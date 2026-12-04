from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_org_audit,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.org_exports.schemas import OrgExportListResponse, OrgExportResponse
from app.modules.org_exports.service import (
    create_org_export,
    export_to_response,
    get_org_export_or_404,
    list_org_exports,
    prepare_org_export_download,
)

router = APIRouter(tags=["org-exports"])


@router.post("/api/v1/org/exports", response_model=OrgExportResponse, status_code=201)
def create_scoped_org_export(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrgExportResponse:
    created, org = create_org_export(
        db,
        org_id=scoped.org_id,
        requested_by=scoped.actor_user.id,
        require_active_org=True,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org_export.created",
        resource_type="org_export",
        resource_id=created.public_id,
        action="create_org_export",
        metadata={"org_slug": org.slug, "public_id": created.public_id},
    )
    return created


@router.get("/api/v1/org/exports", response_model=OrgExportListResponse)
def list_scoped_org_exports(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> OrgExportListResponse:
    return list_org_exports(db, org_id=scoped.org_id)


@router.get("/api/v1/org/exports/{public_id}", response_model=OrgExportResponse)
def get_scoped_org_export(
    public_id: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> OrgExportResponse:
    export = get_org_export_or_404(db, org_id=scoped.org_id, public_id=public_id)
    return export_to_response(export)


@router.get("/api/v1/org/exports/{public_id}/download")
def download_scoped_org_export(
    public_id: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> FileResponse:
    settings: Settings = request.app.state.settings
    export, zip_path, org_slug = prepare_org_export_download(
        db,
        org_id=scoped.org_id,
        public_id=public_id,
        exports_dir=settings.exports_dir,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="org_export.downloaded",
        resource_type="org_export",
        resource_id=export.public_id,
        action="download_org_export",
        metadata={
            "org_slug": org_slug,
            "public_id": export.public_id,
            "size_bytes": export.size_bytes,
            "sha256": export.sha256,
        },
    )
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"org-export-{org_slug}-{export.public_id[:8]}.zip",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/api/v1/admin/organizations/{org_id}/exports",
    response_model=OrgExportResponse,
    status_code=201,
)
def create_admin_org_export(
    org_id: int,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrgExportResponse:
    created, org = create_org_export(
        db,
        org_id=org_id,
        requested_by=ctx.actor_user.id,
        require_active_org=False,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="org_export.created",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=org.id,
            resource_type="org_export",
            resource_id=created.public_id,
            metadata={
                "org_slug": org.slug,
                "org_status": org.status,
                "public_id": created.public_id,
            },
        )
    )
    return created


@router.get(
    "/api/v1/admin/organizations/{org_id}/exports",
    response_model=OrgExportListResponse,
)
def list_admin_org_exports(
    org_id: int,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> OrgExportListResponse:
    return list_org_exports(db, org_id=org_id)


@router.get(
    "/api/v1/admin/organizations/{org_id}/exports/{public_id}",
    response_model=OrgExportResponse,
)
def get_admin_org_export(
    org_id: int,
    public_id: str,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> OrgExportResponse:
    export = get_org_export_or_404(db, org_id=org_id, public_id=public_id)
    return export_to_response(export)


@router.get("/api/v1/admin/organizations/{org_id}/exports/{public_id}/download")
def download_admin_org_export(
    org_id: int,
    public_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> FileResponse:
    settings: Settings = request.app.state.settings
    export, zip_path, org_slug = prepare_org_export_download(
        db,
        org_id=org_id,
        public_id=public_id,
        exports_dir=settings.exports_dir,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="org_export.downloaded",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=org_id,
            resource_type="org_export",
            resource_id=export.public_id,
            metadata={
                "org_slug": org_slug,
                "public_id": export.public_id,
                "size_bytes": export.size_bytes,
                "sha256": export.sha256,
            },
        )
    )
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"org-export-{org_slug}-{export.public_id[:8]}.zip",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
