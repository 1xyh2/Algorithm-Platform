from __future__ import annotations

import re
from dataclasses import dataclass

from app.modules.problems.markdown_validation import (
    extract_asset_public_ids,
    is_safe_markdown_url,
)

DEFAULT_MAX_UGC_IMAGES = 10

_ASSET_ONLY_URL_RE = re.compile(
    r"^/api/v1/assets/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)

_HIGH_RISK_HTML_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "iframe",
        "object",
        "embed",
        "style",
        "form",
        "base",
        "meta",
        "link",
        "svg",
        "img",
        "video",
        "audio",
        "source",
        "picture",
        "canvas",
        "input",
        "button",
        "textarea",
        "select",
        "option",
        "details",
        "summary",
        "dialog",
        "marquee",
        "math",
        "foreignobject",
        "animate",
        "handler",
        "isindex",
        "body",
        "head",
        "html",
        "title",
        "noscript",
        "template",
        "xmp",
        "xml",
    }
)

_HTML_TAG_CANDIDATE_RE = re.compile(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)(?=[\s/>])[^>]*>")
_UNCLOSED_DANGEROUS_TAG_RE = re.compile(
    r"<\s*/?\s*(?:script|iframe|object|embed|svg|style|form|img)\b",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--")
_EVENT_HANDLER_RE = re.compile(r"<\s*[a-zA-Z][^>]*\bon[a-zA-Z]{2,}\s*=", re.IGNORECASE)
_URI_AUTOLINK_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]{1,31}:[^<>\s]*)>")
_EMAIL_AUTOLINK_RE = re.compile(
    r"<([a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*)>"
)
_HTML_OPEN_TAG_RE = re.compile(
    r"<[A-Za-z][A-Za-z0-9:-]*"
    r"(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*"
    r"\s*/?>"
)
_HTML_CLOSE_TAG_RE = re.compile(r"</[A-Za-z][A-Za-z0-9:-]*\s*>")
_HTML_DECL_OR_PI_RE = re.compile(r"<!--|<!\[CDATA\[|<![A-Za-z]|<\?|<>")
_LINE_PREFIX_RE = re.compile(
    r"[ \t]*(?:(?:>[ ]?|(?:[-+*]|\d{1,9}[.)])[ \t]+)[ \t]*)*"
)
_BLOCKQUOTE_PREFIX_RE = re.compile(r"^(?:[ ]{0,3}>[ ]?)*")
_LIST_MARKER_RE = re.compile(r"^(?:[-+*]|\d{1,9}[.)])(?:[ \t]+|$)")
_NON_PARAGRAPH_LEAF_RE = re.compile(
    r"^(?:#{1,6}(?:[ \t]|$)|(?:-[ \t]*){3,}$|(?:_[ \t]*){3,}$|(?:\*[ \t]*){3,}$)"
)
_WHITESPACE_RUN_RE = re.compile(r"[ \t\r\n]+")
_MATH_UNSAFE_CMD_RE = re.compile(
    r"\\(?:href|url|htmlData|htmlClass|htmlId|htmlStyle)\s*\{[^}]*(?:javascript|vbscript|data)\s*:",
    re.IGNORECASE,
)
_MATH_HTML_EXT_RE = re.compile(r"\\html(?:Data|Class|Id|Style)\b", re.IGNORECASE)


class UgcMarkdownError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class UgcMarkdownValidationResult:
    asset_public_ids: tuple[str, ...]
    image_count: int


