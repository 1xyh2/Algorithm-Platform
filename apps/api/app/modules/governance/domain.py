from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.modules.governance.schemas import EditProposalType
from app.modules.problems.limits import SUPPORTED_LANGUAGES
from app.modules.problems.markdown_validation import validate_source_url
from app.modules.problems.schemas import (
    MAX_DESCRIPTION_MD_BYTES,
    MAX_STATEMENT_SECTION_MD_BYTES,
    LanguageLimitOverridePayload,
    ProblemDifficulty,
    ProblemSamplePayload,
    ProblemStatementPayload,
)

AUTO_DOWNGRADE_DISTINCT_STUDENT_THRESHOLD = 3
_LANG_RE = re.compile(r"^[a-z]{2}(?:-[a-z0-9]{1,8})?$")


class GovernanceValidationError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def should_auto_downgrade_problem(
    *,
    problem_status: str,
    bundle_provenance: str | None,
    bundle_verified_by: int | None,
    in_active_contest: bool,
    distinct_open_student_reporters: int,
) -> bool:
    return (
        problem_status == "published"
        and bundle_provenance == "ai_generated"
        and bundle_verified_by is None
        and not in_active_contest
        and distinct_open_student_reporters >= AUTO_DOWNGRADE_DISTINCT_STUDENT_THRESHOLD
    )


