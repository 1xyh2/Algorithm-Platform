from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.org_user import Organization, User
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import get_audit_recorder, require_super_admin
from app.modules.auth.types import AuthContext, OrgStatus, Role, UserStatus
from app.modules.orgs.schemas import (
    CreateOrgAdminRequest,
    CreateOrganizationRequest,
    CreateOrganizationResponse,
    MemberActionResponse,
    OptionalResetPasswordRequest,
    OrganizationDetailResponse,
    OrganizationQuotasResponse,
    OrganizationStatusTransitionResponse,
    OrganizationSummaryResponse,
    PasswordResetReceiptResponse,
    ProvisionedUserResponse,
    UpdateOrganizationQuotasRequest,
    UpdateOrganizationRequest,
    UpdateOrganizationStatusRequest,
    UpdateUserRequest,
    UserSummaryResponse,
)
from app.modules.orgs.service import (
    apply_user_updates,
    build_single_credential_receipt,
    create_organization_with_initial_admin,
    create_user_in_org,
    org_to_detail_response,
    org_to_quotas_response,
    org_to_summary,
    reset_user_password_with_receipt,
    set_user_status,
    transition_organization_status,
    update_organization_quotas,
    user_to_summary,
)
from app.modules.orgs.validators import validate_org_name, validate_timezone
from app.modules.profiles.cache import invalidate_profile_analytics_cache_many

router = APIRouter(prefix="/api/v1/admin", tags=["admin-orgs"])


def _record_admin_audit(
    audit_recorder: AuditRecorder,
    ctx: AuthContext,
    *,
    event_type: str,
    target_org_id: int | None,
    resource_type: str,
    resource_id: int | str,
    metadata: dict[str, object] | None = None,
) -> None:
    audit_recorder.record(
        AuditEvent(
            event_type=event_type,
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=target_org_id,
            resource_type=resource_type,
            resource_id=str(resource_id),
            metadata=dict(metadata or {}),
        )
    )


