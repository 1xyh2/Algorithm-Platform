from __future__ import annotations

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_org_audit,
    require_org_scope,
)
from app.modules.auth.types import OrgScopedAuthContext, Role
from app.modules.orgs.bulk_import import MAX_IMPORT_FILE_BYTES
from app.modules.orgs.schemas import (
    BulkStudentImportResponse,
    ClassDetailResponse,
    ClassStatus,
    CreateOrgUserRequest,
    EnrollClassStudentRequest,
    OptionalResetPasswordRequest,
    OrgUserDetailResponse,
    PasswordResetReceiptResponse,
    ProvisionedUserResponse,
)
from app.modules.orgs.service import (
    build_class_details,
    build_org_users_with_classes,
    build_single_credential_receipt,
    bulk_import_students_into_class,
    create_user_in_org,
    enroll_student_in_class,
    get_authorized_teach_class,
    get_org_user_or_404,
    remove_student_from_class,
    reset_user_password_with_receipt,
    user_to_summary,
)
from app.modules.profiles.service import invalidate_profile_analytics_cache

router = APIRouter(prefix="/api/v1/teach", tags=["teach-classes"])


@router.get("/classes", response_model=list[ClassDetailResponse])
def list_teach_classes(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> list[ClassDetailResponse]:
    if scoped.actor_user.role == Role.TEACHER:
        classrooms = (
            db.execute(
                select(Classroom)
                .join(ClassTeacher, ClassTeacher.class_id == Classroom.id)
                .where(
                    Classroom.org_id == scoped.org_id,
                    ClassTeacher.org_id == scoped.org_id,
                    ClassTeacher.teacher_id == scoped.actor_user.id,
                )
                .order_by(Classroom.id.asc())
            )
            .scalars()
            .all()
        )
    else:
        classrooms = (
            db.execute(
                select(Classroom)
                .where(Classroom.org_id == scoped.org_id)
                .order_by(Classroom.id.asc())
            )
            .scalars()
            .all()
        )
    return build_class_details(db, classrooms)


@router.get("/classes/{class_id}", response_model=ClassDetailResponse)
def get_teach_class(
    class_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    return build_class_details(db, [cls])[0]


@router.get("/students", response_model=list[OrgUserDetailResponse])
def list_teach_org_students(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> list[OrgUserDetailResponse]:
    visible_class_ids: list[int] | None = None
    if scoped.actor_user.role == Role.TEACHER:
        visible_class_ids = list(
            db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.org_id == scoped.org_id,
                    ClassTeacher.teacher_id == scoped.actor_user.id,
                )
            )
            .scalars()
            .all()
        )
    return build_org_users_with_classes(
        db,
        org_id=scoped.org_id,
        org_name=scoped.org.name,
        role=Role.STUDENT,
        visible_class_ids=visible_class_ids,
    )


@router.post("/classes/{class_id}/students/enroll", response_model=ClassDetailResponse)
def enroll_teach_class_student(
    class_id: int,
    payload: EnrollClassStudentRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    updated = enroll_student_in_class(db, cls=cls, student_id=payload.student_id)
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, payload.student_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_student_enrolled",
        resource_type="class",
        resource_id=cls.id,
        action="teach_enroll_student",
        metadata={"student_id": payload.student_id},
    )
    return build_class_details(db, [updated])[0]


@router.post(
    "/classes/{class_id}/students/bulk-import",
    response_model=BulkStudentImportResponse,
)
def bulk_import_teach_class_students(
    class_id: int,
    response: Response,
    file: UploadFile = File(...),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> BulkStudentImportResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    try:
        raw = file.file.read(MAX_IMPORT_FILE_BYTES + 1)
    finally:
        file.file.close()
    if len(raw) > MAX_IMPORT_FILE_BYTES:
        raise ApiError(
            422,
            "FILE_TOO_LARGE",
            f"Uploaded file exceeds maximum size of {MAX_IMPORT_FILE_BYTES // (1024 * 1024)} MiB",
        )

    result = bulk_import_students_into_class(
        db,
        cls=cls,
        org_slug=scoped.org.slug,
        filename=file.filename or "",
        content=raw,
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.students_bulk_imported",
        resource_type="class",
        resource_id=cls.id,
        action="bulk_import_students",
        metadata={
            "total_rows": result.total_rows,
            "created_count": result.created_count,
            "failed_count": result.failed_count,
        },
    )
    return result


@router.post(
    "/classes/{class_id}/students",
    response_model=ProvisionedUserResponse,
    status_code=201,
)
def create_and_enroll_teach_class_student(
    class_id: int,
    payload: CreateOrgUserRequest,
    response: Response,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ProvisionedUserResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot create students in an archived class")
    user, temp_password = create_user_in_org(
        db,
        org_id=scoped.org_id,
        role=Role.STUDENT,
        username=payload.username,
        display_name=payload.display_name,
        initial_password=payload.initial_password,
        enroll_class_ids=[cls.id],
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.student_created",
        resource_type="user",
        resource_id=user.id,
        action="teach_create_student",
        metadata={"target_username": user.username, "class_id": cls.id},
    )
    return ProvisionedUserResponse(
        user=user_to_summary(user, scoped.org.name),
        credential_receipt=build_single_credential_receipt(
            user,
            temp_password,
            org_slug=scoped.org.slug,
            class_name=cls.name,
        ),
    )


@router.delete(
    "/classes/{class_id}/students/{student_id}",
    response_model=ClassDetailResponse,
)
def remove_teach_class_student(
    class_id: int,
    student_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ClassDetailResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    updated = remove_student_from_class(
        db,
        cls=cls,
        student_id=student_id,
        require_enrolled=True,
    )
    invalidate_profile_analytics_cache(request.app.state.redis_clients.cache, student_id)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.class_student_removed",
        resource_type="class",
        resource_id=cls.id,
        action="teach_remove_student",
        metadata={"student_id": student_id},
    )
    return build_class_details(db, [updated])[0]


@router.post(
    "/classes/{class_id}/students/{student_id}/reset-password",
    response_model=PasswordResetReceiptResponse,
)
def reset_teach_class_student_password(
    class_id: int,
    student_id: int,
    request: Request,
    response: Response,
    payload: OptionalResetPasswordRequest | None = None,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> PasswordResetReceiptResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    student = get_org_user_or_404(db, student_id, scoped.org_id)
    if student.role != Role.STUDENT.value:
        raise ApiError(403, "FORBIDDEN", "Teachers may only reset student passwords")

    enrollment = db.get(ClassStudent, (cls.id, student.id))
    if enrollment is None:
        raise ApiError(
            403,
            "STUDENT_NOT_IN_CLASS",
            "Student is not enrolled in this class",
        )

    receipt = reset_user_password_with_receipt(
        db,
        request.app.state.redis_clients.cache,
        student,
        new_password=payload.new_password if payload is not None else None,
        org_slug=scoped.org.slug,
        class_name=cls.name,
    )
    response.headers["Cache-Control"] = "no-store"
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org.password_reset",
        resource_type="user",
        resource_id=student.id,
        action="teach_reset_student_password",
        metadata={
            "target_username": student.username,
            "class_id": cls.id,
            "revoked_sessions": receipt.revoked_sessions,
        },
    )
    return receipt
