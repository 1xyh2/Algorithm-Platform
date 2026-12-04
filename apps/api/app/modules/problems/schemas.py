from __future__ import annotations

import datetime as dt
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.problems.limits import SUPPORTED_LANGUAGES
from app.modules.problems.markdown_validation import normalize_slug, validate_source_url

ProblemVisibility = Literal["private", "org_only", "platform_public"]
ProblemStatus = Literal["draft", "published", "archived"]
ProblemDifficulty = Literal["easy", "medium", "hard"]
SourcePlatform = Literal["luogu", "codeforces", "atcoder", "local"]
TestBundleProvenance = Literal["manual", "imported", "ai_generated"]
TranslationSource = Literal["ai_deepseek", "manual"]
StatementLanguage = Literal["zh", "en", "ja"]
UserProblemStatusValue = Literal["ac", "attempted", "unattempted"]

_LANG_RE = re.compile(r"^[a-z]{2}(?:-[a-z0-9]{1,8})?$")
MAX_DESCRIPTION_MD_BYTES = 1_048_576
MAX_STATEMENT_SECTION_MD_BYTES = 262_144


class TopicTagSummary(BaseModel):
    id: int
    parent_id: int | None
    slug: str
    name: str
    aliases: list[str]
    sort_order: int


class TopicTagCreateRequest(BaseModel):
    parent_id: int | None = None
    slug: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    aliases: list[str] = Field(default_factory=list, max_length=32)
    sort_order: int = Field(default=0, ge=-10000, le=100000)

    @field_validator("slug")
    @classmethod
    def _clean_slug(cls, value: str) -> str:
        return normalize_slug(value)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Tag name must not be blank")
        return trimmed

    @field_validator("aliases")
    @classmethod
    def _clean_aliases(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in values:
            trimmed = raw.strip()
            if not trimmed:
                continue
            if len(trimmed) > 64:
                raise ValueError("Each alias must be at most 64 characters")
            key = trimmed.lower()
            if key not in seen:
                seen.add(key)
                out.append(trimmed)
        return out


class TopicTagUpdateRequest(BaseModel):
    parent_id: int | None = None
    slug: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=64)
    aliases: list[str] | None = Field(default=None, max_length=32)
    sort_order: int | None = Field(default=None, ge=-10000, le=100000)

    @field_validator("slug")
    @classmethod
    def _clean_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_slug(value)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Tag name must not be blank")
        return trimmed

    @field_validator("aliases")
    @classmethod
    def _clean_aliases(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        out: list[str] = []
        seen: set[str] = set()
        for raw in values:
            trimmed = raw.strip()
            if not trimmed:
                continue
            if len(trimmed) > 64:
                raise ValueError("Each alias must be at most 64 characters")
            key = trimmed.lower()
            if key not in seen:
                seen.add(key)
                out.append(trimmed)
        return out


class MediaAssetUploadResponse(BaseModel):
    public_id: str
    url: str
    mime_type: str
    size_bytes: int
    status: str


class ProblemSamplePayload(BaseModel):
    input: str = Field(default="", max_length=65536)
    output: str = Field(default="", max_length=65536)
    explanation: str | None = Field(default=None, max_length=32768)


class ProblemStatementPayload(BaseModel):
    lang: str = Field(min_length=2, max_length=16)
    title: str = Field(min_length=1, max_length=255)
    description_md: str = Field(default="", max_length=MAX_DESCRIPTION_MD_BYTES)
    input_format_md: str = Field(default="", max_length=MAX_STATEMENT_SECTION_MD_BYTES)
    output_format_md: str = Field(default="", max_length=MAX_STATEMENT_SECTION_MD_BYTES)
    constraints_and_hints_md: str = Field(default="", max_length=MAX_STATEMENT_SECTION_MD_BYTES)
    samples: list[ProblemSamplePayload] = Field(default_factory=list, max_length=20)
    is_original: bool | None = None
    translation_source: TranslationSource | None = None

    @field_validator("lang")
    @classmethod
    def _clean_lang(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not _LANG_RE.match(normalized):
            raise ValueError("Language code must be a valid tag such as 'zh' or 'en'")
        return normalized

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Statement title must not be blank")
        return trimmed

    @field_validator("description_md")
    @classmethod
    def _validate_description_md_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_DESCRIPTION_MD_BYTES:
            raise ValueError(
                f"description_md must be at most {MAX_DESCRIPTION_MD_BYTES} UTF-8 bytes"
            )
        return value

    @field_validator("input_format_md", "output_format_md", "constraints_and_hints_md")
    @classmethod
    def _validate_section_md_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_STATEMENT_SECTION_MD_BYTES:
            raise ValueError(
                f"Statement section must be at most {MAX_STATEMENT_SECTION_MD_BYTES} UTF-8 bytes"
            )
        return value


class LanguageLimitOverridePayload(BaseModel):
    time_limit_ms: int | None = Field(default=None, ge=100, le=60000)
    memory_limit_kb: int | None = Field(default=None, ge=16384, le=4194304)


def _validate_overrides(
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


def _clean_optional_text(value: str | None, *, max_len: int) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_len:
        raise ValueError(f"Field must be at most {max_len} characters")
    return trimmed


class ProblemCreateRequest(BaseModel):
    visibility: ProblemVisibility = "org_only"
    status: ProblemStatus | None = None
    difficulty: ProblemDifficulty = "medium"
    source_platform: SourcePlatform | None = "local"
    external_id: str | None = Field(default=None, max_length=128)
    source_url: str | None = Field(default=None, max_length=512)
    source_difficulty: str | None = Field(default=None, max_length=64)
    contest_series: str | None = Field(default=None, max_length=64)
    contest_year: int | None = Field(default=None, ge=1970, le=2100)
    time_limit_ms: int = Field(default=1000, ge=100, le=30000)
    memory_limit_kb: int = Field(default=262144, ge=16384, le=2097152)
    strict_limits: bool = False
    language_limit_overrides: dict[str, LanguageLimitOverridePayload] | None = None
    tag_ids: list[int] = Field(default_factory=list, max_length=32)
    statements: list[ProblemStatementPayload] = Field(min_length=1, max_length=10)

    @field_validator("external_id")
    @classmethod
    def _clean_external_id(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=128)

    @field_validator("source_url")
    @classmethod
    def _clean_source_url(cls, value: str | None) -> str | None:
        return validate_source_url(value)

    @field_validator("source_difficulty")
    @classmethod
    def _clean_source_difficulty(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=64)

    @field_validator("contest_series")
    @classmethod
    def _clean_contest_series(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=64)

    @field_validator("language_limit_overrides")
    @classmethod
    def _clean_overrides(
        cls, value: dict[str, LanguageLimitOverridePayload] | None
    ) -> dict[str, LanguageLimitOverridePayload] | None:
        return _validate_overrides(value)

    @model_validator(mode="after")
    def _validate_unique_langs(self) -> ProblemCreateRequest:
        langs = [stmt.lang for stmt in self.statements]
        if len(langs) != len(set(langs)):
            raise ValueError("Statement languages must be unique per problem")
        if sum(1 for stmt in self.statements if stmt.is_original is True) > 1:
            raise ValueError("At most one statement may be marked as is_original")
        return self


class ProblemUpdateRequest(BaseModel):
    visibility: ProblemVisibility | None = None
    status: ProblemStatus | None = None
    difficulty: ProblemDifficulty | None = None
    source_platform: SourcePlatform | None = None
    external_id: str | None = Field(default=None, max_length=128)
    source_url: str | None = Field(default=None, max_length=512)
    source_difficulty: str | None = Field(default=None, max_length=64)
    contest_series: str | None = Field(default=None, max_length=64)
    contest_year: int | None = Field(default=None, ge=1970, le=2100)
    time_limit_ms: int | None = Field(default=None, ge=100, le=30000)
    memory_limit_kb: int | None = Field(default=None, ge=16384, le=2097152)
    strict_limits: bool | None = None
    language_limit_overrides: dict[str, LanguageLimitOverridePayload] | None = None
    tag_ids: list[int] | None = Field(default=None, max_length=32)
    statements: list[ProblemStatementPayload] | None = Field(
        default=None, min_length=1, max_length=10
    )

    @field_validator("external_id")
    @classmethod
    def _clean_external_id(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=128)

    @field_validator("source_url")
    @classmethod
    def _clean_source_url(cls, value: str | None) -> str | None:
        return validate_source_url(value)

    @field_validator("source_difficulty")
    @classmethod
    def _clean_source_difficulty(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=64)

    @field_validator("contest_series")
    @classmethod
    def _clean_contest_series(cls, value: str | None) -> str | None:
        return _clean_optional_text(value, max_len=64)

    @field_validator("language_limit_overrides")
    @classmethod
    def _clean_overrides(
        cls, value: dict[str, LanguageLimitOverridePayload] | None
    ) -> dict[str, LanguageLimitOverridePayload] | None:
        return _validate_overrides(value)

    @model_validator(mode="after")
    def _validate_unique_langs(self) -> ProblemUpdateRequest:
        if self.statements is not None:
            langs = [stmt.lang for stmt in self.statements]
            if len(langs) != len(set(langs)):
                raise ValueError("Statement languages must be unique per problem")
            if sum(1 for stmt in self.statements if stmt.is_original is True) > 1:
                raise ValueError("At most one statement may be marked as is_original")
        return self


class EffectiveLimitResponse(BaseModel):
    time_limit_ms: int
    memory_limit_kb: int


class TestBundleSummary(BaseModel):
    id: int
    bundle_id: str
    version: int
    provenance: TestBundleProvenance
    checker_type: str
    checker_config: dict[str, Any] | None = None
    testcase_count: int
    total_size_bytes: int
    manifest_sha256: str
    verified_by: int | None = None
    verified_by_username: str | None = None
    verified_at: dt.datetime | None = None
    created_at: dt.datetime


class ProblemStatementResponse(BaseModel):
    id: int
    lang: str
    is_original: bool = False
    is_stale: bool = False
    translation_source: TranslationSource | None = None
    translated_by: int | None = None
    title: str
    description_md: str
    input_format_md: str
    output_format_md: str
    constraints_and_hints_md: str
    samples: list[ProblemSamplePayload]


class ProblemListItemResponse(BaseModel):
    id: int
    problem_code: str
    title: str
    available_langs: list[str]
    original_lang: str | None = None
    has_zh_translation: bool = False
    translation_stale: bool = False
    visibility: ProblemVisibility
    status: ProblemStatus
    origin_org_id: int | None
    created_by: int
    source_platform: str | None
    external_id: str | None
    source_url: str | None
    source_difficulty: str | None
    difficulty: ProblemDifficulty
    contest_series: str | None
    contest_year: int | None
    time_limit_ms: int
    memory_limit_kb: int
    strict_limits: bool
    has_test_bundle: bool
    active_test_bundle_id: int | None
    submission_count: int
    accepted_count: int
    user_status: UserProblemStatusValue = "unattempted"
    tags: list[TopicTagSummary]
    created_at: dt.datetime
    updated_at: dt.datetime


class ProblemListResponse(BaseModel):
    items: list[ProblemListItemResponse]
    total: int
    page: int
    page_size: int


class ProblemDetailResponse(ProblemListItemResponse):
    active_bundle_id: int | None = None
    language_limit_overrides: dict[str, LanguageLimitOverridePayload] | None
    effective_limits: dict[str, EffectiveLimitResponse]
    statements: list[ProblemStatementResponse]
    active_test_bundle: TestBundleSummary | None
