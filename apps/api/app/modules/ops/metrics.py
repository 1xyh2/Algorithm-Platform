from __future__ import annotations

import json
import math
import threading
import time
import uuid
from collections.abc import Mapping

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError, ProgrammingError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.models.live_session import LiveSession
from app.modules.ops.domain import (
    ALERT_RULE_SPECS,
    KNOWN_TESTGEN_STATUSES,
    KNOWN_TRANSLATION_STATUSES,
    KNOWN_VERDICTS,
    OPS_ALERT_SNAPSHOT_KEY,
    OPS_METRICS_AI_TESTGEN_KEY,
    OPS_METRICS_AI_TRANSLATIONS_KEY,
    OPS_METRICS_ALERT_EVAL_KEY,
    OPS_METRICS_ALERT_WEBHOOK_KEY,
    OPS_METRICS_HTTP_DURATION_BUCKETS_PREFIX,
    OPS_METRICS_HTTP_DURATION_COUNT_PREFIX,
    OPS_METRICS_HTTP_DURATION_SUM_PREFIX,
    OPS_METRICS_HTTP_REQUESTS_PREFIX,
    OPS_METRICS_JUDGE_INFLIGHT_KEY,
    OPS_METRICS_JUDGE_VERDICTS_KEY,
    OPS_METRICS_WS_4408_EVENTS_KEY,
    OPS_METRICS_WS_4408_KEY,
    OPS_METRICS_WS_WORKER_CONNS_PREFIX,
    OPS_METRICS_WS_WORKERS_SET_KEY,
    OPS_WORKER_HEARTBEAT_KEY,
)

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

HTTP_DURATION_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_labels(labels: Mapping[str, str] | None) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{_escape_label_value(str(v))}"' for k, v in labels.items()]
    return "{" + ",".join(parts) + "}"


def _format_number(value: int | float) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _encode_metric_field(*parts: str) -> str:
    return json.dumps(list(parts), separators=(",", ":"))


def _decode_metric_field(raw: object, expected_len: int) -> tuple[str, ...] | None:
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, list) or len(parsed) != expected_len:
        return None
    return tuple(str(item) for item in parsed)


