from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.db import get_db
from app.models.org_user import Organization, User
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.sessions import (
    delete_session,
    get_session,
    refresh_session_ttl,
    revoke_all_user_sessions,
)
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)

ACTING_ORG_HEADER = "X-Acting-Org-Id"

PASSWORD_CHANGE_ALLOWLIST_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
        "/api/v1/auth/change-password",
        "/api/v1/import/problems",
        "/healthz",
        "/readyz",
        "/api/v1/healthz",
        "/api/v1/readyz",
    }
)


def should_set_secure_cookie(request: Request, settings: Settings) -> bool:
    if settings.cookie_secure:
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if forwarded_proto == "https":
        return True
    return request.scope.get("scheme") == "https" or request.url.scheme == "https"


def set_session_cookie(
    response: Response,
    request: Request,
    settings: Settings,
    session_id: str,
) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_id,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=should_set_secure_cookie(request, settings),
        path="/",
    )


def clear_session_cookie(response: Response, request: Request, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=should_set_secure_cookie(request, settings),
    )


def build_session_cookie_header(
    request: Request,
    settings: Settings,
    session_id: str,
) -> str:
    carrier = Response()
    set_session_cookie(carrier, request, settings, session_id)
    return carrier.headers["set-cookie"]


class SessionCookieRefreshMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        app = scope.get("app")
        state = getattr(app, "state", None)
        settings: Settings | None = getattr(state, "settings", None)
        if settings is None:
            await self.app(scope, receive, send)
            return

        cookie_prefix = f"{settings.session_cookie_name}=".lower()

        async def send_with_refreshed_cookie(message: Message) -> None:
            if message["type"] == "http.response.start":
                req_state = scope.get("state")
                refreshed_sid = (
                    req_state.get("refreshed_session_id")
                    if isinstance(req_state, dict)
                    else None
                )
                status_code = int(message.get("status", 500))
                if isinstance(refreshed_sid, str) and refreshed_sid and status_code < 400:
                    headers = MutableHeaders(scope=message)
                    already_set = any(
                        hdr.lstrip().lower().startswith(cookie_prefix)
                        for hdr in headers.getlist("set-cookie")
                    )
                    if not already_set:
                        headers.append(
                            "set-cookie",
                            build_session_cookie_header(
                                Request(scope), settings, refreshed_sid
                            ),
                        )
            await send(message)

        await self.app(scope, receive, send_with_refreshed_cookie)


def parse_acting_org_header(raw_value: str | None) -> int | None:
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    if not stripped:
        return None
    if not stripped.isdigit():
        raise ApiError(400, "INVALID_ACTING_ORG_ID", "X-Acting-Org-Id must be a positive integer")
    parsed = int(stripped)
    if parsed <= 0:
        raise ApiError(400, "INVALID_ACTING_ORG_ID", "X-Acting-Org-Id must be a positive integer")
    return parsed


def _to_acting_org(org: Organization) -> ActingOrg:
    return ActingOrg(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=OrgStatus(org.status),
    )


def _to_actor_user(user: User, org_name: str | None) -> ActorUser:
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


class MustChangePasswordMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "").upper()
        path = scope.get("path", "")
        if method == "OPTIONS" or path in PASSWORD_CHANGE_ALLOWLIST_PATHS:
            await self.app(scope, receive, send)
            return

        app = scope.get("app")
        state = getattr(app, "state", None)
        settings: Settings | None = getattr(state, "settings", None)
        redis_clients = getattr(state, "redis_clients", None)
        session_factory = getattr(state, "session_factory", None)

        if settings is None or redis_clients is None or session_factory is None:
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        session_id = request.cookies.get(settings.session_cookie_name)
        if session_id:
            session_rec = get_session(redis_clients.cache, session_id)
            if session_rec is not None:
                with session_factory() as db:
                    row = db.execute(
                        select(User.status, User.must_change_password).where(
                            User.id == session_rec.user_id
                        )
                    ).one_or_none()
                if row is not None and row[0] == UserStatus.ACTIVE and bool(row[1]):
                    response = JSONResponse(
                        status_code=403,
                        content={
                            "detail": "Password change required before accessing this resource",
                            "code": "MUST_CHANGE_PASSWORD",
                        },
                    )
                    await response(scope, receive, send)
                    return

        await self.app(scope, receive, send)


