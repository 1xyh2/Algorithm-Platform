from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

SCHEMA_VERSION_V1 = "1.0"
CONTENT_TYPE_JSON = "application/json"
CALLER_ID_PLATFORM = "algorithm-platform"

STREAM_JOBS_HIGH = "judge:jobs:high"
STREAM_JOBS_NORMAL = "judge:jobs:normal"
STREAM_JOBS_LOW = "judge:jobs:low"
STREAM_RESULTS_DEFAULT = "judge:results:algorithm-platform"
JOBS_STREAM_MAXLEN = 10_000
STREAM_PAYLOAD_FIELD = "payload"

MAX_SOURCE_CODE_BYTES = 128 * 1024
MAX_CUSTOM_RUN_STDIN_BYTES = 1024 * 1024

JobType = Literal["custom_run", "submission", "batch_run"]
Priority = Literal["high", "normal", "low"]

JOB_TYPE_PREFIXES: dict[str, JobType] = {
    "cr_": "custom_run",
    "sub_": "submission",
    "br_": "batch_run",
}
REJUDGE_JOB_PREFIX = "sub_rj_"
_VALID_PRIORITIES: frozenset[str] = frozenset({"high", "normal", "low"})

_PREFIX_BY_JOB_TYPE: dict[JobType, str] = {v: k for k, v in JOB_TYPE_PREFIXES.items()}


class ContractParseError(ValueError):
    pass


@dataclass(frozen=True)
class CompileResultData:
    ok: bool
    message: str
    time_ms: int


@dataclass(frozen=True)
class JobSummaryData:
    time_ms: int
    memory_kb: int
    raw_score: float | None = None
    max_score: float | None = None


@dataclass(frozen=True)
class BatchInputItemData:
    case_id: str
    inline: str | None = None
    staging_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        cleaned_case_id = _validate_batch_case_id(self.case_id)
        has_inline = self.inline is not None
        has_staging = self.staging_path is not None
        if has_inline == has_staging:
            raise ValueError(
                f"batch_run input {cleaned_case_id!r} must set exactly one of inline or staging_path"
            )
        if has_inline:
            return {"case_id": cleaned_case_id, "inline": self.inline}
        cleaned_path = (self.staging_path or "").strip()
        if not cleaned_path:
            raise ValueError(f"batch_run input {cleaned_case_id!r} staging_path must not be blank")
        return {"case_id": cleaned_case_id, "staging_path": cleaned_path}


@dataclass(frozen=True)
class CaseResultData:
    case_id: str
    verdict: str
    time_ms: int
    memory_kb: int
    subtask_id: str | None = None
    score_ratio: float = 0.0
    checker_message: str = ""
    exit_code: int | None = None
    stdout: str = ""
    stdout_truncated: bool = False
    output_path: str = ""
    size_bytes: int = 0
    sha256: str = ""
    stderr: str | None = None
    stderr_truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "subtask_id": self.subtask_id,
            "verdict": self.verdict,
            "time_ms": self.time_ms,
            "memory_kb": self.memory_kb,
            "score_ratio": self.score_ratio,
            "checker_message": self.checker_message,
            "exit_code": self.exit_code,
        }


@dataclass(frozen=True)
class JudgeResultEvent:
    schema_version: str
    job_id: str
    seq: int
    event_type: str
    is_final: bool
    verdict: str | None
    error: str | None
    compile: CompileResultData | None
    summary: JobSummaryData | None
    exit_code: int | None
    stdout: str | None
    stdout_truncated: bool
    stderr: str | None
    stderr_truncated: bool
    raw: dict[str, Any]
    case: CaseResultData | None = None
    cases: tuple[CaseResultData, ...] = ()


def generate_job_id(job_type: JobType) -> str:
    return f"{_PREFIX_BY_JOB_TYPE[job_type]}{uuid.uuid4().hex}"


def generate_rejudge_job_id() -> str:
    return f"{REJUDGE_JOB_PREFIX}{uuid.uuid4().hex[:29]}"


def is_rejudge_job_id(job_id: str) -> bool:
    return job_id.startswith(REJUDGE_JOB_PREFIX)


def infer_job_type(job_id: str) -> JobType | None:
    for prefix, job_type in JOB_TYPE_PREFIXES.items():
        if job_id.startswith(prefix):
            return job_type
    return None


