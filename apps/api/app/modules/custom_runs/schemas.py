from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from app.modules.custom_runs.domain import CustomRunStatus


class CustomRunCreateRequest(BaseModel):
    language: str
    source_code: str
    stdin: str = ""
    problem_id: int | str | None = None
    problem_code: str | None = None


class CustomRunCreateResponse(BaseModel):
    job_id: str
    status: Literal["queued"]
    time_limit_ms: int
    memory_limit_kb: int


class CustomRunStatusResponse(BaseModel):
    job_id: str
    status: CustomRunStatus
    language: str
    problem_id: int | None
    time_limit_ms: int
    memory_limit_kb: int
    compile_output: str
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    time_ms: int | None
    memory_kb: int | None
    exit_code: int | None
    error_message: str | None
    created_at: str
    finished_at: str | None
