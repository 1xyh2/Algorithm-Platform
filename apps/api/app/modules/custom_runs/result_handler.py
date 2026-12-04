from __future__ import annotations

import logging
from dataclasses import replace

from redis import Redis

from app.modules.custom_runs.domain import (
    CustomRunRecord,
    map_judge_verdict_to_custom_run_status,
    utc_now_iso,
)
from app.modules.custom_runs.store import (
    load_custom_run_record,
    publish_custom_run_event,
    release_custom_run_inflight,
    save_custom_run_terminal_if_not_terminal,
    transition_custom_run_status,
)
from app.modules.judge_transport.consumer import ResultHandler
from app.modules.judge_transport.contract import JudgeResultEvent
from app.modules.orgs.quotas import release_org_judge_slot

logger = logging.getLogger(__name__)


def apply_custom_run_result(
    redis_cache: Redis,
    event: JudgeResultEvent,
    *,
    result_ttl_seconds: int = 1800,
) -> CustomRunRecord | None:
    existing = load_custom_run_record(redis_cache, event.job_id)
    is_terminal_event = event.is_final or event.event_type == "finished"
    if existing is None:
        if is_terminal_event:
            try:
                release_org_judge_slot(redis_cache, job_id=event.job_id, org_id=None)
            except Exception:
                logger.warning(
                    "failed to release org judge inflight slot for missing custom run",
                    extra={"job_id": event.job_id},
                )
        logger.warning(
            "custom run cache record missing for judge result",
            extra={"job_id": event.job_id, "event_type": event.event_type},
        )
        return None

    if not is_terminal_event:
        if existing.status == "queued":
            running_record = replace(existing, status="running")
            written = transition_custom_run_status(
                redis_cache,
                running_record,
                expected_status="queued",
                ttl_seconds=result_ttl_seconds,
            )
            if written:
                publish_custom_run_event(redis_cache, running_record)
                return running_record
            return load_custom_run_record(redis_cache, event.job_id)
        return existing

    status = map_judge_verdict_to_custom_run_status(event.verdict)
    compile_output = event.compile.message if event.compile is not None else ""
    time_ms = event.summary.time_ms if event.summary is not None else None
    memory_kb = event.summary.memory_kb if event.summary is not None else None

    terminal_record = replace(
        existing,
        status=status,
        finished_at=utc_now_iso(),
        compile_output=compile_output,
        stdout=event.stdout if event.stdout is not None else "",
        stderr=event.stderr if event.stderr is not None else "",
        stdout_truncated=event.stdout_truncated,
        stderr_truncated=event.stderr_truncated,
        time_ms=time_ms,
        memory_kb=memory_kb,
        exit_code=event.exit_code,
        error_message=event.error,
    )
    written = save_custom_run_terminal_if_not_terminal(
        redis_cache,
        terminal_record,
        ttl_seconds=result_ttl_seconds,
    )
    release_custom_run_inflight(
        redis_cache,
        user_id=existing.user_id,
        job_id=existing.job_id,
    )
    try:
        release_org_judge_slot(
            redis_cache,
            job_id=existing.job_id,
            org_id=existing.org_id,
        )
    except Exception:
        logger.warning(
            "failed to release org judge inflight slot for custom run",
            extra={"job_id": existing.job_id, "org_id": existing.org_id},
        )
    if not written:
        return load_custom_run_record(redis_cache, event.job_id)

    publish_custom_run_event(redis_cache, terminal_record)

    logger.info(
        "custom run result stored",
        extra={
            "job_id": terminal_record.job_id,
            "status": terminal_record.status,
            "time_ms": terminal_record.time_ms,
            "memory_kb": terminal_record.memory_kb,
        },
    )
    return terminal_record


def make_custom_run_result_handler(
    redis_cache: Redis,
    *,
    result_ttl_seconds: int = 1800,
) -> ResultHandler:
    def _handle(event: JudgeResultEvent) -> None:
        apply_custom_run_result(
            redis_cache,
            event,
            result_ttl_seconds=result_ttl_seconds,
        )

    return _handle
