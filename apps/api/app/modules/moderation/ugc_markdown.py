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

_GENERAL_HTML_TAGS: frozenset[str] = _HIGH_RISK_HTML_TAGS | frozenset(
    {
        "a",
        "abbr",
        "address",
        "area",
        "article",
        "aside",
        "b",
        "bdi",
        "bdo",
        "blockquote",
        "br",
        "caption",
        "cite",
        "code",
        "col",
        "colgroup",
        "data",
        "datalist",
        "dd",
        "del",
        "dfn",
        "div",
        "dl",
        "dt",
        "em",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "i",
        "ins",
        "kbd",
        "label",
        "legend",
        "li",
        "main",
        "map",
        "mark",
        "menu",
        "meter",
        "nav",
        "ol",
        "optgroup",
        "output",
        "p",
        "param",
        "pre",
        "progress",
        "q",
        "rp",
        "rt",
        "ruby",
        "s",
        "samp",
        "section",
        "slot",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "time",
        "tr",
        "track",
        "u",
        "ul",
        "var",
        "wbr",
    }
)

_HTML_TAG_CANDIDATE_RE = re.compile(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)(?=[\s/>])[^>]*>")
_UNCLOSED_DANGEROUS_TAG_RE = re.compile(
    r"<\s*/?\s*(?:script|iframe|object|embed|svg|style|form|img)\b",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--")
_EVENT_HANDLER_RE = re.compile(r"<\s*[a-zA-Z][^>]*\bon[a-zA-Z]{2,}\s*=", re.IGNORECASE)
_AUTOLINK_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^<>\s]+)>")
_REF_DEF_RE = re.compile(
    r"^[ \t]{0,3}\[([^\]]+)\]:[ \t]*(?:<([^>\n]+)>|([^\s]+))",
    re.MULTILINE,
)
_REF_IMAGE_RE = re.compile(r"!\[([^\]]*)\](?:\[([^\]]*)\])?")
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


def _strip_fenced_and_inline_code(raw: str) -> str:
    lines = raw.splitlines(keepends=True)
    outside_fence_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in lines:
        stripped = line.lstrip(" ")
        leading_spaces = len(line) - len(stripped)
        if not in_fence:
            if leading_spaces <= 3 and (stripped.startswith("```") or stripped.startswith("~~~")):
                ch = stripped[0]
                run = 0
                while run < len(stripped) and stripped[run] == ch:
                    run += 1
                if run >= 3:
                    rest = stripped[run:]
                    if ch != "`" or "`" not in rest:
                        in_fence = True
                        fence_char = ch
                        fence_len = run
                        outside_fence_lines.append("\n" if line.endswith("\n") else "")
                        continue
            outside_fence_lines.append(line)
        else:
            if leading_spaces <= 3 and stripped.startswith(fence_char * fence_len):
                run = 0
                while run < len(stripped) and stripped[run] == fence_char:
                    run += 1
                if stripped[run:].strip() == "":
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
            outside_fence_lines.append("\n" if line.endswith("\n") else "")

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
            ticks = without_fences[i:tick_end]
            close_idx = without_fences.find(ticks, tick_end)
            if close_idx != -1:
                out.append(" ")
                i = close_idx + len(ticks)
                continue
        out.append(without_fences[i])
        i += 1
    return "".join(out)


def _strip_math_spans(prose: str) -> str:
    text = re.sub(r"\$\$[\s\S]*?\$\$", " ", prose)
    text = re.sub(r"(?<!\\)\$(?!\$)(?:\\.|[^$\n])+?(?<!\\)\$", " ", text)
    return text


def _extract_markdown_dest(raw_dest: str) -> str:
    trimmed = raw_dest.strip()
    if not trimmed:
        return ""
    if trimmed.startswith("<"):
        end = trimmed.find(">")
        if end != -1:
            return trimmed[1:end].strip()
    parts = trimmed.split(None, 1)
    return parts[0].strip() if parts else ""


def _iter_inline_links_and_images(prose: str) -> list[tuple[bool, str]]:
    found: list[tuple[bool, str]] = []
    n = len(prose)
    i = 0
    while i < n:
        if prose[i] == "\\":
            i += 2
            continue
        is_image = prose[i] == "!" and i + 1 < n and prose[i + 1] == "["
        if not is_image and prose[i] != "[":
            i += 1
            continue
        bracket_start = i + 1 if is_image else i
        depth = 1
        j = bracket_start + 1
        while j < n and depth > 0:
            if prose[j] == "\\":
                j += 2
                continue
            if prose[j] == "[":
                depth += 1
            elif prose[j] == "]":
                depth -= 1
            j += 1
        if depth != 0:
            i += 1
            continue
        if j < n and prose[j] == "(":
            k = j + 1
            paren_depth = 1
            in_angle = False
            in_quote = ""
            while k < n and paren_depth > 0:
                ch = prose[k]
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
                inner_label = prose[bracket_start + 1 : j - 1]
                raw_inner = prose[j + 1 : k - 1]
                dest = _extract_markdown_dest(raw_inner)
                found.append((is_image, dest))
                if inner_label:
                    found.extend(_iter_inline_links_and_images(inner_label))
                i = k
                continue
        i = j
    return found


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

    prose_without_math = _strip_math_spans(prose)
    for match in _HTML_TAG_CANDIDATE_RE.finditer(prose_without_math):
        tag_name = match.group(2).lower()
        if tag_name in _GENERAL_HTML_TAGS:
            raise UgcMarkdownError(
                "UGC_RAW_HTML_FORBIDDEN",
                f"Raw HTML tag <{tag_name}> is not allowed in Markdown",
            )

    for match in _AUTOLINK_RE.finditer(prose_without_math):
        url = match.group(1)
        if not is_safe_markdown_url(url):
            raise UgcMarkdownError(
                "UGC_UNSAFE_URL",
                "Unsafe URL scheme is not allowed in Markdown",
            )

    ref_definitions: dict[str, str] = {}
    for match in _REF_DEF_RE.finditer(prose):
        label = match.group(1).strip().lower()
        dest = (match.group(2) or match.group(3) or "").strip()
        if not is_safe_markdown_url(dest):
            raise UgcMarkdownError(
                "UGC_UNSAFE_URL",
                "Unsafe URL scheme is not allowed in Markdown reference link",
            )
        ref_definitions.setdefault(label, dest)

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

    for is_image, dest in _iter_inline_links_and_images(prose):
        if is_image:
            _register_image_url(dest)
        else:
            if not dest or not is_safe_markdown_url(dest):
                raise UgcMarkdownError(
                    "UGC_UNSAFE_URL",
                    "Unsafe URL scheme is not allowed in Markdown link",
                )

    for match in _REF_IMAGE_RE.finditer(prose):
        after_end = match.end()
        if after_end < len(prose) and prose[after_end] == "(":
            continue
        alt_text = match.group(1)
        ref_label = match.group(2)
        lookup_key = (ref_label if ref_label else alt_text).strip().lower()
        if lookup_key in ref_definitions:
            _register_image_url(ref_definitions[lookup_key])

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