def _blank_preserving_newlines(segment: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def _normalize_ref_label(raw_label: str) -> str:
    return _WHITESPACE_RUN_RE.sub(" ", raw_label.strip()).casefold()


def _leading_columns(line: str) -> tuple[int, str]:
    col = 0
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch == " ":
            col += 1
            idx += 1
        elif ch == "\t":
            col += 4 - (col % 4)
            idx += 1
        else:
            break
    return col, line[idx:]


def _strip_fenced_and_inline_code(raw: str) -> str:
    lines = raw.splitlines(keepends=True)
    outside_fence_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    in_indented_code = False
    prev_blank_or_start = True
    active_list_indent: int | None = None

    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        bq_match = _BLOCKQUOTE_PREFIX_RE.match(line)
        body = line[bq_match.end() :] if bq_match else line
        lead_cols, rest = _leading_columns(body)
        is_blank = rest.strip() == ""

        if in_fence:
            if lead_cols <= 3 and rest.startswith(fence_char * fence_len):
                run = 0
                while run < len(rest) and rest[run] == fence_char:
                    run += 1
                if rest[run:].strip() == "":
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
                    prev_blank_or_start = True
            outside_fence_lines.append(nl)
            continue

        if is_blank:
            in_indented_code = False
            prev_blank_or_start = True
            outside_fence_lines.append(line)
            continue

        effective_indent = lead_cols
        if active_list_indent is not None:
            if lead_cols >= active_list_indent:
                effective_indent = lead_cols - active_list_indent
            elif lead_cols < active_list_indent and not _LIST_MARKER_RE.match(rest):
                active_list_indent = None

        if effective_indent >= 4 and (prev_blank_or_start or in_indented_code):
            in_indented_code = True
            prev_blank_or_start = False
            outside_fence_lines.append(nl)
            continue

        in_indented_code = False
        list_m = _LIST_MARKER_RE.match(rest)
        if list_m is not None and effective_indent <= 3:
            marker_width = len(list_m.group(0).expandtabs(4))
            active_list_indent = lead_cols + marker_width
            after_marker = rest[list_m.end() :]
            after_cols, after_rest = _leading_columns(after_marker)
            if after_cols <= 3 and (after_rest.startswith("```") or after_rest.startswith("~~~")):
                ch = after_rest[0]
                run = 0
                while run < len(after_rest) and after_rest[run] == ch:
                    run += 1
                if run >= 3 and (ch != "`" or "`" not in after_rest[run:]):
                    in_fence = True
                    fence_char = ch
                    fence_len = run
                    prev_blank_or_start = False
                    outside_fence_lines.append(nl)
                    continue
        elif effective_indent <= 3 and (rest.startswith("```") or rest.startswith("~~~")):
            ch = rest[0]
            run = 0
            while run < len(rest) and rest[run] == ch:
                run += 1
            if run >= 3 and (ch != "`" or "`" not in rest[run:]):
                in_fence = True
                fence_char = ch
                fence_len = run
                prev_blank_or_start = False
                outside_fence_lines.append(nl)
                continue

        prev_blank_or_start = effective_indent <= 3 and bool(
            _NON_PARAGRAPH_LEAF_RE.match(rest.rstrip("\r\n"))
        )
        outside_fence_lines.append(line)

    without_fences = "".join(outside_fence_lines)

    out: list[str] = []
    i = 0
    n = len(without_fences)
    while i < n:
        if without_fences[i] == "\\":
            if i + 1 < n:
                out.append(without_fences[i : i + 2])
                i += 2
                continue
        if without_fences[i] == "`":
            tick_end = i
            while tick_end < n and without_fences[tick_end] == "`":
                tick_end += 1
            tick_len = tick_end - i
            search_pos = tick_end
            close_idx = -1
            while search_pos < n:
                cand = without_fences.find("`", search_pos)
                if cand == -1:
                    break
                cand_end = cand
                while cand_end < n and without_fences[cand_end] == "`":
                    cand_end += 1
                if cand_end - cand == tick_len:
                    close_idx = cand
                    break
                search_pos = cand_end
            if close_idx != -1:
                out.append(_blank_preserving_newlines(without_fences[i : close_idx + tick_len]))
                i = close_idx + tick_len
                continue
            out.append(without_fences[i:tick_end])
            i = tick_end
            continue
        out.append(without_fences[i])
        i += 1
    return "".join(out)


def _strip_math_spans(prose: str) -> str:
    out: list[str] = []
    i = 0
    n = len(prose)
    while i < n:
        if prose[i] == "\\" and i + 1 < n:
            out.append(prose[i : i + 2])
            i += 2
            continue
        if prose[i] == "$":
            if i + 1 < n and prose[i + 1] == "$":
                j = i + 2
                found_close = -1
                while j < n:
                    if prose[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if prose[j] == "$" and j + 1 < n and prose[j + 1] == "$":
                        found_close = j
                        break
                    j += 1
                if found_close != -1:
                    out.append(_blank_preserving_newlines(prose[i : found_close + 2]))
                    i = found_close + 2
                    continue
                out.append("$$")
                i += 2
                continue
            j = i + 1
            found_close = -1
            while j < n and prose[j] != "\n":
                if prose[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if prose[j] == "$":
                    if j + 1 < n and prose[j + 1] == "$":
                        break
                    if j > i + 1:
                        found_close = j
                    break
                j += 1
            if found_close != -1:
                out.append(_blank_preserving_newlines(prose[i : found_close + 1]))
                i = found_close + 1
                continue
        out.append(prose[i])
        i += 1
    return "".join(out)


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    n = len(chars)
    for start, end in spans:
        lo = max(0, start)
        hi = min(n, end)
        for idx in range(lo, hi):
            if chars[idx] != "\n":
                chars[idx] = " "
    return "".join(chars)


def _scan_link_label(text: str, start: int) -> tuple[int, str] | None:
    n = len(text)
    if start >= n or text[start] != "[":
        return None
    j = start + 1
    count = 0
    while j < n and count <= 999:
        ch = text[j]
        if ch == "\\":
            if j + 1 >= n:
                return None
            j += 2
            count += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            return j, text[start + 1 : j]
        j += 1
        count += 1
    return None


def _parse_dest_at(text: str, pos: int) -> tuple[str, int, tuple[int, int] | None] | None:
    n = len(text)
    if pos >= n:
        return None
    if text[pos] == "<":
        j = pos + 1
        while j < n:
            ch = text[j]
            if ch == "\\" and j + 1 < n:
                j += 2
                continue
            if ch in ("<", "\n", "\r"):
                return None
            if ch == ">":
                return text[pos + 1 : j].strip(), j + 1, (pos, j + 1)
            j += 1
        return None

    j = pos
    paren_depth = 0
    while j < n:
        ch = text[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch in (" ", "\t", "\n", "\r") or ord(ch) < 0x20 or ord(ch) == 0x7F:
            break
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth == 0:
                break
            paren_depth -= 1
        j += 1
    if j == pos or paren_depth != 0:
        return None
    return text[pos:j].strip(), j, None


def _consume_optional_ref_title(text: str, pos: int) -> int | None:
    n = len(text)
    j = pos
    while j < n and text[j] in (" ", "\t"):
        j += 1
    if j >= n or text[j] in ("\n", "\r"):
        return j
    if j == pos:
        return None
    delim = text[j]
    close_delim = ")" if delim == "(" else delim if delim in ('"', "'") else ""
    if not close_delim:
        return None
    j += 1
    while j < n:
        ch = text[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch == "\n" and j + 1 < n and text[j + 1] == "\n":
            return None
        if ch == close_delim:
            k = j + 1
            while k < n and text[k] in (" ", "\t"):
                k += 1
            if k >= n or text[k] in ("\n", "\r"):
                return k
            return None
        j += 1
    return None


def _parse_reference_definitions(
    prose: str,
) -> tuple[dict[str, str], list[tuple[int, int]], list[tuple[int, int]]]:
    ref_definitions: dict[str, str] = {}
    ref_def_spans: list[tuple[int, int]] = []
    angle_dest_spans: list[tuple[int, int]] = []

    n = len(prose)
    line_start = 0
    while line_start < n:
        prefix_match = _LINE_PREFIX_RE.match(prose, line_start)
        p = prefix_match.end() if prefix_match else line_start

        parsed_def = False
        if p < n and prose[p] == "[":
            label_res = _scan_link_label(prose, p)
            if label_res is not None:
                close_bracket, raw_label = label_res
                norm_label = _normalize_ref_label(raw_label)
                if norm_label and close_bracket + 1 < n and prose[close_bracket + 1] == ":":
                    q = close_bracket + 2
                    while q < n and prose[q] in (" ", "\t"):
                        q += 1
                    if q < n and prose[q] in ("\n", "\r"):
                        if prose[q] == "\r" and q + 1 < n and prose[q + 1] == "\n":
                            q += 2
                        else:
                            q += 1
                        cont_prefix = _LINE_PREFIX_RE.match(prose, q)
                        if cont_prefix:
                            q = cont_prefix.end()
                        while q < n and prose[q] in (" ", "\t"):
                            q += 1
                    dest_res = _parse_dest_at(prose, q)
                    if dest_res is not None:
                        dest, after_dest, angle_span = dest_res
                        end_after_title = _consume_optional_ref_title(prose, after_dest)
                        if end_after_title is not None:
                            if not is_safe_markdown_url(dest):
                                raise UgcMarkdownError(
                                    "UGC_UNSAFE_URL",
                                    "Unsafe URL scheme is not allowed in Markdown reference link",
                                )
                            ref_definitions.setdefault(norm_label, dest)
                            ref_def_spans.append((p, end_after_title))
                            if angle_span is not None:
                                angle_dest_spans.append(angle_span)
                            next_nl = prose.find("\n", end_after_title)
                            line_start = n if next_nl == -1 else next_nl + 1
                            parsed_def = True

        if not parsed_def:
            next_nl = prose.find("\n", line_start)
            line_start = n if next_nl == -1 else next_nl + 1

    return ref_definitions, ref_def_spans, angle_dest_spans


def _is_valid_trailing_inline_title(rest: str) -> bool:
    if not rest.strip():
        return True
    if rest[0] not in (" ", "\t", "\n", "\r"):
        return False
    trimmed = rest.strip()
    if len(trimmed) < 2:
        return False
    delim = trimmed[0]
    close_delim = ")" if delim == "(" else delim if delim in ('"', "'") else ""
    if not close_delim or trimmed[-1] != close_delim:
        return False
    j = 1
    end = len(trimmed) - 1
    while j < end:
        if trimmed[j] == "\\" and j + 1 < end:
            j += 2
            continue
        if trimmed[j] == close_delim:
            return False
        j += 1
    return True


def _extract_inline_dest(raw_inner: str, inner_offset: int) -> tuple[str, tuple[int, int] | None]:
    n = len(raw_inner)
    pos = 0
    while pos < n and raw_inner[pos] in (" ", "\t", "\n", "\r"):
        pos += 1
    if pos >= n:
        return "", None
    if raw_inner[pos] == "<":
        j = pos + 1
        while j < n:
            ch = raw_inner[j]
            if ch == "\\" and j + 1 < n:
                j += 2
                continue
            if ch in ("<", "\n", "\r"):
                break
            if ch == ">":
                rest = raw_inner[j + 1 :]
                if _is_valid_trailing_inline_title(rest):
                    return raw_inner[pos + 1 : j].strip(), (
                        inner_offset + pos,
                        inner_offset + j + 1,
                    )
                break
            j += 1
    parts = raw_inner[pos:].split(None, 1)
    return (parts[0].strip() if parts else ""), None


def _compute_matching_brackets(text: str) -> dict[int, int]:
    stack: list[int] = []
    pairs: dict[int, int] = {}
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            pairs[stack.pop()] = i
        i += 1
    return pairs


def _iter_links_and_images(
    text: str,
    ref_definitions: dict[str, str],
    *,
    base_offset: int = 0,
) -> tuple[list[tuple[bool, str]], list[tuple[int, int]]]:
    found: list[tuple[bool, str]] = []
    angle_dest_spans: list[tuple[int, int]] = []
    matching_brackets = _compute_matching_brackets(text)

    n = len(text)
    i = 0
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        is_image = text[i] == "!" and i + 1 < n and text[i + 1] == "["
        if not is_image and text[i] != "[":
            i += 1
            continue

        bracket_start = i + 1 if is_image else i
        close_idx = matching_brackets.get(bracket_start)
        if close_idx is None:
            i += 1
            continue

        inner_label = text[bracket_start + 1 : close_idx]
        after = close_idx + 1

        if after < n and text[after] == "(":
            k = after + 1
            paren_depth = 1
            in_angle = False
            in_quote = ""
            while k < n and paren_depth > 0:
                ch = text[k]
                if ch == "\\":
                    k += 2
                    continue
                if in_quote:
                    if ch == in_quote:
                        in_quote = ""
                elif in_angle:
                    if ch == ">":
                        in_angle = False
                else:
                    if ch == "<":
                        in_angle = True
                    elif ch in ('"', "'"):
                        in_quote = ch
                    elif ch == "(":
                        paren_depth += 1
                    elif ch == ")":
                        paren_depth -= 1
                k += 1
            if paren_depth == 0:
                raw_inner = text[after + 1 : k - 1]
                dest, angle_span = _extract_inline_dest(raw_inner, base_offset + after + 1)
                found.append((is_image, dest))
                if angle_span is not None:
                    angle_dest_spans.append(angle_span)
                if inner_label:
                    sub_found, sub_spans = _iter_links_and_images(
                        inner_label,
                        ref_definitions,
                        base_offset=base_offset + bracket_start + 1,
                    )
                    found.extend(sub_found)
                    angle_dest_spans.extend(sub_spans)
                i = k
                continue

        if after < n and text[after] == "[":
            second_label = _scan_link_label(text, after)
            if second_label is not None:
                close2, raw_ref_label = second_label
                if raw_ref_label == "":
                    lookup_key = _normalize_ref_label(inner_label)
                else:
                    lookup_key = _normalize_ref_label(raw_ref_label)
                if lookup_key and lookup_key in ref_definitions:
                    found.append((is_image, ref_definitions[lookup_key]))
                    if inner_label:
                        sub_found, sub_spans = _iter_links_and_images(
                            inner_label,
                            ref_definitions,
                            base_offset=base_offset + bracket_start + 1,
                        )
                        found.extend(sub_found)
                        angle_dest_spans.extend(sub_spans)
                    i = close2 + 1
                    continue
                i = bracket_start + 1
                continue

        shortcut_label = _scan_link_label(text, bracket_start)
        if shortcut_label is not None:
            shortcut_close, raw_shortcut = shortcut_label
            if shortcut_close == close_idx:
                lookup_key = _normalize_ref_label(raw_shortcut)
                if lookup_key and lookup_key in ref_definitions:
                    found.append((is_image, ref_definitions[lookup_key]))
                    i = after
                    continue

        i = bracket_start + 1

    return found, angle_dest_spans


def _check_raw_html_and_autolinks(masked_prose_without_math: str) -> None:
    n = len(masked_prose_without_math)
    i = 0
    while i < n:
        ch = masked_prose_without_math[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "<":
            uri_match = _URI_AUTOLINK_RE.match(masked_prose_without_math, i)
            if uri_match is not None:
                url = uri_match.group(1)
                if not is_safe_markdown_url(url):
                    raise UgcMarkdownError(
                        "UGC_UNSAFE_URL",
                        "Unsafe URL scheme is not allowed in Markdown",
                    )
                i = uri_match.end()
                continue
            email_match = _EMAIL_AUTOLINK_RE.match(masked_prose_without_math, i)
            if email_match is not None:
                i = email_match.end()
                continue
            if (
                _HTML_OPEN_TAG_RE.match(masked_prose_without_math, i) is not None
                or _HTML_CLOSE_TAG_RE.match(masked_prose_without_math, i) is not None
                or _HTML_DECL_OR_PI_RE.match(masked_prose_without_math, i) is not None
            ):
                raise UgcMarkdownError(
                    "UGC_RAW_HTML_FORBIDDEN",
                    "Raw HTML tags, comments, or declarations are not allowed in Markdown",
                )
        i += 1


def validate_ugc_markdown(
    content: str | None,
    *,
    max_images: int = DEFAULT_MAX_UGC_IMAGES,
) -> UgcMarkdownValidationResult:
    if content is None or not content:
        return UgcMarkdownValidationResult(asset_public_ids=(), image_count=0)

    prose = _strip_fenced_and_inline_code(content)

    if _MATH_UNSAFE_CMD_RE.search(prose) or _MATH_HTML_EXT_RE.search(prose):
        raise UgcMarkdownError(
            "UGC_UNSAFE_MARKDOWN",
            "Unsafe LaTeX command or URL scheme is not allowed in Markdown",
        )

    if _HTML_COMMENT_RE.search(prose):
        raise UgcMarkdownError(
            "UGC_RAW_HTML_FORBIDDEN",
            "Raw HTML comments are not allowed in Markdown",
        )

    if _EVENT_HANDLER_RE.search(prose):
        raise UgcMarkdownError(
            "UGC_RAW_HTML_FORBIDDEN",
            "Raw HTML event handlers are not allowed in Markdown",
        )

    if _UNCLOSED_DANGEROUS_TAG_RE.search(prose):
        raise UgcMarkdownError(
            "UGC_RAW_HTML_FORBIDDEN",
            "Raw HTML tags are not allowed in Markdown",
        )

    for match in _HTML_TAG_CANDIDATE_RE.finditer(prose):
        tag_name = match.group(2).lower()
        if tag_name in _HIGH_RISK_HTML_TAGS:
            raise UgcMarkdownError(
                "UGC_RAW_HTML_FORBIDDEN",
                f"Raw HTML tag <{tag_name}> is not allowed in Markdown",
            )

    ref_definitions, ref_def_spans, ref_angle_spans = _parse_reference_definitions(prose)
    prose_without_ref_defs = _mask_spans(prose, ref_def_spans)

    links_and_images, inline_angle_spans = _iter_links_and_images(
        prose_without_ref_defs,
        ref_definitions,
    )

    prose_without_math = _strip_math_spans(prose)
    masked_for_html_check = _mask_spans(
        prose_without_math,
        [*ref_angle_spans, *inline_angle_spans],
    )
    _check_raw_html_and_autolinks(masked_for_html_check)

    image_count = 0
    seen_assets: set[str] = set()
    ordered_assets: list[str] = []

    def _register_image_url(dest: str) -> None:
        nonlocal image_count
        if not dest or not is_safe_markdown_url(dest):
            raise UgcMarkdownError(
                "UGC_UNSAFE_URL",
                "Image URL uses an unsafe or invalid URL",
            )
        asset_match = _ASSET_ONLY_URL_RE.match(dest)
        if not asset_match:
            raise UgcMarkdownError(
                "UGC_EXTERNAL_IMAGE_FORBIDDEN",
                "External image URLs are not allowed; upload images via /api/v1/assets",
            )
        image_count += 1
        public_id = asset_match.group(1).lower()
        if public_id not in seen_assets:
            seen_assets.add(public_id)
            ordered_assets.append(public_id)

    for is_image, dest in links_and_images:
        if is_image:
            _register_image_url(dest)
        else:
            if not dest or not is_safe_markdown_url(dest):
                raise UgcMarkdownError(
                    "UGC_UNSAFE_URL",
                    "Unsafe URL scheme is not allowed in Markdown link",
                )

    for public_id in extract_asset_public_ids([prose]):
        if public_id not in seen_assets:
            seen_assets.add(public_id)
            ordered_assets.append(public_id)

    if image_count > max_images or len(ordered_assets) > max_images:
        raise UgcMarkdownError(
            "UGC_TOO_MANY_IMAGES",
            f"At most {max_images} images are allowed per Markdown entry",
        )

    return UgcMarkdownValidationResult(
        asset_public_ids=tuple(ordered_assets),
        image_count=image_count,
    )
