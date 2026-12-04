from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel

OrgExportStatus = Literal["queued", "running", "ready", "failed", "expired"]


class OrgExportResponse(BaseModel):
    id: int
    public_id: str
    org_id: int
    requested_by: int
    requested_by_username: str | None = None
    status: OrgExportStatus
    size_bytes: int | None = None
    sha256: str | None = None
    error_message: str | None = None
    expires_at: dt.datetime | None = None
    started_at: dt.datetime | None = None
    finished_at: dt.datetime | None = None
    created_at: dt.datetime


class OrgExportListResponse(BaseModel):
    items: list[OrgExportResponse]
