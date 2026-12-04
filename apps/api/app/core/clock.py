from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from fastapi import Request

from app.core.config import Settings
from app.models.org_user import utc_now

ClockFn = Callable[[], dt.datetime]

TEST_CLOCK_REDIS_KEY = "test:clock:utc_now"


def normalize_utc_naive(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=(value.microsecond // 1000) * 1000)


def normalize_optional_utc_naive(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    return normalize_utc_naive(value)


def parse_utc_iso_timestamp(raw: str | bytes) -> dt.datetime | None:
    text_val = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, bytes) else raw.strip()
    if not text_val:
        return None
    if text_val.endswith(("Z", "z")):
        text_val = f"{text_val[:-1]}+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text_val)
    except ValueError:
        return None
    return normalize_utc_naive(parsed)


def _read_test_clock_override(redis_cache: Any | None, settings: Settings | None) -> dt.datetime | None:
    if redis_cache is None or settings is None or settings.app_env == "production":
        return None
    try:
        raw = redis_cache.get(TEST_CLOCK_REDIS_KEY)
    except Exception:
        return None
    if raw is None:
        return None
    if not isinstance(raw, (str, bytes)):
        return None
    return parse_utc_iso_timestamp(raw)


def get_clock_now(
    *,
    clock: ClockFn | None = None,
    app_state: Any | None = None,
    worker_ctx: Any | None = None,
    redis_cache: Any | None = None,
    settings: Settings | None = None,
) -> dt.datetime:
    if clock is not None:
        return normalize_utc_naive(clock())

    worker_clock: ClockFn | None = getattr(worker_ctx, "clock", None) if worker_ctx is not None else None
    if worker_clock is not None and worker_clock is not utc_now:
        return normalize_utc_naive(worker_clock())

    app_clock: ClockFn | None = getattr(app_state, "clock", None) if app_state is not None else None
    if app_clock is not None and app_clock is not utc_now:
        return normalize_utc_naive(app_clock())

    resolved_settings = settings
    if resolved_settings is None and worker_ctx is not None:
        resolved_settings = getattr(worker_ctx, "settings", None)
    if resolved_settings is None and app_state is not None:
        resolved_settings = getattr(app_state, "settings", None)

    resolved_redis = redis_cache
    if resolved_redis is None and worker_ctx is not None:
        worker_redis = getattr(worker_ctx, "redis_clients", None)
        resolved_redis = getattr(worker_redis, "cache", None)
    if resolved_redis is None and app_state is not None:
        app_redis = getattr(app_state, "redis_clients", None)
        resolved_redis = getattr(app_redis, "cache", None)

    override = _read_test_clock_override(resolved_redis, resolved_settings)
    if override is not None:
        return override

    if worker_clock is not None:
        return normalize_utc_naive(worker_clock())
    if app_clock is not None:
        return normalize_utc_naive(app_clock())
    return normalize_utc_naive(utc_now())


def get_now(request: Request) -> dt.datetime:
    return get_clock_now(app_state=request.app.state)
