from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from redis import Redis

from app.modules.profiles.cache import invalidate_profile_analytics_cache
from app.modules.submissions.domain import (
    submission_events_channel,
    submission_rate_limit_key,
)

RateLimitReason = Literal["ok", "cooldown", "rate_limit"]

_ACQUIRE_SUBMISSION_RATE_LIMIT_LUA = """
local rate_key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local max_submissions = tonumber(ARGV[3])
local cooldown_ms = tonumber(ARGV[4])
local member = ARGV[5]

redis.call('ZREMRANGEBYSCORE', rate_key, '-inf', now_ms - window_ms)

if cooldown_ms > 0 then
  local latest = redis.call('ZRANGE', rate_key, -1, -1, 'WITHSCORES')
  if latest[2] then
    local elapsed = now_ms - tonumber(latest[2])
    if elapsed < cooldown_ms then
      local retry_sec = math.max(1, math.ceil((cooldown_ms - elapsed) / 1000))
      return {0, 'cooldown', retry_sec}
    end
  end
end

local count = redis.call('ZCARD', rate_key)
if count >= max_submissions then
  local oldest = redis.call('ZRANGE', rate_key, 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if oldest[2] then
    retry_ms = math.max(1000, (tonumber(oldest[2]) + window_ms) - now_ms)
  end
  return {0, 'rate_limit', math.max(1, math.ceil(retry_ms / 1000))}
end

redis.call('ZADD', rate_key, now_ms, member)
redis.call('PEXPIRE', rate_key, window_ms + 60000)
return {1, 'ok', 0}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    reason: RateLimitReason
    retry_after_seconds: int
    member: str


def acquire_submission_rate_limit(
    redis_cache: Redis,
    *,
    user_id: int,
    job_id: str,
    max_submissions: int,
    window_seconds: int,
    cooldown_seconds: float,
    now_ms: int | None = None,
) -> RateLimitResult:
    resolved_now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    member = f"{resolved_now_ms}:{job_id}"
    raw = redis_cache.eval(
        _ACQUIRE_SUBMISSION_RATE_LIMIT_LUA,
        1,
        submission_rate_limit_key(user_id),
        str(resolved_now_ms),
        str(int(window_seconds * 1000)),
        str(int(max_submissions)),
        str(int(round(cooldown_seconds * 1000))),
        member,
    )
    allowed = int(raw[0]) == 1
    reason = str(raw[1])
    retry_after = max(1, int(raw[2])) if not allowed else 0
    return RateLimitResult(
        allowed=allowed,
        reason=reason,  # type: ignore[arg-type]
        retry_after_seconds=retry_after,
        member=member,
    )


def rollback_submission_rate_limit(
    redis_cache: Redis,
    *,
    user_id: int,
    member: str,
) -> None:
    redis_cache.zrem(submission_rate_limit_key(user_id), member)


def publish_submission_event(
    redis_cache: Redis,
    submission_id: int,
    payload: Mapping[str, Any],
) -> int:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return int(redis_cache.publish(submission_events_channel(submission_id), encoded))


__all__ = [
    "RateLimitReason",
    "RateLimitResult",
    "acquire_submission_rate_limit",
    "invalidate_profile_analytics_cache",
    "publish_submission_event",
    "rollback_submission_rate_limit",
]
