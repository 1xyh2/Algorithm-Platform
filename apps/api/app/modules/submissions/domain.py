from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping
from typing import Any

from app.modules.judge_transport.contract import MAX_SOURCE_CODE_BYTES
from app.modules.problems.limits import SUPPORTED_LANGUAGES

SUBMISSION_STATUSES: frozenset[str] = frozenset({"pending", "compiling", "judging", "finished"})
SUBMISSION_VERDICTS: frozenset[str] = frozenset(
    {"AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "SE", "PA"}
)


class SubmissionValidationError(ValueError):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def normalize_submission_language(language: str) -> str:
    normalized = language.strip().lower()
    if normalized not in SUPPORTED_LANGUAGES:
        allowed = ", ".join(SUPPORTED_LANGUAGES)
        raise SubmissionValidationError(
            422,
            "UNSUPPORTED_LANGUAGE",
            f"Unsupported language '{language}'. Allowed values: {allowed}",
        )
    return normalized


def validate_submission_source_code(source_code: str) -> None:
    if not source_code or not source_code.strip():
        raise SubmissionValidationError(
            422,
            "EMPTY_SOURCE_CODE",
            "Source code must not be empty",
        )
    if len(source_code.encode("utf-8")) > MAX_SOURCE_CODE_BYTES:
        raise SubmissionValidationError(
            413,
            "SOURCE_CODE_TOO_LARGE",
            f"Source code exceeds maximum size of {MAX_SOURCE_CODE_BYTES} bytes",
        )


def normalize_submission_verdict(raw_verdict: str | None) -> str:
    if raw_verdict is None:
        return "SE"
    normalized = raw_verdict.strip().upper()
    if normalized in SUBMISSION_VERDICTS:
        return normalized
    if normalized == "PE":
        return "WA"
    return "SE"


def _round_non_negative_int(value: float | None) -> int | None:
    if value is None or not math.isfinite(value):
        return None
    if value <= 0.0:
        return 0
    return int(math.floor(value + 0.5))


def compute_score_pair(
    raw_score: float | None,
    max_score: float | None,
    *,
    verdict: str,
) -> tuple[int | None, int | None]:
    raw_int = _round_non_negative_int(raw_score)
    max_int = _round_non_negative_int(max_score)
    if raw_int is not None and max_int is not None:
        if raw_int > max_int:
            raw_int = max_int
        if (
            verdict != "AC"
            and raw_score is not None
            and max_score is not None
            and raw_score < max_score
            and max_int > 0
            and raw_int >= max_int
        ):
            raw_int = max_int - 1
    return raw_int, max_int


def compute_next_user_problem_status(
    *,
    existing_status: str | None,
    existing_first_ac_at: dt.datetime | None,
    existing_attempt_count: int,
    verdict: str,
    finished_at: dt.datetime,
) -> tuple[str, dt.datetime | None, int]:
    next_attempt_count = existing_attempt_count + 1
    if existing_status == "ac":
        return "ac", existing_first_ac_at or finished_at, next_attempt_count
    if verdict == "AC":
        return "ac", finished_at, next_attempt_count
    return "attempted", None, next_attempt_count


def submission_events_channel(submission_id: int) -> str:
    return f"submission:events:{submission_id}"


def submission_rate_limit_key(user_id: int) -> str:
    return f"ratelimit:submission:{user_id}"


def profile_analytics_cache_key(user_id: int) -> str:
    return f"profile:analytics:{user_id}"


def format_sse_event(event_name: str, payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event_name}\ndata: {encoded}\n\n"
