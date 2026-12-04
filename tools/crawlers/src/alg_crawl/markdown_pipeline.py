from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from alg_crawl.models import RawHtmlDetectedError

_INLINE_TOKEN_PREFIX = "ZZALGMATHINLINE"
_BLOCK_TOKEN_PREFIX = "ZZALGMATHBLOCK"
_TOKEN_SUFFIX = "ZZ"
_ANY_PLACEHOLDER_RE = re.compile(r"ZZALGMATH(?:INLINE|BLOCK)(\d+)ZZ")

_CF_BLOCK_MATH_RE = re.compile(r"\$\$\$\$\$\$(.+?)\$\$\$\$\$\$", re.DOTALL)
_CF_INLINE_MATH_RE = re.compile(r"\$\$\$(.+?)\$\$\$", re.DOTALL)
_LATEX_BLOCK_BRACKET_RE = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
_LATEX_INLINE_PAREN_RE = re.compile(r"\\\((.+?)\\\)", re.DOTALL)
_STD_BLOCK_MATH_RE = re.compile(r"(?<!\\)\$\$(.+?)(?<!\\)\$\$", re.DOTALL)
_STD_INLINE_MATH_RE = re.compile(r"(?<!\\)(?<!\$)\$(?!\$)([^\n$]+?)(?<!\\)\$(?!\$)")

_MD_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<inner>[^)]+)\)")
_RAW_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^>\n]*)?/?>|<!--")
_TEXT_TAG_START_RE = re.compile(r"<(?=[A-Za-z/!?])")
_INLINE_HTML_IN_MD_RE = re.compile(
    r"</?(?:table|thead|tbody|tr|td|th|div|span|p|br|hr|img|a|b|strong|i|em|u|s|del|sup|sub|pre|code|center|font|ul|ol|li|h[1-6]|blockquote|svg|figure|figcaption|section|article|details|summary|script|style)\b[^>]*>",
    re.IGNORECASE,
)

_UNICODE_TO_LATEX: dict[str, str] = {
    "\u2009": " ",
    "\u00a0": " ",
    "\u202f": " ",
    "≤": r" \le ",
    "≥": r" \ge ",
    "≠": r" \ne ",
    "×": r" \times ",
    "·": r" \cdot ",
    "…": r" \dots ",
    "−": "-",
    "–": "-",
    "∞": r" \infty ",
    "∑": r" \sum ",
    "∏": r" \prod ",
    "±": r" \pm ",
    "∈": r" \in ",
    "∉": r" \notin ",
    "⊆": r" \subseteq ",
    "⊂": r" \subset ",
    "∪": r" \cup ",
    "∩": r" \cap ",
    "→": r" \to ",
    "←": r" \leftarrow ",
    "↔": r" \leftrightarrow ",
    "⌊": r" \lfloor ",
    "⌋": r" \rfloor ",
    "⌈": r" \lceil ",
    "⌉": r" \rceil ",
    "≡": r" \equiv ",
    "≈": r" \approx ",
    "α": r"\alpha",
    "β": r"\beta",
    "γ": r"\gamma",
    "δ": r"\delta",
    "ε": r"\varepsilon",
    "θ": r"\theta",
    "λ": r"\lambda",
    "μ": r"\mu",
    "π": r"\pi",
    "σ": r"\sigma",
    "φ": r"\varphi",
    "ω": r"\omega",
    "Δ": r"\Delta",
    "Σ": r"\Sigma",
    "Π": r"\Pi",
    "Ω": r"\Omega",
}

_DROP_TAGS = frozenset({"script", "style", "noscript", "iframe", "object", "embed", "meta", "link"})


