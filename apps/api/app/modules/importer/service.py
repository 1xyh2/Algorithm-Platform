from __future__ import annotations

import json
import re
import shutil
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.org_user import utc_now
from app.models.problem import MediaAsset, Problem, ProblemStatement, TopicTag
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.importer.bundles import (
    BundleValidationError,
    build_validated_bundle_spec,
    create_test_bundle_for_problem,
)
from app.modules.importer.schemas import (
    ImportConflictPolicy,
    ProblemImportItemReport,
    ProblemImportReportResponse,
)
from app.modules.importer.zip_safety import (
    ZipEntry,
    ZipLimits,
    ZipSafetyError,
    extract_zip_entries_safely,
    strip_single_wrapper_dir,
)
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.markdown_validation import ALLOWED_SOURCE_PLATFORMS, validate_source_url
from app.modules.problems.media_validation import detect_allowed_image_magic
from app.modules.problems.schemas import (
    LanguageLimitOverridePayload,
    ProblemCreateRequest,
    ProblemDifficulty,
    ProblemSamplePayload,
    ProblemStatementPayload,
    ProblemUpdateRequest,
    ProblemVisibility,
)
from app.modules.problems.service import (
    apply_import_statement_update,
    can_edit_problem,
    can_view_problem,
    create_or_update_problem,
)

SCHEMA_VERSION_V1 = "1.0"
ALLOWED_STATEMENT_LANGUAGES: frozenset[str] = frozenset({"zh", "en", "ja"})
MAX_IMPORT_BATCH_SIZE = 100
MAX_IMPORT_JSON_BYTES = 16 * 1024 * 1024
MAX_IMPORT_ZIP_ARCHIVE_BYTES = 80 * 1024 * 1024
MAX_IMPORT_ZIP_FILE_BYTES = 16 * 1024 * 1024
MAX_IMPORT_ZIP_TOTAL_BYTES = 128 * 1024 * 1024

IMPORT_ZIP_LIMITS = ZipLimits(
    max_archive_bytes=MAX_IMPORT_ZIP_ARCHIVE_BYTES,
    max_file_bytes=MAX_IMPORT_ZIP_FILE_BYTES,
    max_total_uncompressed_bytes=MAX_IMPORT_ZIP_TOTAL_BYTES,
    max_files=5000,
)

_ALLOWED_DIFFICULTIES: frozenset[str] = frozenset({"easy", "medium", "hard"})
_MD_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<inner>[^)]+)\)")
_MD_BQ_PREFIX_RE = re.compile(r"^(?:[ ]{0,3}>[ \t]?)*")
_MD_LIST_ITEM_RE = re.compile(r"^(?P<marker>[ \t]*(?:[-*+]|\d+[.)])[ \t]+)")
_MD_FENCE_OPEN_RE = re.compile(
    r"^(?P<bq>(?:[ ]{0,3}>[ \t]?)*)(?P<list>(?:[ \t]*(?:[-*+]|\d+[.)])[ \t]+)?)(?P<lead>[ \t]*)(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$"
)
_MD_LINK_DEF_LINE_RE = re.compile(
    r"^(?P<indent>(?:[ ]{0,3}>[ \t]?)*[ ]{0,3})\[(?P<label>(?:[^\[\]\\]|\\.)+)\]:(?P<sep>[ \t]*)(?P<rest>[^\r\n]+?)(?P<eol>\r?\n?)$"
)
_MD_LINK_DEF_HEADER_ONLY_RE = re.compile(
    r"^(?P<indent>(?:[ ]{0,3}>[ \t]?)*[ ]{0,3})\[(?P<label>(?:[^\[\]\\]|\\.)+)\]:[ \t]*(?P<eol>\r?\n)$"
)
_MD_NEXT_LINE_TARGET_RE = re.compile(
    r"^(?P<lead>(?:[ ]{0,3}>[ \t]?)*[ \t]*)(?P<rest>[^\r\n]+?)(?P<eol>\r?\n?)$"
)
_MD_TITLE_RE = re.compile(
    r'^(?:"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|\((?:[^()\\]|\\.)*\))$'
)


class ImportEnvelopeError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class ImportItemValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedImportPackage:
    raw_items: tuple[Any, ...]
    envelope_on_conflict: ImportConflictPolicy | None
    envelope_auto_generate_tests: bool | None
    envelope_auto_translate: bool | None
    envelope_statement_language: str | None
    assets_by_rel_path: Mapping[str, bytes]
    testcase_entries: tuple[ZipEntry, ...]


@dataclass(frozen=True)
class ParsedImportItem:
    source_platform: str
    external_id: str | None
    title: str
    difficulty: ProblemDifficulty
    source_url: str | None
    source_difficulty: str | None
    contest_series: str | None
    contest_year: int | None
    time_limit_ms: int
    memory_limit_kb: int
    strict_limits: bool
    language_limit_overrides: dict[str, LanguageLimitOverridePayload] | None
    topic_tags: tuple[str, ...]
    statements: tuple[ProblemStatementPayload, ...]
    statement_language: str
    auto_generate_tests: bool | None
    auto_translate: bool | None
    checker_mode: str | None
    checker_eps: float | int | str | None
    subtasks_raw: Any


def parse_import_json_bytes(raw_bytes: bytes) -> ParsedImportPackage:
    if not raw_bytes:
        raise ImportEnvelopeError("EMPTY_IMPORT_PAYLOAD", "Import JSON payload is empty", status_code=400)
    if len(raw_bytes) > MAX_IMPORT_JSON_BYTES:
        raise ImportEnvelopeError(
            "IMPORT_TOO_LARGE",
            f"Import JSON exceeds maximum allowed size of {MAX_IMPORT_JSON_BYTES} bytes",
            status_code=413,
        )
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ImportEnvelopeError(
            "INVALID_IMPORT_JSON",
            f"Import file is not valid UTF-8 JSON: {exc}",
            status_code=400,
        ) from exc

    return _parse_envelope_object(payload, assets_by_rel_path={}, testcase_entries=())


