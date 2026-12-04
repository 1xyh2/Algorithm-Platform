from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import Settings
from app.core.db import get_db
from app.models.org_user import Organization, User
from app.modules.audit.context import extract_client_ip, get_audit_request_context
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import (
    hash_password,
    validate_password_policy,
    verify_dummy_password,
    verify_password,
)
from app.modules.auth.rbac import (
    clear_session_cookie,
    get_audit_recorder,
    get_session_auth_context,
    set_session_cookie,
)
from app.modules.auth.schemas import (
    ActingOrgResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    MeResponse,
    UserSummaryResponse,
)
from app.modules.auth.sessions import (
    create_session,
    delete_session,
    revoke_all_user_sessions,
)
from app.modules.auth.types import (
    ActorUser,
    AuthContext,
    OrgStatus,
    Role,
    UserStatus,
    role_home_path,
)
from app.modules.contests.exam import (
    handle_student_login_exam_handover,
    rotate_active_exam_session_id,
)
from app.modules.orgs.quotas import is_org_active_current_read

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _resolve_request_client_ip(request: Request, settings: Settings) -> str | None:
    req_ctx = get_audit_request_context()
    if req_ctx.ip_address:
        return req_ctx.ip_address
    peer_host = request.client.host if request.client is not None else None
    return extract_client_ip(
        peer_host,
        request.headers,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )


def _user_to_actor(user: User, org_name: str | None) -> ActorUser:
    return ActorUser(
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


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> LoginResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache

    username = payload.username.strip()
    user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None:
        verify_dummy_password(payload.password)
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid username or password")

    if not verify_password(payload.password, user.password_hash):
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid username or password")

    if user.status != UserStatus.ACTIVE:
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid username or password")

    org_name: str | None = None
    if user.org_id is not None:
        org = db.get(Organization, user.org_id)
        if org is None or org.status != OrgStatus.ACTIVE:
            raise ApiError(401, "ORG_INACTIVE", "Organization is not active")
        org_name = org.name

    client_ip = _resolve_request_client_ip(request, settings)
    session_rec = create_session(
        redis_cache,
        user.id,
        settings.session_ttl_seconds,
        ip_address=client_ip,
    )
    if user.org_id is not None:
        org_active = is_org_active_current_read(db, user.org_id)
        if hasattr(db, "rollback"):
            db.rollback()
        if not org_active:
            delete_session(redis_cache, session_rec.session_id, user_id=user.id)
            raise ApiError(401, "ORG_INACTIVE", "Organization is not active")

    if user.role == Role.STUDENT.value and user.org_id is not None:
        handle_student_login_exam_handover(
            db,
            redis_cache=redis_cache,
            user=user,
            new_session=session_rec,
            now_utc=now_utc,
            session_ttl_seconds=settings.session_ttl_seconds,
            audit_recorder=audit_recorder,
        )

    set_session_cookie(response, request, settings, session_rec.session_id)

    actor = _user_to_actor(user, org_name)
    return LoginResponse(
        user=UserSummaryResponse.from_actor(actor),
        home_path=role_home_path(actor.role),
    )


@router.post("/logout", response_model=LogoutResponse)
def logout(
    request: Request,
    response: Response,
) -> LogoutResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache
    session_id = request.cookies.get(settings.session_cookie_name)
    if session_id:
        delete_session(redis_cache, session_id)
    clear_session_cookie(response, request, settings)
    return LogoutResponse(status="logged_out")


@router.get("/me", response_model=MeResponse)
def me(ctx: AuthContext = Depends(get_session_auth_context)) -> MeResponse:
    return MeResponse(
        user=UserSummaryResponse.from_actor(ctx.actor_user),
        home_path=role_home_path(ctx.actor_user.role),
        effective_org_id=ctx.effective_org_id,
        is_acting_org=ctx.is_acting_org,
        acting_org=(
            ActingOrgResponse.from_domain(ctx.acting_org)
            if ctx.acting_org is not None
            else None
        ),
    )


@router.post("/change-password", response_model=ChangePasswordResponse)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(get_session_auth_context),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ChangePasswordResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache

    user = db.get(User, ctx.actor_user.id)
    if user is None or user.status != UserStatus.ACTIVE:
        raise ApiError(401, "UNAUTHENTICATED", "Authentication required")

    if not verify_password(payload.current_password, user.password_hash):
        raise ApiError(400, "INVALID_CURRENT_PASSWORD", "Current password is incorrect")

    if payload.new_password == payload.current_password:
        raise ApiError(
            400,
            "PASSWORD_UNCHANGED",
            "New password must differ from the current password",
        )

    try:
        validate_password_policy(payload.new_password)
    except ValueError as exc:
        raise ApiError(400, "WEAK_PASSWORD", str(exc)) from None

    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    db.commit()
    db.refresh(user)

    client_ip = _resolve_request_client_ip(request, settings)
    revoked = revoke_all_user_sessions(redis_cache, user.id)
    rotated = create_session(
        redis_cache,
        user.id,
        settings.session_ttl_seconds,
        ip_address=client_ip,
    )
    if user.role == Role.STUDENT.value:
        rotate_active_exam_session_id(
            db,
            user_id=user.id,
            old_session_id=ctx.session_id,
            new_session_id=rotated.session_id,
            new_ip=client_ip,
            now_utc=now_utc,
        )
    set_session_cookie(response, request, settings, rotated.session_id)

    audit_recorder.record(
        AuditEvent(
            event_type="auth.password_changed",
            actor_user_id=user.id,
            actor_username=user.username,
            actor_role=user.role,
            target_org_id=user.org_id,
            resource_type="user",
            resource_id=str(user.id),
            metadata={"revoked_sessions": revoked},
        )
    )

    org_name = ctx.actor_user.org_name
    updated_actor = _user_to_actor(user, org_name)
    return ChangePasswordResponse(
        status="password_changed",
        user=UserSummaryResponse.from_actor(updated_actor),
        home_path=role_home_path(updated_actor.role),
        revoked_sessions=revoked,
    )
