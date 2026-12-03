from __future__ import annotations

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from redis import Redis
from redis.exceptions import RedisError, ResponseError

from app.modules.judge_transport.contract import (
    STREAM_PAYLOAD_FIELD,
    ContractParseError,
    JudgeResultEvent,
    infer_job_type,
    parse_result_event,
)

logger = logging.getLogger(__name__)

ResultHandler = Callable[[JudgeResultEvent], None]
JobTypeResolver = Callable[[JudgeResultEvent], str | None]


class ResultDispatcher:
    def __init__(self, job_type_resolver: JobTypeResolver | None = None) -> None:
        self._handlers: dict[str, ResultHandler] = {}
        self._job_type_resolver: JobTypeResolver = (
            job_type_resolver or (lambda ev: infer_job_type(ev.job_id))
        )

    def register(self, job_type: str, handler: ResultHandler) -> None:
        self._handlers[job_type] = handler

    def dispatch(self, event: JudgeResultEvent) -> bool:
        job_type = self._job_type_resolver(event)
        if job_type is None:
            logger.warning(
                "unrecognized judge result job_id prefix; leaving entry pending",
                extra={"job_id": event.job_id, "event_type": event.event_type},
            )
            return False
        handler = self._handlers.get(job_type)
        if handler is None:
            logger.warning(
                "no judge result handler registered for job_type; leaving entry pending",
                extra={"job_id": event.job_id, "job_type": job_type},
            )
            return False
        handler(event)
        return True


def _is_busygroup_error(exc: Exception) -> bool:
    return "BUSYGROUP" in str(exc).upper()


def _is_nogroup_error(exc: Exception) -> bool:
    return "NOGROUP" in str(exc).upper()


def default_consumer_name(prefix: str = "api-worker") -> str:
    return f"{prefix}-{socket.gethostname()}-{os.getpid()}"


class JudgeResultConsumer:
    def __init__(
        self,
        *,
        redis_mq: Redis,
        stream: str,
        group: str,
        dispatcher: ResultDispatcher,
        consumer_name: str | None = None,
        stop_event: threading.Event | None = None,
        on_heartbeat: Callable[[], None] | None = None,
        block_ms: int = 1000,
        read_count: int = 20,
        autoclaim_idle_ms: int = 30_000,
        autoclaim_interval_seconds: float = 10.0,
        autoclaim_count: int = 20,
        autoclaim_max_pages: int = 100,
    ) -> None:
        self._redis_mq = redis_mq
        self._stream = stream
        self._group = group
        self._consumer_name = consumer_name or default_consumer_name()
        self._dispatcher = dispatcher
        self._stop_event = stop_event or threading.Event()
        self._on_heartbeat = on_heartbeat
        self._block_ms = block_ms
        self._read_count = read_count
        self._autoclaim_idle_ms = autoclaim_idle_ms
        self._autoclaim_interval_seconds = autoclaim_interval_seconds
        self._autoclaim_count = autoclaim_count
        self._autoclaim_max_pages = max(1, autoclaim_max_pages)
        self._last_autoclaim_at = 0.0
        self._autoclaim_cursor = "0-0"

    def ensure_group(self) -> None:
        try:
            self._redis_mq.xgroup_create(
                name=self._stream,
                groupname=self._group,
                id="0",
                mkstream=True,
            )
        except ResponseError as exc:
            if not _is_busygroup_error(exc):
                raise

    def _process_entry(self, msg_id: str, fields: dict[str, Any] | None) -> bool:
        if not fields:
            self._redis_mq.xack(self._stream, self._group, msg_id)
            return True

        raw_payload = fields.get(STREAM_PAYLOAD_FIELD)
        if raw_payload is None:
            logger.error(
                "judge result entry missing payload field",
                extra={"stream": self._stream, "msg_id": msg_id},
            )
            self._redis_mq.xack(self._stream, self._group, msg_id)
            return True

        try:
            event = parse_result_event(raw_payload)
        except ContractParseError as exc:
            logger.error(
                "malformed judge result payload; acknowledging poison entry",
                extra={"stream": self._stream, "msg_id": msg_id, "error": str(exc)},
            )
            self._redis_mq.xack(self._stream, self._group, msg_id)
            return True

        try:
            handled = self._dispatcher.dispatch(event)
        except Exception:
            logger.exception(
                "judge result handler failed; leaving entry pending for retry",
                extra={
                    "stream": self._stream,
                    "msg_id": msg_id,
                    "job_id": event.job_id,
                    "event_type": event.event_type,
                },
            )
            return False

        if not handled:
            return False

        self._redis_mq.xack(self._stream, self._group, msg_id)
        return True

    def recover_idle_pending(self) -> int:
        processed = 0
        cursor = self._autoclaim_cursor
        pages = 0
        completed_scan = False
        while not self._stop_event.is_set() and pages < self._autoclaim_max_pages:
            pages += 1
            raw = self._redis_mq.xautoclaim(
                name=self._stream,
                groupname=self._group,
                consumername=self._consumer_name,
                min_idle_time=self._autoclaim_idle_ms,
                start_id=cursor,
                count=self._autoclaim_count,
            )
            next_cursor = raw[0].decode("utf-8") if isinstance(raw[0], bytes) else str(raw[0])
            claimed = raw[1] if len(raw) > 1 else []
            for msg_id, fields in claimed:
                decoded_id = msg_id.decode("utf-8") if isinstance(msg_id, bytes) else str(msg_id)
                if self._process_entry(decoded_id, fields):
                    processed += 1
            if next_cursor == "0-0" or next_cursor == cursor:
                completed_scan = True
                break
            cursor = next_cursor
        self._autoclaim_cursor = "0-0" if completed_scan else cursor
        self._last_autoclaim_at = time.monotonic()
        return processed

    def poll_once(self) -> int:
        now = time.monotonic()
        processed = 0
        if now - self._last_autoclaim_at >= self._autoclaim_interval_seconds:
            processed += self.recover_idle_pending()

        entries = self._redis_mq.xreadgroup(
            groupname=self._group,
            consumername=self._consumer_name,
            streams={self._stream: ">"},
            count=self._read_count,
            block=self._block_ms,
        )
        if entries:
            for _stream_name, messages in entries:
                for msg_id, fields in messages:
                    if self._process_entry(str(msg_id), fields):
                        processed += 1
        return processed

    def run_forever(self) -> None:
        group_ready = False
        logger.info(
            "judge result consumer started",
            extra={
                "stream": self._stream,
                "group": self._group,
                "consumer": self._consumer_name,
            },
        )
        while not self._stop_event.is_set():
            try:
                if not group_ready:
                    self.ensure_group()
                    group_ready = True
                    if self._on_heartbeat is not None:
                        self._on_heartbeat()
                self.poll_once()
                if self._on_heartbeat is not None:
                    self._on_heartbeat()
            except ResponseError as exc:
                if _is_nogroup_error(exc):
                    group_ready = False
                    logger.warning(
                        "judge result consumer group missing; recreating",
                        extra={"stream": self._stream, "group": self._group},
                    )
                    continue
                logger.exception(
                    "judge result consumer redis response error",
                    extra={"stream": self._stream, "group": self._group},
                )
                self._stop_event.wait(timeout=1.0)
            except RedisError:
                logger.exception(
                    "judge result consumer redis error",
                    extra={"stream": self._stream, "group": self._group},
                )
                self._stop_event.wait(timeout=1.0)
            except Exception:
                logger.exception(
                    "unexpected error in judge result consumer loop",
                    extra={"stream": self._stream, "group": self._group},
                )
                self._stop_event.wait(timeout=1.0)
        logger.info("judge result consumer stopped")
