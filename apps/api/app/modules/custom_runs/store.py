from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Literal

from redis import Redis

from app.modules.custom_runs.domain import CustomRunRecord

AdmissionReason = Literal["ok", "inflight", "cooldown", "rate_limit"]

_ACQUIRE_ADMISSION_LUA = """
local inflight_key = KEYS[1]
local rate_key = KEYS[2]
local job_id = ARGV[1]
local inflight_ttl = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local window_ms = tonumber(ARGV[4])
local max_runs = tonumber(ARGV[5])
local cooldown_ms = tonumber(ARGV[6])
local member = ARGV[7]

if redis.call('EXISTS', inflight_key) == 1 then
  local ttl = redis.call('TTL', inflight_key)
  if ttl < 1 then
    ttl = 1
  end
  return {0, 'inflight', ttl}
end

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
if count >= max_runs then
  local oldest = redis.call('ZRANGE', rate_key, 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if oldest[2] then
    retry_ms = math.max(1000, (tonumber(oldest[2]) + window_ms) - now_ms)
  end
  return {0, 'rate_limit', math.max(1, math.ceil(retry_ms / 1000))}
end

local locked = redis.call('SET', inflight_key, job_id, 'EX', inflight_ttl, 'NX')
if not locked then
  local ttl = redis.call('TTL', inflight_key)
  if ttl < 1 then
    ttl = 1
  end
  return {0, 'inflight', ttl}
end

redis.call('ZADD', rate_key, now_ms, member)
redis.call('PEXPIRE', rate_key, window_ms + 60000)
return {1, 'ok', 0}
"""

_ROLLBACK_ADMISSION_LUA = """
local inflight_key = KEYS[1]
local rate_key = KEYS[2]
local record_key = KEYS[3]
local job_id = ARGV[1]
local member = ARGV[2]

if redis.call('GET', inflight_key) == job_id then
  redis.call('DEL', inflight_key)
end
redis.call('ZREM', rate_key, member)
redis.call('DEL', record_key)
return 1
"""

_RELEASE_INFLIGHT_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

_SAVE_TERMINAL_IF_NOT_TERMINAL_LUA = """
local key = KEYS[1]
local payload = ARGV[1]
local ttl = tonumber(ARGV[2])

local raw = redis.call('GET', key)
if not raw then
  return 0
end

local ok, decoded = pcall(cjson.decode, raw)
if not ok or type(decoded) ~= 'table' then
  return 0
end

local st = decoded['status']
if st == 'OK' or st == 'CE' or st == 'TLE' or st == 'MLE' or st == 'RE' or st == 'OLE' or st == 'SE' then
  return 0
end

redis.call('SET', key, payload, 'EX', ttl)
return 1
"""

_SAVE_IF_STATUS_LUA = """
local key = KEYS[1]
local expected_status = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])

local raw = redis.call('GET', key)
if not raw then
  return 0
end

local ok, decoded = pcall(cjson.decode, raw)
if not ok or type(decoded) ~= 'table' then
  return 0
end

if decoded['status'] ~= expected_status then
  return 0
end

redis.call('SET', key, payload, 'EX', ttl)
return 1
"""


def custom_run_key(job_id: str) -> str:
    return f"custom_run:{job_id}"


def custom_run_inflight_key(user_id: int) -> str:
    return f"custom_run:inflight:{user_id}"


def custom_run_rate_limit_key(user_id: int) -> str:
    return f"ratelimit:custom_run:{user_id}"


def custom_run_events_channel(job_id: str) -> str:
    return f"custom_run:events:{job_id}"


@dataclass(frozen=True)
class AdmissionResult:
    allowed: bool
    reason: AdmissionReason
    retry_after_seconds: int
    member: str


def acquire_custom_run_admission(
    redis_cache: Redis,
    *,
    user_id: int,
    job_id: str,
    inflight_ttl_seconds: int,
    max_runs: int,
    window_seconds: int,
    cooldown_seconds: float,
    now_ms: int | None = None,
) -> AdmissionResult:
    resolved_now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    member = f"{resolved_now_ms}:{job_id}"
    raw = redis_cache.eval(
        _ACQUIRE_ADMISSION_LUA,
        2,
        custom_run_inflight_key(user_id),
        custom_run_rate_limit_key(user_id),
        job_id,
        str(int(inflight_ttl_seconds)),
        str(resolved_now_ms),
        str(int(window_seconds * 1000)),
        str(int(max_runs)),
        str(int(round(cooldown_seconds * 1000))),
        member,
    )
    allowed = int(raw[0]) == 1
    reason = str(raw[1])
    retry_after = max(1, int(raw[2])) if not allowed else 0
    return AdmissionResult(
        allowed=allowed,
        reason=reason,  # type: ignore[arg-type]
        retry_after_seconds=retry_after,
        member=member,
    )


def rollback_custom_run_admission(
    redis_cache: Redis,
    *,
    user_id: int,
    job_id: str,
    member: str,
) -> None:
    redis_cache.eval(
        _ROLLBACK_ADMISSION_LUA,
        3,
        custom_run_inflight_key(user_id),
        custom_run_rate_limit_key(user_id),
        custom_run_key(job_id),
        job_id,
        member,
    )


def save_custom_run_record(
    redis_cache: Redis,
    record: CustomRunRecord,
    *,
    ttl_seconds: int,
) -> None:
    redis_cache.set(custom_run_key(record.job_id), record.to_json(), ex=int(ttl_seconds))


def save_custom_run_terminal_if_not_terminal(
    redis_cache: Redis,
    record: CustomRunRecord,
    *,
    ttl_seconds: int,
) -> bool:
    written = redis_cache.eval(
        _SAVE_TERMINAL_IF_NOT_TERMINAL_LUA,
        1,
        custom_run_key(record.job_id),
        record.to_json(),
        str(int(ttl_seconds)),
    )
    return int(written) == 1


def transition_custom_run_status(
    redis_cache: Redis,
    record: CustomRunRecord,
    *,
    expected_status: str,
    ttl_seconds: int,
) -> bool:
    written = redis_cache.eval(
        _SAVE_IF_STATUS_LUA,
        1,
        custom_run_key(record.job_id),
        expected_status,
        record.to_json(),
        str(int(ttl_seconds)),
    )
    return int(written) == 1


def load_custom_run_record(redis_cache: Redis, job_id: str) -> CustomRunRecord | None:
    raw = redis_cache.get(custom_run_key(job_id))
    return CustomRunRecord.from_json(raw)


def release_custom_run_inflight(redis_cache: Redis, *, user_id: int, job_id: str) -> bool:
    deleted = redis_cache.eval(
        _RELEASE_INFLIGHT_LUA,
        1,
        custom_run_inflight_key(user_id),
        job_id,
    )
    return int(deleted) == 1


def publish_custom_run_event(redis_cache: Redis, record: CustomRunRecord) -> int:
    payload = json.dumps(record.to_public_dict(), separators=(",", ":"), ensure_ascii=False)
    return int(redis_cache.publish(custom_run_events_channel(record.job_id), payload))
