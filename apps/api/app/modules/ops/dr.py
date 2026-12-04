from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Literal

from redis import Redis
from sqlalchemy import func, inspect, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import create_session_factory
from app.models.org_export import OrgExport
from app.models.org_user import utc_now
from app.models.problem import Problem, TestBundle
from app.models.submission import Submission, SubmissionDetail
from app.models.testcase_gen import TestcaseGenJob
from app.modules.auth.errors import ApiError
from app.modules.judge_transport import (
    STREAM_JOBS_NORMAL,
    build_submission_job_envelope,
    enqueue_judge_job,
)
from app.modules.problems.limits import compute_effective_limits
from app.modules.problems.service import verify_active_test_bundle_for_publish
from app.modules.submissions.result_handler import _upsert_user_problem_status
from app.modules.submissions.store import invalidate_profile_analytics_cache
from app.modules.testcase_gen.domain import RUNNING_JOB_STATUSES

logger = logging.getLogger(__name__)

ReconcileMode = Literal["mark_se", "requeue"]

DR_SUBMISSION_INTERRUPTED_ERROR = "System Error: interrupted during disaster recovery restore"
DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR = (
    "System Error: interrupted during disaster recovery restore (test bundle unavailable)"
)
DR_JOB_INTERRUPTED_CODE = "DR_INTERRUPTED"
DR_JOB_INTERRUPTED_MESSAGE = "Interrupted during disaster recovery restore"
DR_REQUEUE_DEDUP_KEY_PREFIX = "dr:requeue:submission:"
_MIN_REQUEUE_DEDUP_TTL_SECONDS = 300


@dataclass(frozen=True)
class ReconcileAfterRestoreReport:
    mode: ReconcileMode
    stale_minutes: int
    cutoff_utc: str
    submissions_scanned: int
    submissions_marked_se: int
    submissions_requeued: int
    submissions_skipped_already_requeued: int
    submissions_marked_se_missing_bundle: int
    testcase_gen_jobs_failed: int
    org_exports_failed: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "stale_minutes": self.stale_minutes,
            "cutoff_utc": self.cutoff_utc,
            "submissions_scanned": self.submissions_scanned,
            "submissions_marked_se": self.submissions_marked_se,
            "submissions_requeued": self.submissions_requeued,
            "submissions_skipped_already_requeued": self.submissions_skipped_already_requeued,
            "submissions_marked_se_missing_bundle": self.submissions_marked_se_missing_bundle,
            "testcase_gen_jobs_failed": self.testcase_gen_jobs_failed,
            "org_exports_failed": self.org_exports_failed,
        }


def _to_naive_utc(ts: dt.datetime) -> dt.datetime:
    if ts.tzinfo is None:
        return ts
    return ts.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "mysql"


def _finalize_submission_as_se(
    db: Session,
    submission: Submission,
    detail: SubmissionDetail | None,
    *,
    error_message: str,
    finished_at: dt.datetime,
) -> None:
    submission.status = "finished"
    submission.verdict = "SE"
    submission.is_terminal = True
    submission.finished_at = finished_at
    if detail is not None:
        detail.error_message = error_message

    db.execute(
        update(Problem)
        .where(Problem.id == submission.problem_id)
        .values(submission_count=Problem.submission_count + 1)
    )
    _upsert_user_problem_status(
        db,
        user_id=submission.user_id,
        problem_id=submission.problem_id,
        org_id=submission.org_id,
        verdict="SE",
        finished_at=finished_at,
    )


def _resolve_requeue_bundle(
    db: Session,
    problem: Problem,
    submission: Submission,
    *,
    testcases_dir: str,
) -> TestBundle | None:
    try:
        active_bundle = verify_active_test_bundle_for_publish(
            db,
            problem,
            testcases_dir=testcases_dir,
        )
    except ApiError:
        return None

    if (
        active_bundle.bundle_id == submission.bundle_id
        and active_bundle.version == submission.bundle_version
    ):
        return active_bundle

    pinned = db.execute(
        select(TestBundle).where(
            TestBundle.problem_id == problem.id,
            TestBundle.bundle_id == submission.bundle_id,
            TestBundle.version == submission.bundle_version,
        )
    ).scalar_one_or_none()
    if pinned is None:
        return None

    probe_problem = Problem(
        id=problem.id,
        active_test_bundle_id=pinned.id,
    )
    try:
        return verify_active_test_bundle_for_publish(
            db,
            probe_problem,
            testcases_dir=testcases_dir,
        )
    except ApiError:
        return None


