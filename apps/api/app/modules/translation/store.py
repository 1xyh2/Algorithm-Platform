from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any

from redis import Redis

from app.models.org_user import utc_now
from app.modules.translation.domain import TranslationStatusValue, TranslationTrigger

TRANSLATION_QUEUE_KEY = "problem:translate:queue"
DEFAULT_LOCK_TTL_SECONDS = 180
DEFAULT_STATUS_TTL_SECONDS = 7 * 24 * 60 * 60

_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_CLAIM_OR_REFRESH_LOCK_LUA = """
local current = redis.call('GET', KEYS[1])
if not current then
    redis.call('SET', KEYS[1], ARGV[1], 'EX', tonumber(ARGV[2]))
    return 1
end
if current == ARGV[1] then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
    return 1
end
return 0
"""


def translation_lock_key(problem_id: int) -> str:
    return f"problem:translate:lock:{problem_id}"


def translation_status_key(problem_id: int) -> str:
    return f"problem:translate:status:{problem_id}"


@dataclass(frozen=True)
class TranslationJobMessage:
    job_id: str
    problem_id: int
    problem_code: str
    actor_user_id: int
    actor_username: str
    actor_role: str
    target_org_id: int | None
    trigger: TranslationTrigger
    enqueued_at: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "job_id": self.job_id,
                "problem_id": self.problem_id,
                "problem_code": self.problem_code,
                "actor_user_id": self.actor_user_id,
                "actor_username": self.actor_username,
                "actor_role": self.actor_role,
                "target_org_id": self.target_org_id,
                "trigger": self.trigger,
                "enqueued_at": self.enqueued_at,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> TranslationJobMessage | None:
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        try:
            trigger_val = data.get("trigger", "manual")
            trigger: TranslationTrigger = (
                "auto_import" if trigger_val == "auto_import" else "manual"
            )
            raw_org = data.get("target_org_id")
            return cls(
                job_id=str(data["job_id"]),
                problem_id=int(data["problem_id"]),
                problem_code=str(data["problem_code"]),
                actor_user_id=int(data["actor_user_id"]),
                actor_username=str(data.get("actor_username") or "system"),
                actor_role=str(data.get("actor_role") or "teacher"),
                target_org_id=int(raw_org) if raw_org is not None else None,
                trigger=trigger,
                enqueued_at=str(data.get("enqueued_at") or utc_now().isoformat()),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True)
