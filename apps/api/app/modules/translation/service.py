from __future__ import annotations

import datetime as dt
import logging
import threading
import uuid
from collections.abc import Callable
from typing import cast

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.redis_clients import RedisClients
from app.models.org_user import utc_now
from app.models.problem import Problem, ProblemStatement
from app.modules.auth.audit import AuditEvent, AuditRecorder, StructuredLogAuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.llm.client import OpenAICompatibleLlmClient
from app.modules.llm.errors import LLM_INVALID_RESPONSE, LLM_NOT_CONFIGURED, LlmGatewayError
from app.modules.ops.metrics import record_ai_translation_metric
from app.modules.problems.schemas import TranslationSource
from app.modules.translation.domain import (
    OriginalSample,
    OriginalStatementSource,
    TranslatedStatementDraft,
    TranslationStatusValue,
    build_translation_messages,
    extract_translatable_input,
    merge_frozen_samples,
    parse_translation_response,
    validate_translated_draft,
)
from app.modules.translation.schemas import TranslationStatusResponse
from app.modules.translation.store import (
    TranslationJobMessage,
    TranslationStatusRecord,
    acquire_translation_lock,
    claim_or_refresh_translation_lock,
    enqueue_translation_job,
    is_translation_locked,
    load_translation_status,
    release_translation_lock,
    save_translation_status,
)

logger = logging.getLogger(__name__)


def _is_chinese_lang(lang: str) -> bool:
    return lang.strip().lower() in ("zh", "zh-cn")


def _load_problem_statements(db: Session, problem_id: int) -> list[ProblemStatement]:
    return list(
        db.execute(
            select(ProblemStatement)
            .where(ProblemStatement.problem_id == problem_id)
            .order_by(ProblemStatement.id.asc())
        )
        .scalars()
        .all()
    )


def _find_original_row(rows: list[ProblemStatement]) -> ProblemStatement | None:
    if not rows:
        return None
    return next((row for row in rows if row.is_original), rows[0])


def _find_zh_row(rows: list[ProblemStatement]) -> ProblemStatement | None:
    return next((row for row in rows if _is_chinese_lang(row.lang)), None)


def load_original_statement_source(
    db: Session,
    problem: Problem,
) -> OriginalStatementSource | None:
    rows = _load_problem_statements(db, problem.id)
    original = _find_original_row(rows)
    if original is None:
        return None

    samples: list[OriginalSample] = []
    for raw_sample in original.samples_json or []:
        if not isinstance(raw_sample, dict):
            continue
        inp = str(raw_sample.get("input", ""))
        out = str(raw_sample.get("output", ""))
        raw_exp = raw_sample.get("explanation")
        exp = str(raw_exp) if raw_exp is not None else None
        samples.append(OriginalSample(input_text=inp, output_text=out, explanation=exp))

    return OriginalStatementSource(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        lang=original.lang,
        title=original.title,
        description_md=original.description_md,
        input_format_md=original.input_format_md,
        output_format_md=original.output_format_md,
        constraints_and_hints_md=original.constraints_and_hints_md,
        samples=tuple(samples),
    )


