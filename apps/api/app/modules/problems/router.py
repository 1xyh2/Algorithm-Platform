from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.db import get_db
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    record_org_audit,
    require_min_role,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.problems.schemas import (
    ProblemCreateRequest,
    ProblemDetailResponse,
    ProblemDifficulty,
    ProblemListResponse,
    ProblemStatus,
    ProblemUpdateRequest,
    ProblemVisibility,
    SourcePlatform,
)
from app.modules.problems.service import (
    archive_problem,
    create_or_update_problem,
    get_editable_problem_or_404,
    get_user_problem_status,
    get_visible_problem_or_404,
    list_problems,
    problem_to_detail,
    publish_problem,
    restore_problem,
)
from app.modules.translation.store import clear_warning_draft_status

router = APIRouter(tags=["problems"])


def _maybe_clear_warning_draft(
    request: Request,
    problem_id: int,
    payload: ProblemUpdateRequest,
) -> None:
    if not payload.statements:
        return
    if not any(stmt.lang.lower() in ("zh", "zh-cn") for stmt in payload.statements):
        return
    redis_clients = getattr(request.app.state, "redis_clients", None)
    if redis_clients is not None:
        clear_warning_draft_status(redis_clients.cache, problem_id)


def _parse_tag_ids(raw_tag_ids: list[str] | None) -> list[int]:
    if not raw_tag_ids:
        return []
    parsed: list[int] = []
    for entry in raw_tag_ids:
        for token in entry.split(","):
            trimmed = token.strip()
            if not trimmed:
                continue
            if not trimmed.isdigit() or int(trimmed) <= 0:
                raise ApiError(422, "INVALID_TOPIC_TAG", "tag_ids must contain positive integers")
            parsed.append(int(trimmed))
    return parsed