class TranslationStatusRecord:
    problem_id: int
    problem_code: str
    status: TranslationStatusValue
    job_id: str | None = None
    source_lang: str | None = None
    target_lang: str = "zh"
    trigger: TranslationTrigger | None = None
    translation_warnings: tuple[str, ...] = field(default_factory=tuple)
    retry_used: bool = False
    model: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    updated_at: str = field(default_factory=lambda: utc_now().isoformat())

    def to_json(self) -> str:
        return json.dumps(
            {
                "problem_id": self.problem_id,
                "problem_code": self.problem_code,
                "status": self.status,
                "job_id": self.job_id,
                "source_lang": self.source_lang,
                "target_lang": self.target_lang,
                "trigger": self.trigger,
                "translation_warnings": list(self.translation_warnings),
                "retry_used": self.retry_used,
                "model": self.model,
                "error_code": self.error_code,
                "error_message": self.error_message,
                "updated_at": self.updated_at,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def parsed_updated_at(self) -> dt.datetime | None:
        if not self.updated_at:
            return None
        try:
            parsed = dt.datetime.fromisoformat(self.updated_at)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.timezone.utc)
        return parsed

    @classmethod
    def from_json(cls, raw: str) -> TranslationStatusRecord | None:
        try:
            data: Any = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        status_val = data.get("status")
        if status_val not in ("idle", "queued", "running", "succeeded", "warning_draft", "failed"):
            return None
        raw_trigger = data.get("trigger")
        trigger: TranslationTrigger | None = (
            raw_trigger if raw_trigger in ("manual", "auto_import") else None
        )
        raw_warnings = data.get("translation_warnings")
        warnings = tuple(
            str(item) for item in raw_warnings if isinstance(item, str) and item.strip()
        ) if isinstance(raw_warnings, list) else ()
        try:
            return cls(
                problem_id=int(data["problem_id"]),
                problem_code=str(data.get("problem_code") or ""),
                status=status_val,
                job_id=str(data["job_id"]) if data.get("job_id") is not None else None,
                source_lang=str(data["source_lang"]) if data.get("source_lang") is not None else None,
                target_lang=str(data.get("target_lang") or "zh"),
                trigger=trigger,
                translation_warnings=warnings,
                retry_used=bool(data.get("retry_used", False)),
                model=str(data["model"]) if data.get("model") is not None else None,
                error_code=str(data["error_code"]) if data.get("error_code") is not None else None,
                error_message=(
                    str(data["error_message"]) if data.get("error_message") is not None else None
                ),
                updated_at=str(data.get("updated_at") or utc_now().isoformat()),
            )
        except (KeyError, TypeError, ValueError):
            return None


def acquire_translation_lock(
    redis_cache: Redis,
    *,
    problem_id: int,
    owner_token: str,
    ttl_seconds: int = DEFAULT_LOCK_TTL_SECONDS,
) -> bool:
    result = redis_cache.set(
        translation_lock_key(problem_id),
        owner_token,
        nx=True,
        ex=int(ttl_seconds),
    )
    return bool(result)


def claim_or_refresh_translation_lock(
    redis_cache: Redis,
    *,
    problem_id: int,
    owner_token: str,
    ttl_seconds: int = DEFAULT_LOCK_TTL_SECONDS,
) -> bool:
    result = redis_cache.eval(
        _CLAIM_OR_REFRESH_LOCK_LUA,
        1,
        translation_lock_key(problem_id),
        owner_token,
        str(int(ttl_seconds)),
    )
    return int(result or 0) == 1


def release_translation_lock(
    redis_cache: Redis,
    *,
    problem_id: int,
    owner_token: str,
) -> bool:
    result = redis_cache.eval(
        _RELEASE_LOCK_LUA,
        1,
        translation_lock_key(problem_id),
        owner_token,
    )
    return int(result or 0) == 1


def is_translation_locked(redis_cache: Redis, problem_id: int) -> bool:
    return bool(redis_cache.exists(translation_lock_key(problem_id)))


def save_translation_status(
    redis_cache: Redis,
    record: TranslationStatusRecord,
    *,
    ttl_seconds: int = DEFAULT_STATUS_TTL_SECONDS,
) -> None:
    redis_cache.set(
        translation_status_key(record.problem_id),
        record.to_json(),
        ex=int(ttl_seconds),
    )


def load_translation_status(
    redis_cache: Redis,
    problem_id: int,
) -> TranslationStatusRecord | None:
    raw = redis_cache.get(translation_status_key(problem_id))
    if not isinstance(raw, str) or not raw:
        return None
    return TranslationStatusRecord.from_json(raw)


def clear_warning_draft_status(
    redis_cache: Redis | None,
    problem_id: int,
) -> None:
    if redis_cache is None:
        return
    try:
        current = load_translation_status(redis_cache, problem_id)
        if current is not None and current.status == "warning_draft":
            redis_cache.delete(translation_status_key(problem_id))
    except Exception:
        return


def enqueue_translation_job(
    redis_mq: Redis,
    job: TranslationJobMessage,
) -> int:
    return int(redis_mq.rpush(TRANSLATION_QUEUE_KEY, job.to_json()))


def pop_translation_job(redis_mq: Redis) -> TranslationJobMessage | None:
    raw = redis_mq.lpop(TRANSLATION_QUEUE_KEY)
    if not isinstance(raw, str) or not raw:
        return None
    return TranslationJobMessage.from_json(raw)