class HttpMetricsStore:
    def __init__(
        self,
        *,
        service_name: str = "api",
        redis_cache: Redis | None = None,
        buckets: tuple[float, ...] = HTTP_DURATION_BUCKETS,
    ) -> None:
        self._service_name = service_name or "api"
        self._redis_cache = redis_cache
        self._buckets = buckets
        self._requests_key = f"{OPS_METRICS_HTTP_REQUESTS_PREFIX}{self._service_name}"
        self._buckets_key = f"{OPS_METRICS_HTTP_DURATION_BUCKETS_PREFIX}{self._service_name}"
        self._sum_key = f"{OPS_METRICS_HTTP_DURATION_SUM_PREFIX}{self._service_name}"
        self._count_key = f"{OPS_METRICS_HTTP_DURATION_COUNT_PREFIX}{self._service_name}"
        self._lock = threading.Lock()
        self._fallback_requests: dict[tuple[str, str, str], int] = {}
        self._fallback_duration_buckets: dict[tuple[str, str, str], int] = {}
        self._fallback_duration_sum: dict[tuple[str, str], float] = {}
        self._fallback_duration_count: dict[tuple[str, str], int] = {}
        self._last_redis_requests: dict[tuple[str, str, str], int] = {}
        self._last_redis_duration_buckets: dict[tuple[str, str, str], int] = {}
        self._last_redis_duration_sum: dict[tuple[str, str], float] = {}
        self._last_redis_duration_count: dict[tuple[str, str], int] = {}

    def _record_local(
        self,
        method: str,
        path: str,
        status: str,
        elapsed: float,
    ) -> None:
        with self._lock:
            req_key = (method, path, status)
            self._fallback_requests[req_key] = self._fallback_requests.get(req_key, 0) + 1
            for bound in self._buckets:
                if elapsed <= bound:
                    b_key = (method, path, _format_number(bound))
                    self._fallback_duration_buckets[b_key] = (
                        self._fallback_duration_buckets.get(b_key, 0) + 1
                    )
            inf_key = (method, path, "+Inf")
            self._fallback_duration_buckets[inf_key] = (
                self._fallback_duration_buckets.get(inf_key, 0) + 1
            )
            dur_key = (method, path)
            self._fallback_duration_sum[dur_key] = (
                self._fallback_duration_sum.get(dur_key, 0.0) + elapsed
            )
            self._fallback_duration_count[dur_key] = (
                self._fallback_duration_count.get(dur_key, 0) + 1
            )

    def _take_local_pending(
        self,
    ) -> tuple[
        dict[tuple[str, str, str], int],
        dict[tuple[str, str, str], int],
        dict[tuple[str, str], float],
        dict[tuple[str, str], int],
    ] | None:
        with self._lock:
            if (
                not self._fallback_requests
                and not self._fallback_duration_buckets
                and not self._fallback_duration_sum
                and not self._fallback_duration_count
            ):
                return None
            pending = (
                dict(self._fallback_requests),
                dict(self._fallback_duration_buckets),
                dict(self._fallback_duration_sum),
                dict(self._fallback_duration_count),
            )
            self._fallback_requests.clear()
            self._fallback_duration_buckets.clear()
            self._fallback_duration_sum.clear()
            self._fallback_duration_count.clear()
            return pending

    def _restore_local_pending(
        self,
        pending: tuple[
            dict[tuple[str, str, str], int],
            dict[tuple[str, str, str], int],
            dict[tuple[str, str], float],
            dict[tuple[str, str], int],
        ],
    ) -> None:
        req_map, bucket_map, sum_map, count_map = pending
        with self._lock:
            for k, v in req_map.items():
                self._fallback_requests[k] = self._fallback_requests.get(k, 0) + v
            for k, v in bucket_map.items():
                self._fallback_duration_buckets[k] = self._fallback_duration_buckets.get(k, 0) + v
            for k, v in sum_map.items():
                self._fallback_duration_sum[k] = self._fallback_duration_sum.get(k, 0.0) + v
            for k, v in count_map.items():
                self._fallback_duration_count[k] = self._fallback_duration_count.get(k, 0) + v

    def _flush_pending_to_redis(self, target_redis: Redis) -> bool:
        pending = self._take_local_pending()
        if pending is None:
            return True
        req_map, bucket_map, sum_map, count_map = pending
        try:
            pipe = target_redis.pipeline(transaction=True)
            for (method, path, status), count in req_map.items():
                pipe.hincrby(self._requests_key, _encode_metric_field(method, path, status), count)
            for (method, path, le_str), count in bucket_map.items():
                pipe.hincrby(self._buckets_key, _encode_metric_field(method, path, le_str), count)
            for (method, path), total_dur in sum_map.items():
                pipe.hincrbyfloat(self._sum_key, _encode_metric_field(method, path), total_dur)
            for (method, path), count in count_map.items():
                pipe.hincrby(self._count_key, _encode_metric_field(method, path), count)
            pipe.execute()
            return True
        except Exception:
            self._restore_local_pending(pending)
            return False

    def observe_http_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
        redis_cache: Redis | None = None,
    ) -> None:
        norm_method = method.upper()
        norm_path = path or "/"
        norm_status = str(status_code)
        elapsed = max(0.0, float(duration_seconds))
        target_redis = redis_cache if redis_cache is not None else self._redis_cache
        if target_redis is None:
            self._record_local(norm_method, norm_path, norm_status, elapsed)
            return

        if not self._flush_pending_to_redis(target_redis):
            self._record_local(norm_method, norm_path, norm_status, elapsed)
            return

        try:
            pipe = target_redis.pipeline(transaction=True)
            req_key = (norm_method, norm_path, norm_status)
            pipe.hincrby(
                self._requests_key,
                _encode_metric_field(norm_method, norm_path, norm_status),
                1,
            )
            matched_bounds: list[str] = []
            for bound in self._buckets:
                if elapsed <= bound:
                    label_bound = _format_number(bound)
                    matched_bounds.append(label_bound)
                    pipe.hincrby(
                        self._buckets_key,
                        _encode_metric_field(norm_method, norm_path, label_bound),
                        1,
                    )
            matched_bounds.append("+Inf")
            pipe.hincrby(
                self._buckets_key,
                _encode_metric_field(norm_method, norm_path, "+Inf"),
                1,
            )
            pipe.hincrbyfloat(
                self._sum_key,
                _encode_metric_field(norm_method, norm_path),
                elapsed,
            )
            pipe.hincrby(
                self._count_key,
                _encode_metric_field(norm_method, norm_path),
                1,
            )
            results = pipe.execute()
            if isinstance(results, list) and len(results) == 3 + len(matched_bounds):
                with self._lock:
                    try:
                        req_total = int(results[0])
                        self._last_redis_requests[req_key] = max(
                            self._last_redis_requests.get(req_key, 0),
                            req_total,
                        )
                        for idx, bound_label in enumerate(matched_bounds, start=1):
                            b_key = (norm_method, norm_path, bound_label)
                            b_total = int(results[idx])
                            self._last_redis_duration_buckets[b_key] = max(
                                self._last_redis_duration_buckets.get(b_key, 0),
                                b_total,
                            )
                        dur_key = (norm_method, norm_path)
                        sum_total = float(results[1 + len(matched_bounds)])
                        cnt_total = int(results[2 + len(matched_bounds)])
                        self._last_redis_duration_sum[dur_key] = max(
                            self._last_redis_duration_sum.get(dur_key, 0.0),
                            sum_total,
                        )
                        self._last_redis_duration_count[dur_key] = max(
                            self._last_redis_duration_count.get(dur_key, 0),
                            cnt_total,
                        )
                    except (TypeError, ValueError):
                        pass
        except Exception:
            self._record_local(norm_method, norm_path, norm_status, elapsed)

    def _read_from_redis(
        self,
        target_redis: Redis,
    ) -> tuple[
        dict[tuple[str, str, str], int],
        dict[tuple[str, str, str], int],
        dict[tuple[str, str], float],
        dict[tuple[str, str], int],
    ] | None:
        self._flush_pending_to_redis(target_redis)
        try:
            pipe = target_redis.pipeline(transaction=True)
            pipe.hgetall(self._requests_key)
            pipe.hgetall(self._buckets_key)
            pipe.hgetall(self._sum_key)
            pipe.hgetall(self._count_key)
            raw_requests, raw_buckets, raw_sums, raw_counts = pipe.execute()
        except Exception:
            return None

        requests_map: dict[tuple[str, str, str], int] = {}
        if isinstance(raw_requests, Mapping):
            for k, v in raw_requests.items():
                decoded = _decode_metric_field(k, 3)
                if decoded is None:
                    continue
                try:
                    requests_map[(decoded[0], decoded[1], decoded[2])] = int(v)
                except (TypeError, ValueError):
                    continue

        buckets_map: dict[tuple[str, str, str], int] = {}
        if isinstance(raw_buckets, Mapping):
            for k, v in raw_buckets.items():
                decoded = _decode_metric_field(k, 3)
                if decoded is None:
                    continue
                try:
                    buckets_map[(decoded[0], decoded[1], decoded[2])] = int(v)
                except (TypeError, ValueError):
                    continue

        sums_map: dict[tuple[str, str], float] = {}
        if isinstance(raw_sums, Mapping):
            for k, v in raw_sums.items():
                decoded = _decode_metric_field(k, 2)
                if decoded is None:
                    continue
                try:
                    sums_map[(decoded[0], decoded[1])] = float(v)
                except (TypeError, ValueError):
                    continue

        counts_map: dict[tuple[str, str], int] = {}
        if isinstance(raw_counts, Mapping):
            for k, v in raw_counts.items():
                decoded = _decode_metric_field(k, 2)
                if decoded is None:
                    continue
                try:
                    counts_map[(decoded[0], decoded[1])] = int(v)
                except (TypeError, ValueError):
                    continue

        return requests_map, buckets_map, sums_map, counts_map

    def render_lines(self, redis_cache: Redis | None = None) -> list[str]:
        target_redis = redis_cache if redis_cache is not None else self._redis_cache
        snapshot = self._read_from_redis(target_redis) if target_redis is not None else None
        if snapshot is None:
            with self._lock:
                requests_map = dict(self._last_redis_requests)
                for k, v in self._fallback_requests.items():
                    requests_map[k] = requests_map.get(k, 0) + v
                buckets_map = dict(self._last_redis_duration_buckets)
                for k, v in self._fallback_duration_buckets.items():
                    buckets_map[k] = buckets_map.get(k, 0) + v
                sums_map = dict(self._last_redis_duration_sum)
                for k, v in self._fallback_duration_sum.items():
                    sums_map[k] = sums_map.get(k, 0.0) + v
                counts_map = dict(self._last_redis_duration_count)
                for k, v in self._fallback_duration_count.items():
                    counts_map[k] = counts_map.get(k, 0) + v
        else:
            requests_map, buckets_map, sums_map, counts_map = snapshot
            with self._lock:
                for k, v in requests_map.items():
                    self._last_redis_requests[k] = max(self._last_redis_requests.get(k, 0), v)
                for k, v in buckets_map.items():
                    self._last_redis_duration_buckets[k] = max(
                        self._last_redis_duration_buckets.get(k, 0), v
                    )
                for k, v in sums_map.items():
                    self._last_redis_duration_sum[k] = max(
                        self._last_redis_duration_sum.get(k, 0.0), v
                    )
                for k, v in counts_map.items():
                    self._last_redis_duration_count[k] = max(
                        self._last_redis_duration_count.get(k, 0), v
                    )

        requests_snap = sorted(requests_map.items())
        duration_keys = sorted(counts_map.keys())

        lines: list[str] = [
            "# HELP platform_http_requests_total Total HTTP requests handled by the API.",
            "# TYPE platform_http_requests_total counter",
        ]
        for (method, path, status), count in requests_snap:
            labels = _format_labels(
                {
                    "service": self._service_name,
                    "method": method,
                    "path": path,
                    "status": status,
                }
            )
            lines.append(f"platform_http_requests_total{labels} {max(0, count)}")

        lines.extend(
            [
                "# HELP platform_http_request_duration_seconds HTTP request latency histogram in seconds.",
                "# TYPE platform_http_request_duration_seconds histogram",
            ]
        )
        for method, path in duration_keys:
            count_val = max(0, counts_map[(method, path)])
            for bound in self._buckets:
                le_str = _format_number(bound)
                bucket_val = max(0, buckets_map.get((method, path, le_str), 0))
                labels = _format_labels(
                    {
                        "service": self._service_name,
                        "method": method,
                        "path": path,
                        "le": le_str,
                    }
                )
                lines.append(f"platform_http_request_duration_seconds_bucket{labels} {bucket_val}")
            inf_val = max(count_val, buckets_map.get((method, path, "+Inf"), count_val))
            inf_labels = _format_labels(
                {
                    "service": self._service_name,
                    "method": method,
                    "path": path,
                    "le": "+Inf",
                }
            )
            lines.append(f"platform_http_request_duration_seconds_bucket{inf_labels} {inf_val}")
            base_labels = _format_labels(
                {
                    "service": self._service_name,
                    "method": method,
                    "path": path,
                }
            )
            sum_val = max(0.0, sums_map.get((method, path), 0.0))
            lines.append(
                f"platform_http_request_duration_seconds_sum{base_labels} {_format_number(sum_val)}"
            )
            lines.append(
                f"platform_http_request_duration_seconds_count{base_labels} {count_val}"
            )

        return lines


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        collector: HttpMetricsStore | None = getattr(
            request.app.state, "metrics_collector", None
        )
        if collector is None or request.url.path == "/metrics":
            return await call_next(request)

        started = time.monotonic()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            route_path = getattr(route, "path", None)
            label_path = str(route_path) if isinstance(route_path, str) else "/__unmatched__"
            redis_clients = getattr(request.app.state, "redis_clients", None)
            redis_cache = redis_clients.cache if redis_clients is not None else None
            collector.observe_http_request(
                method=request.method,
                path=label_path,
                status_code=status_code,
                duration_seconds=time.monotonic() - started,
                redis_cache=redis_cache,
            )