def get_translation_status(
    db: Session,
    *,
    problem: Problem,
    redis_cache: Redis,
    settings: Settings,
) -> TranslationStatusResponse:
    problem_id = problem.id
    problem_code = problem.problem_code

    record = load_translation_status(redis_cache, problem_id)
    locked = is_translation_locked(redis_cache, problem_id)

    if record is not None and record.status in ("queued", "running") and not locked:
        recheck = load_translation_status(redis_cache, problem_id)
        if recheck is not None:
            record = recheck
        locked = is_translation_locked(redis_cache, problem_id)

    db.rollback()
    rows = _load_problem_statements(db, problem_id)
    original = _find_original_row(rows)
    zh_stmt = _find_zh_row(rows)
    has_zh = zh_stmt is not None and (original is None or zh_stmt.id != original.id)
    zh_is_stale = bool(zh_stmt.is_stale) if has_zh and zh_stmt is not None else False
    zh_source: TranslationSource | None = (
        cast(TranslationSource, zh_stmt.translation_source)
        if has_zh
        and zh_stmt is not None
        and zh_stmt.translation_source in ("ai_deepseek", "manual")
        else None
    )

    if record is None:
        status: TranslationStatusValue = "running" if locked else "idle"
        return TranslationStatusResponse(
            problem_id=problem_id,
            problem_code=problem_code,
            status=status,
            source_lang=original.lang if original is not None else None,
            llm_configured=settings.is_llm_configured(),
            has_zh_translation=has_zh,
            zh_is_stale=zh_is_stale,
            zh_translation_source=zh_source,
        )

    effective_status = record.status
    error_code = record.error_code
    error_message = record.error_message
    if effective_status in ("queued", "running") and not locked:
        updated = record.parsed_updated_at()
        age_ok = (
            updated is not None
            and (utc_now() - updated) < dt.timedelta(seconds=2)
        )
        if not age_ok:
            effective_status = "failed"
            error_code = "TRANSLATION_LOCK_EXPIRED"
            error_message = "Translation job lock expired before completion; please retry."

    return TranslationStatusResponse(
        problem_id=problem_id,
        problem_code=problem_code,
        status=effective_status,
        job_id=record.job_id,
        source_lang=record.source_lang or (original.lang if original is not None else None),
        target_lang=record.target_lang,
        trigger=record.trigger,
        llm_configured=settings.is_llm_configured(),
        has_zh_translation=has_zh,
        zh_is_stale=zh_is_stale,
        zh_translation_source=zh_source,
        translation_warnings=list(record.translation_warnings),
        retry_used=record.retry_used,
        model=record.model,
        error_code=error_code,
        error_message=error_message,
        updated_at=record.parsed_updated_at(),
    )


def trigger_problem_translation(
    db: Session,
    *,
    problem: Problem,
    ctx: AuthContext,
    redis_clients: RedisClients,
    settings: Settings,
) -> TranslationStatusResponse:
    if not settings.is_llm_configured():
        raise ApiError(
            503,
            LLM_NOT_CONFIGURED,
            "LLM gateway is not configured (set LLM_BASE_URL and LLM_API_KEY)",
        )

    source = load_original_statement_source(db, problem)
    if source is None:
        raise ApiError(
            422,
            "MISSING_ORIGINAL_STATEMENT",
            "Problem has no original statement to translate",
        )
    if _is_chinese_lang(source.lang):
        raise ApiError(
            422,
            "ORIGINAL_STATEMENT_ALREADY_ZH",
            "Original statement is already in Chinese ('zh')",
        )

    job_id = str(uuid.uuid4())
    acquired = acquire_translation_lock(
        redis_clients.cache,
        problem_id=problem.id,
        owner_token=job_id,
        ttl_seconds=settings.translate_lock_ttl_seconds,
    )
    if not acquired:
        raise ApiError(
            409,
            "TRANSLATION_IN_PROGRESS",
            "A translation job is already queued or running for this problem",
        )

    now_iso = utc_now().isoformat()
    queued_record = TranslationStatusRecord(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        status="queued",
        job_id=job_id,
        source_lang=source.lang,
        target_lang="zh",
        trigger="manual",
        model=settings.llm_translate_model,
        updated_at=now_iso,
    )
    job_msg = TranslationJobMessage(
        job_id=job_id,
        problem_id=problem.id,
        problem_code=problem.problem_code,
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=problem.origin_org_id if problem.visibility != "platform_public" else None,
        trigger="manual",
        enqueued_at=now_iso,
    )
    try:
        save_translation_status(
            redis_clients.cache,
            queued_record,
            ttl_seconds=settings.translate_status_ttl_seconds,
        )
        enqueue_translation_job(redis_clients.mq, job_msg)
    except Exception:
        release_translation_lock(
            redis_clients.cache,
            problem_id=problem.id,
            owner_token=job_id,
        )
        raise

    return get_translation_status(
        db,
        problem=problem,
        redis_cache=redis_clients.cache,
        settings=settings,
    )


