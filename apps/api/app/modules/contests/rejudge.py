from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from redis import Redis
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_utc_naive, parse_utc_iso_timestamp
from app.core.config import Settings
from app.models.contest import Contest, ContestProblem
from app.models.org_user import Organization, utc_now
from app.models.problem import Problem
from app.models.submission import Submission
from app.models.testcase_gen import TESTCASE_GEN_RUNNING_STATUSES, TestcaseGenJob
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.types import OrgScopedAuthContext, OrgStatus
from app.modules.contests.schemas import (
    ContestRejudgeRequest,
    ContestRejudgeResponse,
    ContestRejudgeStatusResponse,
)
from app.modules.contests.scoring import ContestStatus
from app.modules.contests.service import (
    _build_org_audit_event,
    _get_authorized_teach_contest,
    _resolve_pinned_bundle_for_submission,
)
from app.modules.judge_transport import (
    STREAM_JOBS_LOW,
    build_submission_job_envelope,
    enqueue_judge_job,
    generate_rejudge_job_id,
)
from app.modules.orgs.quotas import (
    acquire_org_low_slot,
    assert_org_active_for_execution,
    is_mysql_session,
    is_org_active_current_read,
    release_org_low_slot,
    sync_org_low_slot_members,
)
from app.modules.problems.limits import compute_effective_limits
from app.modules.problems.service import verify_active_test_bundle_for_publish

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)

REJUDGE_PENDING_ORGS_KEY = "rejudge:pending:orgs"

_PURGE_ORG_REJUDGE_QUEUE_LUA = """
local queue_key = KEYS[1]
local orgs_key = KEYS[2]
local org_id = ARGV[1]
local items = redis.call('LRANGE', queue_key, 0, -1)
redis.call('DEL', queue_key)
redis.call('SREM', orgs_key, org_id)
return items
"""

_SREM_IF_EMPTY_LUA = """
local queue_key = KEYS[1]
local orgs_key = KEYS[2]
local org_id = ARGV[1]
if redis.call('LLEN', queue_key) == 0 then
  redis.call('SREM', orgs_key, org_id)
  return 1
end
return 0
"""

_REQUEUE_FRONT_WITH_ORG_LUA = """
local queue_key = KEYS[1]
local orgs_key = KEYS[2]
local item = ARGV[1]
local org_id = ARGV[2]
redis.call('LPUSH', queue_key, item)
redis.call('SADD', orgs_key, org_id)
return 1
"""


def _requeue_front_with_org(redis_cache: Redis, org_id: int, item_text: str) -> None:
    queue_key = contest_rejudge_pending_key(org_id)
    if getattr(redis_cache, "eval", None) is not None:
        redis_cache.eval(
            _REQUEUE_FRONT_WITH_ORG_LUA,
            2,
            queue_key,
            REJUDGE_PENDING_ORGS_KEY,
            item_text,
            str(org_id),
        )
        return
    redis_cache.lpush(queue_key, item_text)
    if hasattr(redis_cache, "sadd"):
        redis_cache.sadd(REJUDGE_PENDING_ORGS_KEY, str(org_id))


def _remove_org_if_queue_empty(redis_cache: Redis, org_id: int) -> None:
    queue_key = contest_rejudge_pending_key(org_id)
    if getattr(redis_cache, "eval", None) is not None:
        redis_cache.eval(_SREM_IF_EMPTY_LUA, 2, queue_key, REJUDGE_PENDING_ORGS_KEY, str(org_id))
        return
    if int(redis_cache.llen(queue_key) or 0) <= 0:
        redis_cache.srem(REJUDGE_PENDING_ORGS_KEY, str(org_id))


def contest_rejudge_pending_key(org_id: int) -> str:
    return f"rejudge:pending:{org_id}"