def _safe_hincrby(redis_cache: Redis | None, key: str, field: str, amount: int = 1) -> None:
    if redis_cache is None:
        return
    try:
        redis_cache.hincrby(key, field, amount)
    except Exception:
        return


def record_judge_verdict_metric(redis_cache: Redis | None, verdict: str) -> None:
    label = (verdict or "unknown").strip().upper() or "unknown"
    _safe_hincrby(redis_cache, OPS_METRICS_JUDGE_VERDICTS_KEY, label, 1)


def record_ai_testgen_metric(redis_cache: Redis | None, status: str) -> None:
    label = (status or "unknown").strip().lower() or "unknown"
    _safe_hincrby(redis_cache, OPS_METRICS_AI_TESTGEN_KEY, label, 1)


def record_ai_translation_metric(redis_cache: Redis | None, status: str) -> None:
    label = (status or "unknown").strip().lower() or "unknown"
    _safe_hincrby(redis_cache, OPS_METRICS_AI_TRANSLATIONS_KEY, label, 1)


def record_ws_close_4408_metric(
    redis_cache: Redis | None,
    amount: int = 1,
    *,
    now_epoch: float | None = None,
) -> None:
    if redis_cache is None or amount <= 0:
        return
    ts = time.time() if now_epoch is None else float(now_epoch)
    try:
        redis_cache.incrby(OPS_METRICS_WS_4408_KEY, amount)
    except Exception:
        return
    try:
        zadd = getattr(redis_cache, "zadd", None)
        if callable(zadd):
            member = f"{int(ts * 1000)}:{uuid.uuid4().hex}:{int(amount)}"
            zadd(OPS_METRICS_WS_4408_EVENTS_KEY, {member: ts})
            zrem = getattr(redis_cache, "zremrangebyscore", None)
            if callable(zrem):
                zrem(OPS_METRICS_WS_4408_EVENTS_KEY, "-inf", ts - 900.0)
            expire = getattr(redis_cache, "expire", None)
            if callable(expire):
                expire(OPS_METRICS_WS_4408_EVENTS_KEY, 1200)
        else:
            raw = redis_cache.get(OPS_METRICS_WS_4408_EVENTS_KEY)
            events: list[list[float]] = []
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        events = [
                            [float(item[0]), float(item[1])]
                            for item in parsed
                            if isinstance(item, list) and len(item) == 2 and float(item[0]) >= ts - 900.0
                        ]
                except (ValueError, TypeError):
                    events = []
            events.append([ts, float(amount)])
            redis_cache.set(
                OPS_METRICS_WS_4408_EVENTS_KEY,
                json.dumps(events, separators=(",", ":")),
                ex=1200,
            )
    except Exception:
        return


