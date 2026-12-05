from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel


class ModerationLogItem(BaseModel):
    id: int
    org_id: int
    actor_user_id: int
    actor_username: str | None = None
    actor_display_name: str | None = None
    action: str
    target_type: str
    target_id: int
    reason: str | None = None
    metadata: dict[str, Any]
    created_at: dt.datetime


class ModerationLogListResponse(BaseModel):
    items: list[ModerationLogItem]
    total: int
    page: int
    page_size: int
