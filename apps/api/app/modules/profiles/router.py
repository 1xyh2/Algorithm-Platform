from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.rbac import get_auth_context, set_session_cookie
from app.modules.auth.sessions import create_session, revoke_all_user_sessions
from app.modules.auth.types import AuthContext
from app.modules.profiles.schemas import (
    ProfileAnalyticsResponse,
    SelfProfileUpdateRequest,
    SelfProfileUpdateResponse,
)
from app.modules.profiles.service import (
    build_student_report_csv_stream,
    get_profile_analytics,
    update_self_profile,
)

router = APIRouter(prefix="/api/v1", tags=["profiles"])


@router.get(
    "/profiles/{username}/analytics",
    response_model=ProfileAnalyticsResponse,
)
def read_profile_analytics(
    username: str,
    request: Request,
    response: Response,
    class_id: int | None = Query(default=None, ge=1),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now: dt.datetime = Depends(get_now),
) -> ProfileAnalyticsResponse:
    analytics, cache_hit = get_profile_analytics(
        db,
        ctx=ctx,
        username=username,
        class_id=class_id,
        redis_cache=request.app.state.redis_clients.cache,
        now_utc=now,
    )
    response.headers["X-Profile-Cache"] = "HIT" if cache_hit else "MISS"
    response.headers["Cache-Control"] = "private, no-store"
    return analytics


@router.get("/profiles/{username}/report.csv")
def export_student_profile_report_csv(
    username: str,
    request: Request,
    class_id: int | None = Query(default=None, ge=1),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now: dt.datetime = Depends(get_now),
) -> StreamingResponse:
    slug, stream = build_student_report_csv_stream(
        db,
        ctx=ctx,
        username=username,
        class_id=class_id,
        redis_cache=request.app.state.redis_clients.cache,
        now_utc=now,
    )
    return StreamingResponse(
        stream,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="student-{slug}-report.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.patch(
    "/users/me/profile",
    response_model=SelfProfileUpdateResponse,
)
def patch_my_profile(
    payload: SelfProfileUpdateRequest,
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SelfProfileUpdateResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache

    user_summary, password_changed, updated_user = update_self_profile(
        db,
        ctx=ctx,
        payload=payload,
        redis_cache=redis_cache,
    )

    revoked_sessions = 0
    if password_changed:
        revoked_sessions = revoke_all_user_sessions(redis_cache, updated_user.id)
        rotated = create_session(redis_cache, updated_user.id, settings.session_ttl_seconds)
        set_session_cookie(response, request, settings, rotated.session_id)

    return SelfProfileUpdateResponse(
        user=user_summary,
        password_changed=password_changed,
        revoked_sessions=revoked_sessions,
    )