async def record_ws_close_4408_metric_async(
    redis_cache: AsyncRedis | None,
    amount: int = 1,
    *,
    now_epoch: float | None = None,
) -> None:
    if redis_cache is None or amount <= 0:
        return
    ts = time.time() if now_epoch is None else float(now_epoch)
    try:
        await redis_cache.incrby(OPS_METRICS_WS_4408_KEY, amount)
    except Exception:
        return
    try:
        zadd = getattr(redis_cache, "zadd", None)
        if callable(zadd):
            member = f"{int(ts * 1000)}:{uuid.uuid4().hex}:{int(amount)}"
            await zadd(OPS_METRICS_WS_4408_EVENTS_KEY, {member: ts})
            zrem = getattr(redis_cache, "zremrangebyscore", None)
            if callable(zrem):
                await zrem(OPS_METRICS_WS_4408_EVENTS_KEY, "-inf", ts - 900.0)
            expire = getattr(redis_cache, "expire", None)
            if callable(expire):
                await expire(OPS_METRICS_WS_4408_EVENTS_KEY, 1200)
        else:
            raw = await redis_cache.get(OPS_METRICS_WS_4408_EVENTS_KEY)
            events: list[list[float]] = []
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        events = [
                            [float(item[0]), float(item[1])]
                            for item in parsed
                            if isinstance(item, list) and len(item) == 2 and float(item[0]) >= ts - 900.0
                        ]
                except (ValueError, TypeError):
                    events = []
            events.append([ts, float(amount)])
            await redis_cache.set(
                OPS_METRICS_WS_4408_EVENTS_KEY,
                json.dumps(events, separators=(",", ":")),
                ex=1200,
            )
    except Exception:
        return


