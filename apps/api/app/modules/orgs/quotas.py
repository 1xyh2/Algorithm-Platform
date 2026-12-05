from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal

from redis import Redis
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.classroom import Classroom
from app.models.org_user import Organization, User
from app.models.testcase_gen import TESTCASE_GEN_RUNNING_STATUSES, TestcaseGenJob
from app.modules.auth.errors import ApiError
from app.modules.auth.types import OrgStatus, Role

DEFAULT_MAX_STUDENTS = 500
DEFAULT_MAX_TEACHERS = 30
DEFAULT_MAX_CLASSES = 50
DEFAULT_MAX_STORAGE_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_CONCURRENT_SUBMISSIONS = 30
DEFAULT_MAX_LOW_INFLIGHT = 2

DEFAULT_ORG_JUDGE_INFLIGHT_TTL_SECONDS = 180
DEFAULT_ORG_LOW_INFLIGHT_TTL_SECONDS = 300
ORG_JUDGE_RETRY_AFTER_SECONDS = 3
ORG_LIFECYCLE_EVENTS_CHANNEL = "org:lifecycle:events"

EntityQuotaKind = Literal["students", "teachers", "classes"]

_ACQUIRE_ORG_JUDGE_SLOT_LUA = """
local zset_key = KEYS[1]
local job_key = KEYS[2]
local limit = tonumber(ARGV[1])
local org_id = ARGV[2]
local now_ms = tonumber(ARGV[3])
local expire_at_ms = tonumber(ARGV[4])
local key_ttl = tonumber(ARGV[5])
local job_id = ARGV[6]

redis.call('ZREMRANGEBYSCORE', zset_key, '-inf', now_ms)

if redis.call('ZSCORE', zset_key, job_id) then
    redis.call('ZADD', zset_key, expire_at_ms, job_id)
    redis.call('EXPIRE', zset_key, key_ttl)
    redis.call('SET', job_key, org_id, 'EX', key_ttl)
    return {1, redis.call('ZCARD', zset_key)}
end

local current = redis.call('ZCARD', zset_key)
if limit >= 0 and current >= limit then
    if current == 0 then
        redis.call('DEL', zset_key)
    end
    return {0, current}
end

redis.call('ZADD', zset_key, expire_at_ms, job_id)
redis.call('EXPIRE', zset_key, key_ttl)
redis.call('SET', job_key, org_id, 'EX', key_ttl)
return {1, current + 1}
"""

_RELEASE_ORG_JUDGE_SLOT_LUA = """
local zset_key = KEYS[1]
local job_key = KEYS[2]
local now_ms = tonumber(ARGV[1])
local job_id = ARGV[2]

redis.call('ZREMRANGEBYSCORE', zset_key, '-inf', now_ms)
local removed = redis.call('ZREM', zset_key, job_id)
redis.call('DEL', job_key)
local remaining = redis.call('ZCARD', zset_key)
if remaining <= 0 then
    redis.call('DEL', zset_key)
    return {removed, 0}
end
return {removed, remaining}
"""


@dataclass(frozen=True)
class OrgJudgeSlotResult:
    allowed: bool
    inflight: int


@dataclass(frozen=True)
class OrgLiveUsage:
    students_count: int
    teachers_count: int
    classes_count: int
    storage_used_bytes: int
    active_judge_inflight: int
    active_low_inflight: int


def org_judge_inflight_key(org_id: int) -> str:
    return f"org:judge:inflight:{org_id}"


def org_judge_inflight_job_key(job_id: str) -> str:
    return f"org:judge:inflight:job:{job_id}"


def org_low_inflight_key(org_id: int) -> str:
    return f"org:low:inflight:{org_id}"


def org_low_inflight_job_key(job_id: str) -> str:
    return f"org:low:inflight:job:{job_id}"


def is_mysql_session(db: Session) -> bool:
    get_bind = getattr(db, "get_bind", None)
    if get_bind is None:
        return False
    bind = get_bind()
    return bind is not None and bind.dialect.name == "mysql"


