from __future__ import annotations

import datetime as dt
import json
import secrets
from dataclasses import dataclass

from redis import Redis

SESSION_KEY_PREFIX = "session:"
USER_SESSIONS_KEY_PREFIX = "user_sessions:"

_REFRESH_SESSION_LUA = """
local s_key = KEYS[1]
local u_key = KEYS[2]
local sid = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])

if not ttl or ttl <= 0 then
    return 0
end

if redis.call('EXISTS', s_key) == 1 and redis.call('SISMEMBER', u_key, sid) == 1 then
    local updated = redis.call('SET', s_key, payload, 'XX', 'EX', ttl)
    if updated then
        redis.call('EXPIRE', u_key, ttl)
        return 1
    end
end
return 0
"""


def session_key(session_id: str) -> str:
    return f"{SESSION_KEY_PREFIX}{session_id}"


def user_sessions_key(user_id: int) -> str:
    return f"{USER_SESSIONS_KEY_PREFIX}{user_id}"


def generate_session_id() -> str:
    return secrets.token_urlsafe(32)


def _utc_iso_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _normalize_ip(ip_address: str | None) -> str | None:
    if not isinstance(ip_address, str):
        return None
    cleaned = ip_address.strip()
    if not cleaned:
        return None
    return cleaned[:64]


@dataclass(frozen=True)
class SessionRecord:
    session_id: str
    user_id: int
    created_at: str
    last_seen_at: str
    ip_address: str | None = None

    def to_json(self) -> str:
        payload: dict[str, object] = {
            "user_id": self.user_id,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
        }
        if self.ip_address is not None:
            payload["ip_address"] = self.ip_address
        return json.dumps(payload, separators=(",", ":"))


def create_session(
    redis_cache: Redis,
    user_id: int,
    ttl_seconds: int,
    *,
    ip_address: str | None = None,
) -> SessionRecord:
    now = _utc_iso_now()
    record = SessionRecord(
        session_id=generate_session_id(),
        user_id=user_id,
        created_at=now,
        last_seen_at=now,
        ip_address=_normalize_ip(ip_address),
    )
    pipe = redis_cache.pipeline(transaction=True)
    pipe.set(session_key(record.session_id), record.to_json(), ex=ttl_seconds)
    pipe.sadd(user_sessions_key(user_id), record.session_id)
    pipe.expire(user_sessions_key(user_id), ttl_seconds)
    pipe.execute()
    return record


def ensure_session_record(
    redis_cache: Redis,
    record: SessionRecord,
    ttl_seconds: int,
) -> None:
    pipe = redis_cache.pipeline(transaction=True)
    pipe.set(session_key(record.session_id), record.to_json(), ex=ttl_seconds)
    pipe.sadd(user_sessions_key(record.user_id), record.session_id)
    pipe.expire(user_sessions_key(record.user_id), ttl_seconds)
    pipe.execute()


def get_session(redis_cache: Redis, session_id: str) -> SessionRecord | None:
    if not session_id:
        return None
    raw = redis_cache.get(session_key(session_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
        user_id = int(data["user_id"])
        created_at = str(data["created_at"])
        last_seen_at = str(data.get("last_seen_at", created_at))
        ip_address = _normalize_ip(data.get("ip_address"))
    except (ValueError, KeyError, TypeError):
        return None
    if not redis_cache.sismember(user_sessions_key(user_id), session_id):
        return None
    return SessionRecord(
        session_id=session_id,
        user_id=user_id,
        created_at=created_at,
        last_seen_at=last_seen_at,
        ip_address=ip_address,
    )


def refresh_session_ttl(
    redis_cache: Redis,
    record: SessionRecord,
    ttl_seconds: int,
    *,
    ip_address: str | None = None,
) -> SessionRecord | None:
    if ttl_seconds <= 0:
        return None
    resolved_ip = _normalize_ip(ip_address) if ip_address is not None else record.ip_address
    refreshed = SessionRecord(
        session_id=record.session_id,
        user_id=record.user_id,
        created_at=record.created_at,
        last_seen_at=_utc_iso_now(),
        ip_address=resolved_ip,
    )
    updated = redis_cache.eval(
        _REFRESH_SESSION_LUA,
        2,
        session_key(refreshed.session_id),
        user_sessions_key(refreshed.user_id),
        refreshed.session_id,
        refreshed.to_json(),
        str(ttl_seconds),
    )
    if int(updated or 0) != 1:
        return None
    return refreshed


def delete_session(
    redis_cache: Redis,
    session_id: str,
    user_id: int | None = None,
) -> None:
    if not session_id:
        return
    resolved_user_id = user_id
    if resolved_user_id is None:
        existing = get_session(redis_cache, session_id)
        if existing is not None:
            resolved_user_id = existing.user_id

    pipe = redis_cache.pipeline(transaction=True)
    pipe.delete(session_key(session_id))
    if resolved_user_id is not None:
        pipe.srem(user_sessions_key(resolved_user_id), session_id)
    pipe.execute()


def revoke_all_user_sessions(
    redis_cache: Redis,
    user_id: int,
    *,
    keep_session_id: str | None = None,
) -> int:
    index_key = user_sessions_key(user_id)
    members = set(redis_cache.smembers(index_key))
    to_revoke = [sid for sid in members if sid != keep_session_id]

    pipe = redis_cache.pipeline(transaction=True)
    if to_revoke:
        pipe.delete(*(session_key(sid) for sid in to_revoke))
    if keep_session_id is None:
        pipe.delete(index_key)
    elif to_revoke:
        pipe.srem(index_key, *to_revoke)
    pipe.execute()
    return len(to_revoke)
