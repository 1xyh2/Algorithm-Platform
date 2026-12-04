from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.modules.llm.client import LlmMessage
from app.modules.llm.errors import LLM_INVALID_RESPONSE, LlmGatewayError
from app.modules.llm.parsing import extract_json_object
from app.modules.problems.schemas import (
    MAX_DESCRIPTION_MD_BYTES,
    MAX_STATEMENT_SECTION_MD_BYTES,
)

TranslationStatusValue = Literal[
    "idle",
    "queued",
    "running",
    "succeeded",
    "warning_draft",
    "failed",
]

TranslationTrigger = Literal["manual", "auto_import"]

TASK_TAG_TRANSLATE = "[TASK:TRANSLATE_STATEMENT]"
TASK_TAG_TRANSLATE_RETRY = "[TASK:TRANSLATE_STATEMENT_RETRY]"

_BQ_PREFIX_RE = re.compile(r"^(?:[ ]{0,3}>[ \t]?)*")
_FENCE_OPEN_RE = re.compile(
    r"^(?P<bq>(?:[ ]{0,3}>[ \t]?)*)(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$"
)

_API_ASSET_LINK_RE = re.compile(r"/api/v1/assets/[A-Za-z0-9._/%-]+")
_REL_ASSET_LINK_RE = re.compile(r"(?<![A-Za-z0-9_/-])(?:\./)?assets/[A-Za-z0-9._/%-]+")

