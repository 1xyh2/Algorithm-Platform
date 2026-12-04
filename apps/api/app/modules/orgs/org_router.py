from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.attendance import AttendanceRecord, AttendanceSession
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.org_user import Organization, User
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_org_audit,
    require_org_scope,
)
from app.modules.auth.types import OrgScopedAuthContext, Role, UserStatus
from app.modules.orgs.schemas import (
    AssignClassTeacherRequest,
    ClassDetailResponse,
    ClassStatus,
    CreateClassRequest,
    CreateOrgStudentRequest,
    CreateOrgUserRequest,
    EnrollClassStudentRequest,
    MemberActionResponse,
    OptionalResetPasswordRequest,
    OrganizationQuotasResponse,
    OrgUserDetailResponse,
    PasswordResetReceiptResponse,
    ProvisionedUserResponse,
    UpdateClassRequest,
    UpdateUserRequest,
)
from app.modules.orgs.service import (
    apply_user_updates,
    assign_teacher_to_class,
    build_class_details,
    build_org_users_with_classes,
    build_single_credential_receipt,
    build_single_org_user_detail,
    create_classroom,
    create_user_in_org,
    enroll_student_in_class,
    get_org_class_or_404,
    get_org_user_or_404,
    org_to_quotas_response,
    remove_student_from_class,
    remove_teacher_from_class,
    reset_user_password_with_receipt,
    set_user_status,
    user_to_summary,
)
from app.modules.orgs.validators import validate_class_name
from app.modules.profiles.service import (
    invalidate_profile_analytics_cache,
    invalidate_profile_analytics_cache_many,
)

router = APIRouter(prefix="/api/v1/org", tags=["org-provisioning"])


def _class_member_user_ids(db: Session, class_id: int, org_id: int) -> list[int]:
    student_ids = (
        db.execute(
            select(ClassStudent.student_id).where(
                ClassStudent.class_id == class_id,
                ClassStudent.org_id == org_id,
            )
        )
        .scalars()
        .all()
    )
    teacher_ids = (
        db.execute(
            select(ClassTeacher.teacher_id).where(
                ClassTeacher.class_id == class_id,
                ClassTeacher.org_id == org_id,
            )
        )
        .scalars()
        .all()
    )
    attendance_student_ids = (
        db.execute(
            select(AttendanceRecord.student_id)
            .join(
                AttendanceSession,
                AttendanceSession.id == AttendanceRecord.session_id,
            )
            .where(
                AttendanceSession.class_id == class_id,
                AttendanceSession.org_id == org_id,
            )
            .distinct()
        )
        .scalars()
        .all()
    )
    return list(dict.fromkeys([*student_ids, *teacher_ids, *attendance_student_ids]))


def _assert_can_manage_org_user(scoped: OrgScopedAuthContext, target: User) -> None:
    if (
        target.role == Role.ORG_ADMIN.value
        and scoped.actor_user.role != Role.SUPER_ADMIN
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Org Admins may only manage Teacher and Student accounts",
        )


