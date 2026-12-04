from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.db import get_db
from app.modules.assignments.domain import AssignmentStatus
from app.modules.assignments.schemas import (
    AssignmentCellSubmissionsResponse,
    AssignmentCreateRequest,
    AssignmentMatrixResponse,
    AssignmentProblemsPutRequest,
    AssignmentTargetsPutRequest,
    AssignmentUpdateRequest,
    StudentAssignmentDetailResponse,
    StudentAssignmentListResponse,
    TeachAssignmentDetailResponse,
    TeachAssignmentListResponse,
)
from app.modules.assignments.service import (
    archive_assignment,
    build_assignment_matrix_csv_stream,
    create_assignment,
    get_assignment_cell_submissions,
    get_assignment_matrix,
    get_student_assignment_detail,
    get_teach_assignment_detail,
    list_student_assignments,
    list_teach_assignments,
    publish_assignment,
    replace_assignment_problems,
    replace_assignment_targets,
    update_assignment,
)
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    record_org_audit,
    require_org_scope,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role

router = APIRouter(prefix="/api/v1", tags=["assignments"])


@router.post(
    "/teach/assignments",
    response_model=TeachAssignmentDetailResponse,
    status_code=201,
)
def post_teach_assignment(
    payload: AssignmentCreateRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = create_assignment(db, scoped=scoped, payload=payload, now_utc=now_utc)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.created",
        resource_type="assignment",
        resource_id=detail.id,
        action="create_assignment",
        metadata={
            "title": detail.title,
            "hard_deadline": detail.hard_deadline,
            "problem_count": detail.problem_count,
            "target_class_count": detail.target_class_count,
            "target_student_count": detail.target_student_count,
        },
    )
    return detail


@router.get("/teach/assignments", response_model=TeachAssignmentListResponse)
def get_teach_assignments(
    status: AssignmentStatus | None = Query(default=None),
    class_id: int | None = Query(default=None, ge=1),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TeachAssignmentListResponse:
    return list_teach_assignments(
        db,
        scoped=scoped,
        status_filter=status,
        class_id=class_id,
    )


@router.get("/teach/assignments/{assignment_id}", response_model=TeachAssignmentDetailResponse)
def get_teach_assignment(
    assignment_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TeachAssignmentDetailResponse:
    return get_teach_assignment_detail(db, scoped=scoped, assignment_id=assignment_id)


@router.patch("/teach/assignments/{assignment_id}", response_model=TeachAssignmentDetailResponse)
def patch_teach_assignment(
    assignment_id: int,
    payload: AssignmentUpdateRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = update_assignment(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        payload=payload,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.updated",
        resource_type="assignment",
        resource_id=detail.id,
        action="update_assignment",
        metadata={
            "fields": sorted(payload.model_fields_set),
            "hard_deadline": detail.hard_deadline,
        },
    )
    return detail


@router.post(
    "/teach/assignments/{assignment_id}/publish",
    response_model=TeachAssignmentDetailResponse,
)
def post_teach_assignment_publish(
    assignment_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = publish_assignment(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.published",
        resource_type="assignment",
        resource_id=detail.id,
        action="publish_assignment",
        metadata={"problem_count": detail.problem_count},
    )
    return detail


@router.post(
    "/teach/assignments/{assignment_id}/archive",
    response_model=TeachAssignmentDetailResponse,
)
def post_teach_assignment_archive(
    assignment_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = archive_assignment(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.archived",
        resource_type="assignment",
        resource_id=detail.id,
        action="archive_assignment",
        metadata={"status": detail.status.value},
    )
    return detail


@router.put(
    "/teach/assignments/{assignment_id}/problems",
    response_model=TeachAssignmentDetailResponse,
)
def put_teach_assignment_problems(
    assignment_id: int,
    payload: AssignmentProblemsPutRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = replace_assignment_problems(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        problem_ids=payload.problem_ids,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.problems_updated",
        resource_type="assignment",
        resource_id=detail.id,
        action="replace_assignment_problems",
        metadata={"problem_ids": list(payload.problem_ids)},
    )
    return detail


@router.put(
    "/teach/assignments/{assignment_id}/targets",
    response_model=TeachAssignmentDetailResponse,
)
def put_teach_assignment_targets(
    assignment_id: int,
    payload: AssignmentTargetsPutRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachAssignmentDetailResponse:
    detail = replace_assignment_targets(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        class_ids=payload.class_ids,
        student_ids=payload.student_ids,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="assignment.targets_updated",
        resource_type="assignment",
        resource_id=detail.id,
        action="replace_assignment_targets",
        metadata={
            "class_ids": list(payload.class_ids),
            "student_ids": list(payload.student_ids),
        },
    )
    return detail


@router.get(
    "/teach/assignments/{assignment_id}/matrix",
    response_model=AssignmentMatrixResponse,
)
def get_teach_assignment_matrix(
    assignment_id: int,
    class_id: int | None = Query(default=None, ge=1),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> AssignmentMatrixResponse:
    return get_assignment_matrix(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        class_id=class_id,
    )


@router.get("/teach/assignments/{assignment_id}/matrix/export.csv")
def export_teach_assignment_matrix_csv(
    assignment_id: int,
    class_id: int | None = Query(default=None, ge=1),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    resolved_id, stream = build_assignment_matrix_csv_stream(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        class_id=class_id,
    )
    return StreamingResponse(
        stream,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="assignment-{resolved_id}-matrix.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/teach/assignments/{assignment_id}/students/{student_id}/problems/{problem_id}/submissions",
    response_model=AssignmentCellSubmissionsResponse,
)
def get_teach_assignment_cell_submissions(
    assignment_id: int,
    student_id: int,
    problem_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> AssignmentCellSubmissionsResponse:
    return get_assignment_cell_submissions(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        student_id=student_id,
        problem_id=problem_id,
        now_utc=now_utc,
    )


@router.get("/assignments", response_model=StudentAssignmentListResponse)
def get_student_assignments(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> StudentAssignmentListResponse:
    return list_student_assignments(db, ctx=ctx, now_utc=now_utc)


@router.get("/assignments/{assignment_id}", response_model=StudentAssignmentDetailResponse)
def get_student_assignment(
    assignment_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> StudentAssignmentDetailResponse:
    return get_student_assignment_detail(
        db,
        ctx=ctx,
        assignment_id=assignment_id,
        now_utc=now_utc,
    )
