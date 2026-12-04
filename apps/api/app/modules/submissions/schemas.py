from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

SubmissionContextType = Literal["practice", "contest", "upsolving"]
SubmissionStatus = Literal["pending", "compiling", "judging", "finished"]
SubmissionVerdict = Literal["AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "SE", "PA"]


class SubmissionCreateRequest(BaseModel):
    language: str = Field(min_length=1, max_length=32)
    source_code: str = Field(min_length=1)


class SubmissionCaseResult(BaseModel):
    case_id: str
    subtask_id: str | None = None
    verdict: str
    time_ms: int
    memory_kb: int
    score_ratio: float = 0.0
    checker_message: str = ""
    exit_code: int | None = None


class SubmissionSummaryResponse(BaseModel):
    id: int
    org_id: int | None
    user_id: int
    username: str | None = None
    display_name: str | None = None
    problem_id: int
    problem_code: str | None = None
    judge_job_id: str
    context_type: SubmissionContextType
    context_id: int | None
    language: str
    bundle_id: str
    bundle_version: int
    status: SubmissionStatus
    verdict: SubmissionVerdict | None
    time_ms: int | None
    memory_kb: int | None
    raw_score: int | None
    max_score: int | None
    passed_cases: int | None = 0
    total_cases: int
    is_terminal: bool
    blind_masked: bool = False
    created_at: dt.datetime
    finished_at: dt.datetime | None


class SubmissionDetailResponse(SubmissionSummaryResponse):
    source_code: str
    compile_output: str | None = None
    case_results: list[SubmissionCaseResult] | None = Field(default_factory=list)
    error_message: str | None = None


class SubmissionListResponse(BaseModel):
    items: list[SubmissionSummaryResponse]
    total: int
    page: int
    page_size: int