def enqueue_auto_translation_for_problem(
    db: Session,
    *,
    problem: Problem,
    ctx: AuthContext,
    redis_clients: RedisClients,
    settings: Settings,
) -> bool:
    if not settings.is_llm_configured():
        return False

    source = load_original_statement_source(db, problem)
    if source is None or _is_chinese_lang(source.lang):
        return False

    rows = _load_problem_statements(db, problem.id)
    existing_zh = _find_zh_row(rows)
    if existing_zh is not None and not existing_zh.is_original and existing_zh.translation_source == "manual":
        return False

    job_id = str(uuid.uuid4())
    acquired = acquire_translation_lock(
        redis_clients.cache,
        problem_id=problem.id,
        owner_token=job_id,
        ttl_seconds=settings.translate_lock_ttl_seconds,
    )
    if not acquired:
        return False

    now_iso = utc_now().isoformat()
    queued_record = TranslationStatusRecord(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        status="queued",
        job_id=job_id,
        source_lang=source.lang,
        target_lang="zh",
        trigger="auto_import",
        model=settings.llm_translate_model,
        updated_at=now_iso,
    )
    job_msg = TranslationJobMessage(
        job_id=job_id,
        problem_id=problem.id,
        problem_code=problem.problem_code,
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=problem.origin_org_id if problem.visibility != "platform_public" else None,
        trigger="auto_import",
        enqueued_at=now_iso,
    )
    try:
        save_translation_status(
            redis_clients.cache,
            queued_record,
            ttl_seconds=settings.translate_status_ttl_seconds,
        )
        enqueue_translation_job(redis_clients.mq, job_msg)
    except Exception:
        release_translation_lock(
            redis_clients.cache,
            problem_id=problem.id,
            owner_token=job_id,
        )
        logger.warning(
            "failed to enqueue auto_translate job",
            extra={"problem_id": problem.id, "problem_code": problem.problem_code},
            exc_info=True,
        )
        return False
    return True


def make_auto_translate_hook(
    settings: Settings,
    redis_clients: RedisClients,
) -> Callable[[Session, Problem, AuthContext], None]:
    def _hook(db: Session, problem: Problem, ctx: AuthContext) -> None:
        enqueue_auto_translation_for_problem(
            db,
            problem=problem,
            ctx=ctx,
            redis_clients=redis_clients,
            settings=settings,
        )

    return _hook


def _persist_translated_zh_statement(
    db: Session,
    *,
    problem_id: int,
    source: OriginalStatementSource,
    draft: TranslatedStatementDraft,
    actor_user_id: int,
    preserve_manual_if_auto: bool,
) -> bool:
    rows = _load_problem_statements(db, problem_id)
    original = _find_original_row(rows)
    if original is None or _is_chinese_lang(original.lang):
        return False

    existing_zh = next((row for row in rows if row.lang == "zh" and row.id != original.id), None)
    if (
        preserve_manual_if_auto
        and existing_zh is not None
        and existing_zh.translation_source == "manual"
    ):
        return False

    frozen_samples = merge_frozen_samples(source.samples, draft.sample_explanations)
    if existing_zh is not None:
        existing_zh.is_original = False
        existing_zh.is_stale = False
        existing_zh.translation_source = "ai_deepseek"
        existing_zh.translated_by = actor_user_id
        existing_zh.title = draft.title
        existing_zh.description_md = draft.description_md
        existing_zh.input_format_md = draft.input_format_md
        existing_zh.output_format_md = draft.output_format_md
        existing_zh.constraints_and_hints_md = draft.constraints_and_hints_md
        existing_zh.samples_json = frozen_samples
    else:
        db.add(
            ProblemStatement(
                problem_id=problem_id,
                lang="zh",
                is_original=False,
                is_stale=False,
                translation_source="ai_deepseek",
                translated_by=actor_user_id,
                title=draft.title,
                description_md=draft.description_md,
                input_format_md=draft.input_format_md,
                output_format_md=draft.output_format_md,
                constraints_and_hints_md=draft.constraints_and_hints_md,
                samples_json=frozen_samples,
            )
        )
    db.commit()
    return True