_HTML_COMMENT_OR_DECL_RE = re.compile(r"<!--|<!DOCTYPE\b|<!\[CDATA\[|<\?", re.IGNORECASE)
_HTML_CLOSE_TAG_RE = re.compile(r"</[A-Za-z][A-Za-z0-9-]*\s*>")
_HTML_SIMPLE_OPEN_TAG_RE = re.compile(r"<[A-Za-z][A-Za-z0-9-]*\s*/?>")
_HTML_ATTR_OPEN_TAG_RE = re.compile(
    r"""<[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))+\s*/?>"""
)
_HTML_KNOWN_TAG_BOOL_ATTR_RE = re.compile(
    r"<(?P<tag>a|abbr|article|aside|audio|b|blockquote|body|br|button|canvas|caption|code|col|colgroup|details|div|dl|dt|dd|em|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|i|iframe|img|input|ins|del|kbd|label|legend|li|link|main|mark|meta|nav|noscript|object|ol|option|p|param|picture|pre|progress|q|s|script|section|select|small|source|span|strong|style|sub|summary|sup|svg|table|tbody|td|template|textarea|tfoot|th|thead|time|title|tr|track|u|ul|var|video|wbr)(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)+\s*/?>",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OriginalSample:
    input_text: str
    output_text: str
    explanation: str | None = None


@dataclass(frozen=True)
class OriginalStatementSource:
    problem_id: int
    problem_code: str
    lang: str
    title: str
    description_md: str
    input_format_md: str
    output_format_md: str
    constraints_and_hints_md: str
    samples: tuple[OriginalSample, ...]


@dataclass(frozen=True)
class TranslatableSampleExplanation:
    index: int
    explanation: str


@dataclass(frozen=True)
class TranslatableStatementInput:
    source_lang: str
    title: str
    description_md: str
    input_format_md: str
    output_format_md: str
    constraints_and_hints_md: str
    sample_explanations: tuple[TranslatableSampleExplanation, ...]


@dataclass(frozen=True)
class TranslatedStatementDraft:
    title: str
    description_md: str
    input_format_md: str
    output_format_md: str
    constraints_and_hints_md: str
    sample_explanations: tuple[str | None, ...]


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    errors: tuple[str, ...]


def extract_translatable_input(source: OriginalStatementSource) -> TranslatableStatementInput:
    explanations: list[TranslatableSampleExplanation] = []
    for idx, sample in enumerate(source.samples):
        if sample.explanation is not None and sample.explanation.strip():
            explanations.append(
                TranslatableSampleExplanation(index=idx, explanation=sample.explanation)
            )
    return TranslatableStatementInput(
        source_lang=source.lang,
        title=source.title,
        description_md=source.description_md,
        input_format_md=source.input_format_md,
        output_format_md=source.output_format_md,
        constraints_and_hints_md=source.constraints_and_hints_md,
        sample_explanations=tuple(explanations),
    )


def build_translation_messages(
    translatable: TranslatableStatementInput,
    *,
    retry_errors: Sequence[str] = (),
    previous_draft: TranslatedStatementDraft | None = None,
) -> list[LlmMessage]:
    system_prompt = (
        "You are an expert competitive programming translator converting algorithm problem statements "
        "into clear, idiomatic Simplified Chinese (zh). "
        "Return ONLY a single valid JSON object with keys: "
        "title, description_md, input_format_md, output_format_md, constraints_and_hints_md, sample_explanations. "
        "Strict rules: "
        "1) Preserve all mathematical formulas in balanced $...$ and $$...$$ LaTeX delimiters. "
        "2) Preserve all fenced code blocks (``` or ~~~) balanced. "
        "3) Output ZERO raw HTML tags (use pure Markdown and LaTeX only). "
        "4) Preserve every /api/v1/assets/... and assets/... image link verbatim without altering or dropping any link. "
        "5) Do not invent or modify sample inputs or outputs; only translate the provided sample_explanations entries."
    )

    payload: dict[str, Any] = {
        "source_language": translatable.source_lang,
        "target_language": "zh",
        "title": translatable.title,
        "description_md": translatable.description_md,
        "input_format_md": translatable.input_format_md,
        "output_format_md": translatable.output_format_md,
        "constraints_and_hints_md": translatable.constraints_and_hints_md,
        "sample_explanations": [
            {"index": item.index, "explanation": item.explanation}
            for item in translatable.sample_explanations
        ],
    }

    if retry_errors:
        error_lines = "\n".join(f"- {err}" for err in retry_errors)
        prev_block = ""
        if previous_draft is not None:
            prev_payload = {
                "title": previous_draft.title,
                "description_md": previous_draft.description_md,
                "input_format_md": previous_draft.input_format_md,
                "output_format_md": previous_draft.output_format_md,
                "constraints_and_hints_md": previous_draft.constraints_and_hints_md,
                "sample_explanations": [
                    {"index": idx, "explanation": exp}
                    for idx, exp in enumerate(previous_draft.sample_explanations)
                    if exp is not None
                ],
            }
            prev_block = (
                "\nPrevious invalid translation JSON:\n"
                f"{json.dumps(prev_payload, ensure_ascii=False, indent=2)}\n"
            )
        user_content = (
            f"{TASK_TAG_TRANSLATE_RETRY}\n"
            "Your previous Chinese translation failed deterministic post-validation.\n"
            f"Validation errors to fix:\n{error_lines}\n"
            f"{prev_block}\n"
            "Authoritative original statement JSON:\n"
            f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
            "Fix every listed error and return ONLY the corrected JSON object."
        )
    else:
        user_content = (
            f"{TASK_TAG_TRANSLATE}\n"
            "Translate the following problem statement JSON into Simplified Chinese (zh).\n"
            f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
            "Return ONLY a JSON object with keys: title, description_md, input_format_md, "
            "output_format_md, constraints_and_hints_md, sample_explanations."
        )

    return [
        LlmMessage(role="system", content=system_prompt),
        LlmMessage(role="user", content=user_content),
    ]


def _pick_str_field(
    parsed: Mapping[str, Any],
    primary: str,
    alias: str | None = None,
    *,
    required_non_blank: bool = False,
    fallback: str = "",
) -> str:
    raw: Any = None
    if primary in parsed:
        raw = parsed[primary]
    elif alias is not None and alias in parsed:
        raw = parsed[alias]

    if raw is None:
        if required_non_blank:
            raise LlmGatewayError(
                LLM_INVALID_RESPONSE,
                f"Translation response missing required field '{primary}'",
            )
        return fallback
    if not isinstance(raw, str):
        raise LlmGatewayError(
            LLM_INVALID_RESPONSE,
            f"Translation response field '{primary}' must be a string",
        )
    if required_non_blank and not raw.strip():
        raise LlmGatewayError(
            LLM_INVALID_RESPONSE,
            f"Translation response field '{primary}' must not be blank",
        )
    return raw


def parse_translation_response(
    raw_content: str,
    *,
    source: OriginalStatementSource,
) -> TranslatedStatementDraft:
    parsed = extract_json_object(raw_content)

    title = _pick_str_field(parsed, "title", required_non_blank=True).strip()[:255]
    description_md = _pick_str_field(
        parsed,
        "description_md",
        "description",
        required_non_blank=bool(source.description_md.strip()),
        fallback="",
    )
    input_format_md = _pick_str_field(
        parsed,
        "input_format_md",
        "input_format",
        fallback="",
    )
    output_format_md = _pick_str_field(
        parsed,
        "output_format_md",
        "output_format",
        fallback="",
    )
    constraints_and_hints_md = _pick_str_field(
        parsed,
        "constraints_and_hints_md",
        "constraints_and_hints",
        fallback="",
    )

    if len(description_md.encode("utf-8")) > MAX_DESCRIPTION_MD_BYTES:
        raise LlmGatewayError(
            LLM_INVALID_RESPONSE,
            "Translated description_md exceeds maximum allowed size",
        )
    for sec_name, sec_val in (
        ("input_format_md", input_format_md),
        ("output_format_md", output_format_md),
        ("constraints_and_hints_md", constraints_and_hints_md),
    ):
        if len(sec_val.encode("utf-8")) > MAX_STATEMENT_SECTION_MD_BYTES:
            raise LlmGatewayError(
                LLM_INVALID_RESPONSE,
                f"Translated {sec_name} exceeds maximum allowed size",
            )

    translated_by_index: dict[int, str | None] = {}
    raw_explanations = parsed.get("sample_explanations")
    if isinstance(raw_explanations, list):
        for pos, entry in enumerate(raw_explanations):
            if isinstance(entry, Mapping):
                idx = entry.get("index")
                exp = entry.get("explanation")
                if isinstance(idx, int) and not isinstance(idx, bool):
                    if isinstance(exp, str) and exp.strip():
                        translated_by_index[idx] = exp
            elif isinstance(entry, str) and entry.strip():
                translated_by_index[pos] = entry

    final_explanations: list[str | None] = []
    for idx, sample in enumerate(source.samples):
        if sample.explanation is None or not sample.explanation.strip():
            final_explanations.append(None)
            continue
        candidate = translated_by_index.get(idx)
        if candidate is not None and len(candidate) <= 32768:
            final_explanations.append(candidate)
        else:
            final_explanations.append(sample.explanation)

    return TranslatedStatementDraft(
        title=title,
        description_md=description_md,
        input_format_md=input_format_md,
        output_format_md=output_format_md,
        constraints_and_hints_md=constraints_and_hints_md,
        sample_explanations=tuple(final_explanations),
    )


def merge_frozen_samples(
    original_samples: Sequence[OriginalSample],
    translated_explanations: Sequence[str | None],
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for idx, sample in enumerate(original_samples):
        item: dict[str, Any] = {
            "input": sample.input_text,
            "output": sample.output_text,
        }
        if sample.explanation is not None and sample.explanation.strip():
            exp = (
                translated_explanations[idx]
                if idx < len(translated_explanations) and translated_explanations[idx]
                else sample.explanation
            )
            if exp and exp.strip():
                item["explanation"] = exp
        merged.append(item)
    return merged


def _strip_fenced_code_blocks(text: str, field_name: str) -> tuple[str, list[str]]:
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    errors: list[str] = []
    active_fence: tuple[str, int, int] | None = None

    for line in lines:
        no_eol = line.rstrip("\r\n")
        eol = line[len(no_eol) :]

        if active_fence is not None:
            fence_char, fence_len, fence_bq_depth = active_fence
            bq_match = _BQ_PREFIX_RE.match(no_eol)
            bq_prefix = bq_match.group(0) if bq_match is not None else ""
            if bq_prefix.count(">") < fence_bq_depth:
                errors.append(
                    f"{field_name}: unbalanced fenced code block (unclosed '{fence_char * fence_len}')"
                )
                active_fence = None
            else:
                after_bq = no_eol[len(bq_prefix) :].lstrip(" \t")
                if (
                    after_bq.startswith(fence_char * fence_len)
                    and after_bq.rstrip(" \t").strip(fence_char) == ""
                ):
                    active_fence = None
                out.append(eol)
                continue

        match = _FENCE_OPEN_RE.match(no_eol)
        if match is not None:
            fence = match.group("fence")
            info = match.group("info")
            if not (fence[0] == "`" and "`" in info):
                bq_depth = (match.group("bq") or "").count(">")
                active_fence = (fence[0], len(fence), bq_depth)
                out.append(eol)
                continue

        out.append(line)

    if active_fence is not None:
        fence_char, fence_len, _ = active_fence
        msg = f"{field_name}: unbalanced fenced code block (unclosed '{fence_char * fence_len}')"
        if msg not in errors:
            errors.append(msg)

    return "".join(out), errors


def _strip_inline_code_spans(text: str) -> str:
    n = len(text)
    out: list[str] = []
    idx = 0
    while idx < n:
        ch = text[idx]
        if ch == "\\" and idx + 1 < n and text[idx + 1] == "`":
            out.append(text[idx : idx + 2])
            idx += 2
            continue
        if ch == "`":
            end_open = idx
            while end_open < n and text[end_open] == "`":
                end_open += 1
            tick_len = end_open - idx
            search = end_open
            found_close = -1
            while search < n:
                if text[search] == "`":
                    end_close = search
                    while end_close < n and text[end_close] == "`":
                        end_close += 1
                    if end_close - search == tick_len:
                        found_close = end_close
                        break
                    search = end_close
                else:
                    search += 1
            if found_close != -1:
                segment = text[idx:found_close]
                out.append("".join("\n" if c == "\n" else " " for c in segment))
                idx = found_close
                continue
            out.append(text[idx:end_open])
            idx = end_open
            continue
        out.append(ch)
        idx += 1
    return "".join(out)


def _check_latex_and_extract_prose(non_code_text: str, field_name: str) -> tuple[str, list[str]]:
    errors: list[str] = []
    prose_chars: list[str] = []
    in_display = False
    in_inline = False
    math_start_idx: int | None = None
    unexpected_single_in_display = False

    idx = 0
    n = len(non_code_text)
    while idx < n:
        ch = non_code_text[idx]
        if ch == "\\" and idx + 1 < n:
            if not in_display and not in_inline:
                prose_chars.append(non_code_text[idx : idx + 2])
            idx += 2
            continue
        if ch == "$":
            if not in_inline and idx + 1 < n and non_code_text[idx + 1] == "$":
                if not in_display:
                    in_display = True
                    math_start_idx = idx + 2
                else:
                    in_display = False
                    math_start_idx = None
                prose_chars.append(" ")
                idx += 2
                continue
            if in_display:
                unexpected_single_in_display = True
                idx += 1
                continue
            if not in_inline:
                in_inline = True
                math_start_idx = idx + 1
            else:
                in_inline = False
                math_start_idx = None
            prose_chars.append(" ")
            idx += 1
            continue
        if not in_display and not in_inline:
            prose_chars.append(ch)
        idx += 1

    if unexpected_single_in_display:
        errors.append(f"{field_name}: unexpected unescaped '$' inside '$$...$$' display math")
    if in_display:
        errors.append(f"{field_name}: unbalanced display LaTeX '$$' delimiter")
    if in_inline:
        errors.append(f"{field_name}: unbalanced inline LaTeX '$' delimiter")

    if (in_display or in_inline) and math_start_idx is not None:
        prose_chars.append(non_code_text[math_start_idx:])

    return "".join(prose_chars), errors


def _find_raw_html_errors(prose_text: str, field_name: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pattern in (
        _HTML_COMMENT_OR_DECL_RE,
        _HTML_CLOSE_TAG_RE,
        _HTML_SIMPLE_OPEN_TAG_RE,
        _HTML_ATTR_OPEN_TAG_RE,
        _HTML_KNOWN_TAG_BOOL_ATTR_RE,
    ):
        for match in pattern.finditer(prose_text):
            snippet = match.group(0).strip()
            key = snippet.lower()
            if key not in seen:
                seen.add(key)
                found.append(f"{field_name}: raw HTML tag {snippet!r} is disallowed")
    return found


def extract_asset_links(texts: Sequence[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for block in texts:
        if not block:
            continue
        for match in _API_ASSET_LINK_RE.finditer(block):
            url = match.group(0).rstrip(".,;:")
            if url not in seen:
                seen.add(url)
                ordered.append(url)
        for match in _REL_ASSET_LINK_RE.finditer(block):
            url = match.group(0).rstrip(".,;:")
            if url.startswith("./"):
                url = url[2:]
            if url not in seen:
                seen.add(url)
                ordered.append(url)
    return ordered


def validate_translated_draft(
    source: OriginalStatementSource,
    draft: TranslatedStatementDraft,
) -> ValidationResult:
    errors: list[str] = []

    fields_to_check: list[tuple[str, str]] = [
        ("title", draft.title),
        ("description_md", draft.description_md),
        ("input_format_md", draft.input_format_md),
        ("output_format_md", draft.output_format_md),
        ("constraints_and_hints_md", draft.constraints_and_hints_md),
    ]
    for idx, exp in enumerate(draft.sample_explanations):
        if exp:
            fields_to_check.append((f"samples[{idx}].explanation", exp))

    for field_name, content in fields_to_check:
        if not content:
            continue
        non_fenced, fence_errors = _strip_fenced_code_blocks(content, field_name)
        errors.extend(fence_errors)

        non_code = _strip_inline_code_spans(non_fenced)
        prose, latex_errors = _check_latex_and_extract_prose(non_code, field_name)
        errors.extend(latex_errors)
        errors.extend(_find_raw_html_errors(prose, field_name))

    original_texts = [
        source.description_md,
        source.input_format_md,
        source.output_format_md,
        source.constraints_and_hints_md,
        *(s.explanation for s in source.samples if s.explanation),
    ]
    translated_texts = [
        draft.description_md,
        draft.input_format_md,
        draft.output_format_md,
        draft.constraints_and_hints_md,
        *(exp for exp in draft.sample_explanations if exp),
    ]

    original_links = extract_asset_links(original_texts)
    translated_links = set(extract_asset_links(translated_texts))
    for link in original_links:
        if link not in translated_links:
            errors.append(f"Missing original asset image link in translation: {link}")

    return ValidationResult(ok=len(errors) == 0, errors=tuple(errors))