def _utc_rfc3339(now: dt.datetime | None = None) -> str:
    resolved = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=dt.timezone.utc)
    else:
        resolved = resolved.astimezone(dt.timezone.utc)
    return resolved.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_custom_run_job_envelope(
    *,
    job_id: str,
    language: str,
    source_code: str,
    stdin: str,
    time_limit_ms: int,
    memory_limit_kb: int,
    reply_to: str = STREAM_RESULTS_DEFAULT,
    caller_id: str = CALLER_ID_PLATFORM,
    created_at: dt.datetime | None = None,
) -> dict[str, Any]:
    cleaned_job_id = job_id.strip()
    if not cleaned_job_id:
        raise ValueError("job_id is required")
    cleaned_reply_to = reply_to.strip()
    if not cleaned_reply_to:
        raise ValueError("reply_to is required")
    if time_limit_ms <= 0 or memory_limit_kb <= 0:
        raise ValueError("time_limit_ms and memory_limit_kb must be positive")
    return {
        "schema_version": SCHEMA_VERSION_V1,
        "content_type": CONTENT_TYPE_JSON,
        "job_id": cleaned_job_id,
        "caller_id": caller_id,
        "job_type": "custom_run",
        "priority": "high",
        "reply_to": cleaned_reply_to,
        "created_at": _utc_rfc3339(created_at),
        "payload": {
            "language": language,
            "source_code": source_code,
            "time_limit_ms": int(time_limit_ms),
            "memory_limit_kb": int(memory_limit_kb),
            "stdin": stdin,
        },
    }


def build_submission_job_envelope(
    *,
    job_id: str,
    language: str,
    source_code: str,
    time_limit_ms: int,
    memory_limit_kb: int,
    bundle_id: str,
    bundle_version: int | str,
    checker: dict[str, Any] | None = None,
    stop_on_first_failure: bool = False,
    priority: Priority = "normal",
    reply_to: str = STREAM_RESULTS_DEFAULT,
    caller_id: str = CALLER_ID_PLATFORM,
    created_at: dt.datetime | None = None,
) -> dict[str, Any]:
    cleaned_job_id = job_id.strip()
    if not cleaned_job_id:
        raise ValueError("job_id is required")
    cleaned_reply_to = reply_to.strip()
    if not cleaned_reply_to:
        raise ValueError("reply_to is required")
    cleaned_bundle_id = bundle_id.strip()
    if not cleaned_bundle_id:
        raise ValueError("bundle_id is required")
    cleaned_version = str(bundle_version).strip()
    if not cleaned_version:
        raise ValueError("bundle_version is required")
    if time_limit_ms <= 0 or memory_limit_kb <= 0:
        raise ValueError("time_limit_ms and memory_limit_kb must be positive")
    if priority not in _VALID_PRIORITIES:
        raise ValueError(f"invalid priority {priority!r}")

    payload: dict[str, Any] = {
        "language": language,
        "source_code": source_code,
        "time_limit_ms": int(time_limit_ms),
        "memory_limit_kb": int(memory_limit_kb),
        "test_bundle": {
            "bundle_id": cleaned_bundle_id,
            "version": cleaned_version,
        },
    }
    if checker is not None:
        payload["checker"] = checker
    if stop_on_first_failure:
        payload["stop_on_first_failure"] = True

    return {
        "schema_version": SCHEMA_VERSION_V1,
        "content_type": CONTENT_TYPE_JSON,
        "job_id": cleaned_job_id,
        "caller_id": caller_id,
        "job_type": "submission",
        "priority": priority,
        "reply_to": cleaned_reply_to,
        "created_at": _utc_rfc3339(created_at),
        "payload": payload,
    }


def _validate_batch_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError("case_id is required")
    if case_id != case_id.strip():
        raise ValueError(f"invalid case_id {case_id!r}: leading or trailing whitespace is not allowed")
    if case_id in (".", "..") or ".." in case_id:
        raise ValueError(f"invalid case_id {case_id!r}: forbidden path traversal")
    if any(ch in case_id for ch in ("/", "\\", "\x00")):
        raise ValueError(f"invalid case_id {case_id!r}: forbidden path separator or null byte")
    return case_id


