from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from redis import Redis

from app.modules.judge_transport.consumer import ResultHandler
from app.modules.judge_transport.contract import (
    STREAM_JOBS_LOW,
    STREAM_RESULTS_DEFAULT,
    BatchInputItemData,
    JudgeResultEvent,
    build_batch_run_job_envelope,
    generate_job_id,
    parse_result_event,
)
from app.modules.judge_transport.producer import enqueue_judge_job

logger = logging.getLogger(__name__)

BATCH_RUN_RESULT_KEY_PREFIX = "batch_run:result:"
BATCH_RUN_NOTIFY_CHANNEL_PREFIX = "batch_run:notify:"


class BatchRunTimeoutError(TimeoutError):
    pass


class BatchRunCancelledError(RuntimeError):
    pass


def batch_run_result_key(job_id: str) -> str:
    return f"{BATCH_RUN_RESULT_KEY_PREFIX}{job_id}"


def batch_run_notify_channel(job_id: str) -> str:
    return f"{BATCH_RUN_NOTIFY_CHANNEL_PREFIX}{job_id}"


def store_batch_run_result(
    redis_cache: Redis,
    event: JudgeResultEvent,
    *,
    result_ttl_seconds: int = 1800,
) -> bool:
    is_terminal = event.is_final or event.event_type == "finished"
    if not is_terminal:
        return False

    encoded = json.dumps(event.raw, separators=(",", ":"), ensure_ascii=False)
    redis_cache.setex(batch_run_result_key(event.job_id), result_ttl_seconds, encoded)
    redis_cache.publish(batch_run_notify_channel(event.job_id), "finished")
    logger.info(
        "batch_run terminal result stored",
        extra={
            "job_id": event.job_id,
            "verdict": event.verdict,
            "case_count": len(event.cases),
        },
    )
    return True


def make_batch_run_result_handler(
    redis_cache: Redis,
    *,
    result_ttl_seconds: int = 1800,
) -> ResultHandler:
    def _handle(event: JudgeResultEvent) -> None:
        store_batch_run_result(
            redis_cache,
            event,
            result_ttl_seconds=result_ttl_seconds,
        )

    return _handle


class BatchRunClient:
    def __init__(
        self,
        *,
        redis_mq: Redis,
        redis_cache: Redis,
        reply_to: str = STREAM_RESULTS_DEFAULT,
        wait_timeout_seconds: float = 300.0,
    ) -> None:
        self._redis_mq = redis_mq
        self._redis_cache = redis_cache
        self._reply_to = reply_to
        self._wait_timeout_seconds = wait_timeout_seconds

    def execute_batch_run(
        self,
        *,
        language: str,
        source_code: str,
        inputs: Sequence[BatchInputItemData | Mapping[str, Any]],
        time_limit_ms: int,
        memory_limit_kb: int,
        output_dir: str | None = None,
        stop_on_first_failure: bool = False,
        on_enqueued: Callable[[str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        stop_event: threading.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> tuple[str, JudgeResultEvent]:
        job_id = generate_job_id("batch_run")
        resolved_output_dir = output_dir
        if resolved_output_dir == "__auto_job_out__":
            resolved_output_dir = f"{job_id}/out"

        envelope = build_batch_run_job_envelope(
            job_id=job_id,
            language=language,
            source_code=source_code,
            inputs=inputs,
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
            output_dir=resolved_output_dir,
            stop_on_first_failure=stop_on_first_failure,
            reply_to=self._reply_to,
        )

        pubsub = self._redis_cache.pubsub(ignore_subscribe_messages=True)
        channel = batch_run_notify_channel(job_id)
        key = batch_run_result_key(job_id)
        wait_limit = timeout_seconds if timeout_seconds is not None else self._wait_timeout_seconds
        deadline = time.monotonic() + wait_limit

        try:
            pubsub.subscribe(channel)
            enqueue_judge_job(self._redis_mq, STREAM_JOBS_LOW, envelope)
            if on_enqueued is not None:
                on_enqueued(job_id)

            while True:
                raw = self._redis_cache.get(key)
                if raw is not None:
                    event = parse_result_event(raw)
                    return job_id, event

                if stop_event is not None and stop_event.is_set():
                    raise BatchRunCancelledError("Worker shutting down while awaiting batch_run")
                if is_cancelled is not None and is_cancelled():
                    raise BatchRunCancelledError("Testcase generation job cancelled")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BatchRunTimeoutError(
                        f"Timed out waiting for Judge Engine batch_run {job_id} after {wait_limit:.0f}s"
                    )

                pubsub.get_message(timeout=min(0.5, remaining))
        finally:
            try:
                pubsub.unsubscribe(channel)
            except Exception:
                pass
            try:
                pubsub.close()
            except Exception:
                pass
