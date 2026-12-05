from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.attendance.schemas import (
    ActiveAttendanceSessionResponse,
    AttendanceAuditLogResponse,
    AttendanceOverrideResponse,
    AttendanceSessionDetailResponse,
    AttendanceSessionSummaryResponse,
    ClassAttendanceSummaryResponse,
    CreateAttendanceSessionRequest,
    DailyCheckinActionResponse,
    DailyCheckinStatusResponse,
    ExtendAttendanceSessionRequest,
    ManualOverrideRecordRequest,
    StudentCheckinRequest,
    StudentCheckinResponse,
)
from app.modules.attendance.service import (
    build_class_attendance_export_stream,
    close_attendance_session,
    create_attendance_session,
    extend_attendance_session,
    get_attendance_session_detail,
    get_class_attendance_summary,
    get_daily_checkin_status,
    list_active_student_sessions,
    list_class_attendance_sessions,
    list_session_audit_logs,
    override_attendance_record,
    perform_daily_checkin,
    refresh_attendance_session_code,
    student_check_in_session,
)
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    record_super_admin_org_write,
    require_org_scope,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role

router = APIRouter(prefix="/api/v1", tags=["attendance"])


@router.get("/daily-checkin/today", response_model=DailyCheckinStatusResponse)
def read_daily_checkin_today(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DailyCheckinStatusResponse:
    return get_daily_checkin_status(
        db,
        ctx=ctx,
        fortune_secret_salt=request.app.state.settings.fortune_secret_salt.get_secret_value(),
    )


@router.post("/daily-checkin", response_model=DailyCheckinActionResponse)
def post_daily_checkin(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> DailyCheckinActionResponse:
    return perform_daily_checkin(
        db,
        ctx=ctx,
        fortune_secret_salt=request.app.state.settings.fortune_secret_salt.get_secret_value(),
        redis_cache=request.app.state.redis_clients.cache,
    )


@router.get(
    "/attendance-sessions/active",
    response_model=list[ActiveAttendanceSessionResponse],
)
def read_active_student_attendance_sessions(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ActiveAttendanceSessionResponse]:
    return list_active_student_sessions(db, ctx=ctx)


@router.post(
    "/attendance-sessions/{session_id}/check-in",
    response_model=StudentCheckinResponse,
)
def post_student_attendance_checkin(
    session_id: int,
    payload: StudentCheckinRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StudentCheckinResponse:
    return student_check_in_session(
        db,
        ctx=ctx,
        session_id=session_id,
        code=payload.code,
        redis_cache=request.app.state.redis_clients.cache,
    )


@router.post(
    "/teach/classes/{class_id}/attendance-sessions",
    response_model=AttendanceSessionDetailResponse,
    status_code=201,
)
def post_teach_attendance_session(
    class_id: int,
    payload: CreateAttendanceSessionRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    detail = create_attendance_session(
        db,
        scoped=scoped,
        class_id=class_id,
        title=payload.title,
        duration_minutes=payload.duration_minutes,
        late_grace_minutes=payload.late_grace_minutes,
        live_session_id=payload.live_session_id,
        redis_cache=request.app.state.redis_clients.cache,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_session",
        resource_id=detail.id,
        action="create_attendance_session",
        metadata={
            "class_id": class_id,
            "duration_minutes": payload.duration_minutes,
            "late_grace_minutes": payload.late_grace_minutes,
            "snapshotted_students": detail.counts.total_students,
        },
    )
    return detail


@router.get(
    "/teach/classes/{class_id}/attendance-sessions",
    response_model=list[AttendanceSessionSummaryResponse],
)
def get_teach_class_attendance_sessions(
    class_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> list[AttendanceSessionSummaryResponse]:
    return list_class_attendance_sessions(db, scoped=scoped, class_id=class_id)


@router.get(
    "/teach/attendance-sessions/{session_id}",
    response_model=AttendanceSessionDetailResponse,
)
def get_teach_attendance_session(
    session_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    return get_attendance_session_detail(db, scoped=scoped, session_id=session_id)


@router.post(
    "/teach/attendance-sessions/{session_id}/close",
    response_model=AttendanceSessionDetailResponse,
)
def post_teach_attendance_session_close(
    session_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    detail = close_attendance_session(db, scoped=scoped, session_id=session_id)
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_session",
        resource_id=detail.id,
        action="close_attendance_session",
        metadata={"class_id": detail.class_id},
    )
    return detail


@router.post(
    "/teach/attendance-sessions/{session_id}/extend",
    response_model=AttendanceSessionDetailResponse,
)
def post_teach_attendance_session_extend(
    session_id: int,
    payload: ExtendAttendanceSessionRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    detail = extend_attendance_session(
        db,
        scoped=scoped,
        session_id=session_id,
        extend_minutes=payload.extend_minutes,
        late_grace_minutes=payload.late_grace_minutes,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_session",
        resource_id=detail.id,
        action="extend_attendance_session",
        metadata={
            "class_id": detail.class_id,
            "extend_minutes": payload.extend_minutes,
        },
    )
    return detail


@router.post(
    "/teach/attendance-sessions/{session_id}/refresh-code",
    response_model=AttendanceSessionDetailResponse,
)
def post_teach_attendance_session_refresh_code(
    session_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    detail = refresh_attendance_session_code(db, scoped=scoped, session_id=session_id)
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_session",
        resource_id=detail.id,
        action="refresh_attendance_code",
        metadata={"class_id": detail.class_id},
    )
    return detail


@router.patch(
    "/teach/attendance-sessions/{session_id}/records/{student_id}",
    response_model=AttendanceOverrideResponse,
)
def patch_teach_attendance_record(
    session_id: int,
    student_id: int,
    payload: ManualOverrideRecordRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> AttendanceOverrideResponse:
    result = override_attendance_record(
        db,
        scoped=scoped,
        session_id=session_id,
        student_id=student_id,
        new_status=payload.status,
        note=payload.note,
        redis_cache=request.app.state.redis_clients.cache,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_record",
        resource_id=result.record.id,
        action="override_attendance_record",
        metadata={
            "session_id": session_id,
            "student_id": student_id,
            "to_status": payload.status.value,
            "audit_log_id": result.audit_log_id,
        },
    )
    return result


@router.get(
    "/teach/attendance-sessions/{session_id}/audit-logs",
    response_model=list[AttendanceAuditLogResponse],
)
def get_teach_attendance_audit_logs(
    session_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> list[AttendanceAuditLogResponse]:
    return list_session_audit_logs(db, scoped=scoped, session_id=session_id)


@router.get(
    "/teach/classes/{class_id}/attendance/summary",
    response_model=ClassAttendanceSummaryResponse,
)
def get_teach_class_attendance_summary(
    class_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ClassAttendanceSummaryResponse:
    return get_class_attendance_summary(db, scoped=scoped, class_id=class_id)


@router.get("/teach/classes/{class_id}/attendance/export")
def export_teach_class_attendance_csv(
    class_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    resolved_class_id, stream = build_class_attendance_export_stream(
        db,
        scoped=scoped,
        class_id=class_id,
    )
    return StreamingResponse(
        stream,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="class-{resolved_class_id}-attendance.csv"',
            "Cache-Control": "no-store",
        },
    )
