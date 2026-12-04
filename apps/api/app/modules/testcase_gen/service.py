from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings
from app.models.org_user import utc_now
from app.models.problem import Problem, ProblemStatement
from app.models.testcase_gen import TestcaseGenJob
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.importer.bundles import BundleValidationError, validate_bundle_segment
from app.modules.judge_transport.contract import MAX_SOURCE_CODE_BYTES
from app.modules.orgs.quotas import assert_org_active_for_execution
from app.modules.testcase_gen.domain import (
    ACTIVE_JOB_STATUSES,
    DEFAULT_CASE_COUNT,
    MAX_BUNDLE_BYTES,
    MAX_CASE_COUNT,
    MAX_CASE_FILE_BYTES,
    TERMINAL_JOB_STATUSES,
    TestcaseGenMode,
    TestcaseGenStatus,
    normalize_gen_language,
)
from app.modules.testcase_gen.schemas import (
    TestcaseGenJobDetailResponse,
    TestcaseGenJobListResponse,
    TestcaseGenTriggerRequest,
)
from app.modules.testcase_gen.staging_store import (
    StagingPathError,
    cleanup_job_staging_dir,
    write_staged_input,
)

ProblemStatusLiteral = Literal["draft", "published", "archived"]


def _validate_source_code(field: str, code: str | None) -> str:
    if code is None or not code.strip():
        raise ApiError(422, "MISSING_SOURCE_CODE", f"{field} is required")
    if len(code.encode("utf-8")) > MAX_SOURCE_CODE_BYTES:
        raise ApiError(
            413,
            "SOURCE_CODE_TOO_LARGE",
            f"{field} exceeds maximum allowed size of {MAX_SOURCE_CODE_BYTES} bytes",
        )
    return code


def _validate_language(field: str, lang: str | None) -> str:
    try:
        return normalize_gen_language(lang)
    except ValueError as exc:
        raise ApiError(422, "UNSUPPORTED_LANGUAGE", f"{field}: {exc}") from exc


def _has_original_samples(db: Session, problem_id: int) -> bool:
    rows = (
        db.execute(
            select(ProblemStatement)
            .where(ProblemStatement.problem_id == problem_id)
            .order_by(ProblemStatement.id.asc())
        )
        .scalars()
        .all()
    )
    if not rows:
        return False
    original = next((r for r in rows if r.is_original), rows[0])
    return any(
        isinstance(sample, dict)
        and isinstance(sample.get("input"), str)
        and isinstance(sample.get("output"), str)
        for sample in (original.samples_json or [])
    )


