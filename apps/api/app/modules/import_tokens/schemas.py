from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.problems.schemas import ProblemVisibility

ImportTokenScope = Literal["problems:import"]
ImportTokenStatus = Literal["active", "expired", "revoked"]


class ImportApiTokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    default_visibility: ProblemVisibility | None = None
    expires_at: dt.datetime | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Token name must not be blank")
        return trimmed

    @field_validator("expires_at")
    @classmethod
    def _normalize_expires_at(cls, value: dt.datetime | None) -> dt.datetime | None:
        if value is None:
            return None
        if value.tzinfo is not None:
            return value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return value


class ImportApiTokenResponse(BaseModel):
    id: int
    org_id: int | None
    created_by: int
    created_by_username: str | None = None
    name: str
    token_prefix: str
    scope: ImportTokenScope
    default_visibility: ProblemVisibility
    status: ImportTokenStatus
    expires_at: dt.datetime | None
    last_used_at: dt.datetime | None
    revoked_at: dt.datetime | None
    revoked_by: int | None
    created_at: dt.datetime


class ImportApiTokenCreatedResponse(ImportApiTokenResponse):
    token: str


class ImportApiTokenListResponse(BaseModel):
    items: list[ImportApiTokenResponse]