def parse_import_zip_bytes(raw_bytes: bytes) -> ParsedImportPackage:
    entries = extract_zip_entries_safely(raw_bytes, limits=IMPORT_ZIP_LIMITS)
    normalized = strip_single_wrapper_dir(
        entries,
        keep_top_dirs=frozenset({"assets", "testcases"}),
    )

    problems_json_bytes: bytes | None = None
    assets_by_rel_path: dict[str, bytes] = {}
    testcase_entries: list[ZipEntry] = []

    for entry in normalized:
        if entry.rel_path == "problems.json":
            problems_json_bytes = entry.data
        elif entry.rel_path.startswith("assets/"):
            rel_asset = entry.rel_path[len("assets/") :]
            if rel_asset:
                assets_by_rel_path[rel_asset] = entry.data
        elif entry.rel_path.startswith("testcases/"):
            rel_tc = entry.rel_path[len("testcases/") :]
            if rel_tc:
                testcase_entries.append(ZipEntry(rel_path=rel_tc, data=entry.data))

    if problems_json_bytes is None:
        nested_problems = [
            ZipEntry(rel_path=entry.rel_path[len("problems/") :], data=entry.data)
            for entry in normalized
            if entry.rel_path.startswith("problems/")
        ]
        if any(e.rel_path == "problems.json" for e in nested_problems):
            assets_by_rel_path = {}
            testcase_entries = []
            for entry in nested_problems:
                if entry.rel_path == "problems.json":
                    problems_json_bytes = entry.data
                elif entry.rel_path.startswith("assets/"):
                    rel_asset = entry.rel_path[len("assets/") :]
                    if rel_asset:
                        assets_by_rel_path[rel_asset] = entry.data
                elif entry.rel_path.startswith("testcases/"):
                    rel_tc = entry.rel_path[len("testcases/") :]
                    if rel_tc:
                        testcase_entries.append(ZipEntry(rel_path=rel_tc, data=entry.data))

    if problems_json_bytes is None:
        raise ImportEnvelopeError(
            "MISSING_PROBLEMS_JSON",
            "Import ZIP archive must contain problems.json",
            status_code=422,
        )

    try:
        payload = json.loads(problems_json_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ImportEnvelopeError(
            "INVALID_IMPORT_JSON",
            f"problems.json is not valid UTF-8 JSON: {exc}",
            status_code=422,
        ) from exc

    return _parse_envelope_object(
        payload,
        assets_by_rel_path=assets_by_rel_path,
        testcase_entries=tuple(testcase_entries),
    )


def _parse_optional_statement_language(
    raw_value: Any,
    *,
    error_cls: type[ImportEnvelopeError] | type[ImportItemValidationError],
) -> str | None:
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        raise error_cls(
            "INVALID_STATEMENT_LANGUAGE",
            "statement_language must be one of 'zh', 'en', or 'ja'",
        )
    normalized = raw_value.strip().lower()
    if not normalized:
        return None
    if normalized not in ALLOWED_STATEMENT_LANGUAGES:
        raise error_cls(
            "INVALID_STATEMENT_LANGUAGE",
            f"statement_language must be one of 'zh', 'en', or 'ja' (got {raw_value!r})",
        )
    return normalized


def _parse_envelope_object(
    payload: Any,
    *,
    assets_by_rel_path: Mapping[str, bytes],
    testcase_entries: tuple[ZipEntry, ...],
) -> ParsedImportPackage:
    if not isinstance(payload, dict):
        raise ImportEnvelopeError(
            "INVALID_IMPORT_SCHEMA",
            "Import payload must be a JSON object",
            status_code=422,
        )

    schema_version = payload.get("schema_version")
    if schema_version != SCHEMA_VERSION_V1:
        raise ImportEnvelopeError(
            "UNSUPPORTED_SCHEMA_VERSION",
            f"Unsupported schema_version {schema_version!r}; expected {SCHEMA_VERSION_V1!r}",
            status_code=422,
        )

    raw_conflict = payload.get("on_conflict")
    envelope_on_conflict: ImportConflictPolicy | None = None
    if raw_conflict is not None:
        if raw_conflict not in ("skip", "update_statement"):
            raise ImportEnvelopeError(
                "INVALID_ON_CONFLICT",
                f"Invalid on_conflict policy: {raw_conflict!r}",
                status_code=422,
            )
        envelope_on_conflict = raw_conflict

    envelope_auto_gen: bool | None = None
    if "auto_generate_tests" in payload and payload["auto_generate_tests"] is not None:
        if not isinstance(payload["auto_generate_tests"], bool):
            raise ImportEnvelopeError(
                "INVALID_IMPORT_SCHEMA",
                "auto_generate_tests must be a boolean",
                status_code=422,
            )
        envelope_auto_gen = payload["auto_generate_tests"]

    envelope_auto_translate: bool | None = None
    if "auto_translate" in payload and payload["auto_translate"] is not None:
        if not isinstance(payload["auto_translate"], bool):
            raise ImportEnvelopeError(
                "INVALID_IMPORT_SCHEMA",
                "auto_translate must be a boolean",
                status_code=422,
            )
        envelope_auto_translate = payload["auto_translate"]

    envelope_statement_language = _parse_optional_statement_language(
        payload.get("statement_language"),
        error_cls=ImportEnvelopeError,
    )

    if "problems" in payload:
        raw_problems = payload["problems"]
        if not isinstance(raw_problems, list):
            raise ImportEnvelopeError(
                "INVALID_IMPORT_SCHEMA",
                "problems field must be an array",
                status_code=422,
            )
        if len(raw_problems) == 0:
            raise ImportEnvelopeError(
                "INVALID_IMPORT_BATCH_SIZE",
                "Import batch must contain at least 1 problem",
                status_code=422,
            )
        if len(raw_problems) > MAX_IMPORT_BATCH_SIZE:
            raise ImportEnvelopeError(
                "INVALID_IMPORT_BATCH_SIZE",
                f"Import batch exceeds maximum allowed size of {MAX_IMPORT_BATCH_SIZE} problems",
                status_code=422,
            )
        items = tuple(raw_problems)
    else:
        items = (payload,)

    return ParsedImportPackage(
        raw_items=items,
        envelope_on_conflict=envelope_on_conflict,
        envelope_auto_generate_tests=envelope_auto_gen,
        envelope_auto_translate=envelope_auto_translate,
        envelope_statement_language=envelope_statement_language,
        assets_by_rel_path=assets_by_rel_path,
        testcase_entries=testcase_entries,
    )


def _require_int_in_range(
    obj: Mapping[str, Any],
    field: str,
    *,
    min_val: int,
    max_val: int,
) -> int:
    val = obj.get(field)
    if val is None or isinstance(val, bool) or not isinstance(val, int):
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            f"Missing or non-integer required field '{field}'",
        )
    if not (min_val <= val <= max_val):
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            f"Field '{field}' must be between {min_val} and {max_val} (got {val})",
        )
    return val


