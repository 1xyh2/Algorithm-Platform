from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.modules.judge_transport.contract import (
    MAX_CUSTOM_RUN_STDIN_BYTES,
    MAX_SOURCE_CODE_BYTES,
)
from app.modules.problems.limits import (
    SUPPORTED_LANGUAGES,
    EffectiveLimit,
    compute_effective_limits,
)

DEFAULT_UNBOUND_TIME_LIMIT_MS = 2000
DEFAULT_UNBOUND_MEMORY_LIMIT_KB = 262_144
MAX_BOUND_TIME_LIMIT_MS = 5000
MAX_BOUND_MEMORY_LIMIT_KB = 524_288

CustomRunTerminalStatus = Literal["OK", "CE", "TLE", "MLE", "RE", "OLE", "SE"]
CustomRunStatus = Literal["queued", "running", "OK", "CE", "TLE", "MLE", "RE", "OLE", "SE"]

TERMINAL_STATUSES: frozenset[str] = frozenset({"OK", "CE", "TLE", "MLE", "RE", "OLE", "SE"})
_VALID_STATUSES: frozenset[str] = TERMINAL_STATUSES | frozenset({"queued", "running"})
_JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_VERDICT_TO_CUSTOM_RUN_STATUS: dict[str, CustomRunTerminalStatus] = {
    "AC": "OK",
    "OK": "OK",
    "CE": "CE",
    "TLE": "TLE",
    "MLE": "MLE",
    "RE": "RE",
    "OLE": "OLE",
    "SE": "SE",
}


class CustomRunValidationError(ValueError):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def is_valid_job_id(job_id: str) -> bool:
    return bool(_JOB_ID_PATTERN.match(job_id))


def normalize_custom_run_language(language: str) -> str:
    normalized = language.strip().lower()
    if normalized not in SUPPORTED_LANGUAGES:
        allowed = ", ".join(SUPPORTED_LANGUAGES)
        raise CustomRunValidationError(
            422,
            "UNSUPPORTED_LANGUAGE",
            f"Unsupported language '{language}'. Allowed values: {allowed}",
        )
    return normalized


def validate_custom_run_payload_sizes(source_code: str, stdin: str) -> None:
    source_bytes = len(source_code.encode("utf-8"))
    if source_bytes > MAX_SOURCE_CODE_BYTES:
        raise CustomRunValidationError(
            413,
            "SOURCE_CODE_TOO_LARGE",
            f"Source code exceeds maximum size of {MAX_SOURCE_CODE_BYTES} bytes",
        )
    stdin_bytes = len(stdin.encode("utf-8"))
    if stdin_bytes > MAX_CUSTOM_RUN_STDIN_BYTES:
        raise CustomRunValidationError(
            413,
            "STDIN_TOO_LARGE",
            f"Standard input exceeds maximum size of {MAX_CUSTOM_RUN_STDIN_BYTES} bytes",
        )


def resolve_custom_run_limits(
    *,
    language: str,
    problem_time_limit_ms: int | None = None,
    problem_memory_limit_kb: int | None = None,
    strict_limits: bool = False,
    language_limit_overrides: Mapping[str, Any] | None = None,
) -> EffectiveLimit:
    lang = normalize_custom_run_language(language)
    if problem_time_limit_ms is None or problem_memory_limit_kb is None:
        return EffectiveLimit(
            language=lang,
            time_limit_ms=DEFAULT_UNBOUND_TIME_LIMIT_MS,
            memory_limit_kb=DEFAULT_UNBOUND_MEMORY_LIMIT_KB,
        )

    effective = compute_effective_limits(
        time_limit_ms=problem_time_limit_ms,
        memory_limit_kb=problem_memory_limit_kb,
        language=lang,
        strict_limits=strict_limits,
        language_limit_overrides=language_limit_overrides,
    )
    return EffectiveLimit(
        language=effective.language,
        time_limit_ms=min(effective.time_limit_ms, MAX_BOUND_TIME_LIMIT_MS),
        memory_limit_kb=min(effective.memory_limit_kb, MAX_BOUND_MEMORY_LIMIT_KB),
    )


def map_judge_verdict_to_custom_run_status(verdict: str | None) -> CustomRunTerminalStatus:
    if verdict is None:
        return "SE"
    return _VERDICT_TO_CUSTOM_RUN_STATUS.get(verdict.strip().upper(), "SE")


def format_sse_event(event_name: str, payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event_name}\ndata: {encoded}\n\n"


@dataclass(frozen=True)
class CustomRunRecord:
    job_id: str
    user_id: int
    org_id: int | None
    problem_id: int | None
    language: str
    status: CustomRunStatus
    time_limit_ms: int
    memory_limit_kb: int
    created_at: str
    finished_at: str | None = None
    compile_output: str = ""
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    time_ms: int | None = None
    memory_kb: int | None = None
    exit_code: int | None = None
    error_message: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "user_id": self.user_id,
            "org_id": self.org_id,
            "problem_id": self.problem_id,
            "language": self.language,
            "status": self.status,
            "time_limit_ms": self.time_limit_ms,
            "memory_limit_kb": self.memory_limit_kb,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "compile_output": self.compile_output,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "time_ms": self.time_ms,
            "memory_kb": self.memory_kb,
            "exit_code": self.exit_code,
            "error_message": self.error_message,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "language": self.language,
            "problem_id": self.problem_id,
            "time_limit_ms": self.time_limit_ms,
            "memory_limit_kb": self.memory_limit_kb,
            "compile_output": self.compile_output,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "time_ms": self.time_ms,
            "memory_kb": self.memory_kb,
            "exit_code": self.exit_code,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_storage_dict(), separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes | None) -> CustomRunRecord | None:
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None

        job_id = data.get("job_id")
        user_id = data.get("user_id")
        language = data.get("language")
        status = data.get("status")
        time_limit_ms = data.get("time_limit_ms")
        memory_limit_kb = data.get("memory_limit_kb")
        created_at = data.get("created_at")

        if (
            not isinstance(job_id, str)
            or not isinstance(user_id, int)
            or isinstance(user_id, bool)
            or not isinstance(language, str)
            or not isinstance(status, str)
            or status not in _VALID_STATUSES
            or not isinstance(time_limit_ms, int)
            or not isinstance(memory_limit_kb, int)
            or not isinstance(created_at, str)
        ):
            return None

        org_id = data.get("org_id")
        if org_id is not None and (not isinstance(org_id, int) or isinstance(org_id, bool)):
            return None

        problem_id = data.get("problem_id")
        if problem_id is not None and (
            not isinstance(problem_id, int) or isinstance(problem_id, bool)
        ):
            return None

        return cls(
            job_id=job_id,
            user_id=user_id,
            org_id=org_id,
            problem_id=problem_id,
            language=language,
            status=status,  # type: ignore[arg-type]
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
            created_at=created_at,
            finished_at=data.get("finished_at") if isinstance(data.get("finished_at"), str) else None,
            compile_output=str(data.get("compile_output") or ""),
            stdout=str(data.get("stdout") or ""),
            stderr=str(data.get("stderr") or ""),
            stdout_truncated=bool(data.get("stdout_truncated", False)),
            stderr_truncated=bool(data.get("stderr_truncated", False)),
            time_ms=data.get("time_ms") if isinstance(data.get("time_ms"), int) else None,
            memory_kb=data.get("memory_kb") if isinstance(data.get("memory_kb"), int) else None,
            exit_code=data.get("exit_code") if isinstance(data.get("exit_code"), int) else None,
            error_message=(
                data.get("error_message") if isinstance(data.get("error_message"), str) else None
            ),
        )
