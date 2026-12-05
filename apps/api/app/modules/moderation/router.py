from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.community import MODERATION_ACTIONS, MODERATION_TARGET_TYPES
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import require_org_scope
from app.modules.auth.types import OrgScopedAuthContext, Role
from app.modules.moderation.schemas import ModerationLogItem, ModerationLogListResponse
from app.modules.moderation.service import list_moderation_logs

router = APIRouter(prefix="/api/v1/moderation", tags=["moderation"])


@router.get("/logs", response_model=ModerationLogListResponse)
def get_moderation_logs(
    target_type: str | None = Query(default=None),
    target_id: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None),
    actor_user_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ModerationLogListResponse:
    if actor_user_id is not None and not scoped.auth.has_role_at_least(Role.ORG_ADMIN):
        raise ApiError(403, "FORBIDDEN", "Only administrators may filter moderation logs by actor")
    if target_type is not None and target_type not in MODERATION_TARGET_TYPES:
        raise ApiError(422, "INVALID_TARGET_TYPE", "Unsupported moderation target_type")
    if action is not None and action not in MODERATION_ACTIONS:
        raise ApiError(422, "INVALID_MODERATION_ACTION", "Unsupported moderation action")

    rows, total = list_moderation_logs(
        db,
        org_id=scoped.org_id,
        target_type=target_type,
        target_id=target_id,
        action=action,
        actor_user_id=actor_user_id,
        page=page,
        page_size=page_size,
    )
    return ModerationLogListResponse(
        items=[
            ModerationLogItem(
                id=log.id,
                org_id=log.org_id,
                actor_user_id=log.actor_user_id,
                actor_username=actor.username if actor is not None else None,
                actor_display_name=actor.display_name if actor is not None else None,
                action=log.action,
                target_type=log.target_type,
                target_id=log.target_id,
                reason=log.reason,
                metadata=dict(log.metadata_json or {}),
                created_at=log.created_at,
            )
            for log, actor in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )
