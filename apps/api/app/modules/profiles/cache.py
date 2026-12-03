from __future__ import annotations

import logging
from collections.abc import Sequence

from redis import Redis

logger = logging.getLogger(__name__)

PROFILE_ANALYTICS_CACHE_TTL_SECONDS = 60
PROFILE_ANALYTICS_VERSION_TTL_SECONDS = 7 * 24 * 3600
_BATCH_INVALIDATE_CHUNK_SIZE = 200

_SET_PROFILE_CACHE_IF_VERSION_MATCHES_LUA = """
local ver_key = KEYS[1]
local data_key = KEYS[2]
local expected_ver = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])

local current_ver = redis.call('GET', ver_key)
if not current_ver then
  current_ver = '0'
end
if current_ver ~= expected_ver then
  return 0
end
redis.call('SET', data_key, payload, 'EX', ttl)
return 1
"""

_INVALIDATE_PROFILE_CACHE_LUA = """
local ver_key = KEYS[1]
local data_key = KEYS[2]
local ver_ttl = tonumber(ARGV[1])

redis.call('INCR', ver_key)
redis.call('EXPIRE', ver_key, ver_ttl)
return redis.call('DEL', data_key)
"""

_INVALIDATE_PROFILE_CACHE_MANY_LUA = """
local ver_ttl = tonumber(ARGV[1])
local total_deleted = 0
for i = 1, #KEYS, 2 do
  redis.call('INCR', KEYS[i])
  redis.call('EXPIRE', KEYS[i], ver_ttl)
  total_deleted = total_deleted + redis.call('DEL', KEYS[i + 1])
end
return total_deleted
"""


def profile_analytics_cache_key(user_id: int) -> str:
    return f"profile:analytics:{user_id}"


def profile_analytics_cache_version_key(user_id: int) -> str:
    return f"profile:analytics:ver:{user_id}"


def _decode_redis_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return str(value)


def read_profile_analytics_cache(
    redis_cache: Redis | None,
    user_id: int,
) -> tuple[str | None, str | None]:
    """Read (version_token, raw_payload) atomically from Redis.

    Returns (None, None) when Redis is unavailable or errors so the caller fails
    open to MySQL without blindly populating cache without a version guard.
    """
    if redis_cache is None:
        return None, None
    ver_key = profile_analytics_cache_version_key(user_id)
    data_key = profile_analytics_cache_key(user_id)
    try:
        raw_ver, raw_data = redis_cache.mget(ver_key, data_key)
        ver_token = _decode_redis_str(raw_ver) or "0"
        payload = _decode_redis_str(raw_data)
        return ver_token, payload
    except Exception:
        logger.warning(
            "failed to read profile analytics cache; recomputing from MySQL",
            extra={"user_id": user_id},
        )
        return None, None


def write_profile_analytics_cache_if_version_matches(
    redis_cache: Redis | None,
    user_id: int,
    *,
    expected_version: str | None,
    payload: str,
    ttl_seconds: int = PROFILE_ANALYTICS_CACHE_TTL_SECONDS,
) -> bool:
    """Populate the profile cache only if the per-user epoch has not advanced."""
    if redis_cache is None or expected_version is None:
        return False
    ver_key = profile_analytics_cache_version_key(user_id)
    data_key = profile_analytics_cache_key(user_id)
    try:
        written = redis_cache.eval(
            _SET_PROFILE_CACHE_IF_VERSION_MATCHES_LUA,
            2,
            ver_key,
            data_key,
            expected_version,
            payload,
            str(int(ttl_seconds)),
        )
        return bool(int(written or 0) == 1)
    except Exception:
        logger.warning(
            "failed to populate profile analytics cache",
            extra={"user_id": user_id},
        )
        return False


def invalidate_profile_analytics_cache(redis_cache: Redis | None, user_id: int) -> int:
    """Atomically advance the per-user version epoch and delete cached data."""
    if redis_cache is None:
        return 0
    ver_key = profile_analytics_cache_version_key(user_id)
    data_key = profile_analytics_cache_key(user_id)
    try:
        deleted = redis_cache.eval(
            _INVALIDATE_PROFILE_CACHE_LUA,
            2,
            ver_key,
            data_key,
            str(PROFILE_ANALYTICS_VERSION_TTL_SECONDS),
        )
        return int(deleted or 0)
    except Exception:
        logger.warning(
            "failed to invalidate profile analytics cache",
            extra={"user_id": user_id},
        )
        return 0


def invalidate_profile_analytics_cache_many(
    redis_cache: Redis | None,
    user_ids: Sequence[int],
) -> int:
    """Atomically advance epochs and delete cached data for a batch of users."""
    if redis_cache is None:
        return 0
    unique_ids = list(dict.fromkeys(int(uid) for uid in user_ids))
    if not unique_ids:
        return 0

    total_deleted = 0
    for start in range(0, len(unique_ids), _BATCH_INVALIDATE_CHUNK_SIZE):
        chunk = unique_ids[start : start + _BATCH_INVALIDATE_CHUNK_SIZE]
        keys: list[str] = []
        for uid in chunk:
            keys.append(profile_analytics_cache_version_key(uid))
            keys.append(profile_analytics_cache_key(uid))
        try:
            deleted = redis_cache.eval(
                _INVALIDATE_PROFILE_CACHE_MANY_LUA,
                len(keys),
                *keys,
                str(PROFILE_ANALYTICS_VERSION_TTL_SECONDS),
            )
            total_deleted += int(deleted or 0)
        except Exception:
            logger.warning(
                "failed to batch-invalidate profile analytics cache",
                extra={"user_count": len(chunk)},
            )
    return total_deleted
