from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.core.redis_clients import RedisClients
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_super_admin_org_write,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.problems.service import get_editable_problem_or_404
from app.modules.translation.schemas import TranslationStatusResponse
from app.modules.translation.service import (
    get_translation_status,
    trigger_problem_translation,
)

router = APIRouter(tags=["translation"])


@router.get(
    "/api/v1/teach/problems/{id_or_code}/translate/status",
    response_model=TranslationStatusResponse,
)
def get_teach_problem_translation_status(
    id_or_code: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TranslationStatusResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    settings: Settings = request.app.state.settings
    redis_clients: RedisClients = request.app.state.redis_clients
    return get_translation_status(
        db,
        problem=problem,
        redis_cache=redis_clients.cache,
        settings=settings,
    )


@router.post(
    "/api/v1/teach/problems/{id_or_code}/translate",
    response_model=TranslationStatusResponse,
    status_code=202,
)
def trigger_teach_problem_translation(
    id_or_code: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TranslationStatusResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    settings: Settings = request.app.state.settings
    redis_clients: RedisClients = request.app.state.redis_clients
    status = trigger_problem_translation(
        db,
        problem=problem,
        ctx=scoped.auth,
        redis_clients=redis_clients,
        settings=settings,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="problem",
        resource_id=problem.problem_code,
        action="trigger_translation",
        metadata={"job_id": status.job_id, "source_lang": status.source_lang},
    )
    return status


@router.get(
    "/api/v1/admin/problems/{id_or_code}/translate/status",
    response_model=TranslationStatusResponse,
)
def get_admin_problem_translation_status(
    id_or_code: str,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TranslationStatusResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    settings: Settings = request.app.state.settings
    redis_clients: RedisClients = request.app.state.redis_clients
    return get_translation_status(
        db,
        problem=problem,
        redis_cache=redis_clients.cache,
        settings=settings,
    )


@router.post(
    "/api/v1/admin/problems/{id_or_code}/translate",
    response_model=TranslationStatusResponse,
    status_code=202,
)
def trigger_admin_problem_translation(
    id_or_code: str,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TranslationStatusResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    settings: Settings = request.app.state.settings
    redis_clients: RedisClients = request.app.state.redis_clients
    status = trigger_problem_translation(
        db,
        problem=problem,
        ctx=ctx,
        redis_clients=redis_clients,
        settings=settings,
    )
    if problem.origin_org_id is not None:
        audit_recorder.record(
            AuditEvent(
                event_type="super_admin.org_write",
                actor_user_id=ctx.actor_user.id,
                actor_username=ctx.actor_user.username,
                actor_role=ctx.actor_user.role.value,
                target_org_id=problem.origin_org_id,
                resource_type="problem",
                resource_id=problem.problem_code,
                metadata={
                    "action": "trigger_translation",
                    "job_id": status.job_id,
                    "source_lang": status.source_lang,
                },
            )
        )
    return status