def lock_organization(
    db: Session,
    org_id: int,
    *,
    read_only: bool = False,
) -> Organization | None:
    if not hasattr(db, "execute"):
        return db.get(Organization, org_id)
    stmt = (
        select(Organization)
        .where(Organization.id == org_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update(read=read_only)
    return db.execute(stmt).scalar_one_or_none()


def assert_org_active_for_execution(
    db: Session,
    org_id: int | None,
    *,
    lock_share: bool = False,
    lock_update: bool = False,
) -> Organization | None:
    if org_id is None:
        return None
    if lock_update:
        org = lock_organization(db, org_id, read_only=False)
    elif lock_share:
        org = lock_organization(db, org_id, read_only=True)
    else:
        org = db.get(Organization, org_id)
    if org is None or org.status != OrgStatus.ACTIVE.value:
        raise ApiError(403, "ORG_INACTIVE", "Organization is not active")
    return org


def is_org_active_current_read(db: Session, org_id: int) -> bool:
    org = lock_organization(db, org_id, read_only=True)
    return org is not None and org.status == OrgStatus.ACTIVE.value


def count_org_entity(
    db: Session,
    org_id: int,
    kind: EntityQuotaKind,
    *,
    current_read: bool = False,
) -> int:
    if kind == "students":
        stmt = select(func.count(User.id)).where(
            User.org_id == org_id,
            User.role == Role.STUDENT.value,
        )
    elif kind == "teachers":
        stmt = select(func.count(User.id)).where(
            User.org_id == org_id,
            User.role == Role.TEACHER.value,
        )
    else:
        stmt = select(func.count(Classroom.id)).where(Classroom.org_id == org_id)
    if current_read and is_mysql_session(db):
        stmt = stmt.with_for_update(read=True)
    return int(db.execute(stmt).scalar_one())


def enforce_entity_quota(
    db: Session,
    *,
    org_id: int,
    kind: EntityQuotaKind,
    incoming_count: int = 1,
    lock_org: bool = True,
) -> Organization:
    org = lock_organization(db, org_id) if lock_org else db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    if incoming_count <= 0:
        return org

    cap_attr = f"max_{kind}"
    limit: int | None = getattr(org, cap_attr)
    if limit is None:
        return org

    current = count_org_entity(db, org_id, kind, current_read=lock_org)
    if current + incoming_count > limit:
        raise ApiError(
            422,
            "QUOTA_EXCEEDED",
            f"Organization {kind} quota exceeded ({current} existing + {incoming_count} requested > limit {limit})",
            extra={
                "quota": cap_attr,
                "limit": limit,
                "current": current,
                "requested": incoming_count,
            },
        )
    return org


def enforce_and_charge_org_storage(
    db: Session,
    *,
    org_id: int,
    delta_bytes: int,
    charge: bool = True,
) -> None:
    if delta_bytes <= 0:
        return
    org = lock_organization(db, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    if (
        org.max_storage_bytes is not None
        and org.storage_used_bytes + delta_bytes > org.max_storage_bytes
    ):
        raise ApiError(
            422,
            "STORAGE_QUOTA_EXCEEDED",
            f"Organization storage quota exceeded ({org.storage_used_bytes + delta_bytes} > {org.max_storage_bytes} bytes)",
            extra={
                "quota": "max_storage_bytes",
                "limit_bytes": org.max_storage_bytes,
                "used_bytes": org.storage_used_bytes,
                "requested_bytes": delta_bytes,
            },
        )
    if charge:
        db.execute(
            update(Organization)
            .where(Organization.id == org_id)
            .values(storage_used_bytes=Organization.storage_used_bytes + delta_bytes)
        )


def acquire_org_judge_slot(
    redis_cache: Redis,
    *,
    org_id: int,
    job_id: str,
    max_concurrent: int | None,
    ttl_seconds: int = DEFAULT_ORG_JUDGE_INFLIGHT_TTL_SECONDS,
    now_ms: int | None = None,
) -> OrgJudgeSlotResult:
    limit = -1 if max_concurrent is None else max(0, int(max_concurrent))
    effective_ttl = max(1, int(ttl_seconds))
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    expire_at_ms = current_ms + effective_ttl * 1000
    raw = redis_cache.eval(
        _ACQUIRE_ORG_JUDGE_SLOT_LUA,
        2,
        org_judge_inflight_key(org_id),
        org_judge_inflight_job_key(job_id),
        str(limit),
        str(org_id),
        str(current_ms),
        str(expire_at_ms),
        str(effective_ttl + 60),
        job_id,
    )
    allowed = int(raw[0]) == 1
    inflight = max(0, int(raw[1]))
    return OrgJudgeSlotResult(allowed=allowed, inflight=inflight)


def release_org_judge_slot(
    redis_cache: Redis,
    *,
    job_id: str,
    org_id: int | None = None,
    now_ms: int | None = None,
) -> bool:
    job_key = org_judge_inflight_job_key(job_id)
    resolved_org_id = org_id
    if resolved_org_id is None:
        raw_org = redis_cache.get(job_key)
        if not raw_org:
            return False
        if isinstance(raw_org, bytes):
            raw_org = raw_org.decode("utf-8", errors="ignore")
        try:
            resolved_org_id = int(str(raw_org).strip())
        except ValueError:
            redis_cache.delete(job_key)
            return False

    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    raw = redis_cache.eval(
        _RELEASE_ORG_JUDGE_SLOT_LUA,
        2,
        org_judge_inflight_key(resolved_org_id),
        job_key,
        str(current_ms),
        job_id,
    )
    return int(raw[0]) == 1


def get_org_judge_inflight(
    redis_cache: Redis | None,
    org_id: int,
    *,
    now_ms: int | None = None,
) -> int:
    if redis_cache is None:
        return 0
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    key = org_judge_inflight_key(org_id)
    zcount = getattr(redis_cache, "zcount", None)
    if zcount is not None:
        return max(0, int(zcount(key, f"({current_ms}", "+inf")))
    return 0


def acquire_org_low_slot(
    redis_cache: Redis | None,
    *,
    org_id: int,
    job_id: str,
    max_low_inflight: int | None,
    ttl_seconds: int = DEFAULT_ORG_LOW_INFLIGHT_TTL_SECONDS,
    now_ms: int | None = None,
) -> OrgJudgeSlotResult:
    if redis_cache is None or getattr(redis_cache, "eval", None) is None:
        return OrgJudgeSlotResult(allowed=True, inflight=0)
    limit = -1 if max_low_inflight is None else max(0, int(max_low_inflight))
    effective_ttl = max(1, int(ttl_seconds))
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    expire_at_ms = current_ms + effective_ttl * 1000
    raw = redis_cache.eval(
        _ACQUIRE_ORG_JUDGE_SLOT_LUA,
        2,
        org_low_inflight_key(org_id),
        org_low_inflight_job_key(job_id),
        str(limit),
        str(org_id),
        str(current_ms),
        str(expire_at_ms),
        str(effective_ttl + 60),
        job_id,
    )
    allowed = int(raw[0]) == 1
    inflight = max(0, int(raw[1]))
    return OrgJudgeSlotResult(allowed=allowed, inflight=inflight)


def release_org_low_slot(
    redis_cache: Redis | None,
    *,
    job_id: str,
    org_id: int | None = None,
    now_ms: int | None = None,
) -> bool:
    if redis_cache is None or getattr(redis_cache, "eval", None) is None:
        return False
    job_key = org_low_inflight_job_key(job_id)
    resolved_org_id = org_id
    if resolved_org_id is None:
        get_fn = getattr(redis_cache, "get", None)
        if get_fn is None:
            return False
        raw_org = get_fn(job_key)
        if not raw_org:
            return False
        if isinstance(raw_org, bytes):
            raw_org = raw_org.decode("utf-8", errors="ignore")
        try:
            resolved_org_id = int(str(raw_org).strip())
        except ValueError:
            redis_cache.delete(job_key)
            return False

    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    raw = redis_cache.eval(
        _RELEASE_ORG_JUDGE_SLOT_LUA,
        2,
        org_low_inflight_key(resolved_org_id),
        job_key,
        str(current_ms),
        job_id,
    )
    return int(raw[0]) == 1


def sync_org_low_slot_members(
    redis_cache: Redis | None,
    *,
    org_id: int,
    active_job_ids: list[str],
    ttl_seconds: int = DEFAULT_ORG_LOW_INFLIGHT_TTL_SECONDS,
    now_ms: int | None = None,
) -> None:
    if redis_cache is None or not active_job_ids or getattr(redis_cache, "eval", None) is None:
        return
    for job_id in active_job_ids:
        acquire_org_low_slot(
            redis_cache,
            org_id=org_id,
            job_id=job_id,
            max_low_inflight=None,
            ttl_seconds=ttl_seconds,
            now_ms=now_ms,
        )


def get_org_low_inflight(
    redis_cache: Redis | None,
    org_id: int,
    *,
    now_ms: int | None = None,
) -> int:
    if redis_cache is None:
        return 0
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    key = org_low_inflight_key(org_id)
    zcount = getattr(redis_cache, "zcount", None)
    if zcount is not None:
        return max(0, int(zcount(key, f"({current_ms}", "+inf")))
    return 0


def read_org_live_usage(
    db: Session,
    redis_cache: Redis | None,
    org: Organization,
) -> OrgLiveUsage:
    students_count = count_org_entity(db, org.id, "students")
    teachers_count = count_org_entity(db, org.id, "teachers")
    classes_count = count_org_entity(db, org.id, "classes")
    running_tgen_ids = [
        int(jid)
        for jid in db.execute(
            select(TestcaseGenJob.id).where(
                TestcaseGenJob.org_id == org.id,
                TestcaseGenJob.status.in_(tuple(TESTCASE_GEN_RUNNING_STATUSES)),
            )
        )
        .scalars()
        .all()
    ]
    redis_low = 0
    if redis_cache is not None and getattr(redis_cache, "zrangebyscore", None) is not None:
        current_ms = int(time.time() * 1000)
        raw_members = redis_cache.zrangebyscore(
            org_low_inflight_key(org.id),
            f"({current_ms}",
            "+inf",
        )
        members = {
            m.decode("utf-8", errors="ignore") if isinstance(m, bytes) else str(m)
            for m in raw_members
        }
        members.update(f"tgen:{jid}" for jid in running_tgen_ids)
        redis_low = len(members)
    else:
        redis_low = max(len(running_tgen_ids), get_org_low_inflight(redis_cache, org.id))
    active_judge_inflight = get_org_judge_inflight(redis_cache, org.id)
    return OrgLiveUsage(
        students_count=students_count,
        teachers_count=teachers_count,
        classes_count=classes_count,
        storage_used_bytes=int(org.storage_used_bytes),
        active_judge_inflight=active_judge_inflight,
        active_low_inflight=redis_low,
    )


def judge_concurrency_exceeded_error() -> ApiError:
    return ApiError(
        429,
        "ORG_JUDGE_CONCURRENCY_EXCEEDED",
        "Organization concurrent judge submission limit reached; retry shortly",
        headers={"Retry-After": str(ORG_JUDGE_RETRY_AFTER_SECONDS)},
    )