def _parse_samples(raw_samples: Any) -> list[ProblemSamplePayload]:
    if not isinstance(raw_samples, list) or len(raw_samples) == 0:
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            "Problem must include at least 1 sample in 'samples'",
        )
    if len(raw_samples) > 20:
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            "Problem may include at most 20 samples",
        )
    out: list[ProblemSamplePayload] = []
    for idx, entry in enumerate(raw_samples):
        if not isinstance(entry, Mapping):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"Sample #{idx + 1} must be an object",
            )
        if not isinstance(entry.get("input"), str) or not isinstance(entry.get("output"), str):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"Sample #{idx + 1} requires string 'input' and 'output' fields",
            )
        explanation = entry.get("explanation")
        if explanation is not None and not isinstance(explanation, str):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"Sample #{idx + 1} explanation must be a string",
            )
        try:
            out.append(
                ProblemSamplePayload(
                    input=entry["input"],
                    output=entry["output"],
                    explanation=explanation,
                )
            )
        except ValueError as exc:
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", str(exc)) from exc
    return out


def _extract_four_sections(
    section_obj: Mapping[str, Any],
    *,
    context_label: str,
) -> tuple[str, str, str, str]:
    pairs = (
        ("description", "description_md"),
        ("input_format", "input_format_md"),
        ("output_format", "output_format_md"),
        ("constraints_and_hints", "constraints_and_hints_md"),
    )
    values: list[str] = []
    for primary, alias in pairs:
        if primary in section_obj:
            raw_val = section_obj[primary]
        elif alias in section_obj:
            raw_val = section_obj[alias]
        else:
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"{context_label} missing required section '{primary}'",
            )
        if not isinstance(raw_val, str):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"{context_label} section '{primary}' must be a string",
            )
        values.append(raw_val)

    if not values[0].strip():
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            f"{context_label} 'description' must not be blank",
        )
    return values[0], values[1], values[2], values[3]


