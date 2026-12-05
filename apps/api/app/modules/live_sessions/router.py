from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request, WebSocket, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_clock_now, get_now
from app.core.config import Settings
from app.core.db import get_db
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.live_session import LiveSession
from app.models.org_user import Organization, User
from app.modules.attendance.schemas import AttendanceSessionDetailResponse
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    ACTING_ORG_HEADER,
    get_audit_recorder,
    get_auth_context,
    parse_acting_org_header,
    record_super_admin_org_write,
    require_org_scope,
)
from app.modules.auth.sessions import get_session
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.contests.service import get_active_exam_lock_status
from app.modules.live_sessions.domain import (
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHENTICATED,
    RoleInSession,
    is_valid_ws_origin,
)
from app.modules.live_sessions.hub import SessionHub, WsConnection
from app.modules.live_sessions.schemas import (
    AttachLiveSessionAssetsRequest,
    AttachLiveSessionAssetsResponse,
    CreateLiveSessionRequest,
    CreateWhiteboardSnapshotRequest,
    LinkedAttendanceCreateInput,
    LiveCustomRunRequest,
    LiveCustomRunResponse,
    LiveSessionDetailResponse,
    LiveSessionSummaryResponse,
    WhiteboardSnapshotDetailResponse,
    WhiteboardSnapshotSummaryResponse,
)
from app.modules.live_sessions.service import (
    attach_assets_to_live_session_endpoint_service,
    create_linked_attendance_for_live_session,
    create_live_session,
    create_manual_whiteboard_snapshot,
    end_live_session_by_teacher,
    get_live_session_detail,
    get_whiteboard_snapshot_detail,
    list_active_live_sessions,
    list_class_whiteboard_snapshots,
    trigger_teacher_live_custom_run,
)

router = APIRouter(prefix="/api/v1", tags=["live-sessions"])


@dataclass(frozen=True)
class _WsHandshakeResult:
    ok: bool
    close_code: int = 1000
    close_reason: str = ""
    live_session_id: int = 0
    public_id: str = ""
    org_id: int = 0
    class_id: int = 0
    user_id: int = 0
    username: str = ""
    display_name: str = ""
    actor_role: Role = Role.STUDENT
    role_in_session: RoleInSession = RoleInSession.STUDENT
    session_meta: dict[str, Any] | None = None


