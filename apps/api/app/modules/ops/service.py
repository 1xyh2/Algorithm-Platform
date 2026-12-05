from __future__ import annotations

import atexit
import datetime as dt
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from redis import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import case, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.core.config import Settings
from app.core.logging import Redactor
from app.models.submission import Submission
from app.modules.judge_transport.contract import (
    STREAM_JOBS_HIGH,
    STREAM_JOBS_LOW,
    STREAM_JOBS_NORMAL,
)
from app.modules.ops.domain import (
    ALERT_RULE_SPECS,
    DISK_CRITICAL_PCT,
    DISK_WARN_PCT,
    JUDGE_CONSUMER_GROUP,
    MYSQL_CONNECTIONS_WARN_PCT,
    NORMAL_BACKLOG_WARN_COUNT,
    OPS_ALERT_ACTIVE_PREFIX,
    OPS_ALERT_COOLDOWN_PREFIX,
    OPS_ALERT_LAST_FIRED_PREFIX,
    OPS_ALERT_PREV_DLQ_KEY,
    OPS_ALERT_PREV_EVICTED_KEY,
    OPS_ALERT_SNAPSHOT_KEY,
    OPS_ALERT_SUSTAINED_PREFIX,
    OPS_ALERT_WS_4408_WINDOW_KEY,
    OPS_METRICS_JUDGE_INFLIGHT_KEY,
    OPS_METRICS_WS_4408_EVENTS_KEY,
    OPS_METRICS_WS_4408_KEY,
    OPS_WORKER_HEARTBEAT_KEY,
    REDIS_MQ_MEMORY_CRITICAL_PCT,
    STREAM_JOBS_DLQ,
    AlertEvalContext,
    AlertSnapshotItem,
    ApiWorkerHealthData,
    BackupFreshnessData,
    DiskUsageHealthData,
    JudgeEngineHealthData,
    JudgeLanguageData,
    MysqlHealthData,
    RedisCacheHealthData,
    RedisMqHealthData,
    RedisStreamStatsData,
    SubsystemStatus,
    evaluate_alert_rules,
    parse_backup_status_payload,
)
from app.modules.ops.metrics import (
    read_active_live_sessions_count,
    read_active_ws_connections_count,
    record_alert_eval_metric,
    record_alert_webhook_metric,
)
from app.modules.ops.webhook import (
    WebhookDeliveryResult,
    WebhookNotification,
    WebhookValidationError,
    send_webhook_notification,
)

logger = logging.getLogger(__name__)

_HTTP_PROBE_TIMEOUT_SECONDS = 2.0
DEFAULT_WEBHOOK_EXECUTOR_WORKERS = 1
DEFAULT_WEBHOOK_MAX_PENDING = 32


class AlertWebhookDispatcher:
    def __init__(
        self,
        *,
        max_workers: int = DEFAULT_WEBHOOK_EXECUTOR_WORKERS,
        max_pending: int = DEFAULT_WEBHOOK_MAX_PENDING,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._max_pending = max(1, max_pending)
        self._stop_event = stop_event
        self._lock = threading.Lock()
        self._pending = 0
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers),
            thread_name_prefix="alert-webhook",
        )

    def submit(
        self,
        *,
        url: str,
        webhook_format: Any,
        notification: WebhookNotification,
        settings: Settings,
        redactor: Redactor,
        redis_cache: Redis | None,
        transport: httpx.BaseTransport | None,
        backoff_seconds: float,
    ) -> Future[WebhookDeliveryResult | None] | None:
        with self._lock:
            if self._closed:
                return None
            if self._pending >= self._max_pending:
                logger.warning(
                    "alert webhook queue full; dropping delivery",
                    extra={
                        "rule": notification.rule,
                        "event_type": notification.event_type,
                        "max_pending": self._max_pending,
                    },
                )
                record_alert_webhook_metric(redis_cache, str(webhook_format), "dropped")
                return None
            self._pending += 1

        def _run() -> WebhookDeliveryResult | None:
            try:
                return _dispatch_webhook_safely(
                    url=url,
                    webhook_format=webhook_format,
                    notification=notification,
                    settings=settings,
                    redactor=redactor,
                    redis_cache=redis_cache,
                    transport=transport,
                    backoff_seconds=backoff_seconds,
                    stop_event=self._stop_event,
                )
            finally:
                with self._lock:
                    self._pending = max(0, self._pending - 1)

        try:
            return self._executor.submit(_run)
        except RuntimeError:
            with self._lock:
                self._pending = max(0, self._pending - 1)
            return None

    def pending_count(self) -> int:
        with self._lock:
            return self._pending

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = True) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=cancel_futures)


_DEFAULT_WEBHOOK_DISPATCHER_LOCK = threading.Lock()
_DEFAULT_WEBHOOK_DISPATCHER: AlertWebhookDispatcher | None = None


def _shutdown_default_alert_webhook_dispatcher() -> None:
    global _DEFAULT_WEBHOOK_DISPATCHER
    with _DEFAULT_WEBHOOK_DISPATCHER_LOCK:
        dispatcher = _DEFAULT_WEBHOOK_DISPATCHER
        _DEFAULT_WEBHOOK_DISPATCHER = None
    if dispatcher is not None:
        dispatcher.shutdown(wait=False, cancel_futures=True)


atexit.register(_shutdown_default_alert_webhook_dispatcher)


def get_default_alert_webhook_dispatcher() -> AlertWebhookDispatcher:
    global _DEFAULT_WEBHOOK_DISPATCHER
    with _DEFAULT_WEBHOOK_DISPATCHER_LOCK:
        if _DEFAULT_WEBHOOK_DISPATCHER is None:
            _DEFAULT_WEBHOOK_DISPATCHER = AlertWebhookDispatcher()
        return _DEFAULT_WEBHOOK_DISPATCHER


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso_utc(ts: dt.datetime) -> str:
    utc_ts = ts.astimezone(dt.timezone.utc) if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    return utc_ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stream_entry_ms(entry_id: str) -> int | None:
    try:
        ms_part = str(entry_id).split("-", 1)[0]
        return int(ms_part)
    except (TypeError, ValueError):
        return None


def record_worker_heartbeat_in_redis(
    redis_cache: Redis | None,
    *,
    service_name: str = "api-worker",
    now_epoch: float | None = None,
) -> None:
    if redis_cache is None:
        return
    ts = time.time() if now_epoch is None else now_epoch
    payload = json.dumps({"ts": ts, "service": service_name}, separators=(",", ":"))
    try:
        redis_cache.set(OPS_WORKER_HEARTBEAT_KEY, payload, ex=300)
    except Exception:
        logger.debug("failed to publish api-worker heartbeat to redis-cache")


