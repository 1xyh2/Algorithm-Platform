from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Literal

from redis import Redis
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.clock import get_clock_now, normalize_utc_naive
from app.core.config import Settings
from app.models.classroom import ClassStudent, ClassTeacher
from app.models.contest import Contest, ContestTargetClass
from app.models.org_user import utc_now
from app.models.problem import Problem
from app.models.submission import Submission, SubmissionDetail
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, Role
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)
from app.modules.contests.scoring import should_mask_oi_submission
from app.modules.judge_transport import (
    STREAM_JOBS_NORMAL,
    build_submission_job_envelope,
    enqueue_judge_job,
    generate_job_id,
)
from app.modules.orgs.quotas import (
    acquire_org_judge_slot,
    assert_org_active_for_execution,
    judge_concurrency_exceeded_error,
    release_org_judge_slot,
)
from app.modules.problems.limits import compute_effective_limits
from app.modules.problems.service import (
    can_edit_problem,
    get_visible_problem_or_404,
    verify_active_test_bundle_for_publish,
)
from app.modules.submissions.domain import (
    SubmissionValidationError,
    normalize_submission_language,
    validate_submission_source_code,
)
from app.modules.submissions.schemas import (
    SubmissionCaseResult,
    SubmissionCreateRequest,
    SubmissionDetailResponse,
    SubmissionListResponse,
    SubmissionSummaryResponse,
)
from app.modules.submissions.store import (
    acquire_submission_rate_limit,
    invalidate_profile_analytics_cache,
    rollback_submission_rate_limit,
)

logger = logging.getLogger(__name__)


def _parse_case_results(raw_cases: Any) -> list[SubmissionCaseResult]:
    if not isinstance(raw_cases, list):
        return []
    parsed: list[SubmissionCaseResult] = []
    for item in raw_cases:
        if not isinstance(item, dict):
            continue
        case_id = item.get("case_id")
        verdict = item.get("verdict")
        if not isinstance(case_id, str) or not isinstance(verdict, str):
            continue
        parsed.append(
            SubmissionCaseResult(
                case_id=case_id,
                subtask_id=item.get("subtask_id") if isinstance(item.get("subtask_id"), str) else None,
                verdict=verdict,
                time_ms=int(item.get("time_ms") or 0),
                memory_kb=int(item.get("memory_kb") or 0),
                score_ratio=float(item.get("score_ratio") or 0.0),
                checker_message=str(item.get("checker_message") or ""),
                exit_code=item.get("exit_code") if isinstance(item.get("exit_code"), int) else None,
            )
        )
    return parsed


def submission_to_summary(
    submission: Submission,
    *,
    problem_code: str | None = None,
    username: str | None = None,
    display_name: str | None = None,
    blind_masked: bool = False,
) -> SubmissionSummaryResponse:
    resolved_problem_code = problem_code
    if resolved_problem_code is None and "problem" in submission.__dict__ and submission.problem is not None:
        resolved_problem_code = submission.problem.problem_code

    resolved_username = username
    resolved_display_name = display_name
    if "user" in submission.__dict__ and submission.user is not None:
        if resolved_username is None:
            resolved_username = submission.user.username
        if resolved_display_name is None:
            resolved_display_name = submission.user.display_name

    return SubmissionSummaryResponse(
        id=submission.id,
        org_id=submission.org_id,
        user_id=submission.user_id,
        username=resolved_username,
        display_name=resolved_display_name,
        problem_id=submission.problem_id,
        problem_code=resolved_problem_code,
        judge_job_id=submission.judge_job_id,
        context_type=submission.context_type,  # type: ignore[arg-type]
        context_id=submission.context_id,
        language=submission.language,
        bundle_id=submission.bundle_id,
        bundle_version=submission.bundle_version,
        status=submission.status,  # type: ignore[arg-type]
        verdict=None if blind_masked else submission.verdict,  # type: ignore[arg-type]
        time_ms=None if blind_masked else submission.time_ms,
        memory_kb=None if blind_masked else submission.memory_kb,
        raw_score=None if blind_masked else submission.raw_score,
        max_score=None if blind_masked else submission.max_score,
        passed_cases=None if blind_masked else submission.passed_cases,
        total_cases=submission.total_cases,
        is_terminal=bool(submission.is_terminal),
        blind_masked=blind_masked,
        created_at=submission.created_at,
        finished_at=submission.finished_at,
    )