def read_active_live_sessions_count(db_engine: Engine | None) -> int:
    if db_engine is None:
        return 0
    try:
        with db_engine.connect() as conn:
            val = conn.execute(
                select(func.count(LiveSession.id)).where(LiveSession.status == "active")
            ).scalar_one()
            return max(0, int(val or 0))
    except (OperationalError, ProgrammingError, Exception):
        return 0


def read_active_ws_connections_count(
    redis_cache: Redis | None,
    *,
    local_fallback: int = 0,
) -> int:
    if redis_cache is None:
        return max(0, local_fallback)
    smembers = getattr(redis_cache, "smembers", None)
    if not callable(smembers):
        return max(0, local_fallback)
    try:
        worker_ids = smembers(OPS_METRICS_WS_WORKERS_SET_KEY)
    except Exception:
        return max(0, local_fallback)
    if not worker_ids:
        return max(0, local_fallback)

    total = 0
    stale: list[str] = []
    for raw_wid in worker_ids:
        wid = raw_wid.decode("utf-8", errors="ignore") if isinstance(raw_wid, bytes) else str(raw_wid)
        try:
            raw_val = redis_cache.get(f"{OPS_METRICS_WS_WORKER_CONNS_PREFIX}{wid}")
        except Exception:
            continue
        if raw_val is None:
            stale.append(wid)
            continue
        try:
            total += max(0, int(raw_val))
        except (TypeError, ValueError):
            stale.append(wid)

    if stale:
        srem = getattr(redis_cache, "srem", None)
        if callable(srem):
            try:
                srem(OPS_METRICS_WS_WORKERS_SET_KEY, *stale)
            except Exception:
                pass
    return max(total, local_fallback)