def parse_import_item(
    raw: Any,
    *,
    default_statement_language: str | None = None,
) -> ParsedImportItem:
    if not isinstance(raw, Mapping):
        raise ImportItemValidationError("INVALID_IMPORT_ITEM", "Problem item must be a JSON object")

    raw_platform = raw.get("source_platform")
    if not isinstance(raw_platform, str) or raw_platform.strip().lower() not in ALLOWED_SOURCE_PLATFORMS:
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            f"source_platform must be one of {sorted(ALLOWED_SOURCE_PLATFORMS)}",
        )
    source_platform = raw_platform.strip().lower()

    raw_ext = raw.get("external_id")
    external_id: str | None = None
    if raw_ext is not None:
        if not isinstance(raw_ext, str):
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", "external_id must be a string")
        trimmed_ext = raw_ext.strip()
        if trimmed_ext:
            if len(trimmed_ext) > 128 or "\x00" in trimmed_ext:
                raise ImportItemValidationError("INVALID_IMPORT_ITEM", "Invalid external_id")
            external_id = trimmed_ext

    if source_platform != "local" and not external_id:
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            f"external_id is required when source_platform is {source_platform!r}",
        )

    time_limit_ms = _require_int_in_range(raw, "time_limit_ms", min_val=100, max_val=30000)
    memory_limit_kb = _require_int_in_range(raw, "memory_limit_kb", min_val=16384, max_val=2097152)

    raw_diff = raw.get("difficulty", "medium")
    if not isinstance(raw_diff, str) or raw_diff.strip().lower() not in _ALLOWED_DIFFICULTIES:
        raise ImportItemValidationError(
            "INVALID_IMPORT_ITEM",
            "difficulty must be one of 'easy', 'medium', or 'hard'",
        )
    difficulty: ProblemDifficulty = raw_diff.strip().lower()  # type: ignore[assignment]

    raw_source_url = raw.get("source_url")
    if raw_source_url is not None and not isinstance(raw_source_url, str):
        raise ImportItemValidationError("INVALID_IMPORT_ITEM", "source_url must be a string")
    try:
        source_url = validate_source_url(raw_source_url)
    except ValueError as exc:
        raise ImportItemValidationError("INVALID_IMPORT_ITEM", str(exc)) from exc

    def _opt_str(key: str, max_len: int) -> str | None:
        val = raw.get(key)
        if val is None:
            return None
        if not isinstance(val, str):
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", f"{key} must be a string")
        cleaned = val.strip()
        if not cleaned:
            return None
        if len(cleaned) > max_len:
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                f"{key} must be at most {max_len} characters",
            )
        return cleaned

    source_difficulty = _opt_str("source_difficulty", 64)
    contest_series = _opt_str("contest_series", 64)

    contest_year: int | None = None
    if raw.get("contest_year") is not None:
        contest_year = _require_int_in_range(raw, "contest_year", min_val=1970, max_val=2100)

    strict_limits = raw.get("strict_limits", False)
    if not isinstance(strict_limits, bool):
        raise ImportItemValidationError("INVALID_IMPORT_ITEM", "strict_limits must be a boolean")

    raw_overrides = raw.get("language_limit_overrides")
    overrides: dict[str, LanguageLimitOverridePayload] | None = None
    if raw_overrides is not None:
        if not isinstance(raw_overrides, Mapping):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "language_limit_overrides must be an object",
            )
        parsed_overrides: dict[str, LanguageLimitOverridePayload] = {}
        for lang_key, cfg in raw_overrides.items():
            if not isinstance(lang_key, str) or not isinstance(cfg, Mapping):
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    "language_limit_overrides entries must be objects",
                )
            try:
                parsed_overrides[lang_key] = LanguageLimitOverridePayload(**dict(cfg))
            except ValueError as exc:
                raise ImportItemValidationError("INVALID_IMPORT_ITEM", str(exc)) from exc
        overrides = parsed_overrides or None

    item_auto_gen: bool | None = None
    if "auto_generate_tests" in raw and raw["auto_generate_tests"] is not None:
        if not isinstance(raw["auto_generate_tests"], bool):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "auto_generate_tests must be a boolean",
            )
        item_auto_gen = raw["auto_generate_tests"]

    item_auto_translate: bool | None = None
    if "auto_translate" in raw and raw["auto_translate"] is not None:
        if not isinstance(raw["auto_translate"], bool):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "auto_translate must be a boolean",
            )
        item_auto_translate = raw["auto_translate"]

    item_statement_language = _parse_optional_statement_language(
        raw.get("statement_language"),
        error_cls=ImportItemValidationError,
    )
    resolved_default_stmt_lang = item_statement_language or default_statement_language

    raw_tags = raw.get("topic_tags")
    if raw_tags is None and "tags" in raw:
        raw_tags = raw.get("tags")
    topic_tags: list[str] = []
    if raw_tags is not None:
        if not isinstance(raw_tags, list):
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", "topic_tags must be an array")
        if len(raw_tags) > 32:
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "topic_tags may contain at most 32 entries",
            )
        for tag_val in raw_tags:
            if not isinstance(tag_val, str):
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    "topic_tags entries must be strings",
                )
            trimmed_tag = tag_val.strip()
            if trimmed_tag:
                topic_tags.append(trimmed_tag)

    statements: list[ProblemStatementPayload] = []
    primary_title: str

    if "statements" in raw and raw["statements"] is not None:
        raw_stmts = raw["statements"]
        if not isinstance(raw_stmts, list) or len(raw_stmts) == 0 or len(raw_stmts) > 10:
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "statements must be a non-empty array (1-10 languages)",
            )
        top_samples = raw.get("samples")
        seen_langs: set[str] = set()
        for idx, stmt_raw in enumerate(raw_stmts):
            if not isinstance(stmt_raw, Mapping):
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    f"statements[{idx}] must be an object",
                )
            lang = stmt_raw.get("lang")
            title = stmt_raw.get("title")
            if not isinstance(lang, str) or not isinstance(title, str) or not title.strip():
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    f"statements[{idx}] requires non-blank string 'lang' and 'title'",
                )
            section_source = stmt_raw.get("statement") if isinstance(stmt_raw.get("statement"), Mapping) else stmt_raw
            desc, inp, out, hints = _extract_four_sections(
                section_source,
                context_label=f"statements[{idx}]",
            )
            samples = _parse_samples(
                stmt_raw.get("samples") if stmt_raw.get("samples") is not None else top_samples
            )
            raw_stmt_is_orig = stmt_raw.get("is_original")
            if raw_stmt_is_orig is not None and not isinstance(raw_stmt_is_orig, bool):
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    f"statements[{idx}].is_original must be a boolean",
                )
            raw_trans_src = stmt_raw.get("translation_source")
            if raw_trans_src is not None and raw_trans_src not in ("ai_deepseek", "manual"):
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    f"statements[{idx}].translation_source must be 'ai_deepseek' or 'manual'",
                )
            try:
                stmt_payload = ProblemStatementPayload(
                    lang=lang,
                    title=title,
                    description_md=desc,
                    input_format_md=inp,
                    output_format_md=out,
                    constraints_and_hints_md=hints,
                    samples=samples,
                    is_original=raw_stmt_is_orig,
                    translation_source=raw_trans_src,
                )
            except ValueError as exc:
                raise ImportItemValidationError("INVALID_IMPORT_ITEM", str(exc)) from exc
            if stmt_payload.lang in seen_langs:
                raise ImportItemValidationError(
                    "INVALID_IMPORT_ITEM",
                    f"Duplicate statement language {stmt_payload.lang!r}",
                )
            seen_langs.add(stmt_payload.lang)
            statements.append(stmt_payload)
        if sum(1 for s in statements if s.is_original is True) > 1:
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "At most one statement may be marked is_original=true",
            )
        if resolved_default_stmt_lang is not None:
            if resolved_default_stmt_lang not in seen_langs:
                raise ImportItemValidationError(
                    "INVALID_STATEMENT_LANGUAGE",
                    f"statement_language {resolved_default_stmt_lang!r} not found in statements",
                )
            original_lang = resolved_default_stmt_lang
        else:
            explicit_orig = next((s.lang for s in statements if s.is_original is True), None)
            original_lang = explicit_orig or statements[0].lang
        statements = [
            stmt.model_copy(update={"is_original": stmt.lang == original_lang})
            for stmt in statements
        ]
        resolved_statement_language = original_lang
        raw_top_title = raw.get("title")
        primary_title = (
            raw_top_title.strip()
            if isinstance(raw_top_title, str) and raw_top_title.strip()
            else statements[0].title
        )
    else:
        raw_title = raw.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", "Missing required non-blank 'title'")
        raw_stmt = raw.get("statement")
        if not isinstance(raw_stmt, Mapping):
            raise ImportItemValidationError(
                "INVALID_IMPORT_ITEM",
                "Missing required 4-section 'statement' object",
            )
        desc, inp, out, hints = _extract_four_sections(raw_stmt, context_label="statement")
        samples = _parse_samples(raw.get("samples"))
        explicit_lang = raw.get("lang", raw.get("language"))
        if explicit_lang is not None and not isinstance(explicit_lang, str):
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", "lang must be a string")
        cleaned_explicit_lang = explicit_lang.strip().lower() if isinstance(explicit_lang, str) and explicit_lang.strip() else None
        if (
            item_statement_language is not None
            and cleaned_explicit_lang is not None
            and cleaned_explicit_lang != item_statement_language
        ):
            raise ImportItemValidationError(
                "INVALID_STATEMENT_LANGUAGE",
                f"statement_language {item_statement_language!r} conflicts with lang {cleaned_explicit_lang!r}",
            )
        raw_lang = item_statement_language or cleaned_explicit_lang or default_statement_language or "zh"
        try:
            stmt_payload = ProblemStatementPayload(
                lang=raw_lang,
                title=raw_title,
                description_md=desc,
                input_format_md=inp,
                output_format_md=out,
                constraints_and_hints_md=hints,
                samples=samples,
                is_original=True,
            )
        except ValueError as exc:
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", str(exc)) from exc
        statements.append(stmt_payload)
        resolved_statement_language = stmt_payload.lang
        primary_title = stmt_payload.title

    checker_mode: str | None = None
    checker_eps: float | int | str | None = None
    raw_checker = raw.get("checker")
    if raw_checker is not None:
        if not isinstance(raw_checker, Mapping):
            raise ImportItemValidationError("INVALID_IMPORT_ITEM", "checker must be an object")
        raw_mode = raw_checker.get("mode", raw_checker.get("type"))
        if raw_mode is not None:
            if not isinstance(raw_mode, str):
                raise ImportItemValidationError("INVALID_IMPORT_ITEM", "checker.mode must be a string")
            checker_mode = raw_mode
        if "eps" in raw_checker:
            checker_eps = raw_checker.get("eps")

    return ParsedImportItem(
        source_platform=source_platform,
        external_id=external_id,
        title=primary_title,
        difficulty=difficulty,
        source_url=source_url,
        source_difficulty=source_difficulty,
        contest_series=contest_series,
        contest_year=contest_year,
        time_limit_ms=time_limit_ms,
        memory_limit_kb=memory_limit_kb,
        strict_limits=strict_limits,
        language_limit_overrides=overrides,
        topic_tags=tuple(topic_tags),
        statements=tuple(statements),
        statement_language=resolved_statement_language,
        auto_generate_tests=item_auto_gen,
        auto_translate=item_auto_translate,
        checker_mode=checker_mode,
        checker_eps=checker_eps,
        subtasks_raw=raw.get("subtasks"),
    )