@dataclass
class MathStore:
    inline: list[str] = field(default_factory=list)
    block: list[str] = field(default_factory=list)

    def add_inline(self, expr: str) -> str:
        cleaned = _normalize_math_expr(expr)
        idx = len(self.inline)
        self.inline.append(cleaned)
        return f"{_INLINE_TOKEN_PREFIX}{idx}{_TOKEN_SUFFIX}"

    def add_block(self, expr: str) -> str:
        cleaned = _normalize_math_expr(expr, multiline=True)
        idx = len(self.block)
        self.block.append(cleaned)
        return f"{_BLOCK_TOKEN_PREFIX}{idx}{_TOKEN_SUFFIX}"

    def restore(self, text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            token = match.group(0)
            idx = int(match.group(1))
            if token.startswith(_BLOCK_TOKEN_PREFIX):
                expr = self.block[idx]
                return f"\n\n$$\n{expr}\n$$\n\n"
            expr = self.inline[idx]
            return f"${expr}$"

        restored = _ANY_PLACEHOLDER_RE.sub(_repl, text)
        restored = re.sub(r"(?<!\$)\$([^\n$]+)\$(?=\$(?!\$))", r"$\1$ ", restored)
        return restored

    def restore_plain_text(self, text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            token = match.group(0)
            idx = int(match.group(1))
            if token.startswith(_BLOCK_TOKEN_PREFIX):
                return self.block[idx]
            return self.inline[idx]

        return _ANY_PLACEHOLDER_RE.sub(_repl, text)


def _normalize_math_expr(expr: str, *, multiline: bool = False) -> str:
    out = expr
    for uni, latex in _UNICODE_TO_LATEX.items():
        if uni in out:
            out = out.replace(uni, latex)
    if multiline:
        lines = [line.strip() for line in out.strip().splitlines()]
        return "\n".join(lines)
    return re.sub(r"\s+", " ", out).strip()


def _inline_dom_to_latex(node: Tag | NavigableString) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        text = str(node)
        for uni, latex in _UNICODE_TO_LATEX.items():
            if uni in text:
                text = text.replace(uni, latex)
        return text

    name = (node.name or "").lower()
    if name == "br":
        return r" \\ "
    inner = "".join(_inline_dom_to_latex(child) for child in node.children)
    if name == "sup":
        return f"^{{{inner.strip()}}}"
    if name == "sub":
        return f"_{{{inner.strip()}}}"
    classes = set(node.get("class") or [])
    if "tex-font-style-tt" in classes or name == "code":
        return rf"\texttt{{{inner.strip()}}}"
    if "tex-font-style-bf" in classes or "tex-font-style-bold" in classes or name in ("b", "strong"):
        return rf"\mathbf{{{inner.strip()}}}"
    return inner


def _replace_math_delimiters_in_text(text: str, store: MathStore) -> str:
    out = _CF_BLOCK_MATH_RE.sub(lambda m: store.add_block(m.group(1)), text)
    out = _CF_INLINE_MATH_RE.sub(lambda m: store.add_inline(m.group(1)), out)
    out = _LATEX_BLOCK_BRACKET_RE.sub(lambda m: store.add_block(m.group(1)), out)
    out = _LATEX_INLINE_PAREN_RE.sub(lambda m: store.add_inline(m.group(1)), out)
    out = _STD_BLOCK_MATH_RE.sub(lambda m: store.add_block(m.group(1)), out)
    out = _STD_INLINE_MATH_RE.sub(lambda m: store.add_inline(m.group(1)), out)
    return out


def _is_inside_code_or_pre(node: Tag | NavigableString) -> bool:
    parent = node.parent
    while isinstance(parent, Tag):
        if (parent.name or "").lower() in ("pre", "code"):
            return True
        parent = parent.parent
    return False


def _pre_has_math(pre_tag: Tag) -> bool:
    if pre_tag.find("var") is not None:
        return True
    if pre_tag.find(class_="tex-span") is not None:
        return True
    raw = pre_tag.get_text()
    return bool(
        _LATEX_INLINE_PAREN_RE.search(raw)
        or _LATEX_BLOCK_BRACKET_RE.search(raw)
        or _CF_INLINE_MATH_RE.search(raw)
    )


def _is_safe_link_url(raw: str) -> bool:
    cleaned = raw.strip()
    if not cleaned or cleaned.startswith("//") or "\\" in cleaned:
        return False
    parsed = urlsplit(cleaned)
    if not parsed.scheme:
        return True
    return parsed.scheme.lower() in ("http", "https", "mailto")


def _fence_for_text(content: str, lang: str = "text") -> str:
    runs = re.findall(r"`+", content)
    max_ticks = max((len(r) for r in runs), default=0)
    fence = "`" * max(3, max_ticks + 1)
    body = content.rstrip("\n")
    return f"{fence}{lang}\n{body}\n{fence}"


def _escape_plain_text(text: str) -> str:
    return _TEXT_TAG_START_RE.sub(r"\\<", text)


@dataclass
class HtmlToMarkdownResult:
    markdown: str
    warnings: list[str] = field(default_factory=list)


ImageResolver = Callable[[str, str], str]
InlineSvgResolver = Callable[[str], str]


def _default_image_resolver(src: str, alt: str) -> str:
    return f"![{alt}]({src})"


def convert_html_to_markdown(
    html_or_tag: str | Tag,
    *,
    base_url: str | None = None,
    image_resolver: ImageResolver | None = None,
    inline_svg_resolver: InlineSvgResolver | None = None,
    section_name: str = "statement",
) -> HtmlToMarkdownResult:
    if isinstance(html_or_tag, Tag):
        soup = BeautifulSoup(str(html_or_tag), "lxml")
        root: Tag = soup.body if soup.body is not None else soup
    else:
        soup = BeautifulSoup(html_or_tag, "lxml")
        root = soup.body if soup.body is not None else soup

    for comment in list(root.find_all(string=lambda s: isinstance(s, Comment))):
        comment.extract()
    for tag in list(root.find_all(_DROP_TAGS)):
        tag.decompose()

    store = MathStore()
    warnings: list[str] = []
    resolve_img = image_resolver or _default_image_resolver

    for tex_span in list(root.find_all("span", class_="tex-span")):
        if tex_span.parent is None:
            continue
        expr = _inline_dom_to_latex(tex_span).strip()
        if expr:
            tex_span.replace_with(NavigableString(store.add_inline(expr)))
        else:
            tex_span.decompose()

    for var_tag in list(root.find_all("var")):
        if var_tag.parent is None:
            continue
        expr = _inline_dom_to_latex(var_tag).strip()
        if expr:
            var_tag.replace_with(NavigableString(store.add_inline(expr)))
        else:
            var_tag.decompose()

    for text_node in list(root.find_all(string=True)):
        if isinstance(text_node, Comment) or text_node.parent is None:
            continue
        if _is_inside_code_or_pre(text_node):
            parent_pre = text_node.find_parent("pre")
            if parent_pre is None or not _pre_has_math(parent_pre):
                continue
        raw = str(text_node)
        replaced = _replace_math_delimiters_in_text(raw, store)
        if replaced != raw:
            text_node.replace_with(NavigableString(replaced))

    def _render_children(node: Tag) -> str:
        return "".join(_render_node(child) for child in node.children)

    def _render_table(table_tag: Tag) -> str:
        rows = _extract_table_rows(table_tag)
        if not rows:
            return ""
        is_complex = _table_is_complex(table_tag, rows)
        if is_complex:
            if "complex_table_downgraded" not in warnings:
                warnings.append("complex_table_downgraded")
            grid_text = _render_complex_table_ascii(rows, store)
            return f"\n\n{_fence_for_text(grid_text, 'text')}\n\n"

        rendered_rows: list[list[str]] = []
        max_cols = 0
        for row_cells in rows:
            cells_md: list[str] = []
            for cell in row_cells:
                cell_text = re.sub(r"\s+", " ", _render_children(cell)).strip()
                cell_text = cell_text.replace("|", r"\|")
                cells_md.append(cell_text)
            max_cols = max(max_cols, len(cells_md))
            rendered_rows.append(cells_md)

        if max_cols == 0:
            return ""
        padded = [r + [""] * (max_cols - len(r)) for r in rendered_rows]
        header = padded[0]
        body = padded[1:]
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(["---"] * max_cols) + " |",
        ]
        for row in body:
            lines.append("| " + " | ".join(row) + " |")
        return "\n\n" + "\n".join(lines) + "\n\n"

    def _render_list(list_tag: Tag, *, ordered: bool, depth: int = 0) -> str:
        items: list[str] = []
        indent = "  " * depth
        counter = 1
        for child in list_tag.children:
            if not isinstance(child, Tag) or (child.name or "").lower() != "li":
                continue
            prefix = f"{counter}. " if ordered else "- "
            counter += 1
            parts: list[str] = []
            nested: list[str] = []
            for li_child in child.children:
                if isinstance(li_child, Tag) and (li_child.name or "").lower() in ("ul", "ol"):
                    nested.append(
                        _render_list(
                            li_child,
                            ordered=(li_child.name or "").lower() == "ol",
                            depth=depth + 1,
                        ).strip("\n")
                    )
                else:
                    parts.append(_render_node(li_child))
            line_body = re.sub(r"\n{2,}", "\n", "".join(parts)).strip()
            line_body = line_body.replace("\n", f"\n{indent}  ")
            entry = f"{indent}{prefix}{line_body}"
            if nested:
                entry = entry + "\n" + "\n".join(nested)
            items.append(entry)
        block = "\n".join(items)
        return f"\n\n{block}\n\n" if depth == 0 else f"\n{block}\n"

    def _render_pre(pre_tag: Tag) -> str:
        has_math_token = bool(_ANY_PLACEHOLDER_RE.search(pre_tag.get_text()))
        if has_math_token or _pre_has_math(pre_tag):
            inner_md = _render_pre_as_blockquote(pre_tag)
            return f"\n\n{inner_md}\n\n"
        raw_code = pre_tag.get_text()
        raw_code = raw_code.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        return f"\n\n{_fence_for_text(raw_code, 'text')}\n\n"

    def _render_pre_as_blockquote(pre_tag: Tag) -> str:
        def _collect_text(el: Tag | NavigableString) -> str:
            if isinstance(el, NavigableString):
                return _escape_plain_text(str(el))
            tag_name = (el.name or "").lower()
            if tag_name == "br":
                return "\n"
            return "".join(_collect_text(ch) for ch in el.children)

        raw = _collect_text(pre_tag).replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        lines = raw.split("\n")
        quoted: list[str] = []
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                quoted.append(">")
            else:
                suffix = "  " if idx < len(lines) - 1 else ""
                quoted.append(f"> {stripped}{suffix}")
        return "\n".join(quoted)

    def _render_node(node: Tag | NavigableString) -> str:
        if isinstance(node, Comment):
            return ""
        if isinstance(node, NavigableString):
            text = str(node)
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            text = re.sub(r"[ \t\n]+", " ", text)
            return _escape_plain_text(text)

        name = (node.name or "").lower()
        classes = set(node.get("class") or [])

        if name in ("html", "body"):
            return _render_children(node)
        if name == "svg":
            if inline_svg_resolver is not None:
                return f"\n\n{inline_svg_resolver(str(node))}\n\n"
            return ""
        if name == "img":
            src = str(node.get("src") or "").strip()
            alt = re.sub(r"\s+", " ", str(node.get("alt") or "")).strip()
            if not src:
                return ""
            if base_url:
                src = urljoin(base_url, src)
            return resolve_img(src, alt)
        if name == "br":
            return "  \n"
        if name == "hr":
            return "\n\n---\n\n"
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(name[1])
            heading = _render_children(node).strip()
            if not heading:
                return ""
            return f"\n\n{'#' * level} {heading}\n\n"
        if name == "p":
            body = _render_children(node).strip()
            return f"\n\n{body}\n\n" if body else ""
        if name == "blockquote":
            body = _render_children(node).strip()
            if not body:
                return ""
            lines = [f"> {ln}" if ln.strip() else ">" for ln in body.splitlines()]
            return "\n\n" + "\n".join(lines) + "\n\n"
        if name == "pre":
            return _render_pre(node)
        if name == "code":
            if node.find_parent("pre") is not None:
                return node.get_text()
            code_text = node.get_text().strip()
            if not code_text:
                return ""
            if "`" in code_text:
                return f"`` {code_text} ``"
            return f"`{code_text}`"
        if name == "table":
            return _render_table(node)
        if name == "ul":
            return _render_list(node, ordered=False)
        if name == "ol":
            return _render_list(node, ordered=True)
        if name == "a":
            label = _render_children(node).strip()
            href = str(node.get("href") or "").strip()
            if base_url and href and not href.startswith("#") and ":" not in href.split("/", 1)[0]:
                href = urljoin(base_url, href)
            if not label:
                label = href
            if href and _is_safe_link_url(href):
                return f"[{label}]({href})"
            return label
        if name in ("strong", "b") or "tex-font-style-bf" in classes or "tex-font-style-bold" in classes:
            inner = _render_children(node).strip()
            return f"**{inner}**" if inner else ""
        if (
            name in ("em", "i", "u")
            or "tex-font-style-it" in classes
            or "tex-font-style-sl" in classes
            or "tex-font-style-underline" in classes
        ):
            inner = _render_children(node).strip()
            return f"*{inner}*" if inner else ""
        if "tex-font-style-tt" in classes:
            inner = node.get_text().strip()
            if not inner:
                return ""
            if _ANY_PLACEHOLDER_RE.search(inner):
                return _render_children(node)
            if "`" in inner:
                return f"`` {inner} ``"
            return f"`{inner}`"
        if name in ("del", "s", "strike") or "tex-font-style-strikethrough" in classes:
            inner = _render_children(node).strip()
            return f"~~{inner}~~" if inner else ""
        if name == "sup":
            inner = _render_children(node).strip()
            return f"^{inner}" if inner else ""
        if name == "sub":
            inner = _render_children(node).strip()
            return f"_{inner}" if inner else ""
        if name in ("div", "section", "article", "center", "figure", "figcaption", "dl", "dt", "dd"):
            inner = _render_children(node).strip()
            return f"\n\n{inner}\n\n" if inner else ""
        return _render_children(node)

    rendered = _render_node(root)
    restored = store.restore(rendered)
    cleaned = _cleanup_markdown(restored)
    assert_no_raw_html(cleaned, section_name=section_name)
    return HtmlToMarkdownResult(markdown=cleaned, warnings=warnings)


def _extract_table_rows(table_tag: Tag) -> list[list[Tag]]:
    rows: list[list[Tag]] = []
    for tr in table_tag.find_all("tr"):
        if tr.find_parent("table") is not table_tag:
            continue
        cells = [
            cell
            for cell in tr.find_all(["th", "td"], recursive=False)
            if isinstance(cell, Tag)
        ]
        if cells:
            rows.append(cells)
    return rows


def _parse_span_attr(cell: Tag, attr: str) -> int:
    raw = str(cell.get(attr) or "1").strip()
    try:
        val = int(raw)
        return max(1, val)
    except ValueError:
        return 1


def _table_is_complex(table_tag: Tag, rows: list[list[Tag]]) -> bool:
    for row in rows:
        for cell in row:
            if _parse_span_attr(cell, "colspan") > 1 or _parse_span_attr(cell, "rowspan") > 1:
                return True
            if cell.find("table") is not None:
                return True
    return False


def _render_complex_table_ascii(rows: list[list[Tag]], store: MathStore) -> str:
    grid: list[list[str | None]] = []
    for r_idx, row in enumerate(rows):
        while len(grid) <= r_idx:
            grid.append([])
        col = 0
        for cell in row:
            while col < len(grid[r_idx]) and grid[r_idx][col] is not None:
                col += 1
            colspan = _parse_span_attr(cell, "colspan")
            rowspan = _parse_span_attr(cell, "rowspan")
            raw_text = re.sub(r"\s+", " ", store.restore_plain_text(cell.get_text(" "))).strip()
            for dr in range(rowspan):
                target_r = r_idx + dr
                while len(grid) <= target_r:
                    grid.append([])
                while len(grid[target_r]) < col + colspan:
                    grid[target_r].append(None)
                for dc in range(colspan):
                    if dr == 0 and dc == 0:
                        grid[target_r][col + dc] = raw_text
                    elif dr == 0:
                        grid[target_r][col + dc] = "<-"
                    else:
                        grid[target_r][col + dc] = "^"
            col += colspan

    max_cols = max((len(r) for r in grid), default=0)
    normalized = [
        [(r[c] if c < len(r) and r[c] is not None else "") for c in range(max_cols)]
        for r in grid
    ]
    widths = [
        max((len(row[c]) for row in normalized), default=3)
        for c in range(max_cols)
    ]
    widths = [max(w, 3) for w in widths]
    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep]
    for r_idx, row in enumerate(normalized):
        lines.append("| " + " | ".join(row[c].ljust(widths[c]) for c in range(max_cols)) + " |")
        if r_idx == 0 or r_idx == len(normalized) - 1:
            lines.append(sep)
    return "\n".join(lines)


