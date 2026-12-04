from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Literal

from redis import Redis
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import create_session_factory
from app.models.contest import Contest, ContestProblem
from app.models.org_export import OrgExport
from app.models.org_user import utc_now
from app.models.problem import Problem, TestBundle
from app.models.submission import Submission, SubmissionDetail
from app.models.testcase_gen import TestcaseGenJob
from app.modules.auth.errors import ApiError
from app.modules.contests.aggregation import refresh_contest_participant_score
from app.modules.contests.lifecycle import (
    backfill_contest_problem_counters,
    finalize_contest_in_db,
)
from app.modules.contests.scoring import ContestStatus
from app.modules.contests.standings import refresh_contest_standings_cache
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
    contest: Contest | None = None,
) -> tuple[bool, bool, list[int]]:
    submission.status = "finished"
    submission.verdict = "SE"
    submission.is_terminal = True
    submission.finished_at = finished_at
    if detail is not None:
        detail.error_message = error_message

    if submission.context_type == "contest" and submission.context_id is not None:
        if contest is None:
            return False, False, []
        db.flush()
        refresh_contest_participant_score(
            db,
            contest_id=contest.id,
            user_id=submission.user_id,
            now=finished_at,
            bump_standings_version=True,
        )
        if (
            contest.status in (ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)
            and contest.end_at <= finished_at
        ):
            contest.status = ContestStatus.ENDED.value
            contest.updated_at = finished_at
            db.flush()
        if contest.status in (ContestStatus.ENDED.value, ContestStatus.FINALIZED.value):
            remaining_pending = int(
                db.execute(
                    select(func.count(Submission.id)).where(
                        Submission.context_type == "contest",
                        Submission.context_id == contest.id,
                        Submission.is_terminal.is_(False),
                    )
                ).scalar_one()
            )
            if remaining_pending == 0:
                was_finalized = contest.status == ContestStatus.FINALIZED.value
                changed, part_uids = finalize_contest_in_db(
                    db,
                    contest_id=contest.id,
                    now=finished_at,
                    force_recompute=was_finalized,
                    contest_already_locked=True,
                    backfill_counters=False,
                )
                return changed, was_finalized, part_uids
        return False, False, []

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
    return False, False, []


def _resolve_requeue_bundle(
    db: Session,
    problem: Problem,
    submission: Submission,
    *,
    testcases_dir: str,
) -> TestBundle | None:
    pinned = db.execute(
        select(TestBundle).where(
            TestBundle.problem_id == problem.id,
            TestBundle.bundle_id == submission.bundle_id,
            TestBundle.version == submission.bundle_version,
        )
    ).scalar_one_or_none()
    if pinned is not None:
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
            pass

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
    affected_contest_ids: set[int] = set()
    has_contests_table = inspector.has_table("contests")
    has_contest_problems_table = inspector.has_table("contest_problems")

    if inspector.has_table("submissions"):
        with session_factory() as db:
            candidates = [
                (
                    int(row[0]),
                    int(row[1]),
                    str(row[2]),
                    int(row[3]) if row[3] is not None else None,
                )
                for row in db.execute(
                    select(
                        Submission.id,
                        Submission.problem_id,
                        Submission.context_type,
                        Submission.context_id,
                    )
                    .where(
                        Submission.is_terminal.is_(False),
                        Submission.created_at < cutoff_naive,
                    )
                    .order_by(Submission.problem_id.asc(), Submission.id.asc())
                ).all()
            ]
        submissions_scanned = len(candidates)

        for submission_id, problem_id, pre_ctx_type, pre_ctx_id in candidates:
            backfill_contest: tuple[int, bool] | None = None
            with session_factory() as db:
                is_mysql = _is_mysql_session(db)
                if is_mysql:
                    db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))

                contest: Contest | None = None
                if (
                    pre_ctx_type == "contest"
                    and pre_ctx_id is not None
                    and has_contests_table
                ):
                    contest_stmt = (
                        select(Contest)
                        .where(Contest.id == pre_ctx_id)
                        .execution_options(populate_existing=True)
                    )
                    if is_mysql:
                        contest_stmt = contest_stmt.with_for_update()
                    contest = db.execute(contest_stmt).scalar_one_or_none()

                prob_stmt = (
                    select(Problem)
                    .where(Problem.id == problem_id)
                    .execution_options(populate_existing=True)
                )
                if is_mysql:
                    prob_stmt = prob_stmt.with_for_update()
                problem = db.execute(prob_stmt).scalar_one_or_none()

                sub_stmt = (
                    select(Submission)
                    .where(Submission.id == submission_id)
                    .execution_options(populate_existing=True)
                )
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
                    finalized_now, was_finalized, part_uids = _finalize_submission_as_se(
                        db,
                        submission,
                        detail,
                        error_message=DR_SUBMISSION_INTERRUPTED_ERROR,
                        finished_at=now_naive,
                        contest=contest,
                    )
                    db.commit()
                    submissions_marked_se += 1
                    affected_user_ids.add(submission.user_id)
                    if contest is not None:
                        affected_contest_ids.add(int(contest.id))
                        if finalized_now:
                            backfill_contest = (int(contest.id), was_finalized)
                            affected_user_ids.update(part_uids)
                else:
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
                        finalized_now, was_finalized, part_uids = _finalize_submission_as_se(
                            db,
                            submission,
                            detail,
                            error_message=DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR,
                            finished_at=now_naive,
                            contest=contest,
                        )
                        db.commit()
                        submissions_marked_se += 1
                        submissions_marked_se_missing_bundle += 1
                        affected_user_ids.add(submission.user_id)
                        if contest is not None:
                            affected_contest_ids.add(int(contest.id))
                            if finalized_now:
                                backfill_contest = (int(contest.id), was_finalized)
                                affected_user_ids.update(part_uids)
                    else:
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

                        eff_time_ms = problem.time_limit_ms
                        eff_mem_kb = problem.memory_limit_kb
                        if (
                            submission.context_type == "contest"
                            and submission.context_id is not None
                            and has_contest_problems_table
                        ):
                            cp_row = db.execute(
                                select(
                                    ContestProblem.pinned_time_limit_ms,
                                    ContestProblem.pinned_memory_limit_kb,
                                ).where(
                                    ContestProblem.contest_id == int(submission.context_id),
                                    ContestProblem.problem_id == problem.id,
                                )
                            ).one_or_none()
                            if cp_row is not None:
                                if cp_row[0] is not None:
                                    eff_time_ms = int(cp_row[0])
                                if cp_row[1] is not None:
                                    eff_mem_kb = int(cp_row[1])

                        enqueued = False
                        try:
                            limits = compute_effective_limits(
                                time_limit_ms=eff_time_ms,
                                memory_limit_kb=eff_mem_kb,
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

            if backfill_contest is not None:
                b_cid, b_force = backfill_contest
                with session_factory() as db:
                    backfill_contest_problem_counters(
                        db,
                        contest_id=b_cid,
                        now=now_naive,
                        force_recompute=b_force,
                    )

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

    if redis_cache is not None and affected_contest_ids:
        for cid in sorted(affected_contest_ids):
            try:
                with session_factory() as db:
                    refresh_contest_standings_cache(db, redis_cache, cid)
            except Exception:
                logger.warning(
                    "failed to refresh contest standings cache during DR reconcile",
                    extra={"contest_id": cid},
                )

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
