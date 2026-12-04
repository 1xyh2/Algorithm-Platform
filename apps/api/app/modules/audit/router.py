from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.audit.schemas import AuditLogListResponse
from app.modules.audit.service import (
    AuditLogFilters,
    query_audit_logs,
    render_audit_logs_csv_chunks,
)
from app.modules.auth.rbac import require_org_scope, require_super_admin
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role

router = APIRouter(tags=["audit-logs"])


@router.get("/api/v1/admin/audit-logs", response_model=AuditLogListResponse)
def list_admin_audit_logs(
    acting_org_id: int | None = Query(default=None, gt=0),
    actor_user_id: int | None = Query(default=None, gt=0),
    action: str | None = Query(default=None, max_length=64),
    target_type: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=128),
    from_ts: dt.datetime | None = Query(default=None, alias="from"),
    to_ts: dt.datetime | None = Query(default=None, alias="to"),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> AuditLogListResponse:
    return query_audit_logs(
        db,
        filters=AuditLogFilters(
            acting_org_id=acting_org_id,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            from_ts=from_ts,
            to_ts=to_ts,
        ),
        page=page,
        page_size=page_size,
    )


@router.get("/api/v1/admin/audit-logs/export.csv")
def export_admin_audit_logs_csv(
    acting_org_id: int | None = Query(default=None, gt=0),
    actor_user_id: int | None = Query(default=None, gt=0),
    action: str | None = Query(default=None, max_length=64),
    target_type: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=128),
    from_ts: dt.datetime | None = Query(default=None, alias="from"),
    to_ts: dt.datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=10000, ge=1, le=50000),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    filters = AuditLogFilters(
        acting_org_id=acting_org_id,
        actor_user_id=actor_user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        from_ts=from_ts,
        to_ts=to_ts,
    )
    chunks = list(render_audit_logs_csv_chunks(db, filters=filters, limit=limit))
    return StreamingResponse(
        iter(chunks),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit-logs.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/v1/org/audit-logs", response_model=AuditLogListResponse)
def list_org_audit_logs(
    actor_user_id: int | None = Query(default=None, gt=0),
    action: str | None = Query(default=None, max_length=64),
    target_type: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=128),
    from_ts: dt.datetime | None = Query(default=None, alias="from"),
    to_ts: dt.datetime | None = Query(default=None, alias="to"),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> AuditLogListResponse:
    return query_audit_logs(
        db,
        filters=AuditLogFilters(
            acting_org_id=scoped.org_id,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            from_ts=from_ts,
            to_ts=to_ts,
        ),
        page=page,
        page_size=page_size,
    )