def _cleanup_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [
        line if line.endswith("  ") else line.rstrip(" \t")
        for line in text.split("\n")
    ]
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def normalize_markdown_with_embedded_html(
    md: str,
    *,
    base_url: str | None = None,
    image_resolver: ImageResolver | None = None,
    inline_svg_resolver: InlineSvgResolver | None = None,
    section_name: str = "statement",
) -> HtmlToMarkdownResult:
    if not md or not md.strip():
        return HtmlToMarkdownResult(markdown="")

    warnings: list[str] = []
    resolve_img = image_resolver or _default_image_resolver

    protected_tokens: list[str] = []

    def _stash(raw: str) -> str:
        idx = len(protected_tokens)
        protected_tokens.append(raw)
        return f"ZZALGPROT{idx}ZZ"

    def _protect_fences(text: str) -> str:
        lines = text.splitlines(keepends=True)
        out: list[str] = []
        in_fence: tuple[str, int] | None = None
        buf: list[str] = []
        for line in lines:
            stripped = line.lstrip(" \t")
            if in_fence is None:
                m = re.match(r"^(`{3,}|~{3,})", stripped)
                if m:
                    in_fence = (m.group(1)[0], len(m.group(1)))
                    buf = [line]
                    continue
                out.append(line)
            else:
                buf.append(line)
                ch, length = in_fence
                if stripped.startswith(ch * length) and stripped.strip(ch + " \t\r\n") == "":
                    out.append(_stash("".join(buf)))
                    in_fence = None
                    buf = []
        if buf:
            out.append(_stash("".join(buf)))
        return "".join(out)

    working = _protect_fences(md.replace("\r\n", "\n"))
    working = re.sub(r"(`+)([^`\n]+?)\1", lambda m: _stash(m.group(0)), working)
    working = _STD_BLOCK_MATH_RE.sub(lambda m: _stash(m.group(0)), working)
    working = _STD_INLINE_MATH_RE.sub(lambda m: _stash(m.group(0)), working)

    def _rewrite_md_img(match: re.Match[str]) -> str:
        alt = match.group("alt").strip()
        inner = match.group("inner").strip()
        if inner.startswith("<") and ">" in inner:
            src = inner[1 : inner.find(">")].strip()
        else:
            src = inner.split(None, 1)[0].strip()
        if base_url:
            src = urljoin(base_url, src)
        return resolve_img(src, alt)

    working = _MD_IMAGE_RE.sub(_rewrite_md_img, working)

    if _INLINE_HTML_IN_MD_RE.search(working):
        block_html_re = re.compile(
            r"</?(?:table|thead|tbody|tr|td|th|div|p|ul|ol|li|pre|blockquote|center|svg|figure|section|article|details)\b",
            re.IGNORECASE,
        )
        converted_blocks: list[str] = []
        for block in re.split(r"\n{2,}", working):
            if not _INLINE_HTML_IN_MD_RE.search(block):
                converted_blocks.append(block)
            elif block_html_re.search(block):
                res = convert_html_to_markdown(
                    block,
                    base_url=base_url,
                    image_resolver=resolve_img,
                    inline_svg_resolver=inline_svg_resolver,
                    section_name=section_name,
                )
                for w in res.warnings:
                    if w not in warnings:
                        warnings.append(w)
                converted_blocks.append(res.markdown)
            else:
                new_lines: list[str] = []
                for ln in block.split("\n"):
                    if _INLINE_HTML_IN_MD_RE.search(ln):
                        res = convert_html_to_markdown(
                            ln,
                            base_url=base_url,
                            image_resolver=resolve_img,
                            inline_svg_resolver=inline_svg_resolver,
                            section_name=section_name,
                        )
                        for w in res.warnings:
                            if w not in warnings:
                                warnings.append(w)
                        new_lines.append(res.markdown)
                    else:
                        new_lines.append(ln)
                converted_blocks.append("\n".join(new_lines))
        working = "\n\n".join(converted_blocks)

    working = _TEXT_TAG_START_RE.sub(r"\\<", working)

    def _restore_prot(match: re.Match[str]) -> str:
        return protected_tokens[int(match.group(1))]

    restored = re.sub(r"ZZALGPROT(\d+)ZZ", _restore_prot, working)
    cleaned = _cleanup_markdown(restored)
    assert_no_raw_html(cleaned, section_name=section_name)
    return HtmlToMarkdownResult(markdown=cleaned, warnings=warnings)


def assert_no_raw_html(markdown: str, *, section_name: str = "statement") -> None:
    if not markdown:
        return
    if _ANY_PLACEHOLDER_RE.search(markdown):
        raise RawHtmlDetectedError(section_name, "Unresolved math placeholder in output")

    lines = markdown.splitlines()
    in_fence: tuple[str, int] | None = None
    in_block_math = False
    for line in lines:
        stripped = line.lstrip(" \t")
        if in_fence is not None:
            ch, length = in_fence
            if stripped.startswith(ch * length) and stripped.strip(ch + " \t") == "":
                in_fence = None
            continue
        fence_match = re.match(r"^(?:[ ]{0,3}>[ \t]?)*[ \t]*(`{3,}|~{3,})", line)
        if fence_match:
            marker = fence_match.group(1)
            in_fence = (marker[0], len(marker))
            continue

        if stripped == "$$" or (
            stripped.startswith("$$") and stripped.count("$$") % 2 == 1
        ):
            in_block_math = not in_block_math
            continue
        if in_block_math:
            if stripped.endswith("$$") and stripped.count("$$") % 2 == 1:
                in_block_math = False
            continue

        scrubbed = _strip_inline_code_and_math(line)
        for m in _RAW_HTML_TAG_RE.finditer(scrubbed):
            start = m.start()
            backslashes = 0
            pos = start - 1
            while pos >= 0 and scrubbed[pos] == "\\":
                backslashes += 1
                pos -= 1
            if backslashes % 2 == 1:
                continue
            raise RawHtmlDetectedError(section_name, m.group(0))


def _strip_inline_code_and_math(line: str) -> str:
    out: list[str] = []
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch == "`":
            run = idx
            while run < n and line[run] == "`":
                run += 1
            ticks = run - idx
            closing = line.find("`" * ticks, run)
            if closing != -1:
                idx = closing + ticks
                continue
        if ch == "$" and (idx == 0 or line[idx - 1] != "\\"):
            if idx + 1 < n and line[idx + 1] == "$":
                closing = line.find("$$", idx + 2)
                if closing != -1:
                    idx = closing + 2
                    continue
            else:
                search_pos = idx + 1
                while search_pos < n:
                    cand = line.find("$", search_pos)
                    if cand == -1:
                        break
                    if line[cand - 1] != "\\":
                        idx = cand + 1
                        break
                    search_pos = cand + 1
                else:
                    out.append(ch)
                    idx += 1
                continue
        out.append(ch)
        idx += 1
    return "".join(out)