def _resolve_ws_handshake_sync(
    *,
    session_factory: Any,
    redis_cache: Any,
    session_cookie: str | None,
    raw_acting_org: str | None,
    public_id: str,
    now_utc: dt.datetime,
) -> _WsHandshakeResult:
    if not session_cookie:
        return _WsHandshakeResult(
            ok=False,
            close_code=WS_CLOSE_UNAUTHENTICATED,
            close_reason="UNAUTHENTICATED",
        )
    session_rec = get_session(redis_cache, session_cookie)
    if session_rec is None:
        return _WsHandshakeResult(
            ok=False,
            close_code=WS_CLOSE_UNAUTHENTICATED,
            close_reason="UNAUTHENTICATED",
        )

    with session_factory() as db:
        user = db.get(User, session_rec.user_id)
        if user is None or user.status != UserStatus.ACTIVE.value:
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_UNAUTHENTICATED,
                close_reason="UNAUTHENTICATED",
            )
        if bool(user.must_change_password):
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_FORBIDDEN,
                close_reason="MUST_CHANGE_PASSWORD",
            )

        user_org: Organization | None = None
        if user.org_id is not None:
            user_org = db.get(Organization, user.org_id)
            if user_org is None or user_org.status != OrgStatus.ACTIVE.value:
                return _WsHandshakeResult(
                    ok=False,
                    close_code=WS_CLOSE_FORBIDDEN,
                    close_reason="ORG_INACTIVE",
                )

        role = Role(user.role)
        acting_org: ActingOrg | None = None
        effective_org_id: int | None
        is_acting_org = False

        if role == Role.SUPER_ADMIN:
            effective_org_id = None
            if raw_acting_org is not None and raw_acting_org.strip():
                try:
                    parsed_org_id = parse_acting_org_header(raw_acting_org)
                except ApiError:
                    return _WsHandshakeResult(
                        ok=False,
                        close_code=WS_CLOSE_FORBIDDEN,
                        close_reason="INVALID_ACTING_ORG_ID",
                    )
                if parsed_org_id is not None:
                    target_org = db.get(Organization, parsed_org_id)
                    if target_org is None:
                        return _WsHandshakeResult(
                            ok=False,
                            close_code=WS_CLOSE_NOT_FOUND,
                            close_reason="LIVE_SESSION_NOT_FOUND",
                        )
                    if target_org.status != OrgStatus.ACTIVE.value:
                        return _WsHandshakeResult(
                            ok=False,
                            close_code=WS_CLOSE_FORBIDDEN,
                            close_reason="ORG_INACTIVE",
                        )
                    acting_org = ActingOrg(
                        id=target_org.id,
                        name=target_org.name,
                        slug=target_org.slug,
                        timezone=target_org.timezone,
                        status=OrgStatus(target_org.status),
                    )
                    effective_org_id = target_org.id
                    is_acting_org = True
        else:
            if raw_acting_org is not None and raw_acting_org.strip():
                try:
                    parsed_org_id = parse_acting_org_header(raw_acting_org)
                except ApiError:
                    return _WsHandshakeResult(
                        ok=False,
                        close_code=WS_CLOSE_FORBIDDEN,
                        close_reason="ACTING_ORG_FORBIDDEN",
                    )
                if parsed_org_id != user.org_id:
                    return _WsHandshakeResult(
                        ok=False,
                        close_code=WS_CLOSE_FORBIDDEN,
                        close_reason="ACTING_ORG_FORBIDDEN",
                    )
            effective_org_id = user.org_id

        live_sess = db.execute(
            select(LiveSession).where(LiveSession.public_id == public_id.strip())
        ).scalar_one_or_none()
        if live_sess is None or live_sess.status != "active":
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_NOT_FOUND,
                close_reason="LIVE_SESSION_NOT_FOUND",
            )

        if role != Role.SUPER_ADMIN:
            if effective_org_id is None or live_sess.org_id != effective_org_id:
                return _WsHandshakeResult(
                    ok=False,
                    close_code=WS_CLOSE_NOT_FOUND,
                    close_reason="LIVE_SESSION_NOT_FOUND",
                )
        elif is_acting_org and live_sess.org_id != effective_org_id:
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_NOT_FOUND,
                close_reason="LIVE_SESSION_NOT_FOUND",
            )

        session_org = db.get(Organization, live_sess.org_id)
        if session_org is None or session_org.status != OrgStatus.ACTIVE.value:
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_FORBIDDEN,
                close_reason="ORG_INACTIVE",
            )

        cls = db.get(Classroom, live_sess.class_id)
        if cls is None:
            return _WsHandshakeResult(
                ok=False,
                close_code=WS_CLOSE_NOT_FOUND,
                close_reason="LIVE_SESSION_NOT_FOUND",
            )

        actor = ActorUser(
            id=user.id,
            org_id=user.org_id,
            org_name=user_org.name if user_org is not None else None,
            username=user.username,
            display_name=user.display_name,
            role=role,
            status=UserStatus(user.status),
            must_change_password=bool(user.must_change_password),
            avatar_url=user.avatar_url,
            preferred_language=user.preferred_language,
            bio=user.bio,
        )
        auth_ctx = AuthContext(
            actor_user=actor,
            effective_org_id=effective_org_id,
            is_acting_org=is_acting_org,
            session_id=session_cookie,
            acting_org=acting_org,
        )

        if role in (Role.SUPER_ADMIN, Role.ORG_ADMIN):
            role_in_session = RoleInSession.TEACHER
        elif role == Role.TEACHER:
            assigned = db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.class_id == live_sess.class_id,
                    ClassTeacher.teacher_id == user.id,
                    ClassTeacher.org_id == live_sess.org_id,
                )
            ).scalar_one_or_none()
            if assigned is None:
                return _WsHandshakeResult(
                    ok=False,
                    close_code=WS_CLOSE_FORBIDDEN,
                    close_reason="FORBIDDEN",
                )
            role_in_session = RoleInSession.TEACHER
        else:
            lock_status = get_active_exam_lock_status(db, ctx=auth_ctx, now_utc=now_utc)
            if lock_status.in_active_exam:
                return _WsHandshakeResult(
                    ok=False,
                    close_code=WS_CLOSE_FORBIDDEN,
                    close_reason="EXAM_MODE_ACTIVE",
                )
            enrolled = db.execute(
                select(ClassStudent.class_id).where(
                    ClassStudent.class_id == live_sess.class_id,
                    ClassStudent.student_id == user.id,
                    ClassStudent.org_id == live_sess.org_id,
                )
            ).scalar_one_or_none()
            if enrolled is None:
                return _WsHandshakeResult(
                    ok=False,
                    close_code=WS_CLOSE_FORBIDDEN,
                    close_reason="FORBIDDEN",
                )
            role_in_session = RoleInSession.STUDENT

        session_meta = {
            "id": live_sess.id,
            "public_id": live_sess.public_id,
            "org_id": live_sess.org_id,
            "class_id": live_sess.class_id,
            "class_name": cls.name,
            "title": live_sess.title,
            "status": live_sess.status,
            "started_at": live_sess.started_at.isoformat() + "Z",
        }
        return _WsHandshakeResult(
            ok=True,
            live_session_id=live_sess.id,
            public_id=live_sess.public_id,
            org_id=live_sess.org_id,
            class_id=live_sess.class_id,
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            actor_role=role,
            role_in_session=role_in_session,
            session_meta=session_meta,
        )


