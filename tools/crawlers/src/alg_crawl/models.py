from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SiteName = Literal["luogu", "codeforces", "atcoder"]
AccessLayer = Literal["L1", "L2", "L3"]
DifficultyTier = Literal["easy", "medium", "hard"]
StatementLang = Literal["zh", "en", "ja"]
ConflictPolicy = Literal["skip", "update_statement"]
VisibilityMode = Literal["platform_public", "org_only", "private"]
CheckerMode = Literal["standard", "float_tolerance", "custom_spj"]
ConversionItemStatus = Literal[
    "converted",
    "skipped_unsupported",
    "blocked_unsupported",
    "failed_missing_asset",
    "failed_parse",
]

MAX_IMPORT_BATCH_SIZE = 100
MAX_ASSET_BYTES = 5 * 1024 * 1024
MAX_IMPORT_JSON_BYTES = 16 * 1024 * 1024
MAX_IMPORT_ZIP_ARCHIVE_BYTES = 80 * 1024 * 1024
MAX_DESCRIPTION_MD_BYTES = 1_048_576
MAX_SECTION_MD_BYTES = 262_144


class CrawlerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AntiBotChallengeError(CrawlerError):
    def __init__(self, site: str, url: str, status_code: int | None, reason: str) -> None:
        self.site = site
        self.url = url
        self.status_code = status_code
        self.reason = reason
        detail = (
            f"Halted immediately on {site} ({url}): {reason}"
            f"{f' [HTTP {status_code}]' if status_code is not None else ''}. "
            "Automated CAPTCHA or Turnstile bypass is disabled. "
            "Retry with '--browser' for an interactive local Playwright session "
            "or '--from-html <path>' for offline saved HTML."
        )
        super().__init__("ANTI_BOT_CHALLENGE", detail)


class RateLimitExceededError(CrawlerError):
    def __init__(self, site: str, url: str, status_code: int, attempts: int) -> None:
        self.site = site
        self.url = url
        self.status_code = status_code
        self.attempts = attempts
        super().__init__(
            "RATE_LIMIT_EXCEEDED",
            f"Exhausted {attempts} attempts on {site} ({url}) with HTTP {status_code}",
        )


class LuoguMirrorRejectedError(CrawlerError):
    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(
            "LUOGU_MIRROR_REJECTED",
            f"Luogu mirror problem {target!r} is rejected by default to avoid duplicates; "
            "crawl the canonical source platform or pass --allow-luogu-mirror",
        )


class UnsupportedProblemError(CrawlerError):
    def __init__(self, external_id: str, reason: str) -> None:
        self.external_id = external_id
        self.reason = reason
        super().__init__(
            "UNSUPPORTED_PROBLEM",
            f"Problem {external_id!r} is unsupported ({reason}); pass --force in single mode to import as draft",
        )


class MissingAssetError(CrawlerError):
    def __init__(self, external_id: str, asset_ref: str, detail: str) -> None:
        self.external_id = external_id
        self.asset_ref = asset_ref
        super().__init__(
            "MISSING_ASSET",
            f"Missing asset {asset_ref!r} for problem {external_id!r}: {detail} "
            "(pass --allow-missing-assets to continue with placeholder text)",
        )


class RawHtmlDetectedError(CrawlerError):
    def __init__(self, section: str, snippet: str) -> None:
        self.section = section
        self.snippet = snippet
        super().__init__(
            "RAW_HTML_DETECTED",
            f"Raw HTML tag detected in {section!r}: {snippet!r}",
        )


class ImporterSample(BaseModel):
    input: str = Field(default="", max_length=65536)
    output: str = Field(default="", max_length=65536)
    explanation: str | None = Field(default=None, max_length=32768)


class ImporterStatement(BaseModel):
    description: str
    input_format: str = ""
    output_format: str = ""
    constraints_and_hints: str = ""

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("statement.description must not be blank")
        if len(value.encode("utf-8")) > MAX_DESCRIPTION_MD_BYTES:
            raise ValueError("statement.description exceeds 1 MiB UTF-8 limit")
        return value

    @field_validator("input_format", "output_format", "constraints_and_hints")
    @classmethod
    def _validate_section(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_SECTION_MD_BYTES:
            raise ValueError("statement section exceeds 256 KiB UTF-8 limit")
        return value


class ImporterChecker(BaseModel):
    mode: CheckerMode
    eps: float | None = None


class ImporterProblemItem(BaseModel):
    source_platform: SiteName
    external_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    difficulty: DifficultyTier = "medium"
    source_url: str | None = Field(default=None, max_length=512)
    source_difficulty: str | None = Field(default=None, max_length=64)
    contest_series: str | None = Field(default=None, max_length=64)
    contest_year: int | None = Field(default=None, ge=1970, le=2100)
    time_limit_ms: int = Field(default=1000, ge=100, le=30000)
    memory_limit_kb: int = Field(default=262144, ge=16384, le=2097152)
    strict_limits: bool = False
    topic_tags: list[str] = Field(default_factory=list, max_length=32)
    statement_language: StatementLang = "zh"
    statement: ImporterStatement
    samples: list[ImporterSample] = Field(min_length=1, max_length=20)
    checker: ImporterChecker | None = None

    @field_validator("external_id", "title")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field must not be blank")
        return trimmed


class ImporterPackageEnvelope(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    on_conflict: ConflictPolicy | None = None
    auto_generate_tests: bool | None = None
    auto_translate: bool | None = None
    problems: list[ImporterProblemItem] = Field(min_length=1)


@dataclass
class LocalizedAsset:
    rel_path: str
    filename: str
    data: bytes
    mime_type: str
    original_url: str
    rasterized_from_svg: bool = False
    compressed: bool = False


@dataclass
class ParsedProblemResult:
    item: ImporterProblemItem
    assets: dict[str, LocalizedAsset] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass
class ConversionItemReport:
    external_id: str
    status: ConversionItemStatus
    title: str | None = None
    statement_language: str | None = None
    asset_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error_code: str | None = None
    error: str | None = None


@dataclass
class ConversionReport:
    site: SiteName
    target: str
    mode: Literal["single", "contest"]
    output_path: str | None
    converted: int
    skipped_unsupported: int
    blocked_unsupported: int
    failed: int
    items: list[ConversionItemReport] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "site": self.site,
            "target": self.target,
            "mode": self.mode,
            "output_path": self.output_path,
            "converted": self.converted,
            "skipped_unsupported": self.skipped_unsupported,
            "blocked_unsupported": self.blocked_unsupported,
            "failed": self.failed,
            "items": [
                {
                    "external_id": item.external_id,
                    "status": item.status,
                    "title": item.title,
                    "statement_language": item.statement_language,
                    "asset_count": item.asset_count,
                    "warnings": item.warnings,
                    "error_code": item.error_code,
                    "error": item.error,
                }
                for item in self.items
            ],
        }