class TopicTagResolver:
    def __init__(self, tags: Sequence[TopicTag]) -> None:
        self._by_slug: dict[str, int] = {}
        self._by_name: dict[str, int] = {}
        self._by_alias: dict[str, int] = {}
        for tag in tags:
            self._by_slug[tag.slug.strip().lower()] = tag.id
            self._by_name[tag.name.strip().lower()] = tag.id
            for alias in tag.aliases_json or []:
                if isinstance(alias, str) and alias.strip():
                    self._by_alias.setdefault(alias.strip().lower(), tag.id)

    def resolve(self, raw_tags: Sequence[str]) -> tuple[list[int], list[str]]:
        resolved_ids: list[int] = []
        seen_ids: set[int] = set()
        warnings: list[str] = []
        for raw in raw_tags:
            key = raw.strip().lower()
            if not key:
                continue
            tag_id = (
                self._by_slug.get(key)
                or self._by_name.get(key)
                or self._by_alias.get(key)
            )
            if tag_id is None:
                warnings.append(f"Unknown topic tag ignored: {raw.strip()}")
                continue
            if tag_id not in seen_ids:
                seen_ids.add(tag_id)
                resolved_ids.append(tag_id)
        return resolved_ids, warnings


def _split_markdown_link_target(inner: str) -> tuple[str, str]:
    stripped = inner.strip()
    if not stripped:
        return "", ""
    if stripped.startswith("<"):
        end = stripped.find(">")
        if end != -1:
            return stripped[1:end].strip(), stripped[end + 1 :].strip()
    parts = stripped.split(None, 1)
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1].strip()


def _collect_item_assets(
    assets_by_rel_path: Mapping[str, bytes],
    *,
    external_id: str | None,
    single_item_batch: bool,
) -> dict[str, bytes]:
    matched: dict[str, bytes] = {}
    if external_id:
        prefix = f"{external_id}/"
        for rel, data in assets_by_rel_path.items():
            if rel.startswith(prefix):
                sub = rel[len(prefix) :]
                if sub:
                    matched[sub] = data
    if not matched and single_item_batch:
        for rel, data in assets_by_rel_path.items():
            if "/" not in rel:
                matched[rel] = data
    return matched


def _collect_item_testcases(
    testcase_entries: Sequence[ZipEntry],
    *,
    external_id: str | None,
    single_item_batch: bool,
) -> list[ZipEntry]:
    if not testcase_entries:
        return []
    matched: list[ZipEntry] = []
    if external_id:
        prefix = f"{external_id}/"
        for entry in testcase_entries:
            if entry.rel_path.startswith(prefix):
                sub = entry.rel_path[len(prefix) :]
                if sub:
                    matched.append(ZipEntry(rel_path=sub, data=entry.data))
    if not matched and single_item_batch:
        has_prefixed_subdir = any(
            "/" in entry.rel_path and entry.rel_path.split("/", 1)[0] not in ("cases", "spj")
            for entry in testcase_entries
        )
        if not has_prefixed_subdir:
            matched = list(testcase_entries)
    return matched


def _resolve_bundled_asset_key(
    raw_target: str,
    *,
    external_id: str | None,
    item_assets: Mapping[str, bytes],
) -> str | None:
    cleaned = raw_target.strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if (
        lower.startswith(("http://", "https://", "mailto:", "data:", "javascript:", "vbscript:", "file:"))
        or cleaned.startswith("/api/v1/assets/")
        or cleaned.startswith("#")
    ):
        return None

    rel = cleaned
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")

    candidates: list[str] = [rel]
    if rel.startswith("assets/"):
        without_assets = rel[len("assets/") :]
        candidates.append(without_assets)
        if external_id and without_assets.startswith(f"{external_id}/"):
            candidates.append(without_assets[len(external_id) + 1 :])
    if external_id and rel.startswith(f"{external_id}/"):
        candidates.append(rel[len(external_id) + 1 :])

    for cand in candidates:
        if cand in item_assets:
            return cand
    return None


def _is_valid_markdown_title(title: str) -> bool:
    return not title or bool(_MD_TITLE_RE.match(title))


def _strip_blockquote_levels(line: str, max_levels: int) -> tuple[int, str]:
    if max_levels <= 0:
        return 0, line
    pos = 0
    depth = 0
    while depth < max_levels:
        m = re.match(r"^[ ]{0,3}>[ \t]?", line[pos:])
        if m is None:
            break
        pos += m.end()
        depth += 1
    return depth, line[pos:]


def _visual_width(prefix: str, start_col: int = 0) -> int:
    col = start_col
    for ch in prefix:
        if ch == "\t":
            col += 4 - (col % 4)
        else:
            col += 1
    return col


def _leading_visual_indent(text: str) -> int:
    col = 0
    for ch in text:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            break
    return col


