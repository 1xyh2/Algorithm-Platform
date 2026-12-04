from __future__ import annotations

import logging

from redis import Redis
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.problem import Problem
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.custom_runs.domain import (
    CustomRunRecord,
    CustomRunValidationError,
    is_valid_job_id,
    normalize_custom_run_language,
    resolve_custom_run_limits,
    utc_now_iso,
    validate_custom_run_payload_sizes,
)
from app.modules.custom_runs.schemas import (
    CustomRunCreateRequest,
    CustomRunCreateResponse,
    CustomRunStatusResponse,
)
from app.modules.custom_runs.store import (
    acquire_custom_run_admission,
    load_custom_run_record,
    rollback_custom_run_admission,
    save_custom_run_record,
)
from app.modules.judge_transport import (
    STREAM_JOBS_HIGH,
    build_custom_run_job_envelope,
    enqueue_judge_job,
    generate_job_id,
)
from app.modules.orgs.quotas import (
    acquire_org_judge_slot,
    assert_org_active_for_execution,
    judge_concurrency_exceeded_error,
    release_org_judge_slot,
)
from app.modules.problems.service import get_visible_problem_or_404

logger = logging.getLogger(__name__)


def _resolve_optional_problem(
    db: Session,
    ctx: AuthContext,
    payload: CustomRunCreateRequest,
) -> Problem | None:
    raw_id = payload.problem_id
    raw_code = payload.problem_code.strip() if isinstance(payload.problem_code, str) else None
    if raw_code == "":
        raw_code = None

    problem_by_id: Problem | None = None
    if raw_id is not None:
        id_str = str(raw_id).strip()
        if id_str:
            problem_by_id = get_visible_problem_or_404(db, ctx, id_str)

    problem_by_code: Problem | None = None
    if raw_code is not None:
        problem_by_code = get_visible_problem_or_404(db, ctx, raw_code)

    if problem_by_id is not None and problem_by_code is not None:
        if problem_by_id.id != problem_by_code.id:
            raise ApiError(
                422,
                "PROBLEM_REFERENCE_MISMATCH",
                "problem_id and problem_code refer to different problems",
            )
    return problem_by_id or problem_by_code


def _admission_error(reason: str, retry_after: int) -> ApiError:
    if reason == "inflight":
        return ApiError(
            429,
            "CUSTOM_RUN_IN_FLIGHT",
            "Another custom run is already in progress; wait for it to finish",
            headers={"Retry-After": str(retry_after)},
        )
    if reason == "cooldown":
        return ApiError(
            429,
            "CUSTOM_RUN_COOLDOWN",
            f"Custom run cooldown active; retry in {retry_after}s",
            headers={"Retry-After": str(retry_after)},
        )
    return ApiError(
        429,
        "CUSTOM_RUN_RATE_LIMITED",
        f"Custom run rate limit exceeded; retry in {retry_after}s",
        headers={"Retry-After": str(retry_after)},
    )


