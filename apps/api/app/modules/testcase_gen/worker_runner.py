from __future__ import annotations

import datetime as dt
import logging
import threading
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.core.config import Settings
from app.models.org_user import Organization, utc_now
from app.models.testcase_gen import TestcaseGenJob
from app.modules.auth.types import OrgStatus
from app.modules.ops.metrics import record_ai_testgen_metric
from app.modules.orgs.quotas import (
    acquire_org_low_slot,
    get_org_low_inflight,
    release_org_low_slot,
    sync_org_low_slot_members,
)
from app.modules.testcase_gen.batch_runner import BatchRunClient
from app.modules.testcase_gen.domain import RUNNING_JOB_STATUSES
from app.modules.testcase_gen.executor import TestcaseGenExecutor

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


def _initial_running_status(mode: str) -> str:
    if mode == "ai_auto":
        return "analyzing"
    if mode == "manual_generator":
        return "verifying_samples"
    return "generating_outputs"


class TestcaseGenWorkerPool:
    def __init__(
        self,
        *,
        settings: Settings,
        stop_event: threading.Event | None = None,
        stale_timeout_seconds: int | None = None,
    ) -> None:
        self._settings = settings
        self._stop_event = stop_event or threading.Event()
        self._stale_timeout_seconds = (
            stale_timeout_seconds
            if stale_timeout_seconds is not None
            else max(600, settings.testgen_batch_wait_timeout_seconds * 2)
        )
        self._startup_recovered = False
        self._lock = threading.Lock()
        self._inflight_job_ids: set[int] = set()
        self._futures: set[Future[None]] = set()
        self._pool = ThreadPoolExecutor(
            max_workers=settings.testgen_max_concurrency,
            thread_name_prefix="testcase-gen",
        )

    def _on_job_done(self, job_id: int, future: Future[None]) -> None:
        with self._lock:
            self._inflight_job_ids.discard(job_id)
            self._futures.discard(future)
        exc = future.exception()
        if exc is not None:
            logger.error(
                "unhandled exception in testcase_gen worker thread",
                extra={"job_id": job_id, "error": str(exc)},
            )

    def _recover_stale_running_jobs(
        self,
        db: object,
        *,
        local_inflight: set[int],
        startup: bool,
    ) -> int:
        from sqlalchemy.orm import Session

        assert isinstance(db, Session)
        now = utc_now()
        stmt = update(TestcaseGenJob).where(
            TestcaseGenJob.status.in_(tuple(RUNNING_JOB_STATUSES))
        )
        if local_inflight:
            stmt = stmt.where(TestcaseGenJob.id.not_in(tuple(local_inflight)))
        if not startup:
            cutoff = now - dt.timedelta(seconds=self._stale_timeout_seconds)
            stmt = stmt.where(TestcaseGenJob.updated_at < cutoff)

        result = db.execute(
            stmt.values(
                status="failed",
                error_code="WORKER_INTERRUPTED",
                error_message="Worker restarted or timed out while job was running",
                finished_at=now,
                updated_at=now,
            )
        )
        recovered = int(result.rowcount or 0)
        if recovered > 0:
            db.commit()
            logger.warning(
                "recovered stale running testcase_gen jobs",
                extra={"recovered_count": recovered, "startup": startup},
            )
        return recovered

    def poll_and_dispatch_once(self, ctx: WorkerContext) -> int:
        if self._stop_event.is_set():
            return 0

        max_global = self._settings.testgen_max_concurrency

        claimed_items: list[tuple[int, int | None]] = []
        with self._lock:
            local_inflight = set(self._inflight_job_ids)
            is_startup = not self._startup_recovered

        if len(local_inflight) >= max_global and not is_startup:
            return 0

        redis_cache = getattr(getattr(ctx, "redis_clients", None), "cache", None)
        with ctx.session_factory() as db:
            try:
                self._recover_stale_running_jobs(
                    db,
                    local_inflight=local_inflight,
                    startup=is_startup,
                )
                if is_startup:
                    with self._lock:
                        self._startup_recovered = True
                if len(local_inflight) >= max_global:
                    return 0
                active_rows = db.execute(
                    select(TestcaseGenJob.id, TestcaseGenJob.org_id).where(
                        TestcaseGenJob.status.in_(tuple(RUNNING_JOB_STATUSES))
                    )
                ).all()
            except (ProgrammingError, OperationalError) as exc:
                if "1146" in str(exc) or "no such table" in str(exc).lower():
                    logger.debug("testcase_gen_jobs table not yet migrated; skipping poll")
                    return 0
                raise

            active_ids = {int(row[0]) for row in active_rows} | local_inflight
            org_active_counts: dict[int, int] = defaultdict(int)
            org_active_tgen_members: dict[int, list[str]] = defaultdict(list)
            for row_id, row_org_id in active_rows:
                if row_org_id is not None:
                    oid_int = int(row_org_id)
                    org_active_counts[oid_int] += 1
                    org_active_tgen_members[oid_int].append(f"tgen:{int(row_id)}")

            for oid_int, member_ids in org_active_tgen_members.items():
                try:
                    sync_org_low_slot_members(
                        redis_cache,
                        org_id=oid_int,
                        active_job_ids=member_ids,
                        ttl_seconds=self._stale_timeout_seconds,
                    )
                except Exception:
                    logger.warning(
                        "failed to sync active testcase_gen low-lane slots to redis",
                        extra={"org_id": oid_int},
                    )

            available_slots = max_global - len(active_ids)
            if available_slots <= 0:
                return 0

            queued_org_ids = {
                int(oid)
                for oid in db.execute(
                    select(TestcaseGenJob.org_id)
                    .where(
                        TestcaseGenJob.status == "queued",
                        TestcaseGenJob.org_id.is_not(None),
                    )
                    .distinct()
                )
                .scalars()
                .all()
                if oid is not None
            }
            org_policies: dict[int, tuple[str, int | None]] = {}
            if queued_org_ids:
                policy_rows = db.execute(
                    select(
                        Organization.id,
                        Organization.status,
                        Organization.max_low_inflight,
                    ).where(Organization.id.in_(tuple(queued_org_ids)))
                ).all()
                for oid, ostatus, ocap in policy_rows:
                    org_policies[int(oid)] = (str(ostatus), int(ocap) if ocap is not None else None)

            inactive_org_ids = {
                oid
                for oid in queued_org_ids
                if oid not in org_policies or org_policies[oid][0] != OrgStatus.ACTIVE.value
            }
            if inactive_org_ids:
                now = utc_now()
                db.execute(
                    update(TestcaseGenJob)
                    .where(
                        TestcaseGenJob.status == "queued",
                        TestcaseGenJob.org_id.in_(tuple(inactive_org_ids)),
                    )
                    .values(
                        status="cancelled",
                        error_code="ORG_INACTIVE",
                        error_message="Cancelled because organization is not active",
                        finished_at=now,
                        updated_at=now,
                    )
                )
                db.commit()

            excluded_org_ids: set[int] = set(inactive_org_ids)
            for oid, (ostatus, ocap) in org_policies.items():
                redis_low_count = 0
                try:
                    redis_low_count = get_org_low_inflight(redis_cache, oid)
                except Exception:
                    redis_low_count = 0
                effective_low = max(org_active_counts[oid], redis_low_count)
                if ostatus != OrgStatus.ACTIVE.value or (
                    ocap is not None and effective_low >= ocap
                ):
                    excluded_org_ids.add(oid)

            attempts = 0
            max_attempts = max(available_slots * 4, 8)
            while len(claimed_items) < available_slots and attempts < max_attempts:
                attempts += 1
                stmt = select(TestcaseGenJob).where(TestcaseGenJob.status == "queued")
                if active_ids:
                    stmt = stmt.where(TestcaseGenJob.id.not_in(tuple(active_ids)))
                if excluded_org_ids:
                    stmt = stmt.where(
                        or_(
                            TestcaseGenJob.org_id.is_(None),
                            TestcaseGenJob.org_id.not_in(tuple(excluded_org_ids)),
                        )
                    )
                job = db.execute(
                    stmt.order_by(TestcaseGenJob.created_at.asc(), TestcaseGenJob.id.asc()).limit(1)
                ).scalar_one_or_none()
                if job is None:
                    break

                slot_acquired = False
                if job.org_id is not None:
                    policy = org_policies.get(job.org_id)
                    cap = policy[1] if policy is not None else None
                    try:
                        slot_res = acquire_org_low_slot(
                            redis_cache,
                            org_id=job.org_id,
                            job_id=f"tgen:{job.id}",
                            max_low_inflight=cap,
                            ttl_seconds=self._stale_timeout_seconds,
                        )
                        if not slot_res.allowed:
                            excluded_org_ids.add(job.org_id)
                            continue
                        slot_acquired = True
                    except Exception:
                        logger.warning(
                            "failed to acquire shared org low-lane slot for testcase_gen job",
                            extra={"org_id": job.org_id, "job_id": job.id},
                        )

                now = utc_now()
                initial_status = _initial_running_status(job.mode)
                claim = db.execute(
                    update(TestcaseGenJob)
                    .where(TestcaseGenJob.id == job.id, TestcaseGenJob.status == "queued")
                    .values(
                        status=initial_status,
                        started_at=now,
                        updated_at=now,
                    )
                )
                db.commit()
                if claim.rowcount != 1:
                    if slot_acquired and job.org_id is not None:
                        try:
                            release_org_low_slot(
                                redis_cache,
                                job_id=f"tgen:{job.id}",
                                org_id=job.org_id,
                            )
                        except Exception:
                            pass
                    active_ids.add(job.id)
                    continue

                claimed_items.append((job.id, job.org_id))
                active_ids.add(job.id)
                if job.org_id is not None:
                    org_active_counts[job.org_id] += 1
                    policy = org_policies.get(job.org_id)
                    if policy is not None and policy[1] is not None and org_active_counts[job.org_id] >= policy[1]:
                        excluded_org_ids.add(job.org_id)

        if not claimed_items:
            return 0

        batch_client = BatchRunClient(
            redis_mq=ctx.redis_clients.mq,
            redis_cache=ctx.redis_clients.cache,
            reply_to=ctx.settings.judge_result_stream,
            wait_timeout_seconds=ctx.settings.testgen_batch_wait_timeout_seconds,
        )
        executor = TestcaseGenExecutor(
            settings=ctx.settings,
            session_factory=ctx.session_factory,
            batch_client=batch_client,
            audit_recorder=getattr(ctx, "audit_recorder", None),
            stop_event=self._stop_event,
        )

        org_by_job_id = {jid: oid for jid, oid in claimed_items}

        def _run_job_and_record(target_job_id: int) -> None:
            target_org_id = org_by_job_id.get(target_job_id)
            try:
                executor.execute_job(target_job_id)
                try:
                    with ctx.session_factory() as db:
                        final_status = db.execute(
                            select(TestcaseGenJob.status).where(TestcaseGenJob.id == target_job_id)
                        ).scalar_one_or_none()
                    if final_status:
                        record_ai_testgen_metric(ctx.redis_clients.cache, str(final_status))
                except Exception:
                    return
            finally:
                if target_org_id is not None:
                    try:
                        release_org_low_slot(
                            redis_cache,
                            job_id=f"tgen:{target_job_id}",
                            org_id=target_org_id,
                        )
                    except Exception:
                        pass

        dispatched = 0
        for job_id, job_org_id in claimed_items:
            with self._lock:
                if self._stop_event.is_set():
                    if job_org_id is not None:
                        try:
                            release_org_low_slot(
                                redis_cache,
                                job_id=f"tgen:{job_id}",
                                org_id=job_org_id,
                            )
                        except Exception:
                            pass
                    break
                self._inflight_job_ids.add(job_id)
                future = self._pool.submit(_run_job_and_record, job_id)
                self._futures.add(future)
                dispatched += 1
            future.add_done_callback(lambda fut, jid=job_id: self._on_job_done(jid, fut))

        return dispatched

    def shutdown(self, *, wait: bool = True) -> None:
        self._stop_event.set()
        self._pool.shutdown(wait=wait, cancel_futures=False)