def _rewrite_markdown_bundled_assets(
    md: str,
    *,
    external_id: str | None,
    item_assets: Mapping[str, bytes],
    resolve_url: Callable[[str], str],
) -> str:
    if not md or ("![" not in md and "]:" not in md):
        return md

    def _repl_inline(match: re.Match[str]) -> str:
        alt = match.group("alt")
        inner = match.group("inner")
        target, title_part = _split_markdown_link_target(inner)
        asset_key = _resolve_bundled_asset_key(
            target,
            external_id=external_id,
            item_assets=item_assets,
        )
        if asset_key is None:
            return match.group(0)
        url = resolve_url(asset_key)
        if title_part:
            return f"![{alt}]({url} {title_part})"
        return f"![{alt}]({url})"

    lines = md.splitlines(keepends=True)
    out: list[str] = []
    # (fence_char, fence_len, fence_bq_depth, fence_min_indent)
    active_fence: tuple[str, int, int, int] | None = None
    active_list_indent = 0
    active_list_bq_depth = 0
    idx = 0

    while idx < len(lines):
        line = lines[idx]
        line_no_eol = line.rstrip("\r\n")
        bq_match = _MD_BQ_PREFIX_RE.match(line_no_eol)
        bq_prefix = bq_match.group(0) if bq_match is not None else ""
        bq_depth = bq_prefix.count(">")
        after_bq = line_no_eol[len(bq_prefix) :]

        if active_fence is not None:
            fence_char, fence_len, fence_bq_depth, fence_min_indent = active_fence
            matched_bq_depth, after_fence_bq = _strip_blockquote_levels(
                line_no_eol, fence_bq_depth
            )
            if matched_bq_depth < fence_bq_depth or (
                fence_min_indent > 0
                and after_fence_bq.strip() != ""
                and _leading_visual_indent(after_fence_bq) < fence_min_indent
            ):
                active_fence = None
                if bq_depth < active_list_bq_depth or (
                    after_bq.strip() != ""
                    and _leading_visual_indent(after_bq) < active_list_indent
                ):
                    active_list_indent = 0
            else:
                remainder = after_fence_bq.lstrip(" \t")
                if (
                    remainder.startswith(fence_char * fence_len)
                    and remainder.rstrip(" \t").strip(fence_char) == ""
                ):
                    active_fence = None
                out.append(line)
                idx += 1
                continue

        if active_list_indent > 0 and (
            bq_depth < active_list_bq_depth
            or (
                after_bq.strip() != ""
                and _leading_visual_indent(after_bq) < active_list_indent
            )
        ):
            active_list_indent = 0

        fence_match = _MD_FENCE_OPEN_RE.match(line_no_eol)
        if fence_match is not None:
            fence = fence_match.group("fence")
            info = fence_match.group("info")
            if not (fence[0] == "`" and "`" in info):
                list_prefix = fence_match.group("list") or ""
                lead = fence_match.group("lead") or ""
                if list_prefix:
                    fence_min_indent = _visual_width(list_prefix)
                    active_list_indent = fence_min_indent
                    active_list_bq_depth = bq_depth
                elif (
                    active_list_indent > 0
                    and bq_depth == active_list_bq_depth
                    and _visual_width(lead) >= active_list_indent
                ):
                    fence_min_indent = active_list_indent
                else:
                    fence_min_indent = 0
                active_fence = (fence[0], len(fence), bq_depth, fence_min_indent)
                out.append(line)
                idx += 1
                continue

        list_match = _MD_LIST_ITEM_RE.match(after_bq)
        if list_match is not None:
            active_list_indent = _visual_width(list_match.group("marker"))
            active_list_bq_depth = bq_depth

        header_only = _MD_LINK_DEF_HEADER_ONLY_RE.match(line)
        if header_only is not None and idx + 1 < len(lines):
            next_line = lines[idx + 1]
            next_no_eol = next_line.rstrip("\r\n")
            if next_no_eol.strip() and _MD_FENCE_OPEN_RE.match(next_no_eol) is None:
                next_match = _MD_NEXT_LINE_TARGET_RE.match(next_line)
                if next_match is not None:
                    target, title_part = _split_markdown_link_target(next_match.group("rest"))
                    if _is_valid_markdown_title(title_part):
                        asset_key = _resolve_bundled_asset_key(
                            target,
                            external_id=external_id,
                            item_assets=item_assets,
                        )
                        if asset_key is not None:
                            url = resolve_url(asset_key)
                            lead = next_match.group("lead")
                            eol = next_match.group("eol")
                            out.append(line)
                            if title_part:
                                out.append(f"{lead}{url} {title_part}{eol}")
                            else:
                                out.append(f"{lead}{url}{eol}")
                            idx += 2
                            continue

        def_match = _MD_LINK_DEF_LINE_RE.match(line)
        if def_match is not None:
            target, title_part = _split_markdown_link_target(def_match.group("rest"))
            if _is_valid_markdown_title(title_part):
                asset_key = _resolve_bundled_asset_key(
                    target,
                    external_id=external_id,
                    item_assets=item_assets,
                )
                if asset_key is not None:
                    url = resolve_url(asset_key)
                    indent = def_match.group("indent")
                    label = def_match.group("label")
                    sep = def_match.group("sep") or " "
                    eol = def_match.group("eol")
                    if title_part:
                        out.append(f"{indent}[{label}]:{sep}{url} {title_part}{eol}")
                    else:
                        out.append(f"{indent}[{label}]:{sep}{url}{eol}")
                    idx += 1
                    continue

        out.append(_MD_IMAGE_RE.sub(_repl_inline, line) if "![" in line else line)
        idx += 1

    return "".join(out)


def _ingest_and_rewrite_item_assets(
    db: Session,
    *,
    ctx: AuthContext,
    target_org_id: int | None,
    external_id: str | None,
    statements: Sequence[ProblemStatementPayload],
    item_assets: Mapping[str, bytes],
    asset_storage: AssetStorage,
    max_asset_bytes: int,
    written_asset_paths: list[str],
) -> list[ProblemStatementPayload]:
    if not item_assets:
        return list(statements)

    validated_assets: dict[str, tuple[bytes, Any]] = {}
    for rel_key, raw_bytes in item_assets.items():
        try:
            detected = detect_allowed_image_magic(raw_bytes, max_bytes=max_asset_bytes)
        except ValueError as exc:
            code = "ASSET_TOO_LARGE" if "maximum allowed size" in str(exc) else "INVALID_IMAGE_FORMAT"
            raise ImportItemValidationError(
                code,
                f"Bundled asset {rel_key!r} rejected: {exc}",
            ) from exc
        validated_assets[rel_key] = (raw_bytes, detected)

    uploaded_url_by_key: dict[str, str] = {}

    def _ensure_uploaded(asset_key: str) -> str:
        existing_url = uploaded_url_by_key.get(asset_key)
        if existing_url is not None:
            return existing_url

        raw_bytes, detected = validated_assets[asset_key]
        public_id = str(uuid.uuid4())
        storage_rel = asset_storage.build_rel_path(public_id, detected.extension)
        asset_storage.write_bytes(storage_rel, raw_bytes)
        written_asset_paths.append(storage_rel)

        asset = MediaAsset(
            public_id=public_id,
            org_id=target_org_id,
            uploaded_by=ctx.actor_user.id,
            problem_id=None,
            mime_type=detected.mime_type,
            size_bytes=detected.size_bytes,
            sha256=detected.sha256,
            storage_rel_path=storage_rel,
            status="pending",
        )
        db.add(asset)
        url = f"/api/v1/assets/{public_id}"
        uploaded_url_by_key[asset_key] = url
        return url

    def _rewrite_markdown(md: str) -> str:
        return _rewrite_markdown_bundled_assets(
            md,
            external_id=external_id,
            item_assets=item_assets,
            resolve_url=_ensure_uploaded,
        )

    rewritten: list[ProblemStatementPayload] = []
    for stmt in statements:
        new_samples = [
            ProblemSamplePayload(
                input=s.input,
                output=s.output,
                explanation=_rewrite_markdown(s.explanation) if s.explanation else s.explanation,
            )
            for s in stmt.samples
        ]
        rewritten.append(
            ProblemStatementPayload(
                lang=stmt.lang,
                title=stmt.title,
                description_md=_rewrite_markdown(stmt.description_md),
                input_format_md=_rewrite_markdown(stmt.input_format_md),
                output_format_md=_rewrite_markdown(stmt.output_format_md),
                constraints_and_hints_md=_rewrite_markdown(stmt.constraints_and_hints_md),
                samples=new_samples,
                is_original=stmt.is_original,
                translation_source=stmt.translation_source,
            )
        )

    if uploaded_url_by_key:
        db.flush()

    return rewritten