def execute_translation_job(
    job: TranslationJobMessage,
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
    llm_client: OpenAICompatibleLlmClient | None = None,
    audit_recorder: AuditRecorder | None = None,
    stop_event: threading.Event | None = None,
) -> TranslationStatusRecord | None:
    claimed = claim_or_refresh_translation_lock(
        redis_cache,
        problem_id=job.problem_id,
        owner_token=job.job_id,
        ttl_seconds=settings.translate_lock_ttl_seconds,
    )
    if not claimed:
        logger.info(
            "skipping duplicate translation job while lock held by another run",
            extra={"problem_id": job.problem_id, "job_id": job.job_id},
        )
        return load_translation_status(redis_cache, job.problem_id)

    client = llm_client or OpenAICompatibleLlmClient.from_settings(settings)
    recorder = audit_recorder or StructuredLogAuditRecorder()
    status_ttl = settings.translate_status_ttl_seconds

    def _save(record: TranslationStatusRecord) -> TranslationStatusRecord:
        save_translation_status(redis_cache, record, ttl_seconds=status_ttl)
        return record

    source_lang: str | None = None
    try:
        with session_factory() as db:
            problem = db.get(Problem, job.problem_id)
            if problem is None:
                return _save(
                    TranslationStatusRecord(
                        problem_id=job.problem_id,
                        problem_code=job.problem_code,
                        status="failed",
                        job_id=job.job_id,
                        trigger=job.trigger,
                        error_code="PROBLEM_NOT_FOUND",
                        error_message="Problem no longer exists",
                    )
                )
            source = load_original_statement_source(db, problem)
            if source is None:
                return _save(
                    TranslationStatusRecord(
                        problem_id=job.problem_id,
                        problem_code=problem.problem_code,
                        status="failed",
                        job_id=job.job_id,
                        trigger=job.trigger,
                        error_code="MISSING_ORIGINAL_STATEMENT",
                        error_message="Problem has no original statement to translate",
                    )
                )
            source_lang = source.lang
            if _is_chinese_lang(source.lang):
                return _save(
                    TranslationStatusRecord(
                        problem_id=job.problem_id,
                        problem_code=problem.problem_code,
                        status="failed",
                        job_id=job.job_id,
                        source_lang=source.lang,
                        trigger=job.trigger,
                        error_code="ORIGINAL_STATEMENT_ALREADY_ZH",
                        error_message="Original statement is already in Chinese ('zh')",
                    )
                )
            if job.trigger == "auto_import":
                rows = _load_problem_statements(db, problem.id)
                existing_zh = _find_zh_row(rows)
                if (
                    existing_zh is not None
                    and not existing_zh.is_original
                    and existing_zh.translation_source == "manual"
                ):
                    return _save(
                        TranslationStatusRecord(
                            problem_id=job.problem_id,
                            problem_code=problem.problem_code,
                            status="idle",
                            job_id=job.job_id,
                            source_lang=source.lang,
                            trigger=job.trigger,
                        )
                    )

        _save(
            TranslationStatusRecord(
                problem_id=job.problem_id,
                problem_code=source.problem_code,
                status="running",
                job_id=job.job_id,
                source_lang=source.lang,
                trigger=job.trigger,
                model=settings.llm_translate_model,
            )
        )

        translatable = extract_translatable_input(source)
        initial_messages = build_translation_messages(translatable)
        res1 = client.chat_completion(
            model=settings.llm_translate_model,
            messages=initial_messages,
            temperature=0.0,
            response_format={"type": "json_object"},
            stop_event=stop_event,
        )
        draft = parse_translation_response(res1.content, source=source)
        validation = validate_translated_draft(source, draft)
        retry_used = False
        model_used = res1.model
        warnings: tuple[str, ...] = validation.errors

        if not validation.ok:
            retry_used = True
            claim_or_refresh_translation_lock(
                redis_cache,
                problem_id=job.problem_id,
                owner_token=job.job_id,
                ttl_seconds=settings.translate_lock_ttl_seconds,
            )
            retry_messages = build_translation_messages(
                translatable,
                retry_errors=validation.errors,
                previous_draft=draft,
            )
            try:
                res2 = client.chat_completion(
                    model=settings.llm_translate_model,
                    messages=retry_messages,
                    temperature=0.0,
                    response_format={"type": "json_object"},
                    stop_event=stop_event,
                )
                retry_draft = parse_translation_response(res2.content, source=source)
                retry_validation = validate_translated_draft(source, retry_draft)
                draft = retry_draft
                validation = retry_validation
                warnings = retry_validation.errors
                model_used = res2.model
            except LlmGatewayError as retry_exc:
                if retry_exc.code != LLM_INVALID_RESPONSE:
                    raise
                warnings = (*validation.errors, f"Retry returned invalid JSON: {retry_exc.message}")

        with session_factory() as db:
            written = _persist_translated_zh_statement(
                db,
                problem_id=job.problem_id,
                source=source,
                draft=draft,
                actor_user_id=job.actor_user_id,
                preserve_manual_if_auto=(job.trigger == "auto_import"),
            )

        if not written:
            return _save(
                TranslationStatusRecord(
                    problem_id=job.problem_id,
                    problem_code=source.problem_code,
                    status="idle",
                    job_id=job.job_id,
                    source_lang=source.lang,
                    trigger=job.trigger,
                    model=model_used,
                )
            )

        final_status: TranslationStatusValue = "succeeded" if not warnings else "warning_draft"
        final_record = _save(
            TranslationStatusRecord(
                problem_id=job.problem_id,
                problem_code=source.problem_code,
                status=final_status,
                job_id=job.job_id,
                source_lang=source.lang,
                target_lang="zh",
                trigger=job.trigger,
                translation_warnings=warnings,
                retry_used=retry_used,
                model=model_used,
            )
        )
        record_ai_translation_metric(redis_cache, final_status)
        recorder.record(
            AuditEvent(
                event_type="problem.translated",
                actor_user_id=job.actor_user_id,
                actor_username=job.actor_username,
                actor_role=job.actor_role,
                target_org_id=job.target_org_id,
                resource_type="problem",
                resource_id=source.problem_code,
                metadata={
                    "problem_id": job.problem_id,
                    "problem_code": source.problem_code,
                    "source_lang": source.lang,
                    "target_lang": "zh",
                    "status": final_status,
                    "retry_used": retry_used,
                    "warning_count": len(warnings),
                    "trigger": job.trigger,
                    "model": model_used,
                },
            )
        )
        return final_record
    except LlmGatewayError as exc:
        logger.warning(
            "problem translation failed on LLM gateway",
            extra={
                "problem_id": job.problem_id,
                "problem_code": job.problem_code,
                "job_id": job.job_id,
                "error_code": exc.code,
                "status_code": exc.status_code,
            },
        )
        record_ai_translation_metric(redis_cache, "failed")
        return _save(
            TranslationStatusRecord(
                problem_id=job.problem_id,
                problem_code=job.problem_code,
                status="failed",
                job_id=job.job_id,
                source_lang=source_lang,
                trigger=job.trigger,
                model=settings.llm_translate_model,
                error_code=exc.code,
                error_message=exc.message,
            )
        )
    except Exception as exc:
        logger.exception(
            "unexpected error executing translation job",
            extra={
                "problem_id": job.problem_id,
                "problem_code": job.problem_code,
                "job_id": job.job_id,
            },
        )
        record_ai_translation_metric(redis_cache, "failed")
        return _save(
            TranslationStatusRecord(
                problem_id=job.problem_id,
                problem_code=job.problem_code,
                status="failed",
                job_id=job.job_id,
                source_lang=source_lang,
                trigger=job.trigger,
                model=settings.llm_translate_model,
                error_code="TRANSLATION_INTERNAL_ERROR",
                error_message=f"{type(exc).__name__}: {exc}",
            )
        )
    finally:
        release_translation_lock(
            redis_cache,
            problem_id=job.problem_id,
            owner_token=job.job_id,
        )