@router.get("/api/v1/problems", response_model=ProblemListResponse)
def get_problems(
    scope: Literal["browse", "manage"] = Query(default="browse"),
    q: str | None = Query(default=None, max_length=200),
    difficulty: ProblemDifficulty | None = Query(default=None),
    tag_ids: list[str] | None = Query(default=None),
    contest_series: str | None = Query(default=None, max_length=64),
    contest_year: int | None = Query(default=None, ge=1970, le=2100),
    source_platform: SourcePlatform | None = Query(default=None),
    status: ProblemStatus | None = Query(default=None),
    visibility: ProblemVisibility | None = Query(default=None),
    missing_test_data: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProblemListResponse:
    return list_problems(
        db,
        ctx=ctx,
        mode=scope,
        q=q,
        difficulty=difficulty,
        tag_ids=_parse_tag_ids(tag_ids),
        contest_series=contest_series,
        contest_year=contest_year,
        source_platform=source_platform,
        status=status,
        visibility=visibility,
        missing_test_data=missing_test_data,
        page=page,
        page_size=page_size,
    )


@router.post("/api/v1/problems", response_model=ProblemDetailResponse, status_code=201)
def create_problem_direct(
    payload: ProblemCreateRequest,
    ctx: AuthContext = Depends(require_min_role(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemDetailResponse:
    try:
        problem = create_or_update_problem(
            db,
            ctx=ctx,
            payload=payload,
            origin_org_id=None if payload.visibility == "platform_public" else ctx.effective_org_id,
            commit=False,
        )
        is_cross_org_super_admin = ctx.is_super_admin and problem.origin_org_id is not None
        audit_event = AuditEvent(
            event_type="super_admin.org_write" if is_cross_org_super_admin else "problem.created",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="problem",
            resource_id=problem.problem_code,
            metadata={
                "action": "create_problem",
                "visibility": problem.visibility,
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
        detail = problem_to_detail(problem)
        db.commit()
    except Exception:
        db.rollback()
        raise
    emit_post_commit_audit(audit_recorder, audit_event)
    return detail


@router.get("/api/v1/problems/{id_or_code}", response_model=ProblemDetailResponse)
def get_problem_detail(
    id_or_code: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ProblemDetailResponse:
    problem = get_visible_problem_or_404(db, ctx, id_or_code)
    user_status = get_user_problem_status(
        db,
        user_id=ctx.actor_user.id,
        problem_id=problem.id,
    )
    return problem_to_detail(problem, user_status=user_status)


@router.patch("/api/v1/problems/{id_or_code}", response_model=ProblemDetailResponse)
def update_problem_direct(
    id_or_code: str,
    payload: ProblemUpdateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_min_role(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    try:
        updated = create_or_update_problem(
            db,
            ctx=ctx,
            payload=payload,
            problem=problem,
            commit=False,
            testcases_dir=request.app.state.settings.testcases_dir,
            now_utc=now_utc,
        )
        is_cross_org_super_admin = ctx.is_super_admin and updated.origin_org_id is not None
        audit_event = AuditEvent(
            event_type="super_admin.org_write" if is_cross_org_super_admin else "problem.updated",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=updated.origin_org_id,
            resource_type="problem",
            resource_id=updated.problem_code,
            metadata={
                "action": "update_problem",
                "visibility": updated.visibility,
                "status": updated.status,
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
        updated_id = updated.id
        detail = problem_to_detail(updated)
        db.commit()
    except Exception:
        db.rollback()
        raise
    _maybe_clear_warning_draft(request, updated_id, payload)
    emit_post_commit_audit(audit_recorder, audit_event)
    return detail


@router.get("/api/v1/teach/problems", response_model=ProblemListResponse)
def list_teach_problems(
    q: str | None = Query(default=None, max_length=200),
    difficulty: ProblemDifficulty | None = Query(default=None),
    tag_ids: list[str] | None = Query(default=None),
    contest_series: str | None = Query(default=None, max_length=64),
    contest_year: int | None = Query(default=None, ge=1970, le=2100),
    source_platform: SourcePlatform | None = Query(default=None),
    status: ProblemStatus | None = Query(default=None),
    visibility: ProblemVisibility | None = Query(default=None),
    missing_test_data: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ProblemListResponse:
    return list_problems(
        db,
        ctx=scoped.auth,
        mode="teach",
        scoped_org_id=scoped.org_id,
        q=q,
        difficulty=difficulty,
        tag_ids=_parse_tag_ids(tag_ids),
        contest_series=contest_series,
        contest_year=contest_year,
        source_platform=source_platform,
        status=status,
        visibility=visibility,
        missing_test_data=missing_test_data,
        page=page,
        page_size=page_size,
    )


@router.post("/api/v1/teach/problems", response_model=ProblemDetailResponse, status_code=201)
def create_teach_problem(
    payload: ProblemCreateRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemDetailResponse:
    if payload.visibility == "platform_public":
        if not scoped.auth.is_super_admin:
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only Super Admin may create platform_public problems",
            )
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            "Use /api/v1/admin/problems to create platform_public problems",
        )
    problem = create_or_update_problem(
        db,
        ctx=scoped.auth,
        payload=payload,
        origin_org_id=scoped.org_id,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="problem.created",
        resource_type="problem",
        resource_id=problem.problem_code,
        action="create_problem",
        metadata={"visibility": problem.visibility},
    )
    return problem_to_detail(problem)


@router.get("/api/v1/teach/problems/{id_or_code}", response_model=ProblemDetailResponse)
def get_teach_problem(
    id_or_code: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    return problem_to_detail(problem)


@router.patch("/api/v1/teach/problems/{id_or_code}", response_model=ProblemDetailResponse)
def update_teach_problem(
    id_or_code: str,
    payload: ProblemUpdateRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    if payload.visibility == "platform_public" and not scoped.auth.is_super_admin:
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Super Admin may set visibility to platform_public",
        )
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    updated = create_or_update_problem(
        db,
        ctx=scoped.auth,
        payload=payload,
        problem=problem,
        origin_org_id=scoped.org_id,
        testcases_dir=request.app.state.settings.testcases_dir,
        now_utc=now_utc,
    )
    _maybe_clear_warning_draft(request, updated.id, payload)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="problem.updated",
        resource_type="problem",
        resource_id=updated.problem_code,
        action="update_problem",
    )
    return problem_to_detail(updated)


@router.post("/api/v1/teach/problems/{id_or_code}/archive", response_model=ProblemDetailResponse)
def archive_teach_problem(
    id_or_code: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    updated = archive_problem(db, problem, now_utc=now_utc)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="problem.archived",
        resource_type="problem",
        resource_id=updated.problem_code,
        action="archive_problem",
    )
    return problem_to_detail(updated)


@router.post("/api/v1/teach/problems/{id_or_code}/restore", response_model=ProblemDetailResponse)
def restore_teach_problem(
    id_or_code: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    updated = restore_problem(db, problem, now_utc=now_utc)
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="problem.restored",
        resource_type="problem",
        resource_id=updated.problem_code,
        action="restore_problem",
    )
    return problem_to_detail(updated)


@router.post("/api/v1/teach/problems/{id_or_code}/publish", response_model=ProblemDetailResponse)
def publish_teach_problem(
    id_or_code: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    updated = publish_problem(
        db,
        problem,
        testcases_dir=request.app.state.settings.testcases_dir,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="problem.published",
        resource_type="problem",
        resource_id=updated.problem_code,
        action="publish_problem",
    )
    return problem_to_detail(updated)


@router.get("/api/v1/admin/problems", response_model=ProblemListResponse)
def list_admin_problems(
    q: str | None = Query(default=None, max_length=200),
    difficulty: ProblemDifficulty | None = Query(default=None),
    tag_ids: list[str] | None = Query(default=None),
    contest_series: str | None = Query(default=None, max_length=64),
    contest_year: int | None = Query(default=None, ge=1970, le=2100),
    source_platform: SourcePlatform | None = Query(default=None),
    status: ProblemStatus | None = Query(default=None),
    visibility: ProblemVisibility | None = Query(default=None),
    missing_test_data: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ProblemListResponse:
    return list_problems(
        db,
        ctx=ctx,
        mode="admin",
        q=q,
        difficulty=difficulty,
        tag_ids=_parse_tag_ids(tag_ids),
        contest_series=contest_series,
        contest_year=contest_year,
        source_platform=source_platform,
        status=status,
        visibility=visibility,
        missing_test_data=missing_test_data,
        page=page,
        page_size=page_size,
    )


@router.post("/api/v1/admin/problems", response_model=ProblemDetailResponse, status_code=201)
def create_admin_problem(
    payload: ProblemCreateRequest,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemDetailResponse:
    origin_org = None if payload.visibility == "platform_public" else ctx.effective_org_id
    problem = create_or_update_problem(
        db,
        ctx=ctx,
        payload=payload,
        origin_org_id=origin_org,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="problem.created",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="problem",
            resource_id=problem.problem_code,
            metadata={"visibility": problem.visibility},
        )
    )
    return problem_to_detail(problem)


@router.get("/api/v1/admin/problems/{id_or_code}", response_model=ProblemDetailResponse)
def get_admin_problem(
    id_or_code: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    return problem_to_detail(problem)


@router.patch("/api/v1/admin/problems/{id_or_code}", response_model=ProblemDetailResponse)
def update_admin_problem(
    id_or_code: str,
    payload: ProblemUpdateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    updated = create_or_update_problem(
        db,
        ctx=ctx,
        payload=payload,
        problem=problem,
        testcases_dir=request.app.state.settings.testcases_dir,
        now_utc=now_utc,
    )
    _maybe_clear_warning_draft(request, updated.id, payload)
    audit_recorder.record(
        AuditEvent(
            event_type="problem.updated",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=updated.origin_org_id,
            resource_type="problem",
            resource_id=updated.problem_code,
            metadata={"visibility": updated.visibility, "status": updated.status},
        )
    )
    return problem_to_detail(updated)


@router.post("/api/v1/admin/problems/{id_or_code}/archive", response_model=ProblemDetailResponse)
def archive_admin_problem(
    id_or_code: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    updated = archive_problem(db, problem, now_utc=now_utc)
    audit_recorder.record(
        AuditEvent(
            event_type="problem.archived",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=updated.origin_org_id,
            resource_type="problem",
            resource_id=updated.problem_code,
            metadata={"visibility": updated.visibility},
        )
    )
    return problem_to_detail(updated)


@router.post("/api/v1/admin/problems/{id_or_code}/restore", response_model=ProblemDetailResponse)
def restore_admin_problem(
    id_or_code: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    updated = restore_problem(db, problem, now_utc=now_utc)
    audit_recorder.record(
        AuditEvent(
            event_type="problem.restored",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=updated.origin_org_id,
            resource_type="problem",
            resource_id=updated.problem_code,
            metadata={"visibility": updated.visibility},
        )
    )
    return problem_to_detail(updated)


@router.post("/api/v1/admin/problems/{id_or_code}/publish", response_model=ProblemDetailResponse)
def publish_admin_problem(
    id_or_code: str,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ProblemDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    updated = publish_problem(
        db,
        problem,
        testcases_dir=request.app.state.settings.testcases_dir,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="problem.published",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=updated.origin_org_id,
            resource_type="problem",
            resource_id=updated.problem_code,
            metadata={"visibility": updated.visibility},
        )
    )
    return problem_to_detail(updated)