def job_to_detail_response(
    job: TestcaseGenJob,
    problem: Problem,
) -> TestcaseGenJobDetailResponse:
    return TestcaseGenJobDetailResponse(
        id=job.id,
        job_uuid=job.job_uuid,
        problem_id=problem.id,
        problem_code=problem.problem_code,
        problem_status=cast(ProblemStatusLiteral, problem.status),
        org_id=job.org_id,
        triggered_by=job.triggered_by,
        triggered_by_username=(
            job.trigger_user.username if job.trigger_user is not None else None
        ),
        mode=cast(TestcaseGenMode, job.mode),
        status=cast(TestcaseGenStatus, job.status),
        target_case_count=job.target_case_count,
        repair_attempts=job.repair_attempts,
        judge_batch_job_id=job.judge_batch_job_id,
        result_bundle_id=job.result_bundle_id,
        generator_code=job.generator_code,
        generator_lang=job.generator_lang,
        solution_code=job.solution_code,
        solution_lang=job.solution_lang,
        brute_force_code=job.brute_force_code,
        brute_force_lang=job.brute_force_lang,
        staging_rel_path=job.staging_rel_path,
        diagnostic_log=job.diagnostic_log,
        error_code=job.error_code,
        error_message=job.error_message,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def trigger_testcase_gen_job(
    db: Session,
    *,
    problem: Problem,
    triggered_by: int,
    payload: TestcaseGenTriggerRequest,
    settings: Settings,
) -> TestcaseGenJob:
    job_org_id = problem.origin_org_id if problem.visibility != "platform_public" else None
    if job_org_id is not None:
        assert_org_active_for_execution(db, job_org_id)

    active = db.execute(
        select(TestcaseGenJob.id)
        .where(
            TestcaseGenJob.problem_id == problem.id,
            TestcaseGenJob.status.in_(tuple(ACTIVE_JOB_STATUSES)),
        )
        .limit(1)
    ).scalar_one_or_none()
    if active is not None:
        raise ApiError(
            409,
            "TESTCASE_GEN_JOB_ACTIVE",
            "An active test case generation job is already running or queued for this problem",
        )

    job_uuid = str(uuid.uuid4())
    generator_code: str | None = None
    generator_lang: str | None = None
    solution_code: str | None = None
    solution_lang: str | None = None
    target_case_count = payload.target_case_count
    staging_rel_path: str | None = None

    if payload.mode == "ai_auto":
        if not settings.is_llm_configured():
            raise ApiError(
                503,
                "LLM_NOT_CONFIGURED",
                "LLM gateway is not configured (set LLM_BASE_URL and LLM_API_KEY)",
            )
        if not _has_original_samples(db, problem.id):
            raise ApiError(
                422,
                "NO_SAMPLES",
                "Problem must include at least one sample in its original statement",
            )
    elif payload.mode == "manual_generator":
        generator_code = _validate_source_code("generator_code", payload.generator_code)
        generator_lang = _validate_language("generator_lang", payload.generator_lang)
        solution_code = _validate_source_code("solution_code", payload.solution_code)
        solution_lang = _validate_language("solution_lang", payload.solution_lang)
    elif payload.mode == "manual_inputs":
        solution_code = _validate_source_code("solution_code", payload.solution_code)
        solution_lang = _validate_language("solution_lang", payload.solution_lang)
        raw_inputs = payload.manual_inputs or []
        if not raw_inputs:
            raise ApiError(
                422,
                "MISSING_MANUAL_INPUTS",
                "manual_inputs mode requires at least one .in input case",
            )
        if len(raw_inputs) > MAX_CASE_COUNT:
            raise ApiError(
                422,
                "TOO_MANY_MANUAL_INPUTS",
                f"manual_inputs supports at most {MAX_CASE_COUNT} cases",
            )
        seen_case_ids: set[str] = set()
        total_bytes = 0
        validated_pairs: list[tuple[str, bytes]] = []
        for item in raw_inputs:
            try:
                cid = validate_bundle_segment("case_id", item.case_id)
            except BundleValidationError as exc:
                raise ApiError(422, exc.code, exc.message) from exc
            if cid in seen_case_ids:
                raise ApiError(422, "DUPLICATE_CASE_ID", f"Duplicate manual input case_id {cid!r}")
            seen_case_ids.add(cid)
            encoded = item.content.encode("utf-8")
            if len(encoded) > MAX_CASE_FILE_BYTES:
                raise ApiError(
                    413,
                    "INPUT_FILE_TOO_LARGE",
                    f"Input case {cid!r} exceeds {MAX_CASE_FILE_BYTES} bytes",
                )
            total_bytes += len(encoded)
            if total_bytes > MAX_BUNDLE_BYTES:
                raise ApiError(
                    413,
                    "BUNDLE_TOO_LARGE",
                    f"Total manual inputs exceed {MAX_BUNDLE_BYTES} bytes",
                )
            validated_pairs.append((cid, encoded))

        staging_root = settings.effective_testgen_staging_dir()
        try:
            for cid, data in validated_pairs:
                try:
                    write_staged_input(
                        staging_root,
                        job_uuid,
                        cid,
                        data,
                        max_bytes=MAX_CASE_FILE_BYTES,
                    )
                except StagingPathError as exc:
                    raise ApiError(422, "STAGING_WRITE_FAILED", str(exc)) from exc
        except Exception:
            cleanup_job_staging_dir(staging_root, job_uuid)
            raise
        staging_rel_path = job_uuid
        target_case_count = len(validated_pairs)

    job = TestcaseGenJob(
        job_uuid=job_uuid,
        problem_id=problem.id,
        org_id=job_org_id,
        triggered_by=triggered_by,
        mode=payload.mode,
        status="queued",
        target_case_count=target_case_count,
        repair_attempts=0,
        generator_code=generator_code,
        generator_lang=generator_lang,
        solution_code=solution_code,
        solution_lang=solution_lang,
        staging_rel_path=staging_rel_path,
    )
    try:
        if job_org_id is not None:
            assert_org_active_for_execution(db, job_org_id, lock_share=True)
        db.add(job)
        db.commit()
    except Exception:
        db.rollback()
        if staging_rel_path is not None:
            cleanup_job_staging_dir(settings.effective_testgen_staging_dir(), staging_rel_path)
        raise
    return get_testcase_gen_job_or_404(db, problem=problem, job_uuid=job.job_uuid)


def list_testcase_gen_jobs(
    db: Session,
    *,
    problem: Problem,
    settings: Settings,
    limit: int = 50,
) -> TestcaseGenJobListResponse:
    rows = (
        db.execute(
            select(TestcaseGenJob)
            .where(TestcaseGenJob.problem_id == problem.id)
            .options(selectinload(TestcaseGenJob.trigger_user))
            .order_by(TestcaseGenJob.created_at.desc(), TestcaseGenJob.id.desc())
            .limit(max(1, min(limit, 100)))
        )
        .scalars()
        .all()
    )
    return TestcaseGenJobListResponse(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        problem_status=cast(ProblemStatusLiteral, problem.status),
        llm_configured=settings.is_llm_configured(),
        items=[job_to_detail_response(row, problem) for row in rows],
    )


def get_testcase_gen_job_or_404(
    db: Session,
    *,
    problem: Problem,
    job_uuid: str,
) -> TestcaseGenJob:
    cleaned = job_uuid.strip()
    job = db.execute(
        select(TestcaseGenJob)
        .where(
            TestcaseGenJob.problem_id == problem.id,
            TestcaseGenJob.job_uuid == cleaned,
        )
        .options(selectinload(TestcaseGenJob.trigger_user))
    ).scalar_one_or_none()
    if job is None:
        raise ApiError(
            404,
            "TESTCASE_GEN_JOB_NOT_FOUND",
            "Test case generation job not found",
        )
    return job


def cancel_testcase_gen_job(
    db: Session,
    *,
    problem: Problem,
    job_uuid: str,
) -> tuple[TestcaseGenJob, bool]:
    cleaned = job_uuid.strip()
    job = db.execute(
        select(TestcaseGenJob)
        .where(
            TestcaseGenJob.problem_id == problem.id,
            TestcaseGenJob.job_uuid == cleaned,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if job is None:
        raise ApiError(
            404,
            "TESTCASE_GEN_JOB_NOT_FOUND",
            "Test case generation job not found",
        )
    if job.status == "cancelled":
        return get_testcase_gen_job_or_404(db, problem=problem, job_uuid=job.job_uuid), False
    if job.status in TERMINAL_JOB_STATUSES:
        raise ApiError(
            409,
            "JOB_ALREADY_TERMINAL",
            f"Cannot cancel job in terminal status '{job.status}'",
        )
    now = utc_now()
    job.status = "cancelled"
    job.error_code = "CANCELLED"
    job.error_message = "Cancelled by user"
    job.finished_at = now
    job.updated_at = now
    db.commit()
    return get_testcase_gen_job_or_404(db, problem=problem, job_uuid=job.job_uuid), True


def make_auto_generate_tests_hook(
    settings: Settings,
) -> Callable[[Session, Problem, AuthContext], None]:
    def _hook(db: Session, problem: Problem, ctx: AuthContext) -> None:
        if not settings.is_llm_configured():
            return
        job_org_id = problem.origin_org_id if problem.visibility != "platform_public" else None
        if job_org_id is not None:
            assert_org_active_for_execution(db, job_org_id, lock_share=True)

        active = db.execute(
            select(TestcaseGenJob.id)
            .where(
                TestcaseGenJob.problem_id == problem.id,
                TestcaseGenJob.status.in_(tuple(ACTIVE_JOB_STATUSES)),
            )
            .limit(1)
        ).scalar_one_or_none()
        if active is not None:
            return
        db.add(
            TestcaseGenJob(
                job_uuid=str(uuid.uuid4()),
                problem_id=problem.id,
                org_id=problem.origin_org_id if problem.visibility != "platform_public" else None,
                triggered_by=ctx.actor_user.id,
                mode="ai_auto",
                status="queued",
                target_case_count=DEFAULT_CASE_COUNT,
                repair_attempts=0,
            )
        )
        db.flush()

    return _hook