def probe_mysql_health(db_engine: Engine, redactor: Redactor) -> MysqlHealthData:
    started = time.monotonic()
    try:
        with db_engine.connect() as conn:
            dialect = db_engine.dialect.name
            if dialect == "mysql":
                conn.execute(text("SELECT /*+ MAX_EXECUTION_TIME(2000) */ 1")).scalar()
                status_row = conn.execute(
                    text("SHOW GLOBAL STATUS LIKE 'Threads_connected'")
                ).fetchone()
                var_row = conn.execute(
                    text("SHOW GLOBAL VARIABLES LIKE 'max_connections'")
                ).fetchone()
                threads_connected = int(status_row[1]) if status_row is not None else None
                max_connections = int(var_row[1]) if var_row is not None else None
            else:
                conn.execute(text("SELECT 1")).scalar()
                threads_connected = None
                max_connections = None
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return MysqlHealthData(
            up=False,
            status="error",
            latency_ms=elapsed_ms,
            error=redactor.redact_text(f"{type(exc).__name__}: {exc}"),
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    usage_pct: float | None = None
    status: SubsystemStatus = "ok"
    if threads_connected is not None and max_connections is not None and max_connections > 0:
        usage_pct = round((threads_connected / max_connections) * 100.0, 2)
        if usage_pct > MYSQL_CONNECTIONS_WARN_PCT:
            status = "warn"
    return MysqlHealthData(
        up=True,
        status=status,
        latency_ms=elapsed_ms,
        threads_connected=threads_connected,
        max_connections=max_connections,
        connection_usage_pct=usage_pct,
    )


def probe_redis_cache_health(redis_cache: Redis, redactor: Redactor) -> RedisCacheHealthData:
    started = time.monotonic()
    try:
        if not redis_cache.ping():
            raise RuntimeError("redis-cache ping returned falsy response")
        mem_info = redis_cache.info("memory")
        stats_info = redis_cache.info("stats")
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return RedisCacheHealthData(
            up=False,
            status="error",
            latency_ms=elapsed_ms,
            error=redactor.redact_text(f"{type(exc).__name__}: {exc}"),
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    used_mem = int(mem_info.get("used_memory", 0) or 0)
    max_mem = int(mem_info.get("maxmemory", 0) or 0)
    evicted_keys = int(stats_info.get("evicted_keys", 0) or 0)
    usage_pct = round((used_mem / max_mem) * 100.0, 2) if max_mem > 0 else None
    return RedisCacheHealthData(
        up=True,
        status="ok",
        latency_ms=elapsed_ms,
        used_memory_bytes=used_mem,
        maxmemory_bytes=max_mem,
        memory_usage_pct=usage_pct,
        evicted_keys=evicted_keys,
    )


def _inspect_mq_stream(
    redis_mq: Redis,
    stream: str,
    *,
    now_ms: int,
) -> RedisStreamStatsData:
    length = int(redis_mq.xlen(stream))
    groups: list[dict[str, Any]] = []
    try:
        raw_groups = redis_mq.xinfo_groups(stream)
        if isinstance(raw_groups, list):
            groups = [g for g in raw_groups if isinstance(g, Mapping)]
    except ResponseError:
        groups = []

    selected_group: Mapping[str, Any] | None = None
    for grp in groups:
        if str(grp.get("name") or "") == JUDGE_CONSUMER_GROUP:
            selected_group = grp
            break
    if selected_group is None and groups:
        selected_group = groups[0]

    oldest_ts_ms: int | None = None
    if selected_group is not None:
        group_name = str(selected_group.get("name") or JUDGE_CONSUMER_GROUP)
        pending = max(0, int(selected_group.get("pending", 0) or 0))
        raw_lag = selected_group.get("lag")
        last_delivered = str(selected_group.get("last-delivered-id") or "0-0")
        if isinstance(raw_lag, int) and raw_lag >= 0:
            lag = raw_lag
        elif length == 0:
            lag = 0
        else:
            start_id = "-" if last_delivered == "0-0" else f"({last_delivered}"
            lag = len(redis_mq.xrange(stream, min=start_id, max="+", count=1000))
        backlog = pending + lag

        if pending > 0:
            try:
                pel = redis_mq.xpending_range(stream, group_name, min="-", max="+", count=1)
                if pel:
                    msg_id = str(pel[0].get("message_id") or "")
                    pel_ms = _parse_stream_entry_ms(msg_id)
                    if pel_ms is not None:
                        oldest_ts_ms = pel_ms
            except ResponseError:
                pass

        if lag > 0:
            start_id = "-" if last_delivered == "0-0" else f"({last_delivered}"
            undelivered = redis_mq.xrange(stream, min=start_id, max="+", count=1)
            if undelivered:
                undel_ms = _parse_stream_entry_ms(str(undelivered[0][0]))
                if undel_ms is not None and (oldest_ts_ms is None or undel_ms < oldest_ts_ms):
                    oldest_ts_ms = undel_ms
    else:
        pending = 0
        lag = length
        backlog = length
        if length > 0:
            first_entries = redis_mq.xrange(stream, min="-", max="+", count=1)
            if first_entries:
                oldest_ts_ms = _parse_stream_entry_ms(str(first_entries[0][0]))

    oldest_age = 0.0
    if oldest_ts_ms is not None:
        oldest_age = round(max(0.0, (now_ms - oldest_ts_ms) / 1000.0), 2)

    return RedisStreamStatsData(
        stream=stream,
        length=length,
        pending=pending,
        lag=lag,
        backlog=backlog,
        oldest_pending_age_seconds=oldest_age,
    )


def probe_redis_mq_health(
    redis_mq: Redis,
    redactor: Redactor,
    *,
    now_epoch: float | None = None,
) -> RedisMqHealthData:
    started = time.monotonic()
    now_ms = int((time.time() if now_epoch is None else now_epoch) * 1000)
    try:
        if not redis_mq.ping():
            raise RuntimeError("redis-mq ping returned falsy response")
        mem_info = redis_mq.info("memory")
        streams: dict[str, RedisStreamStatsData] = {}
        for lane, stream_name in (
            ("high", STREAM_JOBS_HIGH),
            ("normal", STREAM_JOBS_NORMAL),
            ("low", STREAM_JOBS_LOW),
        ):
            streams[lane] = _inspect_mq_stream(redis_mq, stream_name, now_ms=now_ms)
        dlq_len = int(redis_mq.xlen(STREAM_JOBS_DLQ))
        streams["dlq"] = RedisStreamStatsData(
            stream=STREAM_JOBS_DLQ,
            length=dlq_len,
            backlog=dlq_len,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return RedisMqHealthData(
            up=False,
            status="error",
            latency_ms=elapsed_ms,
            error=redactor.redact_text(f"{type(exc).__name__}: {exc}"),
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    used_mem = int(mem_info.get("used_memory", 0) or 0)
    max_mem = int(mem_info.get("maxmemory", 0) or 0)
    usage_pct = round((used_mem / max_mem) * 100.0, 2) if max_mem > 0 else None

    status: SubsystemStatus = "ok"
    if usage_pct is not None and usage_pct >= REDIS_MQ_MEMORY_CRITICAL_PCT:
        status = "critical"
    elif (
        streams["high"].oldest_pending_age_seconds > 15.0
        or streams["normal"].backlog > NORMAL_BACKLOG_WARN_COUNT
    ):
        status = "warn"

    return RedisMqHealthData(
        up=True,
        status=status,
        latency_ms=elapsed_ms,
        used_memory_bytes=used_mem,
        maxmemory_bytes=max_mem,
        memory_usage_pct=usage_pct,
        streams=streams,
        dlq_length=dlq_len,
    )


def query_recent_submission_se_stats(
    db_engine: Engine,
    *,
    now: dt.datetime | None = None,
    window_minutes: int = 5,
) -> tuple[int, int]:
    now_utc = now or _utc_now()
    cutoff = (now_utc - dt.timedelta(minutes=window_minutes)).replace(tzinfo=None)
    stmt = select(
        func.count(Submission.id),
        func.coalesce(
            func.sum(case((Submission.verdict == "SE", 1), else_=0)),
            0,
        ),
    ).where(
        Submission.is_terminal.is_(True),
        func.coalesce(Submission.finished_at, Submission.created_at) >= cutoff,
    )
    try:
        with db_engine.connect() as conn:
            row = conn.execute(stmt).one()
            return int(row[0] or 0), int(row[1] or 0)
    except (OperationalError, ProgrammingError):
        return 0, 0


def probe_judge_engine_health(
    settings: Settings,
    db_engine: Engine,
    redactor: Redactor,
    *,
    now: dt.datetime | None = None,
    transport: httpx.BaseTransport | None = None,
) -> JudgeEngineHealthData:
    total_5m, se_5m = query_recent_submission_se_stats(db_engine, now=now)
    se_rate_pct = round((se_5m / total_5m) * 100.0, 2) if total_5m > 0 else 0.0

    base_url = settings.judge_engine_http_url.rstrip("/")
    started = time.monotonic()
    up = False
    ready = False
    sandbox_ok = False
    deps: dict[str, Any] = {}
    languages: list[JudgeLanguageData] = []
    error: str | None = None

    try:
        with httpx.Client(
            timeout=_HTTP_PROBE_TIMEOUT_SECONDS,
            follow_redirects=False,
            transport=transport,
        ) as client:
            ready_resp = client.get(f"{base_url}/readyz")
            up = True
            try:
                ready_body = ready_resp.json()
            except ValueError:
                ready_body = {}
            if isinstance(ready_body, Mapping):
                raw_deps = ready_body.get("dependencies")
                if isinstance(raw_deps, Mapping):
                    deps = {str(k): dict(v) if isinstance(v, Mapping) else v for k, v in raw_deps.items()}
                ready = ready_resp.status_code == 200 and ready_body.get("status") == "ready"
                sandbox_dep = deps.get("judge_sandbox")
                if isinstance(sandbox_dep, Mapping):
                    sandbox_ok = sandbox_dep.get("status") == "ok"
                    if not sandbox_ok and sandbox_dep.get("error"):
                        error = redactor.redact_text(str(sandbox_dep["error"]))
                else:
                    sandbox_ok = ready
            if not ready and error is None:
                error = f"judge-engine /readyz returned HTTP {ready_resp.status_code}"

            try:
                langs_resp = client.get(f"{base_url}/v1/languages")
                if langs_resp.status_code == 200:
                    langs_body = langs_resp.json()
                    raw_langs = langs_body.get("languages", []) if isinstance(langs_body, Mapping) else []
                    for entry in raw_langs:
                        if isinstance(entry, Mapping) and entry.get("id"):
                            languages.append(
                                JudgeLanguageData(
                                    id=str(entry["id"]),
                                    name=str(entry.get("name") or entry["id"]),
                                    compiler=str(entry["compiler"]) if entry.get("compiler") else None,
                                    runtime=str(entry["runtime"]) if entry.get("runtime") else None,
                                )
                            )
            except Exception:
                pass
    except Exception as exc:
        error = redactor.redact_text(f"{type(exc).__name__}: {exc}")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    se_critical = total_5m >= settings.alert_se_min_samples and (se_5m / total_5m) > 0.05
    if not up or not ready or not sandbox_ok or se_critical:
        status: SubsystemStatus = "critical" if up else "error"
    else:
        status = "ok"

    return JudgeEngineHealthData(
        up=up,
        ready=ready,
        sandbox_ok=sandbox_ok,
        status=status,
        latency_ms=elapsed_ms,
        languages=tuple(languages),
        submissions_5m_total=total_5m,
        submissions_5m_se=se_5m,
        se_rate_5m_pct=se_rate_pct,
        dependencies=deps,
        error=error,
    )


def probe_api_worker_health(
    settings: Settings,
    redis_cache: Redis | None,
    redactor: Redactor,
    *,
    local_ready_fn: Callable[[], tuple[int, dict[str, Any]]] | None = None,
    local_heartbeat_age_fn: Callable[[], float | None] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ApiWorkerHealthData:
    max_age = float(settings.api_worker_heartbeat_max_age_seconds)
    hb_age: float | None = None
    last_hb_at: str | None = None

    if redis_cache is not None:
        try:
            raw_hb = redis_cache.get(OPS_WORKER_HEARTBEAT_KEY)
            if raw_hb:
                parsed = json.loads(raw_hb)
                ts_val = float(parsed["ts"])
                hb_age = round(max(0.0, time.time() - ts_val), 2)
                last_hb_at = _iso_utc(dt.datetime.fromtimestamp(ts_val, tz=dt.timezone.utc))
        except Exception:
            pass

    if hb_age is None and local_heartbeat_age_fn is not None:
        local_age = local_heartbeat_age_fn()
        if local_age is not None:
            hb_age = round(max(0.0, local_age), 2)

    started = time.monotonic()
    up = False
    ready = False
    deps: dict[str, Any] = {}
    error: str | None = None

    if local_ready_fn is not None:
        try:
            code, payload = local_ready_fn()
            up = True
            ready = code == 200 and payload.get("status") == "ready"
            raw_deps = payload.get("dependencies")
            if isinstance(raw_deps, Mapping):
                deps = dict(raw_deps)
            if not ready:
                error = f"api-worker readiness returned HTTP {code}"
        except Exception as exc:
            error = redactor.redact_text(f"{type(exc).__name__}: {exc}")
    else:
        base_url = settings.api_worker_internal_url.rstrip("/")
        try:
            with httpx.Client(
                timeout=_HTTP_PROBE_TIMEOUT_SECONDS,
                follow_redirects=False,
                transport=transport,
            ) as client:
                resp = client.get(f"{base_url}/readyz")
                up = True
                try:
                    payload = resp.json()
                except ValueError:
                    payload = {}
                if isinstance(payload, Mapping):
                    ready = resp.status_code == 200 and payload.get("status") == "ready"
                    raw_deps = payload.get("dependencies")
                    if isinstance(raw_deps, Mapping):
                        deps = dict(raw_deps)
                if not ready:
                    error = f"api-worker /readyz returned HTTP {resp.status_code}"
        except Exception as exc:
            error = redactor.redact_text(f"{type(exc).__name__}: {exc}")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    hb_stale = hb_age is not None and hb_age > max_age
    if not up:
        status: SubsystemStatus = "error"
    elif not ready or hb_stale:
        status = "warn"
    else:
        status = "ok"

    return ApiWorkerHealthData(
        up=up,
        ready=ready,
        status=status,
        latency_ms=elapsed_ms,
        heartbeat_age_seconds=hb_age,
        heartbeat_max_age_seconds=max_age,
        last_heartbeat_at=last_hb_at,
        dependencies=deps,
        error=error,
    )


def probe_disk_usage(settings: Settings) -> DiskUsageHealthData:
    candidate = settings.data_disk_path
    if not os.path.exists(candidate):
        fallback = settings.testcases_dir
        candidate = fallback if os.path.exists(fallback) else "/"
    try:
        usage = shutil.disk_usage(candidate)
    except OSError as exc:
        return DiskUsageHealthData(
            path=settings.data_disk_path,
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )

    usage_pct = round((usage.used / usage.total) * 100.0, 2) if usage.total > 0 else 0.0
    if usage_pct > DISK_CRITICAL_PCT:
        status: SubsystemStatus = "critical"
    elif usage_pct > DISK_WARN_PCT:
        status = "warn"
    else:
        status = "ok"
    return DiskUsageHealthData(
        path=settings.data_disk_path,
        status=status,
        total_bytes=int(usage.total),
        used_bytes=int(usage.used),
        free_bytes=int(usage.free),
        usage_pct=usage_pct,
    )


def read_backup_freshness(
    settings: Settings,
    *,
    now: dt.datetime | None = None,
) -> BackupFreshnessData:
    status_path = Path(settings.backups_dir) / "last_success.json"
    if not status_path.is_file():
        return BackupFreshnessData(
            exists=False,
            alert_enabled=settings.backup_alert_enabled,
            max_age_hours=settings.backup_max_age_hours,
            status="missing",
        )
    try:
        raw_text = status_path.read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
    except (OSError, ValueError) as exc:
        return BackupFreshnessData(
            exists=True,
            alert_enabled=settings.backup_alert_enabled,
            max_age_hours=settings.backup_max_age_hours,
            status="invalid",
            error=f"{type(exc).__name__}: {exc}",
        )
    return parse_backup_status_payload(
        parsed,
        now=now or _utc_now(),
        alert_enabled=settings.backup_alert_enabled,
        max_age_hours=settings.backup_max_age_hours,
    )


def _compute_counter_delta(
    redis_cache: Redis | None,
    key: str,
    current_value: int | None,
) -> int:
    if current_value is None or redis_cache is None:
        return 0
    try:
        raw_prev = redis_cache.get(key)
        redis_cache.set(key, str(current_value), ex=7 * 24 * 3600)
        if raw_prev is None:
            return 0
        prev_val = int(raw_prev)
        return max(0, current_value - prev_val)
    except (RedisError, ValueError):
        return 0


@dataclass(frozen=True)
class _DlqStreamCursor:
    exists: bool
    entries_added: int | None
    last_id: str


def _read_dlq_cursor(redis_mq: Redis) -> _DlqStreamCursor:
    xinfo_stream = getattr(redis_mq, "xinfo_stream", None)
    if callable(xinfo_stream):
        try:
            info = xinfo_stream(STREAM_JOBS_DLQ)
        except ResponseError as exc:
            if "no such key" in str(exc).lower():
                return _DlqStreamCursor(exists=False, entries_added=0, last_id="0-0")
            info = None
        if isinstance(info, Mapping):
            raw_added = info.get("entries-added")
            entries_added = (
                raw_added
                if isinstance(raw_added, int) and not isinstance(raw_added, bool)
                else None
            )
            raw_last_id = info.get("last-generated-id")
            if isinstance(raw_last_id, bytes):
                last_id = raw_last_id.decode("utf-8", errors="ignore") or "0-0"
            elif raw_last_id:
                last_id = str(raw_last_id)
            else:
                last_entry = info.get("last-entry")
                if isinstance(last_entry, (list, tuple)) and last_entry:
                    last_id = str(last_entry[0])
                else:
                    last_id = "0-0"
            return _DlqStreamCursor(exists=True, entries_added=entries_added, last_id=last_id)

    length = int(redis_mq.xlen(STREAM_JOBS_DLQ))
    if length <= 0:
        return _DlqStreamCursor(exists=False, entries_added=None, last_id="0-0")

    last_id = "0-0"
    xrevrange = getattr(redis_mq, "xrevrange", None)
    if callable(xrevrange):
        tail = xrevrange(STREAM_JOBS_DLQ, max="+", min="-", count=1)
        if tail:
            last_id = str(tail[0][0])
    else:
        entries = redis_mq.xrange(STREAM_JOBS_DLQ, min="-", max="+")
        if entries:
            last_id = str(entries[-1][0])
    return _DlqStreamCursor(exists=True, entries_added=None, last_id=last_id)


def _compute_dlq_delta(
    redis_cache: Redis | None,
    redis_mq: Redis,
    *,
    mq_up: bool,
) -> int:
    if not mq_up or redis_cache is None:
        return 0
    try:
        cursor = _read_dlq_cursor(redis_mq)
        raw_prev = redis_cache.get(OPS_ALERT_PREV_DLQ_KEY)
        serialized = json.dumps(
            {"entries_added": cursor.entries_added, "last_id": cursor.last_id},
            separators=(",", ":"),
        )
        redis_cache.set(OPS_ALERT_PREV_DLQ_KEY, serialized, ex=7 * 24 * 3600)
        if raw_prev is None:
            return 0
        parsed = json.loads(raw_prev)
        if not isinstance(parsed, Mapping):
            return 0
        prev_added = parsed.get("entries_added")
        prev_last_id = str(parsed.get("last_id") or "0-0")
        if (
            cursor.entries_added is not None
            and isinstance(prev_added, int)
            and not isinstance(prev_added, bool)
        ):
            return max(0, cursor.entries_added - prev_added)
        if not cursor.exists:
            return 0
        start_id = "-" if prev_last_id == "0-0" else f"({prev_last_id}"
        new_entries = redis_mq.xrange(STREAM_JOBS_DLQ, min=start_id, max="+", count=1000)
        return len(new_entries)
    except (RedisError, ValueError, TypeError):
        return 0


def _update_sustained_duration(
    redis_cache: Redis | None,
    rule_key: str,
    condition_met: bool,
    *,
    now_epoch: float,
) -> float:
    key = f"{OPS_ALERT_SUSTAINED_PREFIX}{rule_key}"
    if redis_cache is None:
        return 0.0
    try:
        if not condition_met:
            redis_cache.delete(key)
            return 0.0
        redis_cache.set(key, str(now_epoch), ex=86400, nx=True)
        raw_since = redis_cache.get(key)
        if raw_since is None:
            return 0.0
        since = float(raw_since)
        return max(0.0, now_epoch - since)
    except (RedisError, ValueError):
        return 0.0


def _read_ws_4408_count(redis_cache: Redis | None) -> int:
    if redis_cache is None:
        return 0
    try:
        raw = redis_cache.get(OPS_METRICS_WS_4408_KEY)
        return max(0, int(raw)) if raw is not None else 0
    except (RedisError, ValueError):
        return 0


def _read_ws_4408_events_delta(
    redis_cache: Redis | None,
    *,
    now_epoch: float,
    window_seconds: int,
    mutate: bool,
) -> int:
    if redis_cache is None:
        return 0
    cutoff = now_epoch - max(1, window_seconds)
    zrangebyscore = getattr(redis_cache, "zrangebyscore", None)
    if callable(zrangebyscore):
        try:
            if mutate:
                zrem = getattr(redis_cache, "zremrangebyscore", None)
                if callable(zrem):
                    zrem(OPS_METRICS_WS_4408_EVENTS_KEY, "-inf", cutoff - 1.0)
            members = zrangebyscore(OPS_METRICS_WS_4408_EVENTS_KEY, cutoff, "+inf")
            total = 0
            for raw_member in members:
                text_member = (
                    raw_member.decode("utf-8", errors="ignore")
                    if isinstance(raw_member, bytes)
                    else str(raw_member)
                )
                parts = text_member.rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    total += int(parts[1])
                else:
                    total += 1
            return total
        except (RedisError, ValueError, TypeError):
            return 0
    try:
        raw = redis_cache.get(OPS_METRICS_WS_4408_EVENTS_KEY)
        if not raw:
            return 0
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return 0
        kept: list[list[float]] = []
        total = 0
        for item in parsed:
            if not isinstance(item, list) or len(item) != 2:
                continue
            ev_ts = float(item[0])
            ev_amt = max(0, int(item[1]))
            if ev_ts >= cutoff:
                kept.append([ev_ts, float(ev_amt)])
                total += ev_amt
        if mutate and len(kept) != len(parsed):
            redis_cache.set(
                OPS_METRICS_WS_4408_EVENTS_KEY,
                json.dumps(kept, separators=(",", ":")),
                ex=1200,
            )
        return total
    except (RedisError, ValueError, TypeError):
        return 0


def _compute_ws_4408_window_delta(
    redis_cache: Redis | None,
    *,
    current_total: int,
    now_epoch: float,
    window_seconds: int = 300,
    mutate: bool = True,
) -> int:
    if redis_cache is None:
        return 0
    events_delta = _read_ws_4408_events_delta(
        redis_cache,
        now_epoch=now_epoch,
        window_seconds=window_seconds,
        mutate=mutate,
    )
    cutoff = now_epoch - max(1, window_seconds)
    sample_delta = 0
    try:
        raw = redis_cache.get(OPS_ALERT_WS_4408_WINDOW_KEY)
        samples: list[tuple[float, int]] = []
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, list) and len(item) == 2:
                        samples.append((float(item[0]), max(0, int(item[1]))))
        samples.sort(key=lambda pair: pair[0])

        older = [pair for pair in samples if pair[0] <= cutoff]
        recent = [pair for pair in samples if pair[0] > cutoff]
        pruned: list[tuple[float, int]] = []
        if older:
            pruned.append(older[-1])
        pruned.extend(recent)

        if pruned:
            baseline = pruned[0][1]
            sample_delta = max(0, current_total - baseline)

        if mutate:
            pruned.append((now_epoch, current_total))
            if len(pruned) > 256:
                pruned = pruned[-256:]
            redis_cache.set(
                OPS_ALERT_WS_4408_WINDOW_KEY,
                json.dumps([[ts, val] for ts, val in pruned], separators=(",", ":")),
                ex=max(1200, window_seconds * 4),
            )
    except (RedisError, ValueError, TypeError):
        sample_delta = 0
    return max(events_delta, sample_delta)


@dataclass(frozen=True)
class AlertEvaluationRunResult:
    evaluated_at: str
    alerts: tuple[AlertSnapshotItem, ...]
    dispatched: tuple[tuple[str, str, Future[WebhookDeliveryResult | None]], ...]
    suppressed_rules: tuple[str, ...]
    evicted_keys_delta: int
    dlq_delta: int
    normal_backlog_sustained_seconds: float

    def wait_for_dispatches(
        self,
        timeout: float | None = None,
    ) -> tuple[tuple[str, str, WebhookDeliveryResult | None], ...]:
        results: list[tuple[str, str, WebhookDeliveryResult | None]] = []
        for rule, event_type, future in self.dispatched:
            results.append((rule, event_type, future.result(timeout=timeout)))
        return tuple(results)


def evaluate_and_dispatch_alerts(
    *,
    settings: Settings,
    db_engine: Engine,
    redis_cache: Redis,
    redis_mq: Redis,
    redactor: Redactor,
    now: dt.datetime | None = None,
    probe_transport: httpx.BaseTransport | None = None,
    webhook_transport: httpx.BaseTransport | None = None,
    webhook_backoff_seconds: float = 0.25,
    webhook_dispatcher: AlertWebhookDispatcher | None = None,
) -> AlertEvaluationRunResult:
    now_utc = now or _utc_now()
    now_epoch = now_utc.timestamp()
    now_iso = _iso_utc(now_utc)

    mysql_health = probe_mysql_health(db_engine, redactor)
    redis_cache_health = probe_redis_cache_health(redis_cache, redactor)
    redis_mq_health = probe_redis_mq_health(redis_mq, redactor, now_epoch=now_epoch)
    judge_health = probe_judge_engine_health(
        settings,
        db_engine,
        redactor,
        now=now_utc,
        transport=probe_transport,
    )
    disk_health = probe_disk_usage(settings)
    backup_health = read_backup_freshness(settings, now=now_utc)

    cache_for_state = redis_cache if redis_cache_health.up else None
    evicted_delta = _compute_counter_delta(
        cache_for_state,
        OPS_ALERT_PREV_EVICTED_KEY,
        redis_cache_health.evicted_keys,
    )
    dlq_delta = _compute_dlq_delta(
        cache_for_state,
        redis_mq,
        mq_up=redis_mq_health.up,
    )

    normal_stream = redis_mq_health.streams.get("normal")
    normal_backlog = normal_stream.backlog if normal_stream is not None else 0
    sustained_secs = _update_sustained_duration(
        cache_for_state,
        "judge_normal_backlog",
        redis_mq_health.up and normal_backlog > NORMAL_BACKLOG_WARN_COUNT,
        now_epoch=now_epoch,
    )

    ws_4408_total = _read_ws_4408_count(cache_for_state)
    ws_4408_5m_delta = _compute_ws_4408_window_delta(
        cache_for_state,
        current_total=ws_4408_total,
        now_epoch=now_epoch,
        window_seconds=settings.alert_ws_4408_window_seconds,
        mutate=True,
    )

    eval_ctx = AlertEvalContext(
        mysql=mysql_health,
        redis_cache=redis_cache_health,
        redis_mq=redis_mq_health,
        judge_engine=judge_health,
        disk=disk_health,
        backup=backup_health,
        evicted_keys_delta=evicted_delta,
        dlq_delta=dlq_delta,
        normal_backlog_sustained_seconds=sustained_secs,
        normal_backlog_sustained_threshold_seconds=settings.alert_normal_backlog_sustained_seconds,
        se_min_samples=settings.alert_se_min_samples,
        ws_4408_count=ws_4408_total,
        ws_4408_5m_delta=ws_4408_5m_delta,
        ws_4408_delta_threshold=settings.alert_ws_4408_delta_threshold,
    )
    outcomes = evaluate_alert_rules(eval_ctx)

    webhook_url = settings.effective_alert_webhook_url()
    webhook_format = settings.alert_webhook_format
    cooldown_seconds = settings.alert_cooldown_seconds
    dispatcher = webhook_dispatcher or get_default_alert_webhook_dispatcher()

    snapshot_items: list[AlertSnapshotItem] = []
    dispatched: list[tuple[str, str, Future[WebhookDeliveryResult | None]]] = []
    suppressed: list[str] = []

    for outcome in outcomes:
        active_key = f"{OPS_ALERT_ACTIVE_PREFIX}{outcome.rule}"
        cooldown_key = f"{OPS_ALERT_COOLDOWN_PREFIX}{outcome.rule}"
        last_fired_key = f"{OPS_ALERT_LAST_FIRED_PREFIX}{outcome.rule}"

        active_state: str | None = None
        cooldown_ttl = -2
        last_fired_at: str | None = None
        if cache_for_state is not None:
            try:
                raw_active = cache_for_state.get(active_key)
                if raw_active is not None:
                    active_state = str(raw_active)
                cooldown_ttl = int(cache_for_state.ttl(cooldown_key))
                raw_last_fired = cache_for_state.get(last_fired_key)
                if raw_last_fired:
                    last_fired_at = str(raw_last_fired)
            except RedisError:
                pass

        cooldown_active = cooldown_ttl > 0
        cooldown_until: str | None = (
            _iso_utc(now_utc + dt.timedelta(seconds=cooldown_ttl))
            if cooldown_ttl > 0
            else None
        )

        if outcome.firing:
            if cooldown_ttl > 0:
                next_active_state = (
                    "notified" if active_state in ("notified", "1") else "suppressed"
                )
                if cache_for_state is not None:
                    try:
                        cache_for_state.set(active_key, next_active_state, ex=86400)
                    except RedisError:
                        pass
                suppressed.append(outcome.rule)
            else:
                last_fired_at = now_iso
                cooldown_active = True
                cooldown_until = _iso_utc(now_utc + dt.timedelta(seconds=cooldown_seconds))
                if cache_for_state is not None:
                    try:
                        cache_for_state.set(active_key, "notified", ex=86400)
                        cache_for_state.set(cooldown_key, now_iso, ex=cooldown_seconds)
                        cache_for_state.set(last_fired_key, now_iso, ex=7 * 86400)
                    except RedisError:
                        pass
                logger.warning(
                    "system alert firing",
                    extra={
                        "rule": outcome.rule,
                        "severity": outcome.severity,
                        "value": outcome.value,
                        "threshold": outcome.threshold,
                        "summary": outcome.summary,
                    },
                )
                if webhook_url:
                    future = dispatcher.submit(
                        url=webhook_url,
                        webhook_format=webhook_format,
                        notification=WebhookNotification(
                            event_type="firing",
                            severity=outcome.severity,
                            rule=outcome.rule,
                            title=outcome.title,
                            summary=outcome.summary,
                            timestamp=now_iso,
                            details={
                                "value": outcome.value,
                                "threshold": outcome.threshold,
                            },
                        ),
                        settings=settings,
                        redactor=redactor,
                        redis_cache=cache_for_state,
                        transport=webhook_transport,
                        backoff_seconds=webhook_backoff_seconds,
                    )
                    if future is not None:
                        dispatched.append((outcome.rule, "firing", future))
        else:
            if active_state is not None:
                if cache_for_state is not None:
                    try:
                        cache_for_state.delete(active_key)
                    except RedisError:
                        pass
                logger.info(
                    "system alert resolved",
                    extra={
                        "rule": outcome.rule,
                        "severity": outcome.severity,
                        "value": outcome.value,
                        "summary": outcome.summary,
                    },
                )
                if webhook_url and active_state in ("notified", "1"):
                    future = dispatcher.submit(
                        url=webhook_url,
                        webhook_format=webhook_format,
                        notification=WebhookNotification(
                            event_type="resolved",
                            severity=outcome.severity,
                            rule=outcome.rule,
                            title=outcome.title,
                            summary=f"Resolved: {outcome.summary}",
                            timestamp=now_iso,
                            details={
                                "value": outcome.value,
                                "threshold": outcome.threshold,
                            },
                        ),
                        settings=settings,
                        redactor=redactor,
                        redis_cache=cache_for_state,
                        transport=webhook_transport,
                        backoff_seconds=webhook_backoff_seconds,
                    )
                    if future is not None:
                        dispatched.append((outcome.rule, "resolved", future))

        snapshot_items.append(
            AlertSnapshotItem(
                rule=outcome.rule,
                title=outcome.title,
                severity=outcome.severity,
                status="firing" if outcome.firing else "ok",
                summary=outcome.summary,
                value=outcome.value,
                threshold=outcome.threshold,
                last_evaluated_at=now_iso,
                last_fired_at=last_fired_at,
                cooldown_active=cooldown_active,
                cooldown_until=cooldown_until,
            )
        )

    total_inflight = sum(
        stream.pending
        for lane, stream in redis_mq_health.streams.items()
        if lane in ("high", "normal", "low")
    )
    if cache_for_state is not None:
        snapshot_payload = {
            "evaluated_at": now_iso,
            "interval_seconds": settings.alert_eval_interval_seconds,
            "cooldown_seconds": cooldown_seconds,
            "evicted_keys_delta": evicted_delta,
            "dlq_delta": dlq_delta,
            "ws_4408_5m_delta": ws_4408_5m_delta,
            "normal_backlog_sustained_seconds": round(sustained_secs, 2),
            "alerts": [item.to_dict() for item in snapshot_items],
        }
        snapshot_ttl = max(300, int(settings.alert_eval_interval_seconds * 10))
        try:
            cache_for_state.set(
                OPS_ALERT_SNAPSHOT_KEY,
                json.dumps(snapshot_payload, separators=(",", ":")),
                ex=snapshot_ttl,
            )
            cache_for_state.set(OPS_METRICS_JUDGE_INFLIGHT_KEY, str(total_inflight), ex=snapshot_ttl)
        except RedisError:
            pass
        record_alert_eval_metric(cache_for_state, "ok")

    return AlertEvaluationRunResult(
        evaluated_at=now_iso,
        alerts=tuple(snapshot_items),
        dispatched=tuple(dispatched),
        suppressed_rules=tuple(suppressed),
        evicted_keys_delta=evicted_delta,
        dlq_delta=dlq_delta,
        normal_backlog_sustained_seconds=sustained_secs,
    )


def _dispatch_webhook_safely(
    *,
    url: str,
    webhook_format: Any,
    notification: WebhookNotification,
    settings: Settings,
    redactor: Redactor,
    redis_cache: Redis | None,
    transport: httpx.BaseTransport | None,
    backoff_seconds: float,
    stop_event: threading.Event | None = None,
) -> WebhookDeliveryResult | None:
    try:
        delivery = send_webhook_notification(
            url=url,
            webhook_format=webhook_format,
            notification=notification,
            timeout_seconds=settings.alert_webhook_timeout_seconds,
            max_retries=settings.alert_webhook_max_retries,
            backoff_seconds=backoff_seconds,
            redactor=redactor,
            transport=transport,
            stop_event=stop_event,
        )
    except WebhookValidationError as exc:
        logger.warning(
            "invalid alert webhook url skipped",
            extra={
                "rule": notification.rule,
                "event_type": notification.event_type,
                "error": redactor.redact_text(str(exc)),
            },
        )
        record_alert_webhook_metric(redis_cache, str(webhook_format), "invalid_url")
        return None
    record_alert_webhook_metric(
        redis_cache,
        str(webhook_format),
        "ok" if delivery.ok else "error",
    )
    return delivery


def run_system_alert_evaluation_once(
    ctx: Any,
    *,
    webhook_dispatcher: AlertWebhookDispatcher | None = None,
) -> None:
    try:
        evaluate_and_dispatch_alerts(
            settings=ctx.settings,
            db_engine=ctx.db_engine,
            redis_cache=ctx.redis_clients.cache,
            redis_mq=ctx.redis_clients.mq,
            redactor=ctx.redactor,
            webhook_dispatcher=webhook_dispatcher,
        )
    except Exception:
        record_alert_eval_metric(ctx.redis_clients.cache, "error")
        logger.exception("system alert evaluation tick failed")


def _load_alert_snapshot(
    redis_cache: Redis | None,
    *,
    now: dt.datetime,
) -> tuple[str | None, int, int, list[AlertSnapshotItem]] | None:
    if redis_cache is None:
        return None
    try:
        raw = redis_cache.get(OPS_ALERT_SNAPSHOT_KEY)
        if not raw:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, Mapping):
            return None
        now_iso = _iso_utc(now)
        items: list[AlertSnapshotItem] = []
        for entry in parsed.get("alerts", []):
            if isinstance(entry, Mapping):
                item = AlertSnapshotItem.from_dict(entry)
                if item is not None:
                    if item.cooldown_active and item.cooldown_until and item.cooldown_until <= now_iso:
                        item = AlertSnapshotItem(
                            rule=item.rule,
                            title=item.title,
                            severity=item.severity,
                            status=item.status,
                            summary=item.summary,
                            value=item.value,
                            threshold=item.threshold,
                            last_evaluated_at=item.last_evaluated_at,
                            last_fired_at=item.last_fired_at,
                            cooldown_active=False,
                            cooldown_until=None,
                        )
                    items.append(item)
        if not items:
            return None
        return (
            str(parsed.get("evaluated_at") or ""),
            int(parsed.get("evicted_keys_delta", 0) or 0),
            int(parsed.get("dlq_delta", 0) or 0),
            items,
        )
    except Exception:
        return None


def build_system_health_report(
    *,
    settings: Settings,
    db_engine: Engine,
    redis_cache: Redis,
    redis_mq: Redis,
    redactor: Redactor,
    now: dt.datetime | None = None,
    probe_transport: httpx.BaseTransport | None = None,
    local_ws_connections: int = 0,
) -> dict[str, Any]:
    now_utc = now or _utc_now()
    now_epoch = now_utc.timestamp()
    now_iso = _iso_utc(now_utc)

    mysql_health = probe_mysql_health(db_engine, redactor)
    redis_cache_health = probe_redis_cache_health(redis_cache, redactor)
    redis_mq_health = probe_redis_mq_health(redis_mq, redactor, now_epoch=now_epoch)
    judge_health = probe_judge_engine_health(
        settings,
        db_engine,
        redactor,
        now=now_utc,
        transport=probe_transport,
    )
    worker_health = probe_api_worker_health(
        settings,
        redis_cache if redis_cache_health.up else None,
        redactor,
        transport=probe_transport,
    )
    disk_health = probe_disk_usage(settings)
    backup_health = read_backup_freshness(settings, now=now_utc)

    cache_if_up = redis_cache if redis_cache_health.up else None
    ws_4408_total = _read_ws_4408_count(cache_if_up)
    ws_4408_5m_delta = _compute_ws_4408_window_delta(
        cache_if_up,
        current_total=ws_4408_total,
        now_epoch=now_epoch,
        window_seconds=settings.alert_ws_4408_window_seconds,
        mutate=False,
    )

    loaded = _load_alert_snapshot(cache_if_up, now=now_utc)
    if loaded is not None:
        last_evaluated_at, evicted_delta, dlq_delta, alert_items = loaded
        alert_source = "worker_snapshot"
    else:
        evicted_delta = 0
        dlq_delta = 0
        fallback_ctx = AlertEvalContext(
            mysql=mysql_health,
            redis_cache=redis_cache_health,
            redis_mq=redis_mq_health,
            judge_engine=judge_health,
            disk=disk_health,
            backup=backup_health,
            evicted_keys_delta=0,
            dlq_delta=0,
            normal_backlog_sustained_seconds=0.0,
            normal_backlog_sustained_threshold_seconds=settings.alert_normal_backlog_sustained_seconds,
            se_min_samples=settings.alert_se_min_samples,
            ws_4408_count=ws_4408_total,
            ws_4408_5m_delta=ws_4408_5m_delta,
            ws_4408_delta_threshold=settings.alert_ws_4408_delta_threshold,
        )
        alert_items = [
            AlertSnapshotItem(
                rule=o.rule,
                title=o.title,
                severity=o.severity,
                status="firing" if o.firing else "ok",
                summary=o.summary,
                value=o.value,
                threshold=o.threshold,
                last_evaluated_at=now_iso,
            )
            for o in evaluate_alert_rules(fallback_ctx)
        ]
        last_evaluated_at = now_iso
        alert_source = "live_fallback"

    if evicted_delta > 0 and redis_cache_health.up:
        redis_cache_health = RedisCacheHealthData(
            up=redis_cache_health.up,
            status="critical",
            latency_ms=redis_cache_health.latency_ms,
            used_memory_bytes=redis_cache_health.used_memory_bytes,
            maxmemory_bytes=redis_cache_health.maxmemory_bytes,
            memory_usage_pct=redis_cache_health.memory_usage_pct,
            evicted_keys=redis_cache_health.evicted_keys,
            evicted_keys_delta=evicted_delta,
            error=redis_cache_health.error,
        )

    if dlq_delta > 0 and redis_mq_health.up:
        redis_mq_health = RedisMqHealthData(
            up=redis_mq_health.up,
            status="critical",
            latency_ms=redis_mq_health.latency_ms,
            used_memory_bytes=redis_mq_health.used_memory_bytes,
            maxmemory_bytes=redis_mq_health.maxmemory_bytes,
            memory_usage_pct=redis_mq_health.memory_usage_pct,
            streams=redis_mq_health.streams,
            dlq_length=redis_mq_health.dlq_length,
            dlq_delta=dlq_delta,
            error=redis_mq_health.error,
        )

    firing_critical = sum(1 for a in alert_items if a.status == "firing" and a.severity == "critical")
    firing_warn = sum(1 for a in alert_items if a.status == "firing" and a.severity == "warn")

    subsystem_statuses = (
        mysql_health.status,
        redis_cache_health.status,
        redis_mq_health.status,
        judge_health.status,
        worker_health.status,
        disk_health.status,
    )
    if firing_critical > 0 or "critical" in subsystem_statuses or "error" in subsystem_statuses:
        overall_status: SubsystemStatus = "critical"
    elif firing_warn > 0 or "warn" in subsystem_statuses:
        overall_status = "warn"
    else:
        overall_status = "ok"

    return {
        "status": overall_status,
        "generated_at": now_iso,
        "subsystems": {
            "mysql": {
                "up": mysql_health.up,
                "status": mysql_health.status,
                "latency_ms": mysql_health.latency_ms,
                "threads_connected": mysql_health.threads_connected,
                "max_connections": mysql_health.max_connections,
                "connection_usage_pct": mysql_health.connection_usage_pct,
                "error": mysql_health.error,
            },
            "redis_cache": {
                "up": redis_cache_health.up,
                "status": redis_cache_health.status,
                "latency_ms": redis_cache_health.latency_ms,
                "used_memory_bytes": redis_cache_health.used_memory_bytes,
                "maxmemory_bytes": redis_cache_health.maxmemory_bytes,
                "memory_usage_pct": redis_cache_health.memory_usage_pct,
                "evicted_keys": redis_cache_health.evicted_keys,
                "evicted_keys_delta": redis_cache_health.evicted_keys_delta,
                "error": redis_cache_health.error,
            },
            "redis_mq": {
                "up": redis_mq_health.up,
                "status": redis_mq_health.status,
                "latency_ms": redis_mq_health.latency_ms,
                "used_memory_bytes": redis_mq_health.used_memory_bytes,
                "maxmemory_bytes": redis_mq_health.maxmemory_bytes,
                "memory_usage_pct": redis_mq_health.memory_usage_pct,
                "dlq_length": redis_mq_health.dlq_length,
                "dlq_delta": redis_mq_health.dlq_delta,
                "streams": {
                    lane: {
                        "stream": s.stream,
                        "length": s.length,
                        "pending": s.pending,
                        "lag": s.lag,
                        "backlog": s.backlog,
                        "oldest_pending_age_seconds": s.oldest_pending_age_seconds,
                    }
                    for lane, s in redis_mq_health.streams.items()
                },
                "error": redis_mq_health.error,
            },
            "judge_engine": {
                "up": judge_health.up,
                "ready": judge_health.ready,
                "sandbox_ok": judge_health.sandbox_ok,
                "status": judge_health.status,
                "latency_ms": judge_health.latency_ms,
                "languages": [
                    {
                        "id": lang.id,
                        "name": lang.name,
                        "compiler": lang.compiler,
                        "runtime": lang.runtime,
                    }
                    for lang in judge_health.languages
                ],
                "submissions_5m_total": judge_health.submissions_5m_total,
                "submissions_5m_se": judge_health.submissions_5m_se,
                "se_rate_5m_pct": judge_health.se_rate_5m_pct,
                "dependencies": judge_health.dependencies,
                "error": judge_health.error,
            },
            "api_worker": {
                "up": worker_health.up,
                "ready": worker_health.ready,
                "status": worker_health.status,
                "latency_ms": worker_health.latency_ms,
                "heartbeat_age_seconds": worker_health.heartbeat_age_seconds,
                "heartbeat_max_age_seconds": worker_health.heartbeat_max_age_seconds,
                "last_heartbeat_at": worker_health.last_heartbeat_at,
                "dependencies": worker_health.dependencies,
                "error": worker_health.error,
            },
            "disk": {
                "path": disk_health.path,
                "status": disk_health.status,
                "total_bytes": disk_health.total_bytes,
                "used_bytes": disk_health.used_bytes,
                "free_bytes": disk_health.free_bytes,
                "usage_pct": disk_health.usage_pct,
                "error": disk_health.error,
            },
        },
        "backup": {
            "exists": backup_health.exists,
            "alert_enabled": backup_health.alert_enabled,
            "max_age_hours": backup_health.max_age_hours,
            "status": backup_health.status,
            "last_success_at": backup_health.last_success_at,
            "age_hours": backup_health.age_hours,
            "snapshot_id": backup_health.snapshot_id,
            "error": backup_health.error,
        },
        "alerts": {
            "source": alert_source,
            "last_evaluated_at": last_evaluated_at,
            "interval_seconds": settings.alert_eval_interval_seconds,
            "cooldown_seconds": settings.alert_cooldown_seconds,
            "firing_critical": firing_critical,
            "firing_warn": firing_warn,
            "total_rules": len(ALERT_RULE_SPECS),
            "items": [item.to_dict() for item in alert_items],
        },
        "webhook": {
            "configured": settings.is_alert_webhook_configured(),
            "format": settings.alert_webhook_format,
        },
        "live_classroom": {
            "active_sessions": read_active_live_sessions_count(db_engine),
            "active_ws_connections": read_active_ws_connections_count(
                cache_if_up,
                local_fallback=local_ws_connections,
            ),
            "ws_close_4408_total": ws_4408_total,
            "ws_close_4408_5m_delta": ws_4408_5m_delta,
        },
    }