def resolve_auth_context(
    request: Request,
    db: Session,
    *,
    enforce_password_changed: bool = True,
    allow_invalid_acting_org: bool = False,
) -> AuthContext:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache

    session_id = request.cookies.get(settings.session_cookie_name)
    if not session_id:
        raise ApiError(401, "UNAUTHENTICATED", "Authentication required")

    session_rec = get_session(redis_cache, session_id)
    if session_rec is None:
        raise ApiError(401, "UNAUTHENTICATED", "Session expired or invalid")

    user = db.get(User, session_rec.user_id)
    if user is None:
        delete_session(redis_cache, session_id, user_id=session_rec.user_id)
        raise ApiError(401, "UNAUTHENTICATED", "Authentication required")

    if user.status != UserStatus.ACTIVE:
        revoke_all_user_sessions(redis_cache, user.id)
        raise ApiError(401, "UNAUTHENTICATED", "Account is disabled")

    user_org: Organization | None = None
    if user.org_id is not None:
        user_org = db.get(Organization, user.org_id)
        if user_org is None or user_org.status != OrgStatus.ACTIVE:
            raise ApiError(401, "ORG_INACTIVE", "Organization is not active")

    refreshed = refresh_session_ttl(redis_cache, session_rec, settings.session_ttl_seconds)
    if refreshed is None:
        raise ApiError(401, "UNAUTHENTICATED", "Session expired or invalid")
    request.state.refreshed_session_id = refreshed.session_id

    actor = _to_actor_user(user, user_org.name if user_org is not None else None)
    if enforce_password_changed and actor.must_change_password:
        raise ApiError(
            403,
            "MUST_CHANGE_PASSWORD",
            "Password change required before accessing this resource",
        )

    raw_acting_header = request.headers.get(ACTING_ORG_HEADER)
    acting_org: ActingOrg | None = None
    effective_org_id: int | None
    is_acting_org = False

    if actor.role == Role.SUPER_ADMIN:
        effective_org_id = None
        if raw_acting_header is not None and raw_acting_header.strip():
            try:
                parsed_org_id = parse_acting_org_header(raw_acting_header)
            except ApiError:
                if not allow_invalid_acting_org:
                    raise
                parsed_org_id = None
            if parsed_org_id is not None:
                target_org = db.get(Organization, parsed_org_id)
                if target_org is None:
                    if not allow_invalid_acting_org:
                        raise ApiError(
                            400,
                            "INVALID_ACTING_ORG_ID",
                            "Organization in X-Acting-Org-Id was not found",
                        )
                else:
                    acting_org = _to_acting_org(target_org)
                    effective_org_id = target_org.id
                    is_acting_org = True
    else:
        if raw_acting_header is not None and raw_acting_header.strip():
            try:
                parsed_org_id = parse_acting_org_header(raw_acting_header)
            except ApiError:
                raise ApiError(
                    403,
                    "ACTING_ORG_FORBIDDEN",
                    "Only Super Admin may use X-Acting-Org-Id",
                ) from None
            if parsed_org_id != actor.org_id:
                raise ApiError(
                    403,
                    "ACTING_ORG_FORBIDDEN",
                    "Only Super Admin may use X-Acting-Org-Id",
                )
        effective_org_id = actor.org_id

    return AuthContext(
        actor_user=actor,
        effective_org_id=effective_org_id,
        is_acting_org=is_acting_org,
        session_id=session_id,
        acting_org=acting_org,
    )


