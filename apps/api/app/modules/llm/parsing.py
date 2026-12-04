from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from app.modules.llm.errors import LLM_INVALID_RESPONSE, LlmGatewayError

_FENCED_BLOCK_RE = re.compile(
    r"```(?P<lang>[A-Za-z0-9_+#.-]*)[ \t]*\r?\n(?P<code>.*?)```",
    re.DOTALL,
)


def _find_balanced_json_object(text: str) -> str | None:
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
        start = text.find("{", start + 1)
    return None


def extract_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if not raw:
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM returned an empty response")

    candidates: list[str] = [raw]
    for match in _FENCED_BLOCK_RE.finditer(raw):
        lang = (match.group("lang") or "").strip().lower()
        body = match.group("code").strip()
        if body:
            if lang in ("json", ""):
                candidates.insert(0, body)
            else:
                candidates.append(body)

    balanced = _find_balanced_json_object(raw)
    if balanced is not None:
        candidates.append(balanced)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed

    raise LlmGatewayError(
        LLM_INVALID_RESPONSE,
        "LLM response did not contain a valid JSON object",
    )


def extract_code_block(
    text: str,
    *,
    preferred_langs: Sequence[str] = (),
) -> tuple[str | None, str]:
    raw = text.strip()
    if not raw:
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM returned empty code response")

    try:
        parsed = extract_json_object(raw)
    except LlmGatewayError:
        parsed = None

    if isinstance(parsed, dict) and isinstance(parsed.get("code"), str) and parsed["code"].strip():
        raw_lang = parsed.get("language") or parsed.get("lang")
        lang = raw_lang.strip().lower() if isinstance(raw_lang, str) and raw_lang.strip() else None
        return lang, parsed["code"]

    blocks: list[tuple[str | None, str]] = []
    for match in _FENCED_BLOCK_RE.finditer(raw):
        lang_raw = (match.group("lang") or "").strip().lower()
        code = match.group("code")
        if code.strip():
            blocks.append((lang_raw or None, code))

    if blocks:
        preferred_set = {lang.strip().lower() for lang in preferred_langs if lang.strip()}
        if preferred_set:
            for lang, code in blocks:
                if lang in preferred_set:
                    return lang, code
        return blocks[0]

    raise LlmGatewayError(
        LLM_INVALID_RESPONSE,
        "LLM response did not contain a fenced code block or JSON code payload",
    )