def build_batch_run_job_envelope(
    *,
    job_id: str,
    language: str,
    source_code: str,
    inputs: Sequence[BatchInputItemData | Mapping[str, Any]],
    time_limit_ms: int,
    memory_limit_kb: int,
    output_dir: str | None = None,
    stop_on_first_failure: bool = False,
    reply_to: str = STREAM_RESULTS_DEFAULT,
    caller_id: str = CALLER_ID_PLATFORM,
    created_at: dt.datetime | None = None,
) -> dict[str, Any]:
    cleaned_job_id = job_id.strip()
    if not cleaned_job_id:
        raise ValueError("job_id is required")
    if not cleaned_job_id.startswith("br_"):
        raise ValueError("batch_run job_id must start with 'br_'")
    cleaned_reply_to = reply_to.strip()
    if not cleaned_reply_to:
        raise ValueError("reply_to is required")
    cleaned_lang = language.strip().lower()
    if not cleaned_lang:
        raise ValueError("language is required")
    if not source_code or not source_code.strip():
        raise ValueError("source_code is required")
    if len(source_code.encode("utf-8")) > MAX_SOURCE_CODE_BYTES:
        raise ValueError(f"source_code exceeds limit ({MAX_SOURCE_CODE_BYTES} bytes)")
    if time_limit_ms <= 0 or memory_limit_kb <= 0:
        raise ValueError("time_limit_ms and memory_limit_kb must be positive")
    if not inputs:
        raise ValueError("inputs must be non-empty")

    serialized_inputs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_item in inputs:
        if isinstance(raw_item, BatchInputItemData):
            item_dict = raw_item.to_dict()
        elif isinstance(raw_item, Mapping):
            item_dict = BatchInputItemData(
                case_id=str(raw_item.get("case_id", "")),
                inline=raw_item.get("inline"),
                staging_path=raw_item.get("staging_path"),
            ).to_dict()
        else:
            raise ValueError("each batch_run input must be BatchInputItemData or mapping")
        cid = item_dict["case_id"]
        if cid in seen_ids:
            raise ValueError(f"duplicate batch_run case_id {cid!r}")
        seen_ids.add(cid)
        serialized_inputs.append(item_dict)

    payload: dict[str, Any] = {
        "language": cleaned_lang,
        "source_code": source_code,
        "time_limit_ms": int(time_limit_ms),
        "memory_limit_kb": int(memory_limit_kb),
        "inputs": serialized_inputs,
    }
    if output_dir is not None and output_dir.strip():
        payload["output_dir"] = output_dir.strip()
    if stop_on_first_failure:
        payload["stop_on_first_failure"] = True

    return {
        "schema_version": SCHEMA_VERSION_V1,
        "content_type": CONTENT_TYPE_JSON,
        "job_id": cleaned_job_id,
        "caller_id": caller_id,
        "job_type": "batch_run",
        "priority": "low",
        "reply_to": cleaned_reply_to,
        "created_at": _utc_rfc3339(created_at),
        "payload": payload,
    }


def _parse_case_result(raw: Any, *, field: str) -> CaseResultData:
    if not isinstance(raw, dict):
        raise ContractParseError(f"{field} must be a JSON object")
    raw_case_id = raw.get("case_id")
    if not isinstance(raw_case_id, str) or not raw_case_id.strip():
        raise ContractParseError(f"{field}.case_id must be a non-empty string")
    raw_verdict = raw.get("verdict")
    if not isinstance(raw_verdict, str) or not raw_verdict.strip():
        raise ContractParseError(f"{field}.verdict must be a non-empty string")
    raw_subtask = raw.get("subtask_id")
    subtask_id = (
        raw_subtask.strip() if isinstance(raw_subtask, str) and raw_subtask.strip() else None
    )
    raw_time_ms = _optional_int(raw.get("time_ms"), field=f"{field}.time_ms")
    raw_memory_kb = _optional_int(raw.get("memory_kb"), field=f"{field}.memory_kb")
    raw_score_ratio = _optional_float(raw.get("score_ratio"), field=f"{field}.score_ratio")
    raw_checker_msg = raw.get("checker_message")
    checker_message = raw_checker_msg if isinstance(raw_checker_msg, str) else ""
    exit_code = _optional_int(raw.get("exit_code"), field=f"{field}.exit_code")
    raw_stdout = raw.get("stdout")
    stdout = raw_stdout if isinstance(raw_stdout, str) else ""
    raw_output_path = raw.get("output_path")
    output_path = raw_output_path.strip() if isinstance(raw_output_path, str) else ""
    raw_size_bytes = _optional_int(raw.get("size_bytes"), field=f"{field}.size_bytes")
    raw_sha256 = raw.get("sha256")
    sha256 = raw_sha256.strip() if isinstance(raw_sha256, str) else ""
    raw_stderr = raw.get("stderr")
    stderr = raw_stderr if isinstance(raw_stderr, str) else None
    return CaseResultData(
        case_id=raw_case_id.strip(),
        subtask_id=subtask_id,
        verdict=raw_verdict.strip(),
        time_ms=max(0, raw_time_ms or 0),
        memory_kb=max(0, raw_memory_kb or 0),
        score_ratio=raw_score_ratio if raw_score_ratio is not None else 0.0,
        checker_message=checker_message,
        exit_code=exit_code,
        stdout=stdout,
        stdout_truncated=bool(raw.get("stdout_truncated", False)),
        output_path=output_path,
        size_bytes=max(0, raw_size_bytes or 0),
        sha256=sha256,
        stderr=stderr,
        stderr_truncated=bool(raw.get("stderr_truncated", False)),
    )