class _SingleStatementPatch(BaseModel):
    lang: str = Field(default="zh", min_length=2, max_length=16)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description_md: str | None = Field(default=None, max_length=MAX_DESCRIPTION_MD_BYTES)
    input_format_md: str | None = Field(default=None, max_length=MAX_STATEMENT_SECTION_MD_BYTES)
    output_format_md: str | None = Field(default=None, max_length=MAX_STATEMENT_SECTION_MD_BYTES)
    constraints_and_hints_md: str | None = Field(
        default=None,
        max_length=MAX_STATEMENT_SECTION_MD_BYTES,
    )
    samples: list[ProblemSamplePayload] | None = Field(default=None, max_length=20)

    @field_validator("lang")
    @classmethod
    def _clean_lang(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not _LANG_RE.match(normalized):
            raise ValueError("Language code must be a valid tag such as 'zh' or 'en'")
        return normalized

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Statement title must not be blank")
        return trimmed

    @field_validator("description_md")
    @classmethod
    def _validate_desc_bytes(cls, value: str | None) -> str | None:
        if value is not None and len(value.encode("utf-8")) > MAX_DESCRIPTION_MD_BYTES:
            raise ValueError(
                f"description_md must be at most {MAX_DESCRIPTION_MD_BYTES} UTF-8 bytes"
            )
        return value

    @field_validator("input_format_md", "output_format_md", "constraints_and_hints_md")
    @classmethod
    def _validate_section_bytes(cls, value: str | None) -> str | None:
        if value is not None and len(value.encode("utf-8")) > MAX_STATEMENT_SECTION_MD_BYTES:
            raise ValueError(
                f"Statement section must be at most {MAX_STATEMENT_SECTION_MD_BYTES} UTF-8 bytes"
            )
        return value


class _LimitsPatch(BaseModel):
    time_limit_ms: int | None = Field(default=None, ge=100, le=30000)
    memory_limit_kb: int | None = Field(default=None, ge=16384, le=2097152)
    strict_limits: bool | None = None
    language_limit_overrides: dict[str, LanguageLimitOverridePayload] | None = None
    difficulty: ProblemDifficulty | None = None

    @field_validator("language_limit_overrides")
    @classmethod
    def _clean_overrides(
        cls,
        overrides: dict[str, LanguageLimitOverridePayload] | None,
    ) -> dict[str, LanguageLimitOverridePayload] | None:
        if overrides is None:
            return None
        normalized: dict[str, LanguageLimitOverridePayload] = {}
        for raw_lang, cfg in overrides.items():
            lang = raw_lang.strip().lower()
            if lang not in SUPPORTED_LANGUAGES:
                raise ValueError(f"Unsupported language override key: {raw_lang!r}")
            if cfg.time_limit_ms is None and cfg.memory_limit_kb is None:
                continue
            normalized[lang] = cfg
        return normalized or None


class _TagsPatch(BaseModel):
    tag_ids: list[int] = Field(max_length=32)

    @field_validator("tag_ids")
    @classmethod
    def _clean_tag_ids(cls, value: list[int]) -> list[int]:
        deduped: list[int] = []
        seen: set[int] = set()
        for tid in value:
            if tid <= 0:
                raise ValueError("tag_ids must contain positive integers")
            if tid not in seen:
                seen.add(tid)
                deduped.append(tid)
        return deduped


class _TestdataNotePatch(BaseModel):
    note: str = Field(min_length=1, max_length=16384)
    affected_cases: list[str] | None = Field(default=None, max_length=100)
    suggested_fix: str | None = Field(default=None, max_length=8192)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("note must not be blank")
        return trimmed


class _GeneralPatch(BaseModel):
    note: str | None = Field(default=None, max_length=16384)
    difficulty: ProblemDifficulty | None = None
    source_url: str | None = Field(default=None, max_length=512)
    source_difficulty: str | None = Field(default=None, max_length=64)
    contest_series: str | None = Field(default=None, max_length=64)
    contest_year: int | None = Field(default=None, ge=1970, le=2100)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    @field_validator("source_url")
    @classmethod
    def _clean_source_url(cls, value: str | None) -> str | None:
        return validate_source_url(value)

    @field_validator("source_difficulty", "contest_series")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None


def validate_edit_proposal_patch(
    proposal_type: EditProposalType,
    raw_patch: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(raw_patch, dict):
        raise GovernanceValidationError(
            "INVALID_EDIT_PROPOSAL_PATCH",
            "patch_json must be a JSON object",
        )

    try:
        if proposal_type == "statement":
            if "statements" in raw_patch:
                raw_stmts = raw_patch.get("statements")
                if not isinstance(raw_stmts, list) or not raw_stmts or len(raw_stmts) > 10:
                    raise GovernanceValidationError(
                        "INVALID_EDIT_PROPOSAL_PATCH",
                        "statement proposal 'statements' must contain 1 to 10 entries",
                    )
                parsed_stmts = [ProblemStatementPayload.model_validate(item) for item in raw_stmts]
                langs = [s.lang for s in parsed_stmts]
                if len(langs) != len(set(langs)):
                    raise GovernanceValidationError(
                        "INVALID_EDIT_PROPOSAL_PATCH",
                        "Statement languages in patch_json must be unique",
                    )
                if sum(1 for s in parsed_stmts if s.is_original is True) > 1:
                    raise GovernanceValidationError(
                        "INVALID_EDIT_PROPOSAL_PATCH",
                        "At most one statement may be marked as is_original",
                    )
                return {
                    "statements": [
                        s.model_dump(mode="json", exclude_none=True) for s in parsed_stmts
                    ]
                }

            parsed_single = _SingleStatementPatch.model_validate(raw_patch)
            changed_fields = parsed_single.model_fields_set - {"lang"}
            if not changed_fields:
                raise GovernanceValidationError(
                    "INVALID_EDIT_PROPOSAL_PATCH",
                    "Statement patch must modify at least one statement field",
                )
            out: dict[str, Any] = {"lang": parsed_single.lang}
            for field in (
                "title",
                "description_md",
                "input_format_md",
                "output_format_md",
                "constraints_and_hints_md",
                "samples",
            ):
                if field in parsed_single.model_fields_set:
                    val = getattr(parsed_single, field)
                    if field == "samples" and val is not None:
                        out["samples"] = [s.model_dump(mode="json", exclude_none=True) for s in val]
                    elif val is not None:
                        out[field] = val
            return out

        if proposal_type == "limits":
            parsed_limits = _LimitsPatch.model_validate(raw_patch)
            if not parsed_limits.model_fields_set:
                raise GovernanceValidationError(
                    "INVALID_EDIT_PROPOSAL_PATCH",
                    "Limits patch must include at least one limit field",
                )
            return parsed_limits.model_dump(
                mode="json",
                include=parsed_limits.model_fields_set,
            )

        if proposal_type == "tags":
            parsed_tags = _TagsPatch.model_validate(raw_patch)
            return {"tag_ids": parsed_tags.tag_ids}

        if proposal_type == "testdata_note":
            parsed_note = _TestdataNotePatch.model_validate(raw_patch)
            return parsed_note.model_dump(mode="json", exclude_none=True)

        if proposal_type == "general":
            parsed_general = _GeneralPatch.model_validate(raw_patch)
            if not parsed_general.model_fields_set:
                raise GovernanceValidationError(
                    "INVALID_EDIT_PROPOSAL_PATCH",
                    "General proposal patch must include at least one field or note",
                )
            return parsed_general.model_dump(
                mode="json",
                include=parsed_general.model_fields_set,
            )
    except ValidationError as exc:
        first_err = exc.errors()[0]["msg"] if exc.errors() else str(exc)
        raise GovernanceValidationError(
            "INVALID_EDIT_PROPOSAL_PATCH",
            f"Invalid patch_json for proposal_type '{proposal_type}': {first_err}",
        ) from exc

    raise GovernanceValidationError(
        "INVALID_EDIT_PROPOSAL_PATCH",
        f"Unsupported proposal_type: {proposal_type!r}",
    )