def reconcile_after_restore(
    engine: Engine,
    settings: Settings,
    *,
    stale_minutes: int = 5,
    mode: ReconcileMode = "mark_se",
    redis_mq: Redis | None = None,
    redis_cache: Redis | None = None,
    now: dt.datetime | None = None,
) -> ReconcileAfterRestoreReport:
    if stale_minutes < 0:
        raise ValueError("stale_minutes must be >= 0")
    if mode not in ("mark_se", "requeue"):
        raise ValueError(f"unsupported reconcile mode: {mode!r}")
    if mode == "requeue" and redis_mq is None:
        raise ValueError("redis_mq client is required when mode='requeue'")

    now_naive = _to_naive_utc(now or utc_now())
    cutoff_naive = now_naive - dt.timedelta(minutes=stale_minutes)
    cutoff_utc = cutoff_naive.replace(tzinfo=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dedup_ttl = max(stale_minutes * 60, _MIN_REQUEUE_DEDUP_TTL_SECONDS)

    inspector = inspect(engine)
    session_factory = create_session_factory(engine)

    submissions_scanned = 0
    submissions_marked_se = 0
    submissions_requeued = 0
    submissions_skipped_already_requeued = 0
    submissions_marked_se_missing_bundle = 0
    affected_user_ids: set[int] = set()

    if inspector.has_table("submissions"):
        with session_factory() as db:
            candidates = [
                (int(row[0]), int(row[1]))
                for row in db.execute(
                    select(Submission.id, Submission.problem_id)
                    .where(
                        Submission.is_terminal.is_(False),
                        Submission.created_at < cutoff_naive,
                    )
                    .order_by(Submission.problem_id.asc(), Submission.id.asc())
                ).all()
            ]
        submissions_scanned = len(candidates)

        for submission_id, problem_id in candidates:
            with session_factory() as db:
                is_mysql = _is_mysql_session(db)

                prob_stmt = select(Problem).where(Problem.id == problem_id)
                if is_mysql:
                    prob_stmt = prob_stmt.with_for_update()
                problem = db.execute(prob_stmt).scalar_one_or_none()

                sub_stmt = select(Submission).where(Submission.id == submission_id)
                if is_mysql:
                    sub_stmt = sub_stmt.with_for_update()
                submission = db.execute(sub_stmt).scalar_one_or_none()

                if (
                    submission is None
                    or submission.is_terminal
                    or _to_naive_utc(submission.created_at) >= cutoff_naive
                ):
                    db.rollback()
                    continue

                detail = db.get(SubmissionDetail, submission.id)

                if mode == "mark_se":
                    _finalize_submission_as_se(
                        db,
                        submission,
                        detail,
                        error_message=DR_SUBMISSION_INTERRUPTED_ERROR,
                        finished_at=now_naive,
                    )
                    db.commit()
                    submissions_marked_se += 1
                    affected_user_ids.add(submission.user_id)
                    continue

                target_bundle = (
                    _resolve_requeue_bundle(
                        db,
                        problem,
                        submission,
                        testcases_dir=settings.testcases_dir,
                    )
                    if problem is not None
                    else None
                )
                if (
                    problem is None
                    or detail is None
                    or not detail.source_code
                    or target_bundle is None
                ):
                    _finalize_submission_as_se(
                        db,
                        submission,
                        detail,
                        error_message=DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR,
                        finished_at=now_naive,
                    )
                    db.commit()
                    submissions_marked_se += 1
                    submissions_marked_se_missing_bundle += 1
                    affected_user_ids.add(submission.user_id)
                    continue

                assert redis_mq is not None
                dedup_key = f"{DR_REQUEUE_DEDUP_KEY_PREFIX}{submission.id}"
                acquired = bool(
                    redis_mq.set(
                        dedup_key,
                        submission.judge_job_id,
                        nx=True,
                        ex=dedup_ttl,
                    )
                )
                if not acquired:
                    db.rollback()
                    submissions_skipped_already_requeued += 1
                    continue

                enqueued = False
                try:
                    limits = compute_effective_limits(
                        time_limit_ms=problem.time_limit_ms,
                        memory_limit_kb=problem.memory_limit_kb,
                        language=submission.language,
                        strict_limits=bool(problem.strict_limits),
                        language_limit_overrides=problem.language_limit_overrides_json,
                    )
                    envelope = build_submission_job_envelope(
                        job_id=submission.judge_job_id,
                        language=submission.language,
                        source_code=detail.source_code,
                        time_limit_ms=limits.time_limit_ms,
                        memory_limit_kb=limits.memory_limit_kb,
                        bundle_id=target_bundle.bundle_id,
                        bundle_version=target_bundle.version,
                        reply_to=settings.judge_result_stream,
                    )

                    submission.status = "pending"
                    submission.verdict = None
                    submission.time_ms = None
                    submission.memory_kb = None
                    submission.raw_score = None
                    submission.max_score = None
                    submission.passed_cases = 0
                    submission.total_cases = target_bundle.testcase_count
                    submission.finished_at = None
                    detail.compile_output = None
                    detail.case_results_json = None
                    detail.error_message = None

                    db.flush()
                    enqueue_judge_job(redis_mq, STREAM_JOBS_NORMAL, envelope)
                    enqueued = True
                    db.commit()
                except Exception:
                    db.rollback()
                    if not enqueued:
                        try:
                            redis_mq.delete(dedup_key)
                        except Exception:
                            logger.warning(
                                "failed to clear dr requeue dedup key after error",
                                extra={"submission_id": submission.id},
                            )
                    raise

                submissions_requeued += 1

    testcase_gen_jobs_failed = 0
    if inspector.has_table("testcase_gen_jobs"):
        with session_factory() as db:
            res = db.execute(
                update(TestcaseGenJob)
                .where(
                    TestcaseGenJob.status.in_(tuple(RUNNING_JOB_STATUSES)),
                    func.coalesce(
                        TestcaseGenJob.updated_at,
                        TestcaseGenJob.started_at,
                        TestcaseGenJob.created_at,
                    )
                    < cutoff_naive,
                )
                .values(
                    status="failed",
                    error_code=DR_JOB_INTERRUPTED_CODE,
                    error_message=DR_JOB_INTERRUPTED_MESSAGE,
                    finished_at=now_naive,
                    updated_at=now_naive,
                )
            )
            testcase_gen_jobs_failed = int(res.rowcount or 0)
            db.commit()

    org_exports_failed = 0
    if inspector.has_table("org_exports"):
        with session_factory() as db:
            res = db.execute(
                update(OrgExport)
                .where(
                    OrgExport.status == "running",
                    func.coalesce(OrgExport.started_at, OrgExport.created_at) < cutoff_naive,
                )
                .values(
                    status="failed",
                    error_message=DR_JOB_INTERRUPTED_MESSAGE,
                    finished_at=now_naive,
                )
            )
            org_exports_failed = int(res.rowcount or 0)
            db.commit()

    if redis_cache is not None and affected_user_ids:
        for uid in sorted(affected_user_ids):
            try:
                invalidate_profile_analytics_cache(redis_cache, uid)
            except Exception:
                logger.warning(
                    "failed to invalidate profile analytics cache during DR reconcile",
                    extra={"user_id": uid},
                )

    return ReconcileAfterRestoreReport(
        mode=mode,
        stale_minutes=stale_minutes,
        cutoff_utc=cutoff_utc,
        submissions_scanned=submissions_scanned,
        submissions_marked_se=submissions_marked_se,
        submissions_requeued=submissions_requeued,
        submissions_skipped_already_requeued=submissions_skipped_already_requeued,
        submissions_marked_se_missing_bundle=submissions_marked_se_missing_bundle,
        testcase_gen_jobs_failed=testcase_gen_jobs_failed,
        org_exports_failed=org_exports_failed,
    )
