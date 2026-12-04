from __future__ import annotations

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
ORG_JUDGE_RETRY_AFTER_SECONDS = 3
ORG_LIFECYCLE_EVENTS_CHANNEL = "org:lifecycle:events"

EntityQuotaKind = Literal["students", "teachers", "classes"]

_ACQUIRE_ORG_JUDGE_SLOT_LUA = """
local counter_key = KEYS[1]
local job_key = KEYS[2]
local limit = tonumber(ARGV[1])
local org_id = ARGV[2]
local ttl = tonumber(ARGV[3])

if redis.call('EXISTS', job_key) == 1 then
    local cur = tonumber(redis.call('GET', counter_key) or '0')
    if cur < 0 then cur = 0 end
    return {1, cur}
end

local current = tonumber(redis.call('GET', counter_key) or '0')
if current < 0 then
    current = 0
    redis.call('SET', counter_key, '0', 'EX', ttl)
end

if limit >= 0 and current >= limit then
    return {0, current}
end

local next_val = redis.call('INCR', counter_key)
redis.call('EXPIRE', counter_key, ttl)
redis.call('SET', job_key, org_id, 'EX', ttl)
return {1, next_val}
"""

_RELEASE_ORG_JUDGE_SLOT_LUA = """
local counter_key = KEYS[1]
local job_key = KEYS[2]

local deleted = redis.call('DEL', job_key)
if deleted == 0 then
    local cur = tonumber(redis.call('GET', counter_key) or '0')
    if cur < 0 then cur = 0 end
    return {0, cur}
end

local next_val = redis.call('DECR', counter_key)
if next_val <= 0 then
    redis.call('DEL', counter_key)
    return {1, 0}
end
return {1, next_val}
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


def is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "mysql"


def lock_organization(db: Session, org_id: int) -> Organization | None:
    stmt = select(Organization).where(Organization.id == org_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def assert_org_active_for_execution(db: Session, org_id: int | None) -> Organization | None:
    if org_id is None:
        return None
    org = db.get(Organization, org_id)
    if org is None or org.status != OrgStatus.ACTIVE.value:
        raise ApiError(403, "ORG_INACTIVE", "Organization is not active")
    return org


def count_org_entity(db: Session, org_id: int, kind: EntityQuotaKind) -> int:
    if kind == "students":
        return int(
            db.execute(
                select(func.count(User.id)).where(
                    User.org_id == org_id,
                    User.role == Role.STUDENT.value,
                )
            ).scalar_one()
        )
    if kind == "teachers":
        return int(
            db.execute(
                select(func.count(User.id)).where(
                    User.org_id == org_id,
                    User.role == Role.TEACHER.value,
                )
            ).scalar_one()
        )
    return int(
        db.execute(
            select(func.count(Classroom.id)).where(Classroom.org_id == org_id)
        ).scalar_one()
    )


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

    current = count_org_entity(db, org_id, kind)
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
) -> OrgJudgeSlotResult:
    limit = -1 if max_concurrent is None else max(0, int(max_concurrent))
    raw = redis_cache.eval(
        _ACQUIRE_ORG_JUDGE_SLOT_LUA,
        2,
        org_judge_inflight_key(org_id),
        org_judge_inflight_job_key(job_id),
        str(limit),
        str(org_id),
        str(max(1, int(ttl_seconds))),
    )
    allowed = int(raw[0]) == 1
    inflight = max(0, int(raw[1]))
    return OrgJudgeSlotResult(allowed=allowed, inflight=inflight)


def release_org_judge_slot(
    redis_cache: Redis,
    *,
    job_id: str,
    org_id: int | None = None,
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

    raw = redis_cache.eval(
        _RELEASE_ORG_JUDGE_SLOT_LUA,
        2,
        org_judge_inflight_key(resolved_org_id),
        job_key,
    )
    return int(raw[0]) == 1


def get_org_judge_inflight(redis_cache: Redis | None, org_id: int) -> int:
    if redis_cache is None:
        return 0
    raw = redis_cache.get(org_judge_inflight_key(org_id))
    if not raw:
        return 0
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    try:
        return max(0, int(str(raw).strip()))
    except ValueError:
        return 0


def read_org_live_usage(
    db: Session,
    redis_cache: Redis | None,
    org: Organization,
) -> OrgLiveUsage:
    students_count = count_org_entity(db, org.id, "students")
    teachers_count = count_org_entity(db, org.id, "teachers")
    classes_count = count_org_entity(db, org.id, "classes")
    active_low_inflight = int(
        db.execute(
            select(func.count(TestcaseGenJob.id)).where(
                TestcaseGenJob.org_id == org.id,
                TestcaseGenJob.status.in_(tuple(TESTCASE_GEN_RUNNING_STATUSES)),
            )
        ).scalar_one()
    )
    active_judge_inflight = get_org_judge_inflight(redis_cache, org.id)
    return OrgLiveUsage(
        students_count=students_count,
        teachers_count=teachers_count,
        classes_count=classes_count,
        storage_used_bytes=int(org.storage_used_bytes),
        active_judge_inflight=active_judge_inflight,
        active_low_inflight=active_low_inflight,
    )


def judge_concurrency_exceeded_error() -> ApiError:
    return ApiError(
        429,
        "ORG_JUDGE_CONCURRENCY_EXCEEDED",
        "Organization concurrent judge submission limit reached; retry shortly",
        headers={"Retry-After": str(ORG_JUDGE_RETRY_AFTER_SECONDS)},
    )
