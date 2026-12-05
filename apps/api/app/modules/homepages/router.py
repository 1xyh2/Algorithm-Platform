from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.db import get_db
from app.modules.auth.rbac import (
    get_auth_context,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.homepages.schemas import (
    AdminHomeResponse,
    DashboardHomeResponse,
    HomeActivity,
    OrgHomeResponse,
    TeachHomeResponse,
)
from app.modules.homepages.service import (
    build_admin_home,
    build_home_activity,
    build_dashboard_home,
    build_org_home,
    build_teach_home,
)

router = APIRouter(prefix="/api/v1/home", tags=["homepages"])


@router.get("/dashboard", response_model=DashboardHomeResponse)
def get_dashboard_home(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DashboardHomeResponse:
    return build_dashboard_home(
        db,
        ctx=ctx,
        fortune_secret_salt=request.app.state.settings.fortune_secret_salt.get_secret_value(),
        now_utc=now_utc,
    )


@router.get("/teach", response_model=TeachHomeResponse)
def get_teach_home(
    class_id: int | None = Query(default=None, ge=1),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachHomeResponse:
    return build_teach_home(db, scoped=scoped, class_id=class_id, now_utc=now_utc)


@router.get("/org", response_model=OrgHomeResponse)
def get_org_home(
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> OrgHomeResponse:
    return build_org_home(db, scoped=scoped, now_utc=now_utc)


@router.get("/admin", response_model=AdminHomeResponse)
def get_admin_home(
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> AdminHomeResponse:
    return build_admin_home(
        db,
        ctx=ctx,
        secrets_to_redact=request.app.state.settings.secret_values(),
    )


@router.get("/activity", response_model=HomeActivity)
def get_home_activity(
    live: bool = False,
    community: bool = False,
    moderation: bool = False,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> HomeActivity:
    return build_home_activity(
        db, scoped=scoped, now_utc=now_utc, live=live, community=community, moderation=moderation
    )