@router.post("/live-sessions", response_model=LiveSessionDetailResponse, status_code=201)
@router.post(
    "/live-sessions/",
    response_model=LiveSessionDetailResponse,
    status_code=201,
    include_in_schema=False,
)
def post_live_session(
    payload: CreateLiveSessionRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> LiveSessionDetailResponse:
    redis_clients = request.app.state.redis_clients
    detail = create_live_session(
        db,
        scoped=scoped,
        payload=payload,
        redis_cache=redis_clients.cache,
        redis_realtime=redis_clients.effective_realtime,
        now_utc=now_utc,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="live_session",
        resource_id=detail.public_id,
        action="create_live_session",
        metadata={
            "class_id": detail.class_id,
            "resumed_from_snapshot_id": detail.resumed_from_snapshot_id,
            "attendance_session_id": detail.attendance_session_id,
        },
    )
    return detail


@router.get("/live-sessions/active", response_model=list[LiveSessionSummaryResponse])
def get_active_live_sessions(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> list[LiveSessionSummaryResponse]:
    redis_clients = request.app.state.redis_clients
    return list_active_live_sessions(
        db,
        ctx=ctx,
        redis_realtime=redis_clients.effective_realtime,
        now_utc=now_utc,
    )


@router.get("/live-sessions/{public_id}", response_model=LiveSessionDetailResponse)
def get_live_session(
    public_id: str,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> LiveSessionDetailResponse:
    redis_clients = request.app.state.redis_clients
    return get_live_session_detail(
        db,
        ctx=ctx,
        public_id=public_id,
        redis_realtime=redis_clients.effective_realtime,
        now_utc=now_utc,
    )


@router.post("/live-sessions/{public_id}/end", response_model=LiveSessionDetailResponse)
def post_end_live_session(
    public_id: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> LiveSessionDetailResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    detail = end_live_session_by_teacher(
        db,
        scoped=scoped,
        public_id=public_id,
        redis_realtime=redis_clients.effective_realtime,
        retention_days=settings.whiteboard_snapshot_retention_days,
        now_utc=now_utc,
    )
    hub: SessionHub | None = getattr(request.app.state, "live_session_hub", None)
    if hub is not None:
        hub.close_session_local(detail.public_id, end_reason="manual", close_code=1000)
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="live_session",
        resource_id=detail.public_id,
        action="end_live_session",
        metadata={
            "class_id": detail.class_id,
            "already_ended": detail.already_ended,
            "auto_snapshot_id": detail.auto_snapshot_id,
        },
    )
    return detail


@router.post(
    "/live-sessions/{public_id}/attendance",
    response_model=AttendanceSessionDetailResponse,
    status_code=201,
)
def post_live_session_attendance(
    public_id: str,
    payload: LinkedAttendanceCreateInput,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> AttendanceSessionDetailResponse:
    detail = create_linked_attendance_for_live_session(
        db,
        scoped=scoped,
        public_id=public_id,
        payload=payload,
        redis_cache=request.app.state.redis_clients.cache,
        now_utc=now_utc,
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="attendance_session",
        resource_id=detail.id,
        action="create_live_linked_attendance_session",
        metadata={"live_session_public_id": public_id, "class_id": detail.class_id},
    )
    return detail


@router.post(
    "/live-sessions/{public_id}/custom-runs",
    response_model=LiveCustomRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def post_live_session_custom_run(
    public_id: str,
    payload: LiveCustomRunRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> LiveCustomRunResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return trigger_teacher_live_custom_run(
        db,
        scoped=scoped,
        public_id=public_id,
        payload=payload,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        redis_realtime=redis_clients.effective_realtime,
        settings=settings,
    )


@router.post(
    "/live-sessions/{public_id}/whiteboard/snapshots",
    response_model=WhiteboardSnapshotDetailResponse,
    status_code=201,
)
def post_whiteboard_snapshot(
    public_id: str,
    payload: CreateWhiteboardSnapshotRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> WhiteboardSnapshotDetailResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return create_manual_whiteboard_snapshot(
        db,
        scoped=scoped,
        public_id=public_id,
        payload=payload,
        redis_realtime=redis_clients.effective_realtime,
        retention_days=settings.whiteboard_snapshot_retention_days,
        now_utc=now_utc,
    )


@router.post(
    "/live-sessions/{public_id}/whiteboard/assets",
    response_model=AttachLiveSessionAssetsResponse,
)
def post_attach_live_session_assets(
    public_id: str,
    payload: AttachLiveSessionAssetsRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> AttachLiveSessionAssetsResponse:
    attached = attach_assets_to_live_session_endpoint_service(
        db,
        scoped=scoped,
        public_id=public_id,
        asset_public_ids=payload.public_ids,
        now_utc=now_utc,
    )
    return AttachLiveSessionAssetsResponse(attached_public_ids=attached)


@router.get(
    "/classes/{class_id}/whiteboard-snapshots",
    response_model=list[WhiteboardSnapshotSummaryResponse],
)
def get_class_whiteboard_snapshots(
    class_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> list[WhiteboardSnapshotSummaryResponse]:
    return list_class_whiteboard_snapshots(
        db,
        ctx=ctx,
        class_id=class_id,
        now_utc=now_utc,
    )


@router.get(
    "/whiteboard-snapshots/{snapshot_id}",
    response_model=WhiteboardSnapshotDetailResponse,
)
def get_whiteboard_snapshot(
    snapshot_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> WhiteboardSnapshotDetailResponse:
    return get_whiteboard_snapshot_detail(
        db,
        ctx=ctx,
        snapshot_id=snapshot_id,
        now_utc=now_utc,
    )


@router.websocket("/live-sessions/{public_id}/ws")
async def live_session_websocket(
    websocket: WebSocket,
    public_id: str,
) -> None:
    settings: Settings = websocket.app.state.settings
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    forwarded_proto = (
        websocket.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    )
    scheme = forwarded_proto or websocket.url.scheme
    if not is_valid_ws_origin(
        origin,
        host,
        scheme=scheme,
        allowed_origins=settings.trusted_ws_origins(),
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()

    redis_cache = websocket.app.state.redis_clients.cache
    session_factory = websocket.app.state.session_factory
    hub: SessionHub | None = getattr(websocket.app.state, "live_session_hub", None)
    if hub is None:
        await websocket.close(code=1011, reason="HUB_UNAVAILABLE")
        return

    session_cookie = websocket.cookies.get(settings.session_cookie_name)
    raw_acting_org = (
        websocket.headers.get(ACTING_ORG_HEADER)
        or websocket.query_params.get("acting_org_id")
    )
    now_utc = get_clock_now(app_state=websocket.app.state)
    handshake = await anyio.to_thread.run_sync(
        lambda: _resolve_ws_handshake_sync(
            session_factory=session_factory,
            redis_cache=redis_cache,
            session_cookie=session_cookie,
            raw_acting_org=raw_acting_org,
            public_id=public_id,
            now_utc=now_utc,
        )
    )
    if not handshake.ok or handshake.session_meta is None:
        await websocket.close(code=handshake.close_code, reason=handshake.close_reason)
        return

    conn = WsConnection(
        conn_id=uuid.uuid4().hex,
        public_id=handshake.public_id,
        live_session_id=handshake.live_session_id,
        org_id=handshake.org_id,
        class_id=handshake.class_id,
        user_id=handshake.user_id,
        username=handshake.username,
        display_name=handshake.display_name,
        actor_role=handshake.actor_role,
        role_in_session=handshake.role_in_session,
        websocket=websocket,
    )
    await hub.handle_connection(conn, session_meta=handshake.session_meta)
