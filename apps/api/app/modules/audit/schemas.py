from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel, Field


class AuditLogItemResponse(BaseModel):
    id: int
    actor_user_id: int
    actor_username: str | None = None
    actor_display_name: str | None = None
    actor_role: str
    acting_org_id: int | None = None
    acting_org_name: str | None = None
    acting_org_slug: str | None = None
    action: str
    target_type: str | None = None
    target_id: str | None = None
    summary_json: dict[str, Any] = Field(default_factory=dict)
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: dt.datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogItemResponse]
    total: int
    page: int
    page_size: int