@router.get("/quotas", response_model=OrganizationQuotasResponse)
def get_org_quotas(
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> OrganizationQuotasResponse:
    org = db.get(Organization, scoped.org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    return org_to_quotas_response(db, request.app.state.redis_clients.cache, org)


@router.get("/teachers", response_model=list[OrgUserDetailResponse])
def list_org_teachers(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> list[OrgUserDetailResponse]:
    return build_org_users_with_classes(
        db,
        org_id=scoped.org_id,
        org_name=scoped.org.name,
        role=Role.TEACHER,
    )


@router.post("/teachers", response_model=ProvisionedUserResponse, status_code=201)
def create_org_teacher(
    payload: CreateOrgUserRequest,
    response: Response,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ProvisionedUserResponse:
    user, temp_password = create_user_in_org(
        db,
        org_id=scoped.org_id,
        role=Role.TEACHER,
        username=payload.username,
        display_name=payload.display_name,
        initial_password=payload.initial_password,
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.teacher_created",
        resource_type="user",
        resource_id=user.id,
        action="create_teacher",
        metadata={"target_username": user.username, "role": user.role},
    )
    return ProvisionedUserResponse(
        user=user_to_summary(user, scoped.org.name),
        credential_receipt=build_single_credential_receipt(
            user,
            temp_password,
            org_slug=scoped.org.slug,
        ),
    )


@router.get("/students", response_model=list[OrgUserDetailResponse])
def list_org_students(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> list[OrgUserDetailResponse]:
    return build_org_users_with_classes(
        db,
        org_id=scoped.org_id,
        org_name=scoped.org.name,
        role=Role.STUDENT,
    )


@router.post("/students", response_model=ProvisionedUserResponse, status_code=201)
def create_org_student(
    payload: CreateOrgStudentRequest,
    response: Response,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ProvisionedUserResponse:
    user, temp_password = create_user_in_org(
        db,
        org_id=scoped.org_id,
        role=Role.STUDENT,
        username=payload.username,
        display_name=payload.display_name,
        initial_password=payload.initial_password,
        enroll_class_ids=payload.class_ids,
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.student_created",
        resource_type="user",
        resource_id=user.id,
        action="create_student",
        metadata={
            "target_username": user.username,
            "role": user.role,
            "enrolled_class_ids": payload.class_ids,
        },
    )
    return ProvisionedUserResponse(
        user=user_to_summary(user, scoped.org.name),
        credential_receipt=build_single_credential_receipt(
            user,
            temp_password,
            org_slug=scoped.org.slug,
        ),
    )


@router.get("/users/{user_id}", response_model=OrgUserDetailResponse)
def get_org_user(
    user_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> OrgUserDetailResponse:
    target = get_org_user_or_404(db, user_id, scoped.org_id)
    return build_single_org_user_detail(db, target, scoped.org.name)


@router.patch("/users/{user_id}", response_model=OrgUserDetailResponse)
def update_org_user(
    user_id: int,
    payload: UpdateUserRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrgUserDetailResponse:
    target = get_org_user_or_404(db, user_id, scoped.org_id)
    _assert_can_manage_org_user(scoped, target)
    updated = apply_user_updates(
        db,
        target,
        display_name=payload.display_name,
        preferred_language=payload.preferred_language,
        redis_cache=request.app.state.redis_clients.cache,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.user_updated",
        resource_type="user",
        resource_id=updated.id,
        action="update_user",
        metadata={"target_username": updated.username},
    )
    return build_single_org_user_detail(db, updated, scoped.org.name)


@router.post(
    "/users/{user_id}/reset-password",
    response_model=PasswordResetReceiptResponse,
)
def reset_org_user_password(
    user_id: int,
    request: Request,
    response: Response,
    payload: OptionalResetPasswordRequest | None = None,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> PasswordResetReceiptResponse:
    target = get_org_user_or_404(db, user_id, scoped.org_id)
    _assert_can_manage_org_user(scoped, target)
    receipt = reset_user_password_with_receipt(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_password=payload.new_password if payload is not None else None,
        org_slug=scoped.org.slug,
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.password_reset",
        resource_type="user",
        resource_id=target.id,
        action="reset_user_password",
        metadata={
            "target_username": target.username,
            "revoked_sessions": receipt.revoked_sessions,
        },
    )
    return receipt


@router.post("/users/{user_id}/disable", response_model=MemberActionResponse)
def disable_org_user(
    user_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target = get_org_user_or_404(db, user_id, scoped.org_id)
    if target.id == scoped.actor_user.id:
        raise ApiError(400, "CANNOT_DISABLE_SELF", "You cannot disable your own account")
    _assert_can_manage_org_user(scoped, target)
    updated, revoked = set_user_status(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_status=UserStatus.DISABLED,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.user_disabled",
        resource_type="user",
        resource_id=updated.id,
        action="disable_user",
        metadata={"target_username": updated.username, "revoked_sessions": revoked},
    )
    return MemberActionResponse(
        user_id=updated.id,
        status=UserStatus(updated.status),
        must_change_password=bool(updated.must_change_password),
        revoked_sessions=revoked,
    )


@router.post("/users/{user_id}/enable", response_model=MemberActionResponse)
def enable_org_user(
    user_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target = get_org_user_or_404(db, user_id, scoped.org_id)
    _assert_can_manage_org_user(scoped, target)
    updated, revoked = set_user_status(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_status=UserStatus.ACTIVE,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.user_enabled",
        resource_type="user",
        resource_id=updated.id,
        action="enable_user",
        metadata={"target_username": updated.username},
    )
    return MemberActionResponse(
        user_id=updated.id,
        status=UserStatus(updated.status),
        must_change_password=bool(updated.must_change_password),
        revoked_sessions=revoked,
    )


@router.get("/classes", response_model=list[ClassDetailResponse])
def list_org_classes(
    status: Literal["active", "archived", "all"] = Query(default="all"),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> list[ClassDetailResponse]:
    stmt = (
        select(Classroom)
        .where(Classroom.org_id == scoped.org_id)
        .order_by(Classroom.id.asc())
    )
    if status != "all":
        stmt = stmt.where(Classroom.status == status)
    classrooms = db.execute(stmt).scalars().all()
    return build_class_details(db, classrooms)


@router.post("/classes", response_model=ClassDetailResponse, status_code=201)
def create_org_class(
    payload: CreateClassRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = create_classroom(
        db,
        org_id=scoped.org_id,
        name=payload.name,
        lead_teacher_id=payload.lead_teacher_id,
        teacher_ids=payload.teacher_ids,
        student_ids=payload.student_ids,
    )
    affected_user_ids = [*payload.student_ids, *payload.teacher_ids]
    if payload.lead_teacher_id is not None:
        affected_user_ids.append(payload.lead_teacher_id)
    invalidate_profile_analytics_cache_many(
        request.app.state.redis_clients.cache,
        affected_user_ids,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_created",
        resource_type="class",
        resource_id=cls.id,
        action="create_class",
        metadata={"class_name": cls.name},
    )
    return build_class_details(db, [cls])[0]


@router.get("/classes/{class_id}", response_model=ClassDetailResponse)
def get_org_class(
    class_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    return build_class_details(db, [cls])[0]


@router.patch("/classes/{class_id}", response_model=ClassDetailResponse)
def update_org_class(
    class_id: int,
    payload: UpdateClassRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    try:
        cls.name = validate_class_name(payload.name)
    except ValueError as exc:
        raise ApiError(400, "INVALID_CLASS_NAME", str(exc)) from None
    db.commit()
    db.refresh(cls)
    invalidate_profile_analytics_cache_many(
        request.app.state.redis_clients.cache,
        _class_member_user_ids(db, cls.id, scoped.org_id),
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_updated",
        resource_type="class",
        resource_id=cls.id,
        action="update_class",
        metadata={"class_name": cls.name},
    )
    return build_class_details(db, [cls])[0]


@router.post("/classes/{class_id}/archive", response_model=ClassDetailResponse)
def archive_org_class(
    class_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    cls.status = ClassStatus.ARCHIVED.value
    db.commit()
    db.refresh(cls)
    invalidate_profile_analytics_cache_many(
        request.app.state.redis_clients.cache,
        _class_member_user_ids(db, cls.id, scoped.org_id),
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_archived",
        resource_type="class",
        resource_id=cls.id,
        action="archive_class",
        metadata={"class_name": cls.name},
    )
    return build_class_details(db, [cls])[0]


@router.post("/classes/{class_id}/restore", response_model=ClassDetailResponse)
def restore_org_class(
    class_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    cls.status = ClassStatus.ACTIVE.value
    db.commit()
    db.refresh(cls)
    invalidate_profile_analytics_cache_many(
        request.app.state.redis_clients.cache,
        _class_member_user_ids(db, cls.id, scoped.org_id),
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_restored",
        resource_type="class",
        resource_id=cls.id,
        action="restore_class",
        metadata={"class_name": cls.name},
    )
    return build_class_details(db, [cls])[0]


@router.post("/classes/{class_id}/teachers", response_model=ClassDetailResponse)
def assign_org_class_teacher(
    class_id: int,
    payload: AssignClassTeacherRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    updated = assign_teacher_to_class(
        db,
        cls=cls,
        teacher_id=payload.teacher_id,
        is_lead=payload.is_lead,
    )
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, payload.teacher_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_teacher_assigned",
        resource_type="class",
        resource_id=cls.id,
        action="assign_teacher",
        metadata={"teacher_id": payload.teacher_id, "is_lead": payload.is_lead},
    )
    return build_class_details(db, [updated])[0]


@router.delete(
    "/classes/{class_id}/teachers/{teacher_id}",
    response_model=ClassDetailResponse,
)
def remove_org_class_teacher(
    class_id: int,
    teacher_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    updated = remove_teacher_from_class(db, cls=cls, teacher_id=teacher_id)
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, teacher_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_teacher_removed",
        resource_type="class",
        resource_id=cls.id,
        action="remove_teacher",
        metadata={"teacher_id": teacher_id},
    )
    return build_class_details(db, [updated])[0]


@router.post("/classes/{class_id}/students", response_model=ClassDetailResponse)
def enroll_org_class_student(
    class_id: int,
    payload: EnrollClassStudentRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    updated = enroll_student_in_class(db, cls=cls, student_id=payload.student_id)
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, payload.student_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_student_enrolled",
        resource_type="class",
        resource_id=cls.id,
        action="enroll_student",
        metadata={"student_id": payload.student_id},
    )
    return build_class_details(db, [updated])[0]


@router.delete(
    "/classes/{class_id}/students/{student_id}",
    response_model=ClassDetailResponse,
)
def remove_org_class_student(
    class_id: int,
    student_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_org_class_or_404(db, class_id, scoped.org_id)
    updated = remove_student_from_class(db, cls=cls, student_id=student_id)
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, student_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_student_removed",
        resource_type="class",
        resource_id=cls.id,
        action="remove_student",
        metadata={"student_id": student_id},
    )
    return build_class_details(db, [updated])[0]