def _decode_str(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _format_utc_iso(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    return f"{normalize_utc_naive(value).isoformat()}Z"


def _snapshot_submission(sub: Submission) -> dict[str, Any]:
    return {
        "judge_job_id": sub.judge_job_id,
        "bundle_id": sub.bundle_id,
        "bundle_version": int(sub.bundle_version),
        "status": sub.status,
        "verdict": sub.verdict,
        "time_ms": sub.time_ms,
        "memory_kb": sub.memory_kb,
        "raw_score": sub.raw_score,
        "max_score": sub.max_score,
        "passed_cases": int(sub.passed_cases),
        "total_cases": int(sub.total_cases),
        "is_terminal": bool(sub.is_terminal),
        "finished_at": _format_utc_iso(sub.finished_at),
    }


def _restore_submission_from_snapshot(
    db: Session,
    *,
    submission_id: int,
    expected_job_id: str,
    previous_snapshot: Mapping[str, Any] | None,
) -> bool:
    stmt = (
        select(Submission)
        .where(Submission.id == submission_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    sub = db.execute(stmt).scalar_one_or_none()
    if (
        sub is None
        or sub.is_terminal
        or sub.status != "pending"
        or sub.judge_job_id != expected_job_id
    ):
        return False

    if isinstance(previous_snapshot, Mapping) and previous_snapshot.get("judge_job_id"):
        sub.judge_job_id = str(previous_snapshot["judge_job_id"])
        sub.bundle_id = str(previous_snapshot.get("bundle_id") or sub.bundle_id)
        sub.bundle_version = int(previous_snapshot.get("bundle_version") or sub.bundle_version)
        sub.status = str(previous_snapshot.get("status") or "finished")
        sub.verdict = (
            str(previous_snapshot["verdict"])
            if previous_snapshot.get("verdict") is not None
            else None
        )
        sub.time_ms = (
            int(previous_snapshot["time_ms"])
            if previous_snapshot.get("time_ms") is not None
            else None
        )
        sub.memory_kb = (
            int(previous_snapshot["memory_kb"])
            if previous_snapshot.get("memory_kb") is not None
            else None
        )
        sub.raw_score = (
            int(previous_snapshot["raw_score"])
            if previous_snapshot.get("raw_score") is not None
            else None
        )
        sub.max_score = (
            int(previous_snapshot["max_score"])
            if previous_snapshot.get("max_score") is not None
            else None
        )
        sub.passed_cases = int(previous_snapshot.get("passed_cases") or 0)
        sub.total_cases = int(previous_snapshot.get("total_cases") or sub.total_cases)
        sub.is_terminal = bool(previous_snapshot.get("is_terminal", True))
        raw_finished = previous_snapshot.get("finished_at")
        sub.finished_at = (
            parse_utc_iso_timestamp(str(raw_finished)) if raw_finished is not None else None
        )
    else:
        sub.status = "finished"
        sub.verdict = "SE"
        sub.is_terminal = True
        sub.finished_at = utc_now()
    return True


def _restore_batch_after_redis_failure(
    db: Session,
    entries: Sequence[Mapping[str, Any]],
) -> None:
    try:
        db.rollback()
        db.expire_all()
        for item in entries:
            _restore_submission_from_snapshot(
                db,
                submission_id=int(item["submission_id"]),
                expected_job_id=str(item["judge_job_id"]),
                previous_snapshot=item.get("previous_snapshot"),
            )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("failed to restore contest rejudge submissions after redis failure")


def trigger_contest_rejudge(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    payload: ContestRejudgeRequest,
    redis_cache: Redis,
    settings: Settings,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> ContestRejudgeResponse:
    now = normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())
    contest, _teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    if contest.status == ContestStatus.DRAFT.value or (
        contest.status == ContestStatus.SCHEDULED.value and now < contest.start_at
    ):
        raise ApiError(
            409,
            "CONTEST_NOT_STARTED",
            "Cannot rejudge a contest before it has started",
        )

    cp_preview = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.id.asc())
        )
        .scalars()
        .all()
    )
    if not cp_preview:
        raise ApiError(422, "CONTEST_NO_PROBLEMS", "Contest has no problems")

    problem_ids_ordered = sorted({int(cp.problem_id) for cp in cp_preview})
    prob_stmt = (
        select(Problem)
        .options(selectinload(Problem.active_test_bundle))
        .where(Problem.id.in_(problem_ids_ordered))
        .order_by(Problem.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        prob_stmt = prob_stmt.with_for_update()
    locked_problems = db.execute(prob_stmt).scalars().all()
    problems_by_id = {int(p.id): p for p in locked_problems}

    cp_stmt = (
        select(ContestProblem)
        .where(ContestProblem.contest_id == contest.id)
        .order_by(ContestProblem.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        cp_stmt = cp_stmt.with_for_update()
    locked_cps = db.execute(cp_stmt).scalars().all()
    cp_by_problem_id = {int(cp.problem_id): cp for cp in locked_cps}
    cp_by_label = {cp.label.upper(): cp for cp in locked_cps}

    scoped_problem_id: int | None = None
    if payload.problem_id is not None:
        if payload.problem_id not in cp_by_problem_id:
            raise ApiError(404, "NOT_FOUND", "Contest problem not found")
        scoped_problem_id = int(payload.problem_id)
    if payload.label is not None:
        label_cp = cp_by_label.get(payload.label.upper())
        if label_cp is None:
            raise ApiError(404, "NOT_FOUND", "Contest problem not found")
        if scoped_problem_id is not None and scoped_problem_id != int(label_cp.problem_id):
            raise ApiError(
                422,
                "INVALID_REJUDGE_SCOPE",
                "problem_id and label refer to different contest problems",
            )
        scoped_problem_id = int(label_cp.problem_id)

    if payload.submission_ids is not None:
        valid_ids = {
            int(sid)
            for sid in db.execute(
                select(Submission.id).where(
                    Submission.id.in_(payload.submission_ids),
                    Submission.context_type == "contest",
                    Submission.context_id == contest.id,
                    Submission.org_id == contest.org_id,
                )
            )
            .scalars()
            .all()
        }
        missing_ids = [sid for sid in payload.submission_ids if sid not in valid_ids]
        if missing_ids:
            raise ApiError(
                404,
                "SUBMISSION_NOT_FOUND",
                f"Contest submission(s) not found: {missing_ids[:5]}",
            )

    sub_filters: list[Any] = [
        Submission.context_type == "contest",
        Submission.context_id == contest.id,
        Submission.org_id == contest.org_id,
        Submission.is_terminal.is_(True),
    ]
    if scoped_problem_id is not None:
        sub_filters.append(Submission.problem_id == scoped_problem_id)
    if payload.submission_ids is not None:
        sub_filters.append(Submission.id.in_(payload.submission_ids))

    sub_stmt = (
        select(Submission)
        .options(selectinload(Submission.detail))
        .where(*sub_filters)
        .order_by(Submission.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        sub_stmt = sub_stmt.with_for_update()
    target_submissions = db.execute(sub_stmt).scalars().all()

    if scoped_problem_id is not None:
        upgrade_target_pids = [scoped_problem_id]
    elif payload.submission_ids is not None:
        upgrade_target_pids = sorted({int(sub.problem_id) for sub in target_submissions})
    else:
        upgrade_target_pids = sorted(cp_by_problem_id.keys())

    upgraded_problem_ids: list[int] = []
    upgrade_records: list[dict[str, Any]] = []
    if payload.upgrade_pinned_bundle:
        for pid in upgrade_target_pids:
            cp = cp_by_problem_id.get(pid)
            prob = problems_by_id.get(pid)
            if cp is None or prob is None:
                continue
            bundle = verify_active_test_bundle_for_publish(
                db, prob, testcases_dir=settings.testcases_dir
            )
            changed = (
                cp.pinned_bundle_id != bundle.bundle_id
                or cp.pinned_bundle_version != bundle.version
                or cp.pinned_time_limit_ms != prob.time_limit_ms
                or cp.pinned_memory_limit_kb != prob.memory_limit_kb
            )
            if changed:
                upgrade_records.append(
                    {
                        "problem_id": pid,
                        "label": cp.label,
                        "previous_bundle_id": cp.pinned_bundle_id,
                        "previous_bundle_version": cp.pinned_bundle_version,
                        "new_bundle_id": bundle.bundle_id,
                        "new_bundle_version": int(bundle.version),
                        "new_time_limit_ms": int(prob.time_limit_ms),
                        "new_memory_limit_kb": int(prob.memory_limit_kb),
                    }
                )
                cp.pinned_bundle_id = bundle.bundle_id
                cp.pinned_bundle_version = int(bundle.version)
                cp.pinned_time_limit_ms = int(prob.time_limit_ms)
                cp.pinned_memory_limit_kb = int(prob.memory_limit_kb)
                cp.pinned_at = now
                cp.updated_at = now
                upgraded_problem_ids.append(pid)

    queue_entries: list[dict[str, Any]] = []
    queued_submission_ids: list[int] = []
    bundle_cache: dict[int, Any] = {}
    for sub in target_submissions:
        if sub.detail is None:
            continue
        cp = cp_by_problem_id.get(int(sub.problem_id))
        if cp is None:
            continue
        pinned_bundle = bundle_cache.get(cp.id)
        if pinned_bundle is None:
            if cp.pinned_bundle_id is None or cp.pinned_bundle_version is None:
                prob = problems_by_id.get(int(cp.problem_id))
                if prob is None:
                    continue
                active_bundle = verify_active_test_bundle_for_publish(
                    db, prob, testcases_dir=settings.testcases_dir
                )
                cp.pinned_bundle_id = active_bundle.bundle_id
                cp.pinned_bundle_version = int(active_bundle.version)
                cp.pinned_time_limit_ms = int(prob.time_limit_ms)
                cp.pinned_memory_limit_kb = int(prob.memory_limit_kb)
                cp.pinned_at = now
                cp.updated_at = now
            pinned_bundle = _resolve_pinned_bundle_for_submission(db, cp)
            bundle_cache[cp.id] = pinned_bundle

        prev_snapshot = _snapshot_submission(sub)
        new_job_id = generate_rejudge_job_id()
        sub.judge_job_id = new_job_id
        sub.bundle_id = pinned_bundle.bundle_id
        sub.bundle_version = int(pinned_bundle.version)
        sub.status = "pending"
        sub.verdict = None
        sub.time_ms = None
        sub.memory_kb = None
        sub.raw_score = None
        sub.max_score = None
        sub.passed_cases = 0
        sub.total_cases = int(pinned_bundle.testcase_count)
        sub.is_terminal = False
        sub.finished_at = None

        queue_entries.append(
            {
                "submission_id": int(sub.id),
                "contest_id": int(contest.id),
                "org_id": int(contest.org_id),
                "problem_id": int(sub.problem_id),
                "judge_job_id": new_job_id,
                "previous_snapshot": prev_snapshot,
            }
        )
        queued_submission_ids.append(int(sub.id))

    staged_events: list[AuditEvent] = []
    if upgraded_problem_ids:
        upgrade_event = _build_org_audit_event(
            scoped,
            native_event_type="contest.bundle_upgraded",
            resource_type="contest",
            resource_id=contest.id,
            action="upgrade_contest_pinned_bundle",
            metadata={
                "contest_id": contest.id,
                "upgraded_problem_ids": upgraded_problem_ids,
                "upgrades": upgrade_records,
            },
        )
        stage_audit_event(db, upgrade_event, audit_recorder=audit_recorder)
        staged_events.append(upgrade_event)

    scope_kind = (
        "submissions"
        if payload.submission_ids is not None
        else ("problem" if scoped_problem_id is not None else "contest")
    )
    rejudge_event = _build_org_audit_event(
        scoped,
        native_event_type="contest.rejudge_triggered",
        resource_type="contest",
        resource_id=contest.id,
        action="trigger_contest_rejudge",
        metadata={
            "contest_id": contest.id,
            "scope": scope_kind,
            "problem_id": scoped_problem_id,
            "queued_count": len(queued_submission_ids),
            "upgrade_pinned_bundle": bool(payload.upgrade_pinned_bundle),
            "upgraded_problem_ids": upgraded_problem_ids,
        },
    )
    stage_audit_event(db, rejudge_event, audit_recorder=audit_recorder)
    staged_events.append(rejudge_event)

    db.commit()
    if audit_recorder is not None:
        for ev in staged_events:
            emit_post_commit_audit(audit_recorder, ev)

    queue_key = contest_rejudge_pending_key(contest.org_id)
    org_queue_len = 0
    if queue_entries:
        try:
            serialized = [
                json.dumps(item, separators=(",", ":"), ensure_ascii=False)
                for item in queue_entries
            ]
            pipe = redis_cache.pipeline(transaction=True)
            pipe.rpush(queue_key, *serialized)
            pipe.sadd(REJUDGE_PENDING_ORGS_KEY, str(contest.org_id))
            pipe.llen(queue_key)
            pipe_res = pipe.execute()
            org_queue_len = int(pipe_res[-1] or len(serialized))
        except Exception as exc:
            logger.exception(
                "failed to enqueue contest rejudge batch to redis",
                extra={"contest_id": contest.id, "org_id": contest.org_id},
            )
            _restore_batch_after_redis_failure(db, queue_entries)
            raise ApiError(
                503,
                "JUDGE_QUEUE_UNAVAILABLE",
                "Contest rejudge queue is temporarily unavailable",
            ) from exc
    else:
        try:
            llen_fn = getattr(redis_cache, "llen", None)
            if llen_fn is not None:
                org_queue_len = int(llen_fn(queue_key) or 0)
        except Exception:
            org_queue_len = 0

    return ContestRejudgeResponse(
        contest_id=contest.id,
        upgraded_problem_ids=upgraded_problem_ids,
        queued_count=len(queued_submission_ids),
        submission_ids=queued_submission_ids,
        org_pending_queue_length=org_queue_len,
    )


def get_contest_rejudge_status(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    redis_cache: Redis | None,
) -> ContestRejudgeStatusResponse:
    contest, _teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=False
    )
    total_submissions = int(
        db.execute(
            select(func.count(Submission.id)).where(
                Submission.context_type == "contest",
                Submission.context_id == contest.id,
                Submission.org_id == contest.org_id,
            )
        ).scalar_one()
    )
    pending_count = int(
        db.execute(
            select(func.count(Submission.id)).where(
                Submission.context_type == "contest",
                Submission.context_id == contest.id,
                Submission.org_id == contest.org_id,
                Submission.is_terminal.is_(False),
                Submission.judge_job_id.like("sub_rj_%"),
            )
        ).scalar_one()
    )
    queued_count = 0
    if redis_cache is not None and hasattr(redis_cache, "lrange"):
        try:
            raw_items = redis_cache.lrange(
                contest_rejudge_pending_key(contest.org_id), 0, -1
            )
            for raw in raw_items:
                try:
                    parsed = json.loads(_decode_str(raw))
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and int(parsed.get("contest_id") or 0) == contest.id:
                    queued_count += 1
        except Exception:
            queued_count = 0

    effective_queued = min(queued_count, pending_count)
    running_count = max(0, pending_count - effective_queued)
    return ContestRejudgeStatusResponse(
        contest_id=contest.id,
        total_submissions=total_submissions,
        pending_count=pending_count,
        queued_count=effective_queued,
        running_count=running_count,
        in_progress=pending_count > 0,
    )


def _pop_all_pending_rejudge_items(redis_cache: Redis | None, org_id: int) -> list[str]:
    if redis_cache is None:
        return []
    queue_key = contest_rejudge_pending_key(org_id)
    if getattr(redis_cache, "eval", None) is not None:
        raw_items = redis_cache.eval(
            _PURGE_ORG_REJUDGE_QUEUE_LUA,
            2,
            queue_key,
            REJUDGE_PENDING_ORGS_KEY,
            str(org_id),
        )
        return [_decode_str(item) for item in (raw_items or [])]
    if hasattr(redis_cache, "lrange"):
        items = [_decode_str(item) for item in redis_cache.lrange(queue_key, 0, -1)]
        if hasattr(redis_cache, "delete"):
            redis_cache.delete(queue_key)
        if hasattr(redis_cache, "srem"):
            redis_cache.srem(REJUDGE_PENDING_ORGS_KEY, str(org_id))
        return items
    return []


def cancel_pending_org_rejudge_backlog(
    db: Session,
    redis_cache: Redis | None,
    *,
    org_id: int,
    reason: str | None = None,
) -> int:
    try:
        raw_items = _pop_all_pending_rejudge_items(redis_cache, org_id)
    except Exception:
        logger.warning(
            "failed to pop pending contest rejudge backlog from redis",
            extra={"org_id": org_id, "reason": reason},
        )
        return 0

    if not raw_items:
        return 0

    restored_count = 0
    restored_contest_ids: set[int] = set()
    restored_participant_pairs: set[tuple[int, int]] = set()
    restored_problem_users: dict[int, set[int]] = {}
    for raw in raw_items:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        sub_id = int(parsed.get("submission_id") or 0)
        job_id = str(parsed.get("judge_job_id") or "")
        if sub_id <= 0 or not job_id:
            continue
        if _restore_submission_from_snapshot(
            db,
            submission_id=sub_id,
            expected_job_id=job_id,
            previous_snapshot=parsed.get("previous_snapshot"),
        ):
            restored_count += 1
            sub_row = db.execute(
                select(Submission.context_id, Submission.user_id, Submission.problem_id).where(
                    Submission.id == sub_id
                )
            ).one_or_none()
            if sub_row is not None and sub_row[0] is not None:
                cid = int(sub_row[0])
                uid = int(sub_row[1])
                pid = int(sub_row[2])
                restored_contest_ids.add(cid)
                restored_participant_pairs.add((cid, uid))
                restored_problem_users.setdefault(pid, set()).add(uid)

    if restored_count > 0:
        db.commit()

        from app.modules.contests.aggregation import refresh_contest_participant_score
        from app.modules.contests.lifecycle import (
            backfill_contest_problem_counters,
            finalize_contest_in_db,
        )
        from app.modules.contests.standings import refresh_contest_standings_cache
        from app.modules.profiles.cache import invalidate_profile_analytics_cache
        from app.modules.submissions.result_handler import recompute_problem_and_user_status

        now = normalize_utc_naive(utc_now())
        is_mysql = is_mysql_session(db)
        contest_status_by_id = {
            int(row[0]): str(row[1])
            for row in db.execute(
                select(Contest.id, Contest.status).where(Contest.id.in_(restored_contest_ids))
            ).all()
        }
        for cid, uid in sorted(restored_participant_pairs):
            if contest_status_by_id.get(cid) != ContestStatus.FINALIZED.value:
                refresh_contest_participant_score(db, contest_id=cid, user_id=uid, now=now)
        db.commit()

        invalidated_users: set[int] = set()
        finalized_cids: set[int] = set()
        for cid in sorted(restored_contest_ids):
            finalized, affected_uids = finalize_contest_in_db(
                db,
                contest_id=cid,
                now=now,
                force_recompute=True,
                backfill_counters=False,
            )
            if finalized:
                db.commit()
                finalized_cids.add(cid)
                invalidated_users.update(affected_uids)
                backfill_contest_problem_counters(
                    db,
                    contest_id=cid,
                    now=now,
                    force_recompute=True,
                )
            else:
                db.rollback()

        if restored_problem_users:
            for pid in sorted(restored_problem_users):
                db.rollback()
                if is_mysql:
                    db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
                recompute_problem_and_user_status(
                    db,
                    problem_id=pid,
                    user_ids=sorted(restored_problem_users[pid]),
                    now=now,
                )
                db.commit()

        if redis_cache is not None:
            for cid in sorted(restored_contest_ids):
                try:
                    refresh_contest_standings_cache(db, redis_cache, cid)
                except Exception:
                    logger.warning(
                        "failed to refresh contest standings cache after rejudge cancellation",
                        extra={"contest_id": cid, "org_id": org_id},
                    )
            for uid in sorted(invalidated_users):
                invalidate_profile_analytics_cache(redis_cache, uid)
    else:
        db.rollback()

    logger.info(
        "cancelled unqueued contest rejudge backlog for inactive organization",
        extra={
            "org_id": org_id,
            "popped_count": len(raw_items),
            "restored_count": restored_count,
            "reason": reason,
        },
    )
    return len(raw_items)


def _is_missing_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "1146" in msg or "no such table" in msg or "doesn't exist" in msg


def drain_contest_rejudge_queues_once(ctx: WorkerContext) -> int:
    redis_cache = ctx.redis_clients.cache
    redis_mq = ctx.redis_clients.mq
    if not hasattr(redis_cache, "smembers"):
        return 0

    raw_orgs = redis_cache.smembers(REJUDGE_PENDING_ORGS_KEY)
    if not raw_orgs:
        return 0

    org_ids: list[int] = []
    for raw_oid in raw_orgs:
        text_oid = _decode_str(raw_oid).strip()
        try:
            org_ids.append(int(text_oid))
        except ValueError:
            redis_cache.srem(REJUDGE_PENDING_ORGS_KEY, text_oid)
    org_ids.sort()

    dispatched_total = 0
    low_ttl = ctx.settings.contest_rejudge_inflight_ttl_seconds

    for org_id in org_ids:
        queue_key = contest_rejudge_pending_key(org_id)
        if int(redis_cache.llen(queue_key) or 0) <= 0:
            _remove_org_if_queue_empty(redis_cache, org_id)
            continue

        with ctx.session_factory() as db:
            try:
                org = db.execute(
                    select(Organization)
                    .where(Organization.id == org_id)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
            except (ProgrammingError, OperationalError) as exc:
                if _is_missing_table_error(exc):
                    return 0
                raise

            if org is None or org.status != OrgStatus.ACTIVE.value:
                cancel_pending_org_rejudge_backlog(
                    db,
                    redis_cache,
                    org_id=org_id,
                    reason=f"org_status={org.status if org is not None else 'missing'}",
                )
                continue

            max_low = int(org.max_low_inflight) if org.max_low_inflight is not None else None
            if max_low == 0:
                db.rollback()
                continue

            running_tgen_ids = [
                f"tgen:{int(jid)}"
                for jid in db.execute(
                    select(TestcaseGenJob.id).where(
                        TestcaseGenJob.org_id == org_id,
                        TestcaseGenJob.status.in_(tuple(TESTCASE_GEN_RUNNING_STATUSES)),
                    )
                )
                .scalars()
                .all()
            ]
            if running_tgen_ids:
                sync_org_low_slot_members(
                    redis_cache,
                    org_id=org_id,
                    active_job_ids=running_tgen_ids,
                    ttl_seconds=low_ttl,
                )
            db.rollback()

        while True:
            peeked_raw = redis_cache.lindex(queue_key, 0)
            if peeked_raw is None:
                _remove_org_if_queue_empty(redis_cache, org_id)
                break

            peeked_text = _decode_str(peeked_raw)
            try:
                descriptor = json.loads(peeked_text)
            except json.JSONDecodeError:
                redis_cache.lpop(queue_key)
                continue

            if not isinstance(descriptor, dict):
                redis_cache.lpop(queue_key)
                continue

            job_id = str(descriptor.get("judge_job_id") or "").strip()
            sub_id = int(descriptor.get("submission_id") or 0)
            contest_id = int(descriptor.get("contest_id") or 0)
            if not job_id or sub_id <= 0 or contest_id <= 0:
                redis_cache.lpop(queue_key)
                continue

            slot = acquire_org_low_slot(
                redis_cache,
                org_id=org_id,
                job_id=job_id,
                max_low_inflight=max_low,
                ttl_seconds=low_ttl,
            )
            if not slot.allowed:
                break

            popped_raw = redis_cache.lpop(queue_key)
            if popped_raw is None:
                release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
                _remove_org_if_queue_empty(redis_cache, org_id)
                break

            popped_text = _decode_str(popped_raw)
            if popped_text != peeked_text:
                release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
                _requeue_front_with_org(redis_cache, org_id, popped_text)
                continue

            with ctx.session_factory() as db:
                if not is_org_active_current_read(db, org_id):
                    release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
                    restored_popped = _restore_submission_from_snapshot(
                        db,
                        submission_id=sub_id,
                        expected_job_id=job_id,
                        previous_snapshot=descriptor.get("previous_snapshot"),
                    )
                    if restored_popped:
                        db.commit()
                        from app.modules.contests.aggregation import refresh_contest_participant_score
                        from app.modules.contests.lifecycle import (
                            backfill_contest_problem_counters,
                            finalize_contest_in_db,
                        )
                        from app.modules.contests.standings import refresh_contest_standings_cache
                        from app.modules.profiles.cache import invalidate_profile_analytics_cache
                        from app.modules.submissions.result_handler import recompute_problem_and_user_status

                        now_restore = normalize_utc_naive(utc_now())
                        is_mysql = is_mysql_session(db)
                        sub_row = db.execute(
                            select(Submission.user_id, Submission.problem_id).where(
                                Submission.id == sub_id
                            )
                        ).one_or_none()
                        if sub_row is not None:
                            r_uid, r_pid = int(sub_row[0]), int(sub_row[1])
                            contest_status = db.execute(
                                select(Contest.status).where(Contest.id == contest_id)
                            ).scalar_one_or_none()
                            if contest_status != ContestStatus.FINALIZED.value:
                                refresh_contest_participant_score(
                                    db, contest_id=contest_id, user_id=r_uid, now=now_restore
                                )
                                db.commit()
                            finalized, aff_uids = finalize_contest_in_db(
                                db,
                                contest_id=contest_id,
                                now=now_restore,
                                force_recompute=True,
                                backfill_counters=False,
                            )
                            if finalized:
                                db.commit()
                                backfill_contest_problem_counters(
                                    db,
                                    contest_id=contest_id,
                                    now=now_restore,
                                    force_recompute=True,
                                )
                            else:
                                db.rollback()
                            db.rollback()
                            if is_mysql:
                                db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
                            recompute_problem_and_user_status(
                                db,
                                problem_id=r_pid,
                                user_ids=[r_uid],
                                now=now_restore,
                            )
                            db.commit()
                            if finalized or contest_status != ContestStatus.FINALIZED.value:
                                try:
                                    refresh_contest_standings_cache(db, redis_cache, contest_id)
                                except Exception:
                                    pass
                            for u in aff_uids:
                                invalidate_profile_analytics_cache(redis_cache, u)
                    else:
                        db.commit()
                    cancel_pending_org_rejudge_backlog(
                        db,
                        redis_cache,
                        org_id=org_id,
                        reason="org_inactive_at_dispatch",
                    )
                    break

                sub = db.execute(
                    select(Submission)
                    .options(
                        selectinload(Submission.detail),
                        selectinload(Submission.problem),
                    )
                    .where(Submission.id == sub_id)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()

                if (
                    sub is None
                    or sub.is_terminal
                    or sub.status != "pending"
                    or sub.judge_job_id != job_id
                    or sub.detail is None
                    or sub.problem is None
                ):
                    db.rollback()
                    release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
                    continue

                cp = db.execute(
                    select(ContestProblem).where(
                        ContestProblem.contest_id == contest_id,
                        ContestProblem.problem_id == sub.problem_id,
                    )
                ).scalar_one_or_none()
                problem = sub.problem
                eff_time_ms = (
                    cp.pinned_time_limit_ms
                    if cp is not None and cp.pinned_time_limit_ms is not None
                    else problem.time_limit_ms
                )
                eff_mem_kb = (
                    cp.pinned_memory_limit_kb
                    if cp is not None and cp.pinned_memory_limit_kb is not None
                    else problem.memory_limit_kb
                )
                limits = compute_effective_limits(
                    time_limit_ms=eff_time_ms,
                    memory_limit_kb=eff_mem_kb,
                    language=sub.language,
                    strict_limits=bool(problem.strict_limits),
                    language_limit_overrides=problem.language_limit_overrides_json,
                )
                envelope = build_submission_job_envelope(
                    job_id=job_id,
                    language=sub.language,
                    source_code=sub.detail.source_code,
                    time_limit_ms=limits.time_limit_ms,
                    memory_limit_kb=limits.memory_limit_kb,
                    bundle_id=sub.bundle_id,
                    bundle_version=sub.bundle_version,
                    priority="low",
                    reply_to=ctx.settings.judge_result_stream,
                )
                try:
                    enqueue_judge_job(redis_mq, STREAM_JOBS_LOW, envelope)
                    dispatched_total += 1
                except Exception:
                    logger.exception(
                        "failed to dispatch contest rejudge job to judge:jobs:low",
                        extra={"org_id": org_id, "submission_id": sub_id, "judge_job_id": job_id},
                    )
                    release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
                    _requeue_front_with_org(redis_cache, org_id, popped_text)
                    db.rollback()
                    break
                db.rollback()

        _remove_org_if_queue_empty(redis_cache, org_id)

    return dispatched_total