def record_alert_eval_metric(redis_cache: Redis | None, outcome: str) -> None:
    _safe_hincrby(redis_cache, OPS_METRICS_ALERT_EVAL_KEY, outcome, 1)


def record_alert_webhook_metric(
    redis_cache: Redis | None,
    webhook_format: str,
    outcome: str,
) -> None:
    _safe_hincrby(redis_cache, OPS_METRICS_ALERT_WEBHOOK_KEY, f"{webhook_format}:{outcome}", 1)


def _read_db_pool_metrics(db_engine: Engine | None) -> dict[str, int]:
    if db_engine is None:
        return {}
    pool = getattr(db_engine, "pool", None)
    if pool is None:
        return {}
    metrics: dict[str, int] = {}
    for metric_name, attr in (
        ("size", "size"),
        ("checkedout", "checkedout"),
        ("overflow", "overflow"),
        ("checkedin", "checkedin"),
    ):
        getter = getattr(pool, attr, None)
        if callable(getter):
            try:
                metrics[metric_name] = int(getter())
            except Exception:
                continue
    return metrics


def _safe_hgetall_ints(redis_cache: Redis | None, key: str) -> dict[str, int]:
    if redis_cache is None:
        return {}
    try:
        raw = redis_cache.hgetall(key)
    except Exception:
        return {}
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _safe_get_int(redis_cache: Redis | None, key: str, default: int = 0) -> int:
    if redis_cache is None:
        return default
    try:
        raw = redis_cache.get(key)
        return int(raw) if raw is not None else default
    except Exception:
        return default


def _read_worker_heartbeat_age_from_redis(redis_cache: Redis | None) -> float | None:
    if redis_cache is None:
        return None
    try:
        raw = redis_cache.get(OPS_WORKER_HEARTBEAT_KEY)
        if not raw:
            return None
        parsed = json.loads(raw)
        ts = float(parsed["ts"])
        return max(0.0, time.time() - ts)
    except Exception:
        return None


