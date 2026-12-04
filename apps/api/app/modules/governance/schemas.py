from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.problems.schemas import ProblemStatus, ProblemVisibility

PromotionRequestStatus = Literal["pending", "approved", "rejected", "withdrawn"]
EditProposalStatus = Literal["pending", "applied", "rejected", "withdrawn"]
EditProposalType = Literal["statement", "limits", "tags", "testdata_note", "general"]
DataIssueReasonCategory = Literal[
    "wrong_output",
    "invalid_input",
    "time_limit",
    "spj_needed",
    "other",
]
DataIssueReportStatus = Literal["open", "downgraded", "resolved", "dismissed"]


def _clean_optional_note(value: str | None, *, max_len: int = 2000) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_len:
        raise ValueError(f"Note must be at most {max_len} characters")
    return trimmed


class PromotionRequestCreateRequest(BaseModel):
    request_note: str | None = Field(default=None, max_length=2000)

    @field_validator("request_note")
    @classmethod
    def _clean_request_note(cls, value: str | None) -> str | None:
        return _clean_optional_note(value, max_len=2000)


class ReviewActionRequest(BaseModel):
    review_note: str | None = Field(default=None, max_length=2000)

    @field_validator("review_note")
    @classmethod
    def _clean_review_note(cls, value: str | None) -> str | None:
        return _clean_optional_note(value, max_len=2000)


class WithdrawActionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_note(value, max_len=2000)


class PromotionRequestResponse(BaseModel):
    id: int
    problem_id: int
    problem_code: str
    problem_title: str
    problem_status: ProblemStatus
    problem_visibility: ProblemVisibility
    origin_org_id: int
    origin_org_name: str | None = None
    origin_org_slug: str | None = None
    requested_by: int
    requested_by_username: str | None = None
    status: PromotionRequestStatus
    request_note: str | None = None
    reviewed_by: int | None = None
    reviewed_by_username: str | None = None
    review_note: str | None = None
    reviewed_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class PromotionRequestListResponse(BaseModel):
    items: list[PromotionRequestResponse]
    total: int
    page: int
    page_size: int


class EditProposalCreateRequest(BaseModel):
    proposal_type: EditProposalType
    summary: str = Field(min_length=1, max_length=255)
    patch_json: dict[str, Any] = Field(default_factory=dict)

    @field_validator("summary")
    @classmethod
    def _clean_summary(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Summary must not be blank")
        return trimmed


class EditProposalResponse(BaseModel):
    id: int
    problem_id: int
    problem_code: str
    problem_title: str
    origin_org_id: int
    origin_org_name: str | None = None
    origin_org_slug: str | None = None
    proposed_by: int
    proposed_by_username: str | None = None
    status: EditProposalStatus
    proposal_type: EditProposalType
    summary: str
    patch_json: dict[str, Any]
    reviewed_by: int | None = None
    reviewed_by_username: str | None = None
    review_note: str | None = None
    reviewed_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class EditProposalListResponse(BaseModel):
    items: list[EditProposalResponse]
    total: int
    page: int
    page_size: int


class ProblemDemoteRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
    target_org_id: int | None = Field(default=None, ge=1)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return _clean_optional_note(value, max_len=2000)


class PracticeRejudgeRequest(BaseModel):
    submission_ids: list[int] | None = Field(default=None, max_length=1000)
    only_outdated_bundle: bool = False

    @field_validator("submission_ids")
    @classmethod
    def _clean_submission_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        deduped: list[int] = []
        seen: set[int] = set()
        for sid in value:
            if sid <= 0:
                raise ValueError("submission_ids must contain positive integers")
            if sid not in seen:
                seen.add(sid)
                deduped.append(sid)
        return deduped


class PracticeRejudgeResponse(BaseModel):
    problem_id: int
    problem_code: str
    bundle_id: str
    bundle_version: int
    queued_count: int
    failed_count: int = 0
    submission_ids: list[int]


class DataIssueReportCreateRequest(BaseModel):
    submission_id: int = Field(ge=1)
    reason_category: DataIssueReasonCategory
    description: str = Field(min_length=1, max_length=4000)

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Description must not be blank")
        return trimmed


class DataIssueResolutionRequest(BaseModel):
    resolution_note: str | None = Field(default=None, max_length=2000)

    @field_validator("resolution_note")
    @classmethod
    def _clean_resolution_note(cls, value: str | None) -> str | None:
        return _clean_optional_note(value, max_len=2000)


class DataIssueReportResponse(BaseModel):
    id: int
    problem_id: int
    problem_code: str
    problem_title: str
    problem_status: ProblemStatus
    problem_visibility: ProblemVisibility
    problem_origin_org_id: int | None = None
    test_bundle_id: int
    bundle_id: str | None = None
    bundle_version: int | None = None
    bundle_provenance: str | None = None
    bundle_verified: bool = False
    submission_id: int
    reporter_user_id: int
    reporter_username: str | None = None
    reporter_role: str | None = None
    reporter_org_id: int | None = None
    reason_category: DataIssueReasonCategory
    description: str
    status: DataIssueReportStatus
    resolved_by: int | None = None
    resolved_by_username: str | None = None
    resolution_note: str | None = None
    resolved_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class DataIssueReportCreateResponse(DataIssueReportResponse):
    auto_downgraded: bool = False
    distinct_open_student_reporters: int = 0


class DataIssueReportListResponse(BaseModel):
    items: list[DataIssueReportResponse]
    total: int
    page: int
    page_size: int
