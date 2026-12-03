from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.org_user import Organization, User
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password, validate_password_policy
from app.modules.auth.rbac import (
    ACTING_ORG_HEADER,
    assert_same_org_or_404,
    get_audit_recorder,
    parse_acting_org_header,
    record_super_admin_org_write,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.schemas import (
    ActingOrgEnterRequest,
    ActingOrgEnterResponse,
    ActingOrgExitRequest,
    ActingOrgExitResponse,
    ActingOrgResponse,
    AdminContextResponse,
    MemberActionResponse,
    OrganizationSummaryResponse,
    OrgContextResponse,
    ResetPasswordRequest,
    TeachContextResponse,
    UserSummaryResponse,
)
from app.modules.auth.sessions import revoke_all_user_sessions
from app.modules.auth.types import (
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)

router = APIRouter(tags=["rbac-context"])


def _org_to_summary(org: Organization) -> OrganizationSummaryResponse:
    return OrganizationSummaryResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=OrgStatus(org.status),
        max_students=org.max_students,
        max_teachers=org.max_teachers,
        max_classes=org.max_classes,
        max_storage_bytes=org.max_storage_bytes,
        max_daily_judge_submissions=org.max_daily_judge_submissions,
        storage_used_bytes=org.storage_used_bytes,
    )


def _user_row_to_summary(user: User, org_name: str | None) -> UserSummaryResponse:
    return UserSummaryResponse(
        id=user.id,
        org_id=user.org_id,
        org_name=org_name,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=bool(user.must_change_password),
        avatar_url=user.avatar_url,
        preferred_language=user.preferred_language,
        bio=user.bio,
    )


@router.get("/api/v1/admin/organizations", response_model=list[OrganizationSummaryResponse])
def list_admin_organizations(
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[OrganizationSummaryResponse]:
    orgs = db.execute(select(Organization).order_by(Organization.id.asc())).scalars().all()
    return [_org_to_summary(org) for org in orgs]


@router.get("/api/v1/admin/context", response_model=AdminContextResponse)
def get_admin_context(
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> AdminContextResponse:
    org_count = int(db.execute(select(func.count(Organization.id))).scalar_one())
    user_count = int(db.execute(select(func.count(User.id))).scalar_one())
    return AdminContextResponse(
        actor_user_id=ctx.actor_user.id,
        organization_count=org_count,
        user_count=user_count,
        acting_org=(
            ActingOrgResponse.from_domain(ctx.acting_org)
            if ctx.acting_org is not None
            else None
        ),
    )


@router.post("/api/v1/admin/acting-org/enter", response_model=ActingOrgEnterResponse)
def enter_acting_org(
    payload: ActingOrgEnterRequest,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> ActingOrgEnterResponse:
    org = db.get(Organization, payload.org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")

    audit_recorder.record(
        AuditEvent(
            event_type="org_context.enter",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=org.id,
            resource_type="organization",
            resource_id=str(org.id),
            metadata={"org_slug": org.slug, "org_name": org.name},
        )
    )
    return ActingOrgEnterResponse(
        acting_org=ActingOrgResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        ),
        actor_user_id=ctx.actor_user.id,
    )


@router.post("/api/v1/admin/acting-org/exit", response_model=ActingOrgExitResponse)
def exit_acting_org(
    request: Request,
    payload: ActingOrgExitRequest | None = None,
    ctx: AuthContext = Depends(require_super_admin),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> ActingOrgExitResponse:
    exited_org_id = payload.org_id if payload is not None and payload.org_id is not None else None
    if exited_org_id is None:
        exited_org_id = parse_acting_org_header(request.headers.get(ACTING_ORG_HEADER))

    audit_recorder.record(
        AuditEvent(
            event_type="org_context.exit",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=exited_org_id,
            resource_type="organization" if exited_org_id is not None else None,
            resource_id=str(exited_org_id) if exited_org_id is not None else None,
            metadata={},
        )
    )
    return ActingOrgExitResponse(
        status="exited",
        actor_user_id=ctx.actor_user.id,
        exited_org_id=exited_org_id,
    )


@router.get("/api/v1/org/context", response_model=OrgContextResponse)
def get_org_context(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> OrgContextResponse:
    member_count = int(
        db.execute(
            select(func.count(User.id)).where(User.org_id == scoped.org_id)
        ).scalar_one()
    )
    return OrgContextResponse(
        organization=ActingOrgResponse.from_domain(scoped.org),
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        is_acting_org=scoped.is_acting_org,
        member_count=member_count,
    )


@router.get("/api/v1/org/members", response_model=list[UserSummaryResponse])
def list_org_members(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> list[UserSummaryResponse]:
    users = (
        db.execute(
            select(User)
            .where(User.org_id == scoped.org_id)
            .order_by(User.id.asc())
        )
        .scalars()
        .all()
    )
    return [_user_row_to_summary(u, scoped.org.name) for u in users]


@router.get("/api/v1/org/members/{user_id}", response_model=UserSummaryResponse)
def get_org_member(
    user_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> UserSummaryResponse:
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(target.org_id, scoped.org_id)
    return _user_row_to_summary(target, scoped.org.name)


@router.post("/api/v1/org/members/{user_id}/disable", response_model=MemberActionResponse)
def disable_org_member(
    user_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(target.org_id, scoped.org_id)

    if target.id == scoped.actor_user.id:
        raise ApiError(400, "CANNOT_DISABLE_SELF", "You cannot disable your own account")

    target.status = UserStatus.DISABLED.value
    db.commit()
    db.refresh(target)

    revoked = revoke_all_user_sessions(request.app.state.redis_clients.cache, target.id)
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="user",
        resource_id=target.id,
        action="disable_member",
        metadata={"target_username": target.username, "revoked_sessions": revoked},
    )
    return MemberActionResponse(
        user_id=target.id,
        status=UserStatus(target.status),
        must_change_password=bool(target.must_change_password),
        revoked_sessions=revoked,
    )


@router.post("/api/v1/org/members/{user_id}/reset-password", response_model=MemberActionResponse)
def reset_org_member_password(
    user_id: int,
    payload: ResetPasswordRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
) -> MemberActionResponse:
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(target.org_id, scoped.org_id)

    try:
        validate_password_policy(payload.new_password)
    except ValueError as exc:
        raise ApiError(400, "WEAK_PASSWORD", str(exc)) from None

    target.password_hash = hash_password(payload.new_password)
    target.must_change_password = True
    db.commit()
    db.refresh(target)

    revoked = revoke_all_user_sessions(request.app.state.redis_clients.cache, target.id)
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="user",
        resource_id=target.id,
        action="reset_member_password",
        metadata={"target_username": target.username, "revoked_sessions": revoked},
    )
    return MemberActionResponse(
        user_id=target.id,
        status=UserStatus(target.status),
        must_change_password=bool(target.must_change_password),
        revoked_sessions=revoked,
    )


@router.get("/api/v1/teach/context", response_model=TeachContextResponse)
def get_teach_context(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
) -> TeachContextResponse:
    return TeachContextResponse(
        organization=ActingOrgResponse.from_domain(scoped.org),
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        is_acting_org=scoped.is_acting_org,
    )
