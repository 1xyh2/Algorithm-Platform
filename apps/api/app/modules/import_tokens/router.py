from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_super_admin_org_write,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.import_tokens.auth import require_import_token_auth
from app.modules.import_tokens.schemas import (
    ImportApiTokenCreatedResponse,
    ImportApiTokenCreateRequest,
    ImportApiTokenListResponse,
    ImportApiTokenResponse,
)
from app.modules.import_tokens.service import (
    ImportTokenAuthContext,
    create_import_token,
    list_import_tokens,
    resolve_machine_import_visibility,
    revoke_import_token,
    token_to_created_response,
    token_to_response,
)
from app.modules.importer.router import (
    get_asset_storage,
    parse_import_request,
    resolve_on_conflict,
)
from app.modules.importer.schemas import ProblemImportReportResponse
from app.modules.importer.service import execute_problem_import
from app.modules.testcase_gen.service import make_auto_generate_tests_hook
from app.modules.translation.service import make_auto_translate_hook

router = APIRouter(tags=["import-tokens"])


@router.get("/api/v1/admin/import-tokens", response_model=ImportApiTokenListResponse)
def list_admin_import_tokens(
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ImportApiTokenListResponse:
    rows = list_import_tokens(db, org_id=None)
    return ImportApiTokenListResponse(items=[token_to_response(row) for row in rows])


@router.post(
    "/api/v1/admin/import-tokens",
    response_model=ImportApiTokenCreatedResponse,
    status_code=201,
)
def create_admin_import_token(
    payload: ImportApiTokenCreateRequest,
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ImportApiTokenCreatedResponse:
    settings: Settings = request.app.state.settings
    record, plaintext = create_import_token(
        db,
        org_id=None,
        created_by=ctx.actor_user.id,
        name=payload.name,
        default_visibility=payload.default_visibility,
        expires_at=payload.expires_at,
        secret_salt=settings.session_secret_salt.get_secret_value(),
    )
    response.headers["Cache-Control"] = "no-store"
    audit_recorder.record(
        AuditEvent(
            event_type="import_token.created",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=None,
            resource_type="import_api_token",
            resource_id=str(record.id),
            metadata={
                "name": record.name,
                "prefix": record.token_prefix,
                "scope": record.scope,
                "default_visibility": record.default_visibility,
                "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            },
        )
    )
    return token_to_created_response(
        record,
        plaintext,
        creator_username=ctx.actor_user.username,
    )


@router.delete("/api/v1/admin/import-tokens/{token_id}", response_model=ImportApiTokenResponse)
def revoke_admin_import_token(
    token_id: int,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ImportApiTokenResponse:
    record, newly_revoked = revoke_import_token(
        db,
        token_id=token_id,
        org_id=None,
        revoked_by=ctx.actor_user.id,
    )
    if newly_revoked:
        audit_recorder.record(
            AuditEvent(
                event_type="import_token.revoked",
                actor_user_id=ctx.actor_user.id,
                actor_username=ctx.actor_user.username,
                actor_role=ctx.actor_user.role.value,
                target_org_id=None,
                resource_type="import_api_token",
                resource_id=str(record.id),
                metadata={"name": record.name, "prefix": record.token_prefix},
            )
        )
    return token_to_response(record)


@router.get("/api/v1/org/import-tokens", response_model=ImportApiTokenListResponse)
def list_org_import_tokens(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> ImportApiTokenListResponse:
    rows = list_import_tokens(db, org_id=scoped.org_id)
    return ImportApiTokenListResponse(items=[token_to_response(row) for row in rows])


@router.post(
    "/api/v1/org/import-tokens",
    response_model=ImportApiTokenCreatedResponse,
    status_code=201,
)
def create_org_import_token(
    payload: ImportApiTokenCreateRequest,
    request: Request,
    response: Response,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ImportApiTokenCreatedResponse:
    settings: Settings = request.app.state.settings
    record, plaintext = create_import_token(
        db,
        org_id=scoped.org_id,
        created_by=scoped.actor_user.id,
        name=payload.name,
        default_visibility=payload.default_visibility,
        expires_at=payload.expires_at,
        secret_salt=settings.session_secret_salt.get_secret_value(),
    )
    response.headers["Cache-Control"] = "no-store"
    audit_recorder.record(
        AuditEvent(
            event_type="import_token.created",
            actor_user_id=scoped.actor_user.id,
            actor_username=scoped.actor_user.username,
            actor_role=scoped.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type="import_api_token",
            resource_id=str(record.id),
            metadata={
                "name": record.name,
                "prefix": record.token_prefix,
                "scope": record.scope,
                "default_visibility": record.default_visibility,
                "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            },
        )
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="import_api_token",
        resource_id=record.id,
        action="create_import_token",
        metadata={
            "name": record.name,
            "prefix": record.token_prefix,
            "default_visibility": record.default_visibility,
        },
    )
    return token_to_created_response(
        record,
        plaintext,
        creator_username=scoped.actor_user.username,
    )


@router.delete("/api/v1/org/import-tokens/{token_id}", response_model=ImportApiTokenResponse)
def revoke_org_import_token(
    token_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ImportApiTokenResponse:
    record, newly_revoked = revoke_import_token(
        db,
        token_id=token_id,
        org_id=scoped.org_id,
        revoked_by=scoped.actor_user.id,
    )
    if newly_revoked:
        audit_recorder.record(
            AuditEvent(
                event_type="import_token.revoked",
                actor_user_id=scoped.actor_user.id,
                actor_username=scoped.actor_user.username,
                actor_role=scoped.actor_user.role.value,
                target_org_id=scoped.org_id,
                resource_type="import_api_token",
                resource_id=str(record.id),
                metadata={"name": record.name, "prefix": record.token_prefix},
            )
        )
        record_super_admin_org_write(
            audit_recorder,
            scoped,
            resource_type="import_api_token",
            resource_id=record.id,
            action="revoke_import_token",
            metadata={"name": record.name, "prefix": record.token_prefix},
        )
    return token_to_response(record)


@router.post("/api/v1/import/problems", response_model=ProblemImportReportResponse)
async def import_problems_with_bearer_token(
    request: Request,
    token_ctx: ImportTokenAuthContext = Depends(require_import_token_auth),
    db: Session = Depends(get_db),
) -> ProblemImportReportResponse:
    parsed_req = await parse_import_request(request)
    on_conflict = resolve_on_conflict(
        parsed_req.on_conflict,
        parsed_req.package.envelope_on_conflict,
    )
    visibility = resolve_machine_import_visibility(token_ctx, parsed_req.visibility)

    settings: Settings = request.app.state.settings
    return execute_problem_import(
        db,
        ctx=token_ctx.auth_context,
        package=parsed_req.package,
        visibility=visibility,
        origin_org_id=token_ctx.org_id,
        on_conflict=on_conflict,
        asset_storage=get_asset_storage(request),
        testcases_dir=settings.testcases_dir,
        max_asset_bytes=settings.asset_max_bytes,
        require_org_id=token_ctx.org_id,
        request_auto_generate_tests=parsed_req.auto_generate_tests,
        request_auto_translate=parsed_req.auto_translate,
        request_statement_language=parsed_req.statement_language,
        on_auto_generate_tests=make_auto_generate_tests_hook(settings),
        on_auto_translate=make_auto_translate_hook(settings, request.app.state.redis_clients),
    )