def submission_to_detail(
    submission: Submission,
    detail: SubmissionDetail,
    *,
    problem_code: str | None = None,
    username: str | None = None,
    display_name: str | None = None,
    blind_masked: bool = False,
) -> SubmissionDetailResponse:
    summary = submission_to_summary(
        submission,
        problem_code=problem_code,
        username=username,
        display_name=display_name,
        blind_masked=blind_masked,
    )
    if blind_masked:
        return SubmissionDetailResponse(
            **summary.model_dump(),
            source_code=detail.source_code,
            compile_output=None,
            case_results=None,
            error_message=None,
        )
    is_pending = (not submission.is_terminal) and submission.status == "pending"
    return SubmissionDetailResponse(
        **summary.model_dump(),
        source_code=detail.source_code,
        compile_output=None if is_pending else detail.compile_output,
        case_results=[] if is_pending else _parse_case_results(detail.case_results_json),
        error_message=None if is_pending else detail.error_message,
    )


def is_submission_oi_blind_masked(
    db: Session,
    ctx: AuthContext,
    submission: Submission,
    *,
    now_utc: dt.datetime | None = None,
) -> bool:
    if (
        submission.context_type != "contest"
        or submission.context_id is None
        or ctx.actor_user.role != Role.STUDENT
    ):
        return False
    contest = db.get(Contest, int(submission.context_id))
    if contest is None:
        return False
    resolved_now = normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())
    return should_mask_oi_submission(
        contest,
        actor_role=ctx.actor_user.role,
        now_utc=resolved_now,
    )


def can_view_submission(
    ctx: AuthContext,
    submission: Submission,
    problem: Problem | None = None,
) -> bool:
    if ctx.is_super_admin:
        if ctx.is_acting_org:
            return (
                submission.org_id == ctx.effective_org_id
                or submission.user_id == ctx.actor_user.id
            )
        return True

    role = ctx.actor_user.role
    if role == Role.STUDENT:
        return (
            submission.user_id == ctx.actor_user.id
            and submission.org_id == ctx.actor_user.org_id
        )

    if submission.org_id is None or submission.org_id != ctx.effective_org_id:
        return False

    if role == Role.ORG_ADMIN:
        return True

    if (
        submission.user_id != ctx.actor_user.id
        and problem is not None
        and problem.visibility == "private"
        and problem.created_by != ctx.actor_user.id
    ):
        return False
    return True


def _resolve_problem_in_scope_or_404(
    db: Session,
    ctx: AuthContext,
    problem_id_or_code: str,
) -> Problem:
    problem = get_visible_problem_or_404(db, ctx, problem_id_or_code)
    if (
        ctx.is_super_admin
        and ctx.is_acting_org
        and problem.visibility != "platform_public"
        and problem.origin_org_id != ctx.effective_org_id
    ):
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
    return problem


def _rate_limit_error(reason: str, retry_after: int) -> ApiError:
    if reason == "cooldown":
        return ApiError(
            429,
            "SUBMISSION_COOLDOWN",
            f"Submission cooldown active; retry in {retry_after}s",
            headers={"Retry-After": str(retry_after)},
        )
    return ApiError(
        429,
        "SUBMISSION_RATE_LIMITED",
        f"Submission rate limit exceeded; retry in {retry_after}s",
        headers={"Retry-After": str(retry_after)},
    )


def _mark_enqueue_failure_terminal(
    db: Session,
    submission_id: int,
    problem_id: int,
) -> None:
    try:
        db.rollback()
        db.expire_all()
        bind = db.get_bind()
        is_mysql = bind is not None and bind.dialect.name == "mysql"
        if is_mysql:
            db.execute(
                select(Problem.id)
                .where(Problem.id == problem_id)
                .with_for_update()
            ).scalar_one_or_none()
        stmt = (
            select(Submission)
            .where(Submission.id == submission_id)
            .execution_options(populate_existing=True)
        )
        if is_mysql:
            stmt = stmt.with_for_update()
        sub = db.execute(stmt).scalar_one_or_none()
        if sub is None or sub.is_terminal:
            db.rollback()
            return
        now = utc_now()
        sub.status = "finished"
        sub.verdict = "SE"
        sub.is_terminal = True
        sub.finished_at = now
        detail = db.get(SubmissionDetail, submission_id)
        if detail is not None:
            detail.error_message = "Failed to enqueue submission job to judge queue"
        if sub.context_type != "contest":
            db.execute(
                update(Problem)
                .where(Problem.id == problem_id)
                .values(submission_count=Problem.submission_count + 1)
            )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "failed to mark submission terminal SE after enqueue error",
            extra={"submission_id": submission_id},
        )