def create_custom_run(
    db: Session,
    ctx: AuthContext,
    payload: CustomRunCreateRequest,
    *,
    redis_cache: Redis,
    redis_mq: Redis,
    settings: Settings,
) -> CustomRunCreateResponse:
    try:
        language = normalize_custom_run_language(payload.language)
        validate_custom_run_payload_sizes(payload.source_code, payload.stdin)
    except CustomRunValidationError as exc:
        raise ApiError(exc.status_code, exc.code, exc.detail) from exc

    active_org = assert_org_active_for_execution(db, ctx.effective_org_id)
    problem = _resolve_optional_problem(db, ctx, payload)
    limits = resolve_custom_run_limits(
        language=language,
        problem_time_limit_ms=problem.time_limit_ms if problem is not None else None,
        problem_memory_limit_kb=problem.memory_limit_kb if problem is not None else None,
        strict_limits=bool(problem.strict_limits) if problem is not None else False,
        language_limit_overrides=(
            problem.language_limit_overrides_json if problem is not None else None
        ),
    )

    job_id = generate_job_id("custom_run")
    fairness_org_id = active_org.id if active_org is not None else None
    org_slot_acquired = False
    if active_org is not None:
        slot = acquire_org_judge_slot(
            redis_cache,
            org_id=active_org.id,
            job_id=job_id,
            max_concurrent=active_org.max_concurrent_submissions,
            ttl_seconds=settings.org_judge_inflight_ttl_seconds,
        )
        if not slot.allowed:
            raise judge_concurrency_exceeded_error()
        org_slot_acquired = True

    admission = acquire_custom_run_admission(
        redis_cache,
        user_id=ctx.actor_user.id,
        job_id=job_id,
        inflight_ttl_seconds=settings.custom_run_inflight_ttl_seconds,
        max_runs=settings.custom_run_rate_limit_max_runs,
        window_seconds=settings.custom_run_rate_limit_window_seconds,
        cooldown_seconds=settings.custom_run_cooldown_seconds,
    )
    if not admission.allowed:
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=job_id,
                )
            except Exception:
                logger.warning(
                    "failed to release org judge slot after custom run admission rejection",
                    extra={"job_id": job_id, "org_id": fairness_org_id},
                )
        raise _admission_error(admission.reason, admission.retry_after_seconds)

    record = CustomRunRecord(
        job_id=job_id,
        user_id=ctx.actor_user.id,
        org_id=ctx.effective_org_id,
        problem_id=problem.id if problem is not None else None,
        language=language,
        status="queued",
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
        created_at=utc_now_iso(),
    )

    envelope = build_custom_run_job_envelope(
        job_id=job_id,
        language=language,
        source_code=payload.source_code,
        stdin=payload.stdin,
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
        reply_to=settings.judge_result_stream,
    )

    try:
        if fairness_org_id is not None:
            assert_org_active_for_execution(db, fairness_org_id, lock_share=True)
        save_custom_run_record(
            redis_cache,
            record,
            ttl_seconds=settings.custom_run_result_ttl_seconds,
        )
        enqueue_judge_job(redis_mq, STREAM_JOBS_HIGH, envelope)
        if hasattr(db, "rollback"):
            db.rollback()
    except Exception:
        if hasattr(db, "rollback"):
            db.rollback()
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after custom run enqueue error",
                    extra={"job_id": job_id, "org_id": fairness_org_id},
                )
        try:
            rollback_custom_run_admission(
                redis_cache,
                user_id=ctx.actor_user.id,
                job_id=job_id,
                member=admission.member,
            )
        except Exception:
            logger.exception(
                "failed to roll back custom run admission after enqueue error",
                extra={"job_id": job_id, "user_id": ctx.actor_user.id},
            )
        raise

    logger.info(
        "custom run enqueued",
        extra={
            "job_id": job_id,
            "user_id": ctx.actor_user.id,
            "problem_id": record.problem_id,
            "language": language,
            "time_limit_ms": limits.time_limit_ms,
            "memory_limit_kb": limits.memory_limit_kb,
        },
    )
    return CustomRunCreateResponse(
        job_id=job_id,
        status="queued",
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
    )


def load_owned_custom_run_or_404(
    redis_cache: Redis,
    ctx: AuthContext,
    job_id: str,
) -> CustomRunRecord:
    if not is_valid_job_id(job_id):
        raise ApiError(404, "CUSTOM_RUN_NOT_FOUND", "Custom run not found")
    record = load_custom_run_record(redis_cache, job_id)
    if record is None or record.user_id != ctx.actor_user.id:
        raise ApiError(404, "CUSTOM_RUN_NOT_FOUND", "Custom run not found")
    return record


def get_custom_run_status(
    ctx: AuthContext,
    job_id: str,
    *,
    redis_cache: Redis,
) -> CustomRunStatusResponse:
    record = load_owned_custom_run_or_404(redis_cache, ctx, job_id)
    return CustomRunStatusResponse(**record.to_public_dict())
