from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from app.modules.problems.schemas import TestBundleSummary

CheckerMode = Literal["standard", "float_tolerance", "custom_spj"]
ImportConflictPolicy = Literal["skip", "update_statement"]
ImportItemStatus = Literal["created", "updated", "skipped", "failed"]


class TestBundleCaseInfo(BaseModel):
    case_id: str
    subtask_id: str | None = None
    input_file: str
    output_file: str
    input_sha256: str
    output_sha256: str


class TestBundleSubtaskInfo(BaseModel):
    subtask_id: str
    max_score: float


class TestBundleDetailResponse(TestBundleSummary):
    problem_id: int
    problem_code: str
    storage_path: str
    active_test_bundle_id: int
    cases: list[TestBundleCaseInfo] = Field(default_factory=list)
    subtasks: list[TestBundleSubtaskInfo] = Field(default_factory=list)


class TestBundleListResponse(BaseModel):
    problem_id: int
    problem_code: str
    active_test_bundle_id: int | None
    items: list[TestBundleSummary]


class ProblemImportItemReport(BaseModel):
    index: int
    source_platform: str | None = None
    external_id: str | None = None
    title: str | None = None
    status: ImportItemStatus
    problem_id: int | None = None
    problem_code: str | None = None
    statement_language: str | None = None
    translation_stale: bool = False
    auto_generate_tests: bool = False
    auto_translate: bool = False
    has_test_bundle: bool = False
    bundle_version: int | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error: str | None = None


class ProblemImportReportResponse(BaseModel):
    schema_version: str = "1.0"
    on_conflict: ImportConflictPolicy
    total: int
    created: int
    updated: int
    skipped: int
    failed: int
    warnings: list[str] = Field(default_factory=list)
    items: list[ProblemImportItemReport]
    imported_at: dt.datetime
