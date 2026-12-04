from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from app.modules.testcase_gen.domain import (
    DEFAULT_CASE_COUNT,
    MAX_CASE_COUNT,
    MIN_CASE_COUNT,
    TestcaseGenMode,
    TestcaseGenStatus,
)


class ManualInputItemPayload(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)
    content: str


class TestcaseGenTriggerRequest(BaseModel):
    mode: TestcaseGenMode = "ai_auto"
    target_case_count: int = Field(
        default=DEFAULT_CASE_COUNT,
        ge=MIN_CASE_COUNT,
        le=MAX_CASE_COUNT,
    )
    generator_code: str | None = None
    generator_lang: str | None = None
    solution_code: str | None = None
    solution_lang: str | None = None
    manual_inputs: list[ManualInputItemPayload] | None = None


class TestcaseGenJobDetailResponse(BaseModel):
    id: int
    job_uuid: str
    problem_id: int
    problem_code: str
    problem_status: Literal["draft", "published", "archived"]
    org_id: int | None
    triggered_by: int
    triggered_by_username: str | None = None
    mode: TestcaseGenMode
    status: TestcaseGenStatus
    target_case_count: int
    repair_attempts: int
    judge_batch_job_id: str | None = None
    result_bundle_id: int | None = None
    generator_code: str | None = None
    generator_lang: str | None = None
    solution_code: str | None = None
    solution_lang: str | None = None
    brute_force_code: str | None = None
    brute_force_lang: str | None = None
    staging_rel_path: str | None = None
    diagnostic_log: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: dt.datetime | None = None
    finished_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class TestcaseGenJobListResponse(BaseModel):
    problem_id: int
    problem_code: str
    problem_status: Literal["draft", "published", "archived"]
    llm_configured: bool
    items: list[TestcaseGenJobDetailResponse]