def create_submission(
    db: Session,
    ctx: AuthContext,
    problem_id_or_code: str,
    payload: SubmissionCreateRequest,
    *,
    redis_cache: Redis,
    redis_mq: Redis,
    settings: Settings,
    now_utc: dt.datetime | None = None,
) -> SubmissionSummaryResponse:
    try:
        language = normalize_submission_language(payload.language)
        validate_submission_source_code(payload.source_code)
    except SubmissionValidationError as exc:
        raise ApiError(exc.status_code, exc.code, exc.detail) from exc

    active_org = assert_org_active_for_execution(db, ctx.effective_org_id)
    problem = _resolve_problem_in_scope_or_404(db, ctx, problem_id_or_code)
    if (
        problem.visibility != "platform_public"
        and problem.origin_org_id is not None
        and problem.origin_org_id != ctx.effective_org_id
    ):
        assert_org_active_for_execution(db, problem.origin_org_id)

    if ctx.actor_user.role == Role.STUDENT:
        if problem.status != "published":
            raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
    else:
        if problem.status == "archived":
            raise ApiError(
                422,
                "PROBLEM_ARCHIVED",
                "Archived problems do not accept new submissions",
            )
        if problem.status == "draft" and not can_edit_problem(ctx, problem):
            raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    bundle = verify_active_test_bundle_for_publish(
        db,
        problem,
        testcases_dir=settings.testcases_dir,
    )

    limits = compute_effective_limits(
        time_limit_ms=problem.time_limit_ms,
        memory_limit_kb=problem.memory_limit_kb,
        language=language,
        strict_limits=bool(problem.strict_limits),
        language_limit_overrides=problem.language_limit_overrides_json,
    )

    judge_job_id = generate_job_id("submission")
    fairness_org_id = active_org.id if active_org is not None else None
    org_slot_acquired = False
    if active_org is not None:
        slot = acquire_org_judge_slot(
            redis_cache,
            org_id=active_org.id,
            job_id=judge_job_id,
            max_concurrent=active_org.max_concurrent_submissions,
            ttl_seconds=settings.org_judge_inflight_ttl_seconds,
        )
        if not slot.allowed:
            raise judge_concurrency_exceeded_error()
        org_slot_acquired = True

    rate_result = acquire_submission_rate_limit(
        redis_cache,
        user_id=ctx.actor_user.id,
        job_id=judge_job_id,
        max_submissions=settings.submission_rate_limit_max_submissions,
        window_seconds=settings.submission_rate_limit_window_seconds,
        cooldown_seconds=settings.submission_cooldown_seconds,
    )
    if not rate_result.allowed:
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.warning(
                    "failed to release org judge slot after user rate-limit rejection",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        raise _rate_limit_error(rate_result.reason, rate_result.retry_after_seconds)

    now = (
        normalize_utc_naive(now_utc)
        if now_utc is not None
        else get_clock_now(redis_cache=redis_cache, settings=settings)
    )
    submission = Submission(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        problem_id=problem.id,
        judge_job_id=judge_job_id,
        context_type="practice",
        context_id=None,
        language=language,
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="pending",
        verdict=None,
        passed_cases=0,
        total_cases=bundle.testcase_count,
        is_terminal=False,
        created_at=now,
    )
    try:
        if fairness_org_id is not None:
            assert_org_active_for_execution(db, fairness_org_id, lock_share=True)
        db.add(submission)
        db.flush()
        db.add(
            SubmissionDetail(
                submission_id=submission.id,
                source_code=payload.source_code,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after DB error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        try:
            rollback_submission_rate_limit(
                redis_cache,
                user_id=ctx.actor_user.id,
                member=rate_result.member,
            )
        except Exception:
            logger.exception(
                "failed to roll back submission rate limit after DB error",
                extra={"judge_job_id": judge_job_id, "user_id": ctx.actor_user.id},
            )
        raise

    envelope = build_submission_job_envelope(
        job_id=judge_job_id,
        language=language,
        source_code=payload.source_code,
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        reply_to=settings.judge_result_stream,
    )

    submission_id = submission.id
    problem_id = problem.id
    try:
        enqueue_judge_job(redis_mq, STREAM_JOBS_NORMAL, envelope)
    except Exception as exc:
        logger.exception(
            "failed to enqueue submission job to redis-mq",
            extra={
                "submission_id": submission_id,
                "judge_job_id": judge_job_id,
                "user_id": ctx.actor_user.id,
                "problem_id": problem_id,
            },
        )
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after enqueue error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        _mark_enqueue_failure_terminal(db, submission_id, problem_id)
        try:
            invalidate_profile_analytics_cache(redis_cache, ctx.actor_user.id)
        except Exception:
            logger.warning(
                "failed to invalidate profile analytics cache after enqueue failure",
                extra={"user_id": ctx.actor_user.id, "submission_id": submission_id},
            )
        raise ApiError(
            503,
            "JUDGE_QUEUE_UNAVAILABLE",
            "Judge queue is temporarily unavailable",
        ) from exc

    try:
        invalidate_profile_analytics_cache(redis_cache, ctx.actor_user.id)
    except Exception:
        logger.warning(
            "failed to invalidate profile analytics cache after submission creation",
            extra={"user_id": ctx.actor_user.id, "submission_id": submission.id},
        )

    logger.info(
        "submission enqueued",
        extra={
            "submission_id": submission.id,
            "judge_job_id": judge_job_id,
            "user_id": ctx.actor_user.id,
            "problem_id": problem.id,
            "language": language,
            "bundle_id": bundle.bundle_id,
            "bundle_version": bundle.version,
            "time_limit_ms": limits.time_limit_ms,
            "memory_limit_kb": limits.memory_limit_kb,
        },
    )
    return submission_to_summary(
        submission,
        problem_code=problem.problem_code,
        username=ctx.actor_user.username,
        display_name=ctx.actor_user.display_name,
    )


def _can_teacher_view_contest_submission(
    db: Session,
    ctx: AuthContext,
    submission: Submission,
) -> bool:
    if (
        ctx.actor_user.role != Role.TEACHER
        or submission.context_type not in ("contest", "upsolving")
        or submission.context_id is None
        or submission.org_id != ctx.effective_org_id
    ):
        return False
    contest = db.get(Contest, int(submission.context_id))
    if contest is None or contest.org_id != ctx.effective_org_id:
        return False
    target_cids = set(
        int(cid)
        for cid in db.execute(
            select(ContestTargetClass.class_id).where(ContestTargetClass.contest_id == contest.id)
        )
        .scalars()
        .all()
    )
    if target_cids:
        teacher_cids = set(
            int(cid)
            for cid in db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.org_id == contest.org_id,
                    ClassTeacher.teacher_id == ctx.actor_user.id,
                )
            )
            .scalars()
            .all()
        )
        return bool(target_cids & teacher_cids)
    return contest.created_by == ctx.actor_user.id or (
        contest.enrollment_mode == "org_open" and contest.status != "draft"
    )


def get_visible_submission_or_404(
    db: Session,
    ctx: AuthContext,
    submission_id: int,
    *,
    include_detail: bool = True,
) -> Submission:
    options: list[Any] = [
        selectinload(Submission.problem),
        selectinload(Submission.user),
    ]
    if include_detail:
        options.append(selectinload(Submission.detail))
    submission = db.execute(
        select(Submission).options(*options).where(Submission.id == submission_id)
    ).scalar_one_or_none()
    if submission is None:
        raise ApiError(404, "SUBMISSION_NOT_FOUND", "Submission not found")
    if (
        submission.context_type in ("contest", "upsolving")
        and ctx.actor_user.role == Role.TEACHER
    ):
        if not _can_teacher_view_contest_submission(db, ctx, submission):
            raise ApiError(404, "SUBMISSION_NOT_FOUND", "Submission not found")
        return submission

    if not can_view_submission(ctx, submission, submission.problem):
        if not _can_teacher_view_contest_submission(db, ctx, submission):
            raise ApiError(404, "SUBMISSION_NOT_FOUND", "Submission not found")
    return submission


def get_submission_detail(
    db: Session,
    ctx: AuthContext,
    submission_id: int,
    *,
    now_utc: dt.datetime | None = None,
) -> SubmissionDetailResponse:
    submission = get_visible_submission_or_404(db, ctx, submission_id, include_detail=True)
    detail = submission.detail
    if detail is None:
        raise ApiError(404, "SUBMISSION_NOT_FOUND", "Submission detail not found")
    blind_masked = is_submission_oi_blind_masked(db, ctx, submission, now_utc=now_utc)
    return submission_to_detail(submission, detail, blind_masked=blind_masked)


def list_problem_submissions(
    db: Session,
    ctx: AuthContext,
    problem_id_or_code: str,
    *,
    scope: Literal["mine", "org"] = "mine",
    page: int = 1,
    page_size: int = 20,
    now_utc: dt.datetime | None = None,
) -> SubmissionListResponse:
    problem = _resolve_problem_in_scope_or_404(db, ctx, problem_id_or_code)
    resolved_now = normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())

    filters: list[Any] = [Submission.problem_id == problem.id]
    if ctx.actor_user.role == Role.STUDENT or scope == "mine":
        filters.append(Submission.user_id == ctx.actor_user.id)
    elif ctx.is_super_admin:
        if ctx.is_acting_org:
            filters.append(Submission.org_id == ctx.effective_org_id)
    else:
        filters.append(Submission.org_id == ctx.effective_org_id)
        if (
            ctx.actor_user.role == Role.TEACHER
            and problem.visibility == "private"
            and problem.created_by != ctx.actor_user.id
        ):
            filters.append(Submission.user_id == ctx.actor_user.id)

    if ctx.actor_user.role == Role.STUDENT and ctx.actor_user.org_id is not None:
        unfinalized_ids = get_unfinalized_contest_ids(
            db,
            org_id=ctx.actor_user.org_id,
        )
        exclusion = active_contest_submission_exclusion_clause(unfinalized_ids)
        if exclusion is not None:
            filters.append(exclusion)
    elif ctx.actor_user.role == Role.TEACHER and scope == "org" and ctx.effective_org_id is not None:
        unfinalized_ids = get_unfinalized_contest_ids(
            db,
            org_id=ctx.effective_org_id,
        )
        if unfinalized_ids:
            teacher_cids = {
                int(cid)
                for cid in db.execute(
                    select(ClassTeacher.class_id).where(
                        ClassTeacher.org_id == ctx.effective_org_id,
                        ClassTeacher.teacher_id == ctx.actor_user.id,
                    )
                )
                .scalars()
                .all()
            }
            unfinalized_contests = (
                db.execute(
                    select(Contest)
                    .options(selectinload(Contest.target_classes))
                    .where(Contest.id.in_(sorted(unfinalized_ids)))
                )
                .scalars()
                .all()
            )
            hidden_for_teacher: set[int] = set()
            partial_for_teacher: set[int] = set()
            for contest in unfinalized_contests:
                target_cids = {int(tc.class_id) for tc in contest.target_classes}
                if target_cids:
                    if not (target_cids & teacher_cids):
                        hidden_for_teacher.add(int(contest.id))
                    elif not target_cids.issubset(teacher_cids):
                        partial_for_teacher.add(int(contest.id))
                elif contest.created_by != ctx.actor_user.id and not (
                    contest.enrollment_mode == "org_open" and contest.status != "draft"
                ):
                    hidden_for_teacher.add(int(contest.id))
            exclusion = active_contest_submission_exclusion_clause(hidden_for_teacher)
            if exclusion is not None:
                filters.append(exclusion)
            if partial_for_teacher:
                allowed_student_ids = {
                    int(sid)
                    for sid in db.execute(
                        select(ClassStudent.student_id).where(
                            ClassStudent.org_id == ctx.effective_org_id,
                            ClassStudent.class_id.in_(sorted(teacher_cids)),
                        )
                    )
                    .scalars()
                    .all()
                }
                allowed_student_ids.add(ctx.actor_user.id)
                filters.append(
                    or_(
                        Submission.context_type != "contest",
                        Submission.context_id.is_(None),
                        Submission.context_id.not_in(sorted(partial_for_teacher)),
                        Submission.user_id.in_(sorted(allowed_student_ids)),
                    )
                )

    total = int(
        db.execute(select(func.count(Submission.id)).where(*filters)).scalar_one()
    )
    offset = (page - 1) * page_size
    rows = (
        db.execute(
            select(Submission)
            .options(selectinload(Submission.user))
            .where(*filters)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    masked_contest_ids: set[int] = set()
    if ctx.actor_user.role == Role.STUDENT:
        contest_ids = {
            int(row.context_id)
            for row in rows
            if row.context_type == "contest" and row.context_id is not None
        }
        if contest_ids:
            contests = (
                db.execute(select(Contest).where(Contest.id.in_(contest_ids)))
                .scalars()
                .all()
            )
            masked_contest_ids = {
                c.id
                for c in contests
                if should_mask_oi_submission(c, actor_role=ctx.actor_user.role, now_utc=resolved_now)
            }

    return SubmissionListResponse(
        items=[
            submission_to_summary(
                row,
                problem_code=problem.problem_code,
                blind_masked=(
                    row.context_type == "contest"
                    and row.context_id is not None
                    and int(row.context_id) in masked_contest_ids
                ),
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )
