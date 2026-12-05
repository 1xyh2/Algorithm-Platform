from __future__ import annotations

import datetime as dt
import json
import logging
from collections import defaultdict
from collections.abc import Sequence

from redis import Redis
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.org_user import Organization, User, utc_now
from app.models.testcase_gen import TestcaseGenJob
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password, validate_password_policy
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.schemas import OrganizationSummaryResponse, UserSummaryResponse
from app.modules.auth.sessions import revoke_all_user_sessions
from app.modules.auth.types import OrgScopedAuthContext, OrgStatus, Role, UserStatus
from app.modules.orgs.bulk_import import (
    BulkImportFormatError,
    parse_student_import_file,
    validate_student_import_rows,
)
from app.modules.orgs.quotas import (
    DEFAULT_MAX_CLASSES,
    DEFAULT_MAX_CONCURRENT_SUBMISSIONS,
    DEFAULT_MAX_LOW_INFLIGHT,
    DEFAULT_MAX_STORAGE_BYTES,
    DEFAULT_MAX_STUDENTS,
    DEFAULT_MAX_TEACHERS,
    ORG_LIFECYCLE_EVENTS_CHANNEL,
    enforce_entity_quota,
    lock_organization,
    read_org_live_usage,
)
from app.modules.orgs.receipts import CredentialReceiptEntry, render_credentials_csv
from app.modules.orgs.schemas import (
    BulkImportErrorItem,
    BulkStudentImportResponse,
    ClassDetailResponse,
    ClassRefResponse,
    ClassStatus,
    ClassStudentMemberResponse,
    ClassTeacherMemberResponse,
    CredentialReceiptItem,
    CredentialReceiptResponse,
    OrganizationDetailResponse,
    OrganizationQuotasResponse,
    OrganizationStatusTransitionResponse,
    OrgUserDetailResponse,
    PasswordResetReceiptResponse,
    UpdateOrganizationQuotasRequest,
)
from app.modules.orgs.validators import (
    generate_temporary_password,
    validate_class_name,
    validate_display_name,
    validate_org_name,
    validate_org_slug,
    validate_preferred_language,
    validate_timezone,
    validate_username,
)

logger = logging.getLogger(__name__)


def org_to_summary(org: Organization) -> OrganizationSummaryResponse:
    return OrganizationSummaryResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=OrgStatus(org.status),
        max_students=org.max_students,
        max_teachers=org.max_teachers,
        max_classes=org.max_classes,
        max_storage_bytes=org.max_storage_bytes,
        max_daily_judge_submissions=org.max_daily_judge_submissions,
        max_concurrent_submissions=org.max_concurrent_submissions,
        max_low_inflight=org.max_low_inflight,
        storage_used_bytes=org.storage_used_bytes,
    )


def org_to_quotas_response(
    db: Session,
    redis_cache: Redis | None,
    org: Organization,
) -> OrganizationQuotasResponse:
    usage = read_org_live_usage(db, redis_cache, org)
    return OrganizationQuotasResponse(
        org_id=org.id,
        org_name=org.name,
        org_slug=org.slug,
        org_status=OrgStatus(org.status),
        max_students=org.max_students,
        max_teachers=org.max_teachers,
        max_classes=org.max_classes,
        max_storage_bytes=org.max_storage_bytes,
        max_concurrent_submissions=org.max_concurrent_submissions,
        max_low_inflight=org.max_low_inflight,
        students_count=usage.students_count,
        teachers_count=usage.teachers_count,
        classes_count=usage.classes_count,
        storage_used_bytes=usage.storage_used_bytes,
        active_judge_inflight=usage.active_judge_inflight,
        active_low_inflight=usage.active_low_inflight,
    )


def org_to_detail_response(
    db: Session,
    redis_cache: Redis | None,
    org: Organization,
) -> OrganizationDetailResponse:
    summary = org_to_summary(org)
    usage = read_org_live_usage(db, redis_cache, org)
    return OrganizationDetailResponse(
        **summary.model_dump(),
        students_count=usage.students_count,
        teachers_count=usage.teachers_count,
        classes_count=usage.classes_count,
        active_judge_inflight=usage.active_judge_inflight,
        active_low_inflight=usage.active_low_inflight,
    )


def transition_organization_status(
    db: Session,
    redis_cache: Redis,
    *,
    org_id: int,
    new_status: OrgStatus,
    reason: str | None = None,
    actor_user_id: int | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    audit_recorder: AuditRecorder | None = None,
    redis_realtime: Redis | None = None,
) -> OrganizationStatusTransitionResponse:
    org = lock_organization(db, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")

    previous_status = OrgStatus(org.status)
    org.status = new_status.value
    cleaned_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None

    cancelled_jobs = 0
    ended_live_session_public_ids: list[str] = []
    non_admin_user_ids: list[int] = []
    if new_status in (OrgStatus.SUSPENDED, OrgStatus.ARCHIVED):
        now = utc_now()
        cancel_res = db.execute(
            update(TestcaseGenJob)
            .where(
                TestcaseGenJob.org_id == org.id,
                TestcaseGenJob.status == "queued",
            )
            .values(
                status="cancelled",
                error_code="ORG_INACTIVE",
                error_message=f"Cancelled because organization transitioned to '{new_status.value}'",
                finished_at=now,
                updated_at=now,
            )
        )
        cancelled_jobs = int(cancel_res.rowcount or 0)
        from sqlalchemy import inspect as sa_inspect

        bind = db.get_bind()
        if bind is not None and sa_inspect(bind).has_table("live_sessions"):
            from app.modules.live_sessions.service import end_active_org_live_sessions_in_tx

            ended_live_session_public_ids = end_active_org_live_sessions_in_tx(
                db,
                org_id=org.id,
                new_status=new_status,
                actor_user_id=actor_user_id,
                now_utc=now,
            )
        non_admin_user_ids = [
            int(uid)
            for uid in db.execute(
                select(User.id).where(
                    User.org_id == org.id,
                    User.role != Role.SUPER_ADMIN.value,
                )
            )
            .scalars()
            .all()
        ]

    audit_event: AuditEvent | None = None
    if actor_user_id is not None and actor_username is not None and actor_role is not None:
        audit_event = AuditEvent(
            event_type="org.status_changed",
            actor_user_id=actor_user_id,
            actor_username=actor_username,
            actor_role=actor_role,
            target_org_id=org.id,
            resource_type="organization",
            resource_id=org.id,
            metadata={
                "org_slug": org.slug,
                "previous_status": previous_status.value,
                "status": new_status.value,
                "reason": cleaned_reason,
                "cancelled_testcase_gen_jobs": cancelled_jobs,
                "ended_live_sessions": len(ended_live_session_public_ids),
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)

    db.commit()
    db.refresh(org)

    if ended_live_session_public_ids:
        from app.modules.live_sessions.service import cleanup_ended_org_live_sessions_redis

        cleanup_ended_org_live_sessions_redis(
            redis_realtime if redis_realtime is not None else redis_cache,
            public_ids=ended_live_session_public_ids,
            end_reason=(
                "org_suspended" if new_status == OrgStatus.SUSPENDED else "org_archived"
            ),
        )

    cancelled_rejudge_jobs = 0
    if new_status in (OrgStatus.SUSPENDED, OrgStatus.ARCHIVED):
        from app.modules.contests.rejudge import cancel_pending_org_rejudge_backlog

        cancelled_rejudge_jobs = cancel_pending_org_rejudge_backlog(
            db,
            redis_cache,
            org_id=org.id,
            reason=f"org_transition:{new_status.value}",
        )

    revoked_sessions = 0
    revoked_users = 0
    if non_admin_user_ids:
        for uid in non_admin_user_ids:
            count = revoke_all_user_sessions(redis_cache, uid)
            revoked_sessions += count
            if count > 0:
                revoked_users += 1
        from app.modules.profiles.cache import invalidate_profile_analytics_cache_many

        invalidate_profile_analytics_cache_many(redis_cache, non_admin_user_ids)

    event_payload = {
        "event_type": "org.status_changed",
        "org_id": org.id,
        "org_slug": org.slug,
        "previous_status": previous_status.value,
        "status": new_status.value,
        "disconnect_websockets": new_status in (OrgStatus.SUSPENDED, OrgStatus.ARCHIVED),
        "reason": cleaned_reason,
        "occurred_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    published = False
    try:
        redis_cache.publish(
            ORG_LIFECYCLE_EVENTS_CHANNEL,
            json.dumps(event_payload, separators=(",", ":")),
        )
        published = True
    except Exception:
        logger.warning(
            "failed to publish org lifecycle event to redis pubsub",
            extra={"org_id": org.id, "status": new_status.value},
        )

    if audit_event is not None and audit_recorder is not None:
        emit_post_commit_audit(
            audit_recorder,
            AuditEvent(
                event_type=audit_event.event_type,
                actor_user_id=audit_event.actor_user_id,
                actor_username=audit_event.actor_username,
                actor_role=audit_event.actor_role,
                target_org_id=audit_event.target_org_id,
                resource_type=audit_event.resource_type,
                resource_id=audit_event.resource_id,
                metadata={
                    **audit_event.metadata,
                    "revoked_sessions": revoked_sessions,
                    "revoked_users": revoked_users,
                    "cancelled_rejudge_jobs": cancelled_rejudge_jobs,
                    "published_lifecycle_event": published,
                },
            ),
        )

    return OrganizationStatusTransitionResponse(
        organization=org_to_summary(org),
        previous_status=previous_status,
        status=new_status,
        revoked_sessions=revoked_sessions,
        revoked_users=revoked_users,
        cancelled_testcase_gen_jobs=cancelled_jobs,
        cancelled_rejudge_jobs=cancelled_rejudge_jobs,
        ended_live_sessions=len(ended_live_session_public_ids),
        published_lifecycle_event=published,
    )


def update_organization_quotas(
    db: Session,
    redis_cache: Redis | None,
    *,
    org_id: int,
    payload: UpdateOrganizationQuotasRequest,
    actor_user_id: int | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    audit_recorder: AuditRecorder | None = None,
) -> tuple[OrganizationQuotasResponse, dict[str, int | None], dict[str, int | None]]:
    quota_fields = (
        "max_students",
        "max_teachers",
        "max_classes",
        "max_storage_bytes",
        "max_concurrent_submissions",
        "max_low_inflight",
    )
    provided = [field for field in quota_fields if field in payload.model_fields_set]
    if not provided:
        raise ApiError(400, "EMPTY_UPDATE", "At least one quota field must be provided")

    org = lock_organization(db, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")

    previous: dict[str, int | None] = {field: getattr(org, field) for field in provided}
    updated: dict[str, int | None] = {}
    for field in provided:
        val = getattr(payload, field)
        setattr(org, field, val)
        updated[field] = val

    audit_event: AuditEvent | None = None
    if actor_user_id is not None and actor_username is not None and actor_role is not None:
        audit_event = AuditEvent(
            event_type="org.quotas_updated",
            actor_user_id=actor_user_id,
            actor_username=actor_username,
            actor_role=actor_role,
            target_org_id=org.id,
            resource_type="organization",
            resource_id=org.id,
            metadata={
                "org_slug": org.slug,
                "previous": previous,
                "updated": updated,
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)

    db.commit()
    db.refresh(org)
    if audit_event is not None and audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return org_to_quotas_response(db, redis_cache, org), previous, updated


def user_to_summary(user: User, org_name: str | None) -> UserSummaryResponse:
    return UserSummaryResponse(
        id=user.id,
        org_id=user.org_id,
        org_name=org_name,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=bool(user.must_change_password),
        avatar_url=user.avatar_url,
        preferred_language=user.preferred_language,
        bio=user.bio,
    )


def resolve_initial_password(raw_password: str | None) -> str:
    if raw_password is None or raw_password == "":
        return generate_temporary_password()
    try:
        validate_password_policy(raw_password)
    except ValueError as exc:
        raise ApiError(400, "WEAK_PASSWORD", str(exc)) from None
    return raw_password


def build_single_credential_receipt(
    user: User,
    temporary_password: str,
    *,
    org_slug: str | None = None,
    class_name: str | None = None,
) -> CredentialReceiptResponse:
    entry = CredentialReceiptEntry(
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        temporary_password=temporary_password,
        must_change_password=bool(user.must_change_password),
        org_slug=org_slug,
        class_name=class_name,
    )
    return CredentialReceiptResponse(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        temporary_password=temporary_password,
        must_change_password=bool(user.must_change_password),
        org_slug=org_slug,
        class_name=class_name,
        credentials_csv=render_credentials_csv([entry]),
    )


def validate_org_fields(
    *,
    name: str,
    slug: str,
    timezone: str,
) -> tuple[str, str, str]:
    try:
        clean_name = validate_org_name(name)
        clean_slug = validate_org_slug(slug)
        clean_tz = validate_timezone(timezone)
    except ValueError as exc:
        raise ApiError(400, "INVALID_ORGANIZATION_INPUT", str(exc)) from None
    return clean_name, clean_slug, clean_tz


def validate_user_identity_fields(
    *,
    username: str,
    display_name: str,
) -> tuple[str, str]:
    try:
        clean_username = validate_username(username)
        clean_display = validate_display_name(display_name)
    except ValueError as exc:
        raise ApiError(400, "INVALID_USER_INPUT", str(exc)) from None
    return clean_username, clean_display


def _ensure_username_available(db: Session, username: str) -> None:
    existing = db.execute(
        select(User.id).where(func.lower(User.username) == username.lower())
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(409, "USERNAME_TAKEN", f"Username '{username}' is already taken")


def create_organization_with_initial_admin(
    db: Session,
    *,
    name: str,
    slug: str,
    timezone: str,
    admin_username: str,
    admin_display_name: str,
    admin_initial_password: str | None,
) -> tuple[Organization, User, str]:
    clean_name, clean_slug, clean_tz = validate_org_fields(
        name=name,
        slug=slug,
        timezone=timezone,
    )
    clean_username, clean_display = validate_user_identity_fields(
        username=admin_username,
        display_name=admin_display_name,
    )
    temp_password = resolve_initial_password(admin_initial_password)

    existing_slug = db.execute(
        select(Organization.id).where(Organization.slug == clean_slug)
    ).scalar_one_or_none()
    if existing_slug is not None:
        raise ApiError(409, "ORG_SLUG_TAKEN", f"Organization slug '{clean_slug}' is already taken")

    _ensure_username_available(db, clean_username)
    pw_hash = hash_password(temp_password)

    org = Organization(
        name=clean_name,
        slug=clean_slug,
        timezone=clean_tz,
        status=OrgStatus.ACTIVE.value,
        max_students=DEFAULT_MAX_STUDENTS,
        max_teachers=DEFAULT_MAX_TEACHERS,
        max_classes=DEFAULT_MAX_CLASSES,
        max_storage_bytes=DEFAULT_MAX_STORAGE_BYTES,
        max_concurrent_submissions=DEFAULT_MAX_CONCURRENT_SUBMISSIONS,
        max_low_inflight=DEFAULT_MAX_LOW_INFLIGHT,
    )
    try:
        db.add(org)
        db.flush()

        admin_user = User(
            org_id=org.id,
            username=clean_username,
            display_name=clean_display,
            password_hash=pw_hash,
            role=Role.ORG_ADMIN.value,
            status=UserStatus.ACTIVE.value,
            must_change_password=True,
            preferred_language="cpp20",
        )
        db.add(admin_user)
        db.commit()
    except IntegrityError:
        db.rollback()
        if (
            db.execute(
                select(Organization.id).where(Organization.slug == clean_slug)
            ).scalar_one_or_none()
            is not None
        ):
            raise ApiError(
                409,
                "ORG_SLUG_TAKEN",
                f"Organization slug '{clean_slug}' is already taken",
            ) from None
        if (
            db.execute(
                select(User.id).where(func.lower(User.username) == clean_username.lower())
            ).scalar_one_or_none()
            is not None
        ):
            raise ApiError(
                409,
                "USERNAME_TAKEN",
                f"Username '{clean_username}' is already taken",
            ) from None
        raise ApiError(409, "CONFLICT", "Organization provisioning conflict") from None

    db.refresh(org)
    db.refresh(admin_user)
    return org, admin_user, temp_password


def create_user_in_org(
    db: Session,
    *,
    org_id: int,
    role: Role,
    username: str,
    display_name: str,
    initial_password: str | None,
    enroll_class_ids: Sequence[int] = (),
) -> tuple[User, str]:
    clean_username, clean_display = validate_user_identity_fields(
        username=username,
        display_name=display_name,
    )
    temp_password = resolve_initial_password(initial_password)
    _ensure_username_available(db, clean_username)

    unique_class_ids = list(dict.fromkeys(enroll_class_ids))
    target_classes: list[Classroom] = []
    if unique_class_ids:
        if role != Role.STUDENT:
            raise ApiError(400, "INVALID_CLASS_ENROLLMENT", "Only students can be enrolled in classes")
        rows = (
            db.execute(select(Classroom).where(Classroom.id.in_(unique_class_ids)))
            .scalars()
            .all()
        )
        by_id = {cls.id: cls for cls in rows}
        for cid in unique_class_ids:
            cls = by_id.get(cid)
            if cls is None:
                raise ApiError(404, "NOT_FOUND", "Resource not found")
            assert_same_org_or_404(cls.org_id, org_id)
            if cls.status != ClassStatus.ACTIVE.value:
                raise ApiError(400, "CLASS_ARCHIVED", "Cannot enroll students into an archived class")
            target_classes.append(cls)

    pw_hash = hash_password(temp_password)
    try:
        if role == Role.STUDENT:
            enforce_entity_quota(db, org_id=org_id, kind="students", incoming_count=1)
        elif role == Role.TEACHER:
            enforce_entity_quota(db, org_id=org_id, kind="teachers", incoming_count=1)
        user = User(
            org_id=org_id,
            username=clean_username,
            display_name=clean_display,
            password_hash=pw_hash,
            role=role.value,
            status=UserStatus.ACTIVE.value,
            must_change_password=True,
            preferred_language="cpp20",
        )
        db.add(user)
        db.flush()
        for cls in target_classes:
            db.add(
                ClassStudent(
                    class_id=cls.id,
                    student_id=user.id,
                    org_id=org_id,
                )
            )
        db.commit()
    except ApiError:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "USERNAME_TAKEN", f"Username '{clean_username}' is already taken") from None

    db.refresh(user)
    return user, temp_password


def apply_user_updates(
    db: Session,
    user: User,
    *,
    display_name: str | None = None,
    preferred_language: str | None = None,
    redis_cache: Redis | None = None,
) -> User:
    if display_name is None and preferred_language is None:
        raise ApiError(400, "EMPTY_UPDATE", "At least one field must be provided")
    try:
        if display_name is not None:
            user.display_name = validate_display_name(display_name)
        if preferred_language is not None:
            user.preferred_language = validate_preferred_language(preferred_language)
    except ValueError as exc:
        raise ApiError(400, "INVALID_USER_INPUT", str(exc)) from None
    db.commit()
    db.refresh(user)
    from app.modules.profiles.cache import invalidate_profile_analytics_cache

    invalidate_profile_analytics_cache(redis_cache, user.id)
    return user


def reset_user_password_with_receipt(
    db: Session,
    redis_cache: Redis,
    user: User,
    *,
    new_password: str | None = None,
    org_slug: str | None = None,
    class_name: str | None = None,
) -> PasswordResetReceiptResponse:
    temp_password = resolve_initial_password(new_password)
    user.password_hash = hash_password(temp_password)
    user.must_change_password = True
    db.commit()
    db.refresh(user)

    revoked = revoke_all_user_sessions(redis_cache, user.id)
    receipt = build_single_credential_receipt(
        user,
        temp_password,
        org_slug=org_slug,
        class_name=class_name,
    )
    return PasswordResetReceiptResponse(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=bool(user.must_change_password),
        revoked_sessions=revoked,
        temporary_password=temp_password,
        credentials_csv=receipt.credentials_csv,
    )


def set_user_status(
    db: Session,
    redis_cache: Redis,
    user: User,
    *,
    new_status: UserStatus,
) -> tuple[User, int]:
    user.status = new_status.value
    db.commit()
    db.refresh(user)
    revoked = 0
    if new_status == UserStatus.DISABLED:
        revoked = revoke_all_user_sessions(redis_cache, user.id)
    from app.modules.profiles.cache import invalidate_profile_analytics_cache

    invalidate_profile_analytics_cache(redis_cache, user.id)
    return user, revoked


def build_org_users_with_classes(
    db: Session,
    *,
    org_id: int,
    org_name: str,
    role: Role,
    visible_class_ids: Sequence[int] | None = None,
) -> list[OrgUserDetailResponse]:
    users = (
        db.execute(
            select(User)
            .where(User.org_id == org_id, User.role == role.value)
            .order_by(User.id.asc())
        )
        .scalars()
        .all()
    )
    if not users:
        return []

    user_ids = [u.id for u in users]
    classes_by_user: dict[int, list[ClassRefResponse]] = defaultdict(list)

    if visible_class_ids is None or len(visible_class_ids) > 0:
        if role == Role.STUDENT:
            stmt = (
                select(ClassStudent.student_id, Classroom.id, Classroom.name, Classroom.status)
                .join(Classroom, Classroom.id == ClassStudent.class_id)
                .where(
                    ClassStudent.org_id == org_id,
                    Classroom.org_id == org_id,
                    ClassStudent.student_id.in_(user_ids),
                )
                .order_by(Classroom.id.asc())
            )
            if visible_class_ids is not None:
                stmt = stmt.where(ClassStudent.class_id.in_(visible_class_ids))
            rows = db.execute(stmt).all()
        else:
            stmt = (
                select(ClassTeacher.teacher_id, Classroom.id, Classroom.name, Classroom.status)
                .join(Classroom, Classroom.id == ClassTeacher.class_id)
                .where(
                    ClassTeacher.org_id == org_id,
                    Classroom.org_id == org_id,
                    ClassTeacher.teacher_id.in_(user_ids),
                )
                .order_by(Classroom.id.asc())
            )
            if visible_class_ids is not None:
                stmt = stmt.where(ClassTeacher.class_id.in_(visible_class_ids))
            rows = db.execute(stmt).all()

        for uid, cid, cname, cstatus in rows:
            classes_by_user[uid].append(
                ClassRefResponse(id=cid, name=cname, status=ClassStatus(cstatus))
            )

    return [
        OrgUserDetailResponse(
            **user_to_summary(user, org_name).model_dump(),
            classes=classes_by_user.get(user.id, []),
        )
        for user in users
    ]


def build_single_org_user_detail(
    db: Session,
    user: User,
    org_name: str,
) -> OrgUserDetailResponse:
    classes: list[ClassRefResponse] = []
    if user.org_id is not None:
        if user.role == Role.STUDENT.value:
            rows = db.execute(
                select(Classroom.id, Classroom.name, Classroom.status)
                .join(ClassStudent, ClassStudent.class_id == Classroom.id)
                .where(
                    ClassStudent.org_id == user.org_id,
                    ClassStudent.student_id == user.id,
                )
                .order_by(Classroom.id.asc())
            ).all()
        else:
            rows = db.execute(
                select(Classroom.id, Classroom.name, Classroom.status)
                .join(ClassTeacher, ClassTeacher.class_id == Classroom.id)
                .where(
                    ClassTeacher.org_id == user.org_id,
                    ClassTeacher.teacher_id == user.id,
                )
                .order_by(Classroom.id.asc())
            ).all()
        classes = [
            ClassRefResponse(id=cid, name=cname, status=ClassStatus(cstatus))
            for cid, cname, cstatus in rows
        ]
    return OrgUserDetailResponse(
        **user_to_summary(user, org_name).model_dump(),
        classes=classes,
    )


def build_class_details(
    db: Session,
    classrooms: Sequence[Classroom],
) -> list[ClassDetailResponse]:
    if not classrooms:
        return []

    class_ids = [cls.id for cls in classrooms]
    teachers_by_class: dict[int, list[ClassTeacherMemberResponse]] = defaultdict(list)
    students_by_class: dict[int, list[ClassStudentMemberResponse]] = defaultdict(list)

    teacher_rows = db.execute(
        select(ClassTeacher, User)
        .join(User, User.id == ClassTeacher.teacher_id)
        .where(ClassTeacher.class_id.in_(class_ids))
        .order_by(
            ClassTeacher.class_id.asc(),
            ClassTeacher.is_lead.desc(),
            ClassTeacher.assigned_at.asc(),
            User.id.asc(),
        )
    ).all()
    for link, teacher in teacher_rows:
        teachers_by_class[link.class_id].append(
            ClassTeacherMemberResponse(
                user_id=teacher.id,
                username=teacher.username,
                display_name=teacher.display_name,
                role=Role(teacher.role),
                status=UserStatus(teacher.status),
                is_lead=bool(link.is_lead),
                assigned_at=link.assigned_at,
            )
        )

    student_rows = db.execute(
        select(ClassStudent, User)
        .join(User, User.id == ClassStudent.student_id)
        .where(ClassStudent.class_id.in_(class_ids))
        .order_by(
            ClassStudent.class_id.asc(),
            ClassStudent.enrolled_at.asc(),
            User.id.asc(),
        )
    ).all()
    for link, student in student_rows:
        students_by_class[link.class_id].append(
            ClassStudentMemberResponse(
                user_id=student.id,
                username=student.username,
                display_name=student.display_name,
                status=UserStatus(student.status),
                enrolled_at=link.enrolled_at,
            )
        )

    results: list[ClassDetailResponse] = []
    for cls in classrooms:
        t_list = teachers_by_class.get(cls.id, [])
        s_list = students_by_class.get(cls.id, [])
        results.append(
            ClassDetailResponse(
                id=cls.id,
                org_id=cls.org_id,
                name=cls.name,
                status=ClassStatus(cls.status),
                created_at=cls.created_at,
                updated_at=cls.updated_at,
                teacher_count=len(t_list),
                student_count=len(s_list),
                teachers=t_list,
                students=s_list,
            )
        )
    return results


def get_org_class_or_404(db: Session, class_id: int, org_id: int) -> Classroom:
    cls = db.get(Classroom, class_id)
    if cls is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(cls.org_id, org_id)
    return cls


def get_authorized_teach_class(
    db: Session,
    scoped: OrgScopedAuthContext,
    class_id: int,
) -> Classroom:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    if scoped.actor_user.role == Role.TEACHER:
        assigned = db.execute(
            select(ClassTeacher.class_id).where(
                ClassTeacher.class_id == cls.id,
                ClassTeacher.teacher_id == scoped.actor_user.id,
                ClassTeacher.org_id == scoped.org_id,
            )
        ).scalar_one_or_none()
        if assigned is None:
            raise ApiError(403, "FORBIDDEN", "You are not assigned to this class")
    return cls


def get_org_user_or_404(db: Session, user_id: int, org_id: int) -> User:
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(target.org_id, org_id)
    return target


def validate_assignable_teacher(db: Session, teacher_id: int, org_id: int) -> User:
    teacher = get_org_user_or_404(db, teacher_id, org_id)
    if teacher.role not in (Role.TEACHER.value, Role.ORG_ADMIN.value):
        raise ApiError(
            400,
            "INVALID_TEACHER_ROLE",
            "Assigned teacher must have teacher or org_admin role",
        )
    return teacher


def validate_enrollable_student(db: Session, student_id: int, org_id: int) -> User:
    student = get_org_user_or_404(db, student_id, org_id)
    if student.role != Role.STUDENT.value:
        raise ApiError(
            400,
            "INVALID_STUDENT_ROLE",
            "Enrolled user must have student role",
        )
    return student


def create_classroom(
    db: Session,
    *,
    org_id: int,
    name: str,
    lead_teacher_id: int | None = None,
    teacher_ids: Sequence[int] = (),
    student_ids: Sequence[int] = (),
) -> Classroom:
    try:
        clean_name = validate_class_name(name)
    except ValueError as exc:
        raise ApiError(400, "INVALID_CLASS_NAME", str(exc)) from None

    all_teacher_ids = list(
        dict.fromkeys(
            ([lead_teacher_id] if lead_teacher_id is not None else []) + list(teacher_ids)
        )
    )
    unique_student_ids = list(dict.fromkeys(student_ids))

    for tid in all_teacher_ids:
        validate_assignable_teacher(db, tid, org_id)
    for sid in unique_student_ids:
        validate_enrollable_student(db, sid, org_id)

    try:
        enforce_entity_quota(db, org_id=org_id, kind="classes", incoming_count=1)
        cls = Classroom(
            org_id=org_id,
            name=clean_name,
            status=ClassStatus.ACTIVE.value,
        )
        db.add(cls)
        db.flush()

        for tid in all_teacher_ids:
            db.add(
                ClassTeacher(
                    class_id=cls.id,
                    teacher_id=tid,
                    org_id=org_id,
                    is_lead=(lead_teacher_id is not None and tid == lead_teacher_id),
                )
            )
        for sid in unique_student_ids:
            db.add(
                ClassStudent(
                    class_id=cls.id,
                    student_id=sid,
                    org_id=org_id,
                )
            )
        db.commit()
    except ApiError:
        db.rollback()
        raise
    db.refresh(cls)
    return cls


def assign_teacher_to_class(
    db: Session,
    *,
    cls: Classroom,
    teacher_id: int,
    is_lead: bool,
) -> Classroom:
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot assign teachers to an archived class")
    validate_assignable_teacher(db, teacher_id, cls.org_id)

    if is_lead:
        db.execute(
            update(ClassTeacher)
            .where(ClassTeacher.class_id == cls.id, ClassTeacher.teacher_id != teacher_id)
            .values(is_lead=False)
        )

    existing = db.get(ClassTeacher, (cls.id, teacher_id))
    if existing is None:
        db.add(
            ClassTeacher(
                class_id=cls.id,
                teacher_id=teacher_id,
                org_id=cls.org_id,
                is_lead=is_lead,
            )
        )
    else:
        existing.is_lead = is_lead

    db.commit()
    db.refresh(cls)
    return cls


def remove_teacher_from_class(
    db: Session,
    *,
    cls: Classroom,
    teacher_id: int,
) -> Classroom:
    get_org_user_or_404(db, teacher_id, cls.org_id)
    existing = db.get(ClassTeacher, (cls.id, teacher_id))
    if existing is not None:
        db.delete(existing)
        db.commit()
    db.refresh(cls)
    return cls


def enroll_student_in_class(
    db: Session,
    *,
    cls: Classroom,
    student_id: int,
) -> Classroom:
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot enroll students into an archived class")
    validate_enrollable_student(db, student_id, cls.org_id)

    existing = db.get(ClassStudent, (cls.id, student_id))
    if existing is None:
        db.add(
            ClassStudent(
                class_id=cls.id,
                student_id=student_id,
                org_id=cls.org_id,
            )
        )
        db.commit()
    db.refresh(cls)
    return cls


def remove_student_from_class(
    db: Session,
    *,
    cls: Classroom,
    student_id: int,
    require_enrolled: bool = False,
) -> Classroom:
    get_org_user_or_404(db, student_id, cls.org_id)
    existing = db.get(ClassStudent, (cls.id, student_id))
    if existing is None:
        if require_enrolled:
            raise ApiError(
                404,
                "ENROLLMENT_NOT_FOUND",
                "Student is not enrolled in this class",
            )
    else:
        db.delete(existing)
        db.commit()
    db.refresh(cls)
    return cls


def bulk_import_students_into_class(
    db: Session,
    *,
    cls: Classroom,
    org_slug: str,
    filename: str,
    content: bytes,
) -> BulkStudentImportResponse:
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot import students into an archived class")

    try:
        raw_rows = parse_student_import_file(filename, content)
    except BulkImportFormatError as exc:
        raise ApiError(422, exc.code, exc.detail) from None

    validation = validate_student_import_rows(raw_rows)
    errors = [
        BulkImportErrorItem(
            row_number=err.row_number,
            username=err.username,
            reason=err.reason,
        )
        for err in validation.errors
    ]

    existing_usernames_lower: set[str] = set()
    if validation.valid_rows:
        candidate_lowers = [row.username.lower() for row in validation.valid_rows]
        existing_rows = db.execute(
            select(User.username).where(func.lower(User.username).in_(candidate_lowers))
        ).scalars().all()
        existing_usernames_lower = {u.lower() for u in existing_rows}

    pending_rows = []
    for row in validation.valid_rows:
        if row.username.lower() in existing_usernames_lower:
            errors.append(
                BulkImportErrorItem(
                    row_number=row.row_number,
                    username=row.username,
                    reason="Username already exists",
                )
            )
            continue
        pending_rows.append(row)

    if pending_rows:
        enforce_entity_quota(
            db,
            org_id=cls.org_id,
            kind="students",
            incoming_count=len(pending_rows),
            lock_org=False,
        )

    hashed_rows = [(row, hash_password(row.temporary_password)) for row in pending_rows]

    created_items: list[CredentialReceiptItem] = []
    receipt_entries: list[CredentialReceiptEntry] = []

    if hashed_rows:
        try:
            enforce_entity_quota(
                db,
                org_id=cls.org_id,
                kind="students",
                incoming_count=len(hashed_rows),
                lock_org=True,
            )
        except ApiError:
            db.rollback()
            raise

    for row, pw_hash in hashed_rows:
        try:
            with db.begin_nested():
                student = User(
                    org_id=cls.org_id,
                    username=row.username,
                    display_name=row.display_name,
                    password_hash=pw_hash,
                    role=Role.STUDENT.value,
                    status=UserStatus.ACTIVE.value,
                    must_change_password=True,
                    preferred_language="cpp20",
                )
                db.add(student)
                db.flush()
                db.add(
                    ClassStudent(
                        class_id=cls.id,
                        student_id=student.id,
                        org_id=cls.org_id,
                    )
                )
                db.flush()
        except IntegrityError:
            errors.append(
                BulkImportErrorItem(
                    row_number=row.row_number,
                    username=row.username,
                    reason="Username already exists",
                )
            )
            continue

        existing_usernames_lower.add(row.username.lower())
        created_items.append(
            CredentialReceiptItem(
                user_id=student.id,
                username=student.username,
                display_name=student.display_name,
                role=Role.STUDENT,
                temporary_password=row.temporary_password,
                must_change_password=True,
            )
        )
        receipt_entries.append(
            CredentialReceiptEntry(
                username=student.username,
                display_name=student.display_name,
                role=Role.STUDENT.value,
                temporary_password=row.temporary_password,
                must_change_password=True,
                org_slug=org_slug,
                class_name=cls.name,
            )
        )

    db.commit()
    errors.sort(key=lambda item: item.row_number)

    return BulkStudentImportResponse(
        class_id=cls.id,
        class_name=cls.name,
        total_rows=validation.total_rows,
        created_count=len(created_items),
        failed_count=len(errors),
        created=created_items,
        failed=errors,
        credentials_csv=render_credentials_csv(receipt_entries) if receipt_entries else None,
    )