def _optional_int(value: Any, *, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractParseError(f"{field} must be an integer")
    return value


def _optional_float(value: Any, *, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractParseError(f"{field} must be a number")
    return float(value)


def parse_result_event(raw: str | bytes | dict[str, Any]) -> JudgeResultEvent:
    if isinstance(raw, (str, bytes)):
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if not raw.strip():
            raise ContractParseError("empty result event payload")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ContractParseError(f"invalid result event JSON: {exc}") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ContractParseError("result event payload must be JSON string, bytes, or dict")

    if not isinstance(data, dict):
        raise ContractParseError("result event payload must be a JSON object")

    schema_version = data.get("schema_version")
    if schema_version != SCHEMA_VERSION_V1:
        raise ContractParseError(f"unsupported schema_version: {schema_version!r}")

    raw_job_id = data.get("job_id")
    if not isinstance(raw_job_id, str) or not raw_job_id.strip():
        raise ContractParseError("missing required field job_id")
    job_id = raw_job_id.strip()

    raw_seq = data.get("seq", 0)
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int):
        raise ContractParseError("seq must be an integer")

    event_type = data.get("event_type")
    if not isinstance(event_type, str) or not event_type.strip():
        raise ContractParseError("missing required field event_type")

    is_final = bool(data.get("is_final", False))

    raw_verdict = data.get("verdict")
    verdict = raw_verdict.strip() if isinstance(raw_verdict, str) and raw_verdict.strip() else None

    raw_error = data.get("error")
    error = raw_error if isinstance(raw_error, str) and raw_error else None

    compile_data: CompileResultData | None = None
    raw_compile = data.get("compile")
    if isinstance(raw_compile, dict):
        compile_data = CompileResultData(
            ok=bool(raw_compile.get("ok", False)),
            message=str(raw_compile.get("message") or ""),
            time_ms=int(raw_compile.get("time_ms") or 0),
        )

    summary_data: JobSummaryData | None = None
    raw_summary = data.get("summary")
    if isinstance(raw_summary, dict):
        summary_data = JobSummaryData(
            time_ms=int(raw_summary.get("time_ms") or 0),
            memory_kb=int(raw_summary.get("memory_kb") or 0),
            raw_score=_optional_float(raw_summary.get("raw_score"), field="summary.raw_score"),
            max_score=_optional_float(raw_summary.get("max_score"), field="summary.max_score"),
        )

    exit_code = _optional_int(data.get("exit_code"), field="exit_code")
    raw_stdout = data.get("stdout")
    stdout = raw_stdout if isinstance(raw_stdout, str) else None
    raw_stderr = data.get("stderr")
    stderr = raw_stderr if isinstance(raw_stderr, str) else None

    case_data: CaseResultData | None = None
    raw_case = data.get("case")
    if raw_case is not None:
        case_data = _parse_case_result(raw_case, field="case")

    cases_list: list[CaseResultData] = []
    raw_cases = data.get("cases")
    if raw_cases is not None:
        if not isinstance(raw_cases, list):
            raise ContractParseError("cases must be a JSON array")
        for idx, item in enumerate(raw_cases):
            cases_list.append(_parse_case_result(item, field=f"cases[{idx}]"))

    return JudgeResultEvent(
        schema_version=schema_version,
        job_id=job_id,
        seq=raw_seq,
        event_type=event_type.strip(),
        is_final=is_final,
        verdict=verdict,
        error=error,
        compile=compile_data,
        summary=summary_data,
        exit_code=exit_code,
        stdout=stdout,
        stdout_truncated=bool(data.get("stdout_truncated", False)),
        stderr=stderr,
        stderr_truncated=bool(data.get("stderr_truncated", False)),
        raw=data,
        case=case_data,
        cases=tuple(cases_list),
    )