def get_session_auth_context(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    return resolve_auth_context(
        request,
        db,
        enforce_password_changed=False,
        allow_invalid_acting_org=True,
    )


def get_auth_context(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    return resolve_auth_context(
        request,
        db,
        enforce_password_changed=True,
        allow_invalid_acting_org=False,
    )


def get_platform_auth_context(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    return resolve_auth_context(
        request,
        db,
        enforce_password_changed=True,
        allow_invalid_acting_org=True,
    )


def require_min_role(min_role: Role) -> Callable[..., AuthContext]:
    def _dependency(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if not ctx.has_role_at_least(min_role):
            raise ApiError(403, "FORBIDDEN", "Insufficient permissions for this resource")
        return ctx

    return _dependency


def require_super_admin(
    ctx: AuthContext = Depends(get_platform_auth_context),
) -> AuthContext:
    if ctx.actor_user.role != Role.SUPER_ADMIN:
        raise ApiError(403, "FORBIDDEN", "Super Admin role required")
    return ctx


def require_org_scope(min_role: Role) -> Callable[..., OrgScopedAuthContext]:
    def _dependency(
        ctx: AuthContext = Depends(get_auth_context),
        db: Session = Depends(get_db),
    ) -> OrgScopedAuthContext:
        if not ctx.has_role_at_least(min_role):
            raise ApiError(403, "FORBIDDEN", "Insufficient permissions for this resource")

        if ctx.is_super_admin:
            if ctx.acting_org is None:
                raise ApiError(
                    400,
                    "ACTING_ORG_REQUIRED",
                    "Super Admin must pass X-Acting-Org-Id header for organization-scoped endpoints",
                )
            return OrgScopedAuthContext(auth=ctx, org=ctx.acting_org)

        if ctx.effective_org_id is None:
            raise ApiError(403, "FORBIDDEN", "User has no organization scope")
        org = db.get(Organization, ctx.effective_org_id)
        if org is None or org.status != OrgStatus.ACTIVE:
            raise ApiError(401, "ORG_INACTIVE", "Organization is not active")
        return OrgScopedAuthContext(auth=ctx, org=_to_acting_org(org))

    return _dependency


def assert_same_org_or_404(resource_org_id: int | None, effective_org_id: int) -> None:
    if resource_org_id is None or resource_org_id != effective_org_id:
        raise ApiError(404, "NOT_FOUND", "Resource not found")


def get_audit_recorder(request: Request) -> AuditRecorder:
    return request.app.state.audit_recorder


def record_super_admin_org_write(
    audit_recorder: AuditRecorder,
    scoped: OrgScopedAuthContext,
    *,
    resource_type: str,
    resource_id: str | int,
    action: str,
    metadata: dict[str, object] | None = None,
) -> None:
    if not scoped.is_acting_org:
        return
    audit_recorder.record(
        AuditEvent(
            event_type="super_admin.org_write",
            actor_user_id=scoped.actor_user.id,
            actor_username=scoped.actor_user.username,
            actor_role=scoped.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type=resource_type,
            resource_id=str(resource_id),
            metadata={"action": action, **(metadata or {})},
        )
    )


def record_org_audit(
    audit_recorder: AuditRecorder,
    scoped: OrgScopedAuthContext,
    *,
    native_event_type: str,
    resource_type: str,
    resource_id: str | int,
    action: str,
    metadata: dict[str, object] | None = None,
) -> None:
    if scoped.is_acting_org:
        record_super_admin_org_write(
            audit_recorder,
            scoped,
            resource_type=resource_type,
            resource_id=resource_id,
            action=action,
            metadata=metadata,
        )
        return
    audit_recorder.record(
        AuditEvent(
            event_type=native_event_type,
            actor_user_id=scoped.actor_user.id,
            actor_username=scoped.actor_user.username,
            actor_role=scoped.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type=resource_type,
            resource_id=str(resource_id),
            metadata=dict(metadata or {}),
        )
    )