def _find_duplicate_problem(
    db: Session,
    *,
    dedup_scope_org_id: int,
    source_platform: str,
    external_id: str | None,
) -> Problem | None:
    if not external_id:
        return None
    return db.execute(
        select(Problem).where(
            Problem.dedup_scope_org_id == dedup_scope_org_id,
            Problem.source_platform == source_platform,
            Problem.external_id == external_id,
        )
    ).scalar_one_or_none()


def _resolve_import_flag(
    item_value: bool | None,
    request_value: bool | None,
    envelope_value: bool | None,
) -> bool:
    if item_value is not None:
        return item_value
    if request_value is not None:
        return request_value
    if envelope_value is not None:
        return envelope_value
    return False


def execute_problem_import(
    db: Session,
    *,
    ctx: AuthContext,
    package: ParsedImportPackage,
    visibility: ProblemVisibility,
    origin_org_id: int | None,
    on_conflict: ImportConflictPolicy,
    asset_storage: AssetStorage,
    testcases_dir: str | Path,
    max_asset_bytes: int,
    require_org_id: int | None = None,
    request_auto_generate_tests: bool | None = None,
    request_auto_translate: bool | None = None,
    request_statement_language: str | None = None,
    on_auto_generate_tests: Callable[[Session, Problem, AuthContext], None] | None = None,
    on_auto_translate: Callable[[Session, Problem, AuthContext], None] | None = None,
) -> ProblemImportReportResponse:
    resolved_default_stmt_lang = _parse_optional_statement_language(
        request_statement_language,
        error_cls=ImportEnvelopeError,
    ) or package.envelope_statement_language

    tags = db.execute(select(TopicTag)).scalars().all()
    tag_resolver = TopicTagResolver(tags)

    dedup_scope_org_id = 0 if visibility == "platform_public" else (origin_org_id or 0)
    target_asset_org_id = None if visibility == "platform_public" else origin_org_id
    single_item_batch = len(package.raw_items) == 1

    item_reports: list[ProblemImportItemReport] = []
    all_warnings: list[str] = []
    created_count = 0
    updated_count = 0
    skipped_count = 0
    failed_count = 0

    for idx, raw_item in enumerate(package.raw_items):
        raw_platform = (
            str(raw_item.get("source_platform"))
            if isinstance(raw_item, Mapping) and raw_item.get("source_platform") is not None
            else None
        )
        raw_ext_id = (
            str(raw_item.get("external_id"))
            if isinstance(raw_item, Mapping) and raw_item.get("external_id") is not None
            else None
        )
        raw_title = (
            str(raw_item.get("title"))
            if isinstance(raw_item, Mapping) and raw_item.get("title") is not None
            else None
        )

        written_asset_paths: list[str] = []
        materialized_bundle_dir: Path | None = None

        try:
            parsed = parse_import_item(
                raw_item,
                default_statement_language=resolved_default_stmt_lang,
            )
            effective_auto_gen = _resolve_import_flag(
                parsed.auto_generate_tests,
                request_auto_generate_tests,
                package.envelope_auto_generate_tests,
            )
            effective_auto_translate = _resolve_import_flag(
                parsed.auto_translate,
                request_auto_translate,
                package.envelope_auto_translate,
            )
            existing = _find_duplicate_problem(
                db,
                dedup_scope_org_id=dedup_scope_org_id,
                source_platform=parsed.source_platform,
                external_id=parsed.external_id,
            )

            if existing is not None and on_conflict == "skip":
                skipped_count += 1
                visible_existing = can_view_problem(ctx, existing)
                item_reports.append(
                    ProblemImportItemReport(
                        index=idx,
                        source_platform=parsed.source_platform,
                        external_id=parsed.external_id,
                        title=parsed.title,
                        status="skipped",
                        problem_id=existing.id if visible_existing else None,
                        problem_code=existing.problem_code if visible_existing else None,
                        statement_language=parsed.statement_language,
                        auto_generate_tests=effective_auto_gen,
                        auto_translate=effective_auto_translate,
                        has_test_bundle=(
                            existing.active_test_bundle_id is not None if visible_existing else False
                        ),
                    )
                )
                continue

            item_assets = _collect_item_assets(
                package.assets_by_rel_path,
                external_id=parsed.external_id,
                single_item_batch=single_item_batch,
            )

            if existing is not None:
                if not can_edit_problem(ctx, existing, require_org_id=require_org_id):
                    raise ImportItemValidationError(
                        "FORBIDDEN",
                        "You do not have permission to update this existing problem",
                    )

                existing_stmts = (
                    db.execute(
                        select(ProblemStatement)
                        .where(ProblemStatement.problem_id == existing.id)
                        .order_by(ProblemStatement.id.asc())
                    )
                    .scalars()
                    .all()
                )
                orig_existing = next((s for s in existing_stmts if s.is_original), None)
                if orig_existing is None and existing_stmts:
                    orig_existing = existing_stmts[0]
                has_non_orig_rows = orig_existing is not None and any(
                    s.id != orig_existing.id for s in existing_stmts
                )
                incoming_orig = next(
                    (s for s in parsed.statements if s.is_original is True),
                    parsed.statements[0],
                )
                statements_for_ingest = (
                    (incoming_orig,)
                    if (
                        orig_existing is not None
                        and (orig_existing.lang != "zh" or has_non_orig_rows)
                    )
                    else parsed.statements
                )

                rewritten_statements = _ingest_and_rewrite_item_assets(
                    db,
                    ctx=ctx,
                    target_org_id=existing.origin_org_id,
                    external_id=parsed.external_id,
                    statements=statements_for_ingest,
                    item_assets=item_assets,
                    asset_storage=asset_storage,
                    max_asset_bytes=max_asset_bytes,
                    written_asset_paths=written_asset_paths,
                )

                source_metadata: dict[str, Any] = {}
                if isinstance(raw_item, Mapping):
                    if "source_url" in raw_item:
                        source_metadata["source_url"] = parsed.source_url
                    if "source_difficulty" in raw_item:
                        source_metadata["source_difficulty"] = parsed.source_difficulty
                    if "contest_series" in raw_item:
                        source_metadata["contest_series"] = parsed.contest_series
                    if "contest_year" in raw_item:
                        source_metadata["contest_year"] = parsed.contest_year

                updated_problem, translation_stale = apply_import_statement_update(
                    db,
                    ctx=ctx,
                    problem=existing,
                    statements=rewritten_statements,
                    source_metadata=source_metadata,
                    commit=False,
                )
                db.commit()
                if (
                    effective_auto_translate
                    and parsed.statement_language != "zh"
                    and on_auto_translate is not None
                ):
                    on_auto_translate(db, updated_problem, ctx)
                updated_count += 1
                update_warnings: list[str] = []
                if translation_stale:
                    stale_msg = "Existing translation preserved and marked stale (translation_stale)"
                    update_warnings.append(stale_msg)
                    label = parsed.external_id or parsed.title
                    all_warnings.append(f"[item #{idx + 1} {label}] {stale_msg}")
                item_reports.append(
                    ProblemImportItemReport(
                        index=idx,
                        source_platform=parsed.source_platform,
                        external_id=parsed.external_id,
                        title=parsed.title,
                        status="updated",
                        problem_id=updated_problem.id,
                        problem_code=updated_problem.problem_code,
                        statement_language=parsed.statement_language,
                        translation_stale=translation_stale,
                        auto_generate_tests=effective_auto_gen,
                        auto_translate=effective_auto_translate,
                        has_test_bundle=updated_problem.active_test_bundle_id is not None,
                        bundle_version=(
                            updated_problem.active_test_bundle.version
                            if updated_problem.active_test_bundle is not None
                            else None
                        ),
                        warnings=update_warnings,
                    )
                )
                continue

            resolved_tag_ids, item_warnings = tag_resolver.resolve(parsed.topic_tags)
            rewritten_statements = _ingest_and_rewrite_item_assets(
                db,
                ctx=ctx,
                target_org_id=target_asset_org_id,
                external_id=parsed.external_id,
                statements=parsed.statements,
                item_assets=item_assets,
                asset_storage=asset_storage,
                max_asset_bytes=max_asset_bytes,
                written_asset_paths=written_asset_paths,
            )

            item_tc_entries = _collect_item_testcases(
                package.testcase_entries,
                external_id=parsed.external_id,
                single_item_batch=single_item_batch,
            )
            bundle_spec = None
            if item_tc_entries:
                bundle_spec = build_validated_bundle_spec(
                    item_tc_entries,
                    checker_mode=parsed.checker_mode,
                    checker_eps=parsed.checker_eps,
                    subtasks_raw=parsed.subtasks_raw,
                )

            create_payload = ProblemCreateRequest(
                visibility=visibility,
                status="draft",
                difficulty=parsed.difficulty,
                source_platform=parsed.source_platform,  # type: ignore[arg-type]
                external_id=parsed.external_id,
                source_url=parsed.source_url,
                source_difficulty=parsed.source_difficulty,
                contest_series=parsed.contest_series,
                contest_year=parsed.contest_year,
                time_limit_ms=parsed.time_limit_ms,
                memory_limit_kb=parsed.memory_limit_kb,
                strict_limits=parsed.strict_limits,
                language_limit_overrides=parsed.language_limit_overrides,
                tag_ids=resolved_tag_ids,
                statements=rewritten_statements,
            )
            created_problem = create_or_update_problem(
                db,
                ctx=ctx,
                payload=create_payload,
                origin_org_id=origin_org_id,
                commit=False,
                testcases_dir=testcases_dir,
            )

            bundle_version: int | None = None
            if bundle_spec is not None:
                bundle, materialized = create_test_bundle_for_problem(
                    db,
                    problem=created_problem,
                    uploaded_by=ctx.actor_user.id,
                    provenance="imported",
                    spec=bundle_spec,
                    testcases_dir=testcases_dir,
                    commit=False,
                )
                materialized_bundle_dir = materialized.final_dir
                bundle_version = bundle.version

            if (
                effective_auto_gen
                and bundle_spec is None
                and on_auto_generate_tests is not None
            ):
                on_auto_generate_tests(db, created_problem, ctx)

            db.commit()
            if (
                effective_auto_translate
                and parsed.statement_language != "zh"
                and on_auto_translate is not None
            ):
                on_auto_translate(db, created_problem, ctx)
            created_count += 1
            for warn in item_warnings:
                label = parsed.external_id or parsed.title
                all_warnings.append(f"[item #{idx + 1} {label}] {warn}")
            item_reports.append(
                ProblemImportItemReport(
                    index=idx,
                    source_platform=parsed.source_platform,
                    external_id=parsed.external_id,
                    title=parsed.title,
                    status="created",
                    problem_id=created_problem.id,
                    problem_code=created_problem.problem_code,
                    statement_language=parsed.statement_language,
                    translation_stale=False,
                    auto_generate_tests=effective_auto_gen,
                    auto_translate=effective_auto_translate,
                    has_test_bundle=bundle_version is not None,
                    bundle_version=bundle_version,
                    warnings=item_warnings,
                )
            )
        except (ImportItemValidationError, BundleValidationError, ZipSafetyError) as exc:
            db.rollback()
            for rel_path in written_asset_paths:
                asset_storage.delete(rel_path)
            if materialized_bundle_dir is not None:
                shutil.rmtree(materialized_bundle_dir, ignore_errors=True)
            failed_count += 1
            item_reports.append(
                ProblemImportItemReport(
                    index=idx,
                    source_platform=raw_platform,
                    external_id=raw_ext_id,
                    title=raw_title,
                    status="failed",
                    error_code=exc.code,
                    error=exc.message,
                )
            )
        except ApiError as exc:
            db.rollback()
            for rel_path in written_asset_paths:
                asset_storage.delete(rel_path)
            if materialized_bundle_dir is not None:
                shutil.rmtree(materialized_bundle_dir, ignore_errors=True)
            failed_count += 1
            item_reports.append(
                ProblemImportItemReport(
                    index=idx,
                    source_platform=raw_platform,
                    external_id=raw_ext_id,
                    title=raw_title,
                    status="failed",
                    error_code=exc.code,
                    error=exc.detail,
                )
            )
        except Exception as exc:
            db.rollback()
            for rel_path in written_asset_paths:
                asset_storage.delete(rel_path)
            if materialized_bundle_dir is not None:
                shutil.rmtree(materialized_bundle_dir, ignore_errors=True)
            failed_count += 1
            item_reports.append(
                ProblemImportItemReport(
                    index=idx,
                    source_platform=raw_platform,
                    external_id=raw_ext_id,
                    title=raw_title,
                    status="failed",
                    error_code="IMPORT_ITEM_FAILED",
                    error=str(exc),
                )
            )

    return ProblemImportReportResponse(
        schema_version=SCHEMA_VERSION_V1,
        on_conflict=on_conflict,
        total=len(package.raw_items),
        created=created_count,
        updated=updated_count,
        skipped=skipped_count,
        failed=failed_count,
        warnings=all_warnings,
        items=item_reports,
        imported_at=utc_now(),
    )