def _get_org_admin_or_404(db: Session, user_id: int) -> tuple[User, Organization]:
    target = db.get(User, user_id)
    if target is None or target.role != Role.ORG_ADMIN.value or target.org_id is None:
        raise ApiError(404, "NOT_FOUND", "Org Admin account not found")
    org = db.get(Organization, target.org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    return target, org


@router.get("/organizations", response_model=list[OrganizationSummaryResponse])
def list_admin_organizations(
    include_archived: bool = Query(default=False),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[OrganizationSummaryResponse]:
    stmt = select(Organization).order_by(Organization.id.asc())
    if not include_archived:
        stmt = stmt.where(Organization.status != OrgStatus.ARCHIVED.value)
    orgs = db.execute(stmt).scalars().all()
    return [org_to_summary(org) for org in orgs]


@router.post(
    "/organizations",
    response_model=CreateOrganizationResponse,
    status_code=201,
)
def create_admin_organization(
    payload: CreateOrganizationRequest,
    response: Response,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> CreateOrganizationResponse:
    org, admin_user, temp_password = create_organization_with_initial_admin(
        db,
        name=payload.name,
        slug=payload.slug,
        timezone=payload.timezone,
        admin_username=payload.initial_admin.username,
        admin_display_name=payload.initial_admin.display_name,
        admin_initial_password=payload.initial_admin.initial_password,
    )
    response.headers["Cache-Control"] = "no-store"
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.organization_created",
        target_org_id=org.id,
        resource_type="organization",
        resource_id=org.id,
        metadata={
            "org_slug": org.slug,
            "timezone": org.timezone,
            "initial_admin_user_id": admin_user.id,
            "initial_admin_username": admin_user.username,
        },
    )
    return CreateOrganizationResponse(
        organization=org_to_summary(org),
        initial_admin=user_to_summary(admin_user, org.name),
        credential_receipt=build_single_credential_receipt(
            admin_user,
            temp_password,
            org_slug=org.slug,
        ),
    )


@router.get("/organizations/{org_id}", response_model=OrganizationDetailResponse)
def get_admin_organization(
    org_id: int,
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> OrganizationDetailResponse:
    org = db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    return org_to_detail_response(db, request.app.state.redis_clients.cache, org)


@router.post(
    "/organizations/{org_id}/status",
    response_model=OrganizationStatusTransitionResponse,
)
def update_admin_organization_status(
    org_id: int,
    payload: UpdateOrganizationStatusRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrganizationStatusTransitionResponse:
    result = transition_organization_status(
        db,
        request.app.state.redis_clients.cache,
        org_id=org_id,
        new_status=payload.status,
        reason=payload.reason,
    )
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="org.status_changed",
        target_org_id=org_id,
        resource_type="organization",
        resource_id=org_id,
        metadata={
            "org_slug": result.organization.slug,
            "previous_status": result.previous_status.value,
            "status": result.status.value,
            "reason": payload.reason,
            "revoked_sessions": result.revoked_sessions,
            "revoked_users": result.revoked_users,
            "cancelled_testcase_gen_jobs": result.cancelled_testcase_gen_jobs,
            "published_lifecycle_event": result.published_lifecycle_event,
        },
    )
    return result


@router.get(
    "/organizations/{org_id}/quotas",
    response_model=OrganizationQuotasResponse,
)
def get_admin_organization_quotas(
    org_id: int,
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> OrganizationQuotasResponse:
    org = db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    return org_to_quotas_response(db, request.app.state.redis_clients.cache, org)


@router.patch(
    "/organizations/{org_id}/quotas",
    response_model=OrganizationQuotasResponse,
)
def patch_admin_organization_quotas(
    org_id: int,
    payload: UpdateOrganizationQuotasRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrganizationQuotasResponse:
    quotas, previous, updated = update_organization_quotas(
        db,
        request.app.state.redis_clients.cache,
        org_id=org_id,
        payload=payload,
    )
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="org.quotas_updated",
        target_org_id=org_id,
        resource_type="organization",
        resource_id=org_id,
        metadata={
            "org_slug": quotas.org_slug,
            "previous": previous,
            "updated": updated,
        },
    )
    return quotas


@router.patch("/organizations/{org_id}", response_model=OrganizationSummaryResponse)
def update_admin_organization(
    org_id: int,
    payload: UpdateOrganizationRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> OrganizationSummaryResponse:
    org = db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")

    if payload.name is None and payload.timezone is None:
        raise ApiError(400, "EMPTY_UPDATE", "At least one field must be provided")

    try:
        if payload.name is not None:
            org.name = validate_org_name(payload.name)
        if payload.timezone is not None:
            org.timezone = validate_timezone(payload.timezone)
    except ValueError as exc:
        raise ApiError(400, "INVALID_ORGANIZATION_INPUT", str(exc)) from None

    db.commit()
    db.refresh(org)
    org_user_ids = (
        db.execute(select(User.id).where(User.org_id == org.id))
        .scalars()
        .all()
    )
    invalidate_profile_analytics_cache_many(request.app.state.redis_clients.cache, org_user_ids)
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.organization_updated",
        target_org_id=org.id,
        resource_type="organization",
        resource_id=org.id,
        metadata={"org_slug": org.slug, "org_name": org.name, "timezone": org.timezone},
    )
    return org_to_summary(org)


@router.get("/org-admins", response_model=list[UserSummaryResponse])
def list_admin_org_admins(
    org_id: int | None = Query(default=None, gt=0),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[UserSummaryResponse]:
    stmt = (
        select(User, Organization.name)
        .join(Organization, Organization.id == User.org_id)
        .where(User.role == Role.ORG_ADMIN.value)
        .order_by(User.id.asc())
    )
    if org_id is not None:
        stmt = stmt.where(User.org_id == org_id)
    rows = db.execute(stmt).all()
    return [user_to_summary(user, org_name) for user, org_name in rows]


@router.post("/org-admins", response_model=ProvisionedUserResponse, status_code=201)
def create_admin_org_admin(
    payload: CreateOrgAdminRequest,
    response: Response,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ProvisionedUserResponse:
    org = db.get(Organization, payload.org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")

    user, temp_password = create_user_in_org(
        db,
        org_id=org.id,
        role=Role.ORG_ADMIN,
        username=payload.username,
        display_name=payload.display_name,
        initial_password=payload.initial_password,
    )
    response.headers["Cache-Control"] = "no-store"
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.org_admin_created",
        target_org_id=org.id,
        resource_type="user",
        resource_id=user.id,
        metadata={"username": user.username, "org_slug": org.slug},
    )
    return ProvisionedUserResponse(
        user=user_to_summary(user, org.name),
        credential_receipt=build_single_credential_receipt(
            user,
            temp_password,
            org_slug=org.slug,
        ),
    )


@router.patch("/org-admins/{user_id}", response_model=UserSummaryResponse)
def update_admin_org_admin(
    user_id: int,
    payload: UpdateUserRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> UserSummaryResponse:
    target, org = _get_org_admin_or_404(db, user_id)
    updated = apply_user_updates(
        db,
        target,
        display_name=payload.display_name,
        preferred_language=payload.preferred_language,
        redis_cache=request.app.state.redis_clients.cache,
    )
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.org_admin_updated",
        target_org_id=org.id,
        resource_type="user",
        resource_id=updated.id,
        metadata={"username": updated.username},
    )
    return user_to_summary(updated, org.name)


@router.post(
    "/org-admins/{user_id}/reset-password",
    response_model=PasswordResetReceiptResponse,
)
def reset_admin_org_admin_password(
    user_id: int,
    request: Request,
    response: Response,
    payload: OptionalResetPasswordRequest | None = None,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> PasswordResetReceiptResponse:
    target, org = _get_org_admin_or_404(db, user_id)
    receipt = reset_user_password_with_receipt(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_password=payload.new_password if payload is not None else None,
        org_slug=org.slug,
    )
    response.headers["Cache-Control"] = "no-store"
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.org_admin_password_reset",
        target_org_id=org.id,
        resource_type="user",
        resource_id=target.id,
        metadata={
            "username": target.username,
            "revoked_sessions": receipt.revoked_sessions,
        },
    )
    return receipt


@router.post("/org-admins/{user_id}/disable", response_model=MemberActionResponse)
def disable_admin_org_admin(
    user_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target, org = _get_org_admin_or_404(db, user_id)
    updated, revoked = set_user_status(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_status=UserStatus.DISABLED,
    )
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.org_admin_disabled",
        target_org_id=org.id,
        resource_type="user",
        resource_id=updated.id,
        metadata={"username": updated.username, "revoked_sessions": revoked},
    )
    return MemberActionResponse(
        user_id=updated.id,
        status=UserStatus(updated.status),
        must_change_password=bool(updated.must_change_password),
        revoked_sessions=revoked,
    )


@router.post("/org-admins/{user_id}/enable", response_model=MemberActionResponse)
def enable_admin_org_admin(
    user_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target, org = _get_org_admin_or_404(db, user_id)
    updated, revoked = set_user_status(
        db,
        request.app.state.redis_clients.cache,
        target,
        new_status=UserStatus.ACTIVE,
    )
    _record_admin_audit(
        audit_recorder,
        ctx,
        event_type="admin.org_admin_enabled",
        target_org_id=org.id,
        resource_type="user",
        resource_id=updated.id,
        metadata={"username": updated.username},
    )
    return MemberActionResponse(
        user_id=updated.id,
        status=UserStatus(updated.status),
        must_change_password=bool(updated.must_change_password),
        revoked_sessions=revoked,
    )