def _read_alert_states_from_redis(redis_cache: Redis | None) -> dict[str, tuple[str, int]]:
    states: dict[str, tuple[str, int]] = {
        spec.rule: (spec.severity, 0) for spec in ALERT_RULE_SPECS
    }
    if redis_cache is None:
        return states
    try:
        raw = redis_cache.get(OPS_ALERT_SNAPSHOT_KEY)
        if not raw:
            return states
        parsed = json.loads(raw)
        for item in parsed.get("alerts", []):
            if not isinstance(item, Mapping):
                continue
            rule = str(item.get("rule") or "")
            if rule in states:
                sev = str(item.get("severity") or states[rule][0])
                firing = 1 if item.get("status") == "firing" else 0
                states[rule] = (sev, firing)
    except Exception:
        return states
    return states


def render_prometheus_metrics(
    *,
    service_name: str,
    db_engine: Engine | None = None,
    redis_cache: Redis | None = None,
    http_collector: HttpMetricsStore | None = None,
    worker_heartbeat_age_seconds: float | None = None,
    local_ws_connections: int = 0,
) -> str:
    lines: list[str] = [
        "# HELP platform_service_up Service process availability indicator.",
        "# TYPE platform_service_up gauge",
        f"platform_service_up{_format_labels({'service': service_name})} 1",
    ]

    if http_collector is not None:
        lines.extend(http_collector.render_lines(redis_cache=redis_cache))

    pool_stats = _read_db_pool_metrics(db_engine)
    if pool_stats:
        for key, help_text in (
            ("size", "Configured SQLAlchemy DB connection pool size."),
            ("checkedout", "Current checked-out SQLAlchemy DB connections."),
            ("overflow", "Current overflow SQLAlchemy DB connections."),
            ("checkedin", "Current idle checked-in SQLAlchemy DB connections."),
        ):
            if key in pool_stats:
                lines.append(f"# HELP platform_db_pool_{key} {help_text}")
                lines.append(f"# TYPE platform_db_pool_{key} gauge")
                lines.append(
                    f"platform_db_pool_{key}{_format_labels({'service': service_name})} {pool_stats[key]}"
                )

    inflight_jobs = _safe_get_int(redis_cache, OPS_METRICS_JUDGE_INFLIGHT_KEY, default=0)
    lines.extend(
        [
            "# HELP platform_judge_inflight_jobs Current in-flight judge jobs across Redis MQ lanes.",
            "# TYPE platform_judge_inflight_jobs gauge",
            f"platform_judge_inflight_jobs {max(0, inflight_jobs)}",
        ]
    )

    verdict_counts = {v: 0 for v in KNOWN_VERDICTS}
    verdict_counts.update(_safe_hgetall_ints(redis_cache, OPS_METRICS_JUDGE_VERDICTS_KEY))
    lines.extend(
        [
            "# HELP platform_judge_verdicts_total Total finalized submission verdicts.",
            "# TYPE platform_judge_verdicts_total counter",
        ]
    )
    for verdict, count in sorted(verdict_counts.items()):
        lines.append(
            f"platform_judge_verdicts_total{_format_labels({'verdict': verdict})} {max(0, count)}"
        )

    testgen_counts = {s: 0 for s in KNOWN_TESTGEN_STATUSES}
    testgen_counts.update(_safe_hgetall_ints(redis_cache, OPS_METRICS_AI_TESTGEN_KEY))
    lines.extend(
        [
            "# HELP platform_ai_testgen_jobs_total Total AI test case generator jobs by terminal status.",
            "# TYPE platform_ai_testgen_jobs_total counter",
        ]
    )
    for status, count in sorted(testgen_counts.items()):
        lines.append(
            f"platform_ai_testgen_jobs_total{_format_labels({'status': status})} {max(0, count)}"
        )

    translation_counts = {s: 0 for s in KNOWN_TRANSLATION_STATUSES}
    translation_counts.update(_safe_hgetall_ints(redis_cache, OPS_METRICS_AI_TRANSLATIONS_KEY))
    lines.extend(
        [
            "# HELP platform_ai_translations_total Total AI bilingual translations by outcome status.",
            "# TYPE platform_ai_translations_total counter",
        ]
    )
    for status, count in sorted(translation_counts.items()):
        lines.append(
            f"platform_ai_translations_total{_format_labels({'status': status})} {max(0, count)}"
        )

    alert_states = _read_alert_states_from_redis(redis_cache)
    firing_by_severity = {"critical": 0, "warn": 0}
    lines.extend(
        [
            "# HELP platform_alert_active Whether an ADR-0014 system alert rule is currently firing (1=firing, 0=ok).",
            "# TYPE platform_alert_active gauge",
        ]
    )
    for rule, (severity, active_val) in alert_states.items():
        if active_val:
            firing_by_severity[severity] = firing_by_severity.get(severity, 0) + 1
        lines.append(
            f"platform_alert_active{_format_labels({'rule': rule, 'severity': severity})} {active_val}"
        )

    lines.extend(
        [
            "# HELP platform_alerts_firing_total Current number of firing system alerts by severity.",
            "# TYPE platform_alerts_firing_total gauge",
        ]
    )
    for severity in ("critical", "warn"):
        lines.append(
            f"platform_alerts_firing_total{_format_labels({'severity': severity})} {firing_by_severity[severity]}"
        )

    eval_counts = {"ok": 0, "error": 0}
    eval_counts.update(_safe_hgetall_ints(redis_cache, OPS_METRICS_ALERT_EVAL_KEY))
    lines.extend(
        [
            "# HELP platform_alert_eval_runs_total Total alert evaluator runs by outcome.",
            "# TYPE platform_alert_eval_runs_total counter",
        ]
    )
    for outcome, count in sorted(eval_counts.items()):
        lines.append(
            f"platform_alert_eval_runs_total{_format_labels({'outcome': outcome})} {max(0, count)}"
        )

    webhook_counts = _safe_hgetall_ints(redis_cache, OPS_METRICS_ALERT_WEBHOOK_KEY)
    lines.extend(
        [
            "# HELP platform_alert_webhooks_total Total alert webhook delivery attempts by format and outcome.",
            "# TYPE platform_alert_webhooks_total counter",
        ]
    )
    for raw_key, count in sorted(webhook_counts.items()):
        fmt, outcome = raw_key.split(":", 1) if ":" in raw_key else (raw_key, "unknown")
        lines.append(
            f"platform_alert_webhooks_total{_format_labels({'format': fmt, 'outcome': outcome})} {max(0, count)}"
        )

    hb_age = worker_heartbeat_age_seconds
    if hb_age is None:
        hb_age = _read_worker_heartbeat_age_from_redis(redis_cache)
    lines.extend(
        [
            "# HELP platform_worker_heartbeat_age_seconds Age in seconds since the last api-worker heartbeat.",
            "# TYPE platform_worker_heartbeat_age_seconds gauge",
            f"platform_worker_heartbeat_age_seconds {_format_number(hb_age if hb_age is not None else -1.0)}",
        ]
    )

    ws_4408_total = _safe_get_int(redis_cache, OPS_METRICS_WS_4408_KEY, default=0)
    live_sessions_active = read_active_live_sessions_count(db_engine)
    ws_connections_active = read_active_ws_connections_count(
        redis_cache,
        local_fallback=local_ws_connections,
    )
    lines.extend(
        [
            "# HELP platform_ws_close_4408_total Total WebSocket 4408 slow-consumer disconnects.",
            "# TYPE platform_ws_close_4408_total counter",
            f"platform_ws_close_4408_total {max(0, ws_4408_total)}",
            "# HELP platform_live_sessions_active Current active classroom live sessions.",
            "# TYPE platform_live_sessions_active gauge",
            f"platform_live_sessions_active {max(0, live_sessions_active)}",
            "# HELP platform_ws_connections_active Current active live-session WebSocket connections.",
            "# TYPE platform_ws_connections_active gauge",
            f"platform_ws_connections_active {max(0, ws_connections_active)}",
        ]
    )

    return "\n".join(lines) + "\n"
