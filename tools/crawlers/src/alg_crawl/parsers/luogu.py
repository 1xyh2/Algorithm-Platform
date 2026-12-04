from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup

from alg_crawl.assets import ProblemAssetLocalizer
from alg_crawl.browser import InteractiveBrowserSession
from alg_crawl.cache import CachedAssetEntry, CachedProblemRecord, CrawlerCache
from alg_crawl.html_import import import_single_html_to_cache
from alg_crawl.http_client import PoliteHttpClient
from alg_crawl.mappings import CrawlerMappings
from alg_crawl.markdown_pipeline import normalize_markdown_with_embedded_html
from alg_crawl.models import (
    AccessLayer,
    CrawlerError,
    ImporterProblemItem,
    ImporterSample,
    ImporterStatement,
    LuoguMirrorRejectedError,
    ParsedProblemResult,
    UnsupportedProblemError,
)
from alg_crawl.parsers import NormalizedTarget, build_forced_draft_notice, clamp_limits

LUOGU_BASE_URL = "https://www.luogu.com.cn"
_LUOGU_URL_RE = re.compile(r"luogu\.com\.cn/problem/([A-Za-z0-9_]+)", re.IGNORECASE)
_FE_INJECTION_DECODE_RE = re.compile(
    r'window\._feInjection\s*=\s*JSON\.parse\(\s*decodeURIComponent\(\s*"([^"]+)"\s*\)\s*\)'
)
_FE_INJECTION_OBJ_RE = re.compile(
    r"window\._feInjection\s*=\s*(\{.*?\})\s*;",
    re.DOTALL,
)
_MD_IMG_URL_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)")
_HTML_IMG_SRC_RE = re.compile(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', re.IGNORECASE)


def normalize_luogu_target(
    raw_target: str,
    *,
    mappings: CrawlerMappings,
    allow_mirror: bool = False,
) -> NormalizedTarget:
    cleaned = raw_target.strip()
    m = _LUOGU_URL_RE.search(cleaned)
    pid = m.group(1) if m else cleaned
    pid = pid.strip()
    if not pid:
        raise CrawlerError("INVALID_TARGET", "Luogu problem target must not be empty")

    if re.match(r"^[pb]\d+$", pid, re.IGNORECASE):
        pid = pid.upper()
    elif re.match(r"^(cf|sp|uva)[A-Za-z0-9]+$", pid, re.IGNORECASE):
        pid = pid.upper()
    elif re.match(r"^at_", pid, re.IGNORECASE):
        pid = "AT_" + pid[3:]

    if not allow_mirror and not mappings.is_luogu_native(pid):
        raise LuoguMirrorRejectedError(pid)

    return NormalizedTarget(
        site="luogu",
        mode="single",
        cache_key=pid,
        external_id=pid,
        contest_id=None,
        problem_index=None,
        source_url=f"{LUOGU_BASE_URL}/problem/{pid}",
    )


def extract_luogu_problem_payload(raw_html: str) -> dict[str, Any]:
    soup = BeautifulSoup(raw_html, "lxml")

    lentille = soup.find("script", id="lentille-context")
    if lentille is not None and lentille.string:
        try:
            parsed = json.loads(lentille.string)
            problem = (parsed.get("data") or {}).get("problem")
            if isinstance(problem, dict):
                return problem
        except ValueError:
            pass

    m_enc = _FE_INJECTION_DECODE_RE.search(raw_html)
    if m_enc:
        try:
            decoded = unquote(m_enc.group(1))
            parsed = json.loads(decoded)
            problem = (parsed.get("currentData") or {}).get("problem")
            if isinstance(problem, dict):
                return problem
        except ValueError as exc:
            raise CrawlerError(
                "LUOGU_PARSE_ERROR",
                f"Failed to decode Luogu _feInjection JSON: {exc}",
            ) from exc

    m_obj = _FE_INJECTION_OBJ_RE.search(raw_html)
    if m_obj:
        try:
            parsed = json.loads(m_obj.group(1))
            problem = (parsed.get("currentData") or {}).get("problem")
            if isinstance(problem, dict):
                return problem
        except ValueError as exc:
            raise CrawlerError(
                "LUOGU_PARSE_ERROR",
                f"Failed to parse inline Luogu _feInjection JSON: {exc}",
            ) from exc

    raise CrawlerError(
        "LUOGU_INJECTION_NOT_FOUND",
        "Could not locate _feInjection or lentille-context problem data in Luogu HTML",
    )


def _extract_luogu_sections_raw(problem: dict[str, Any]) -> tuple[str, str, str, str, str]:
    content = problem.get("content") if isinstance(problem.get("content"), dict) else {}
    background = str(content.get("background") or problem.get("background") or "").strip()
    description = str(content.get("description") or problem.get("description") or "").strip()
    input_fmt = str(
        content.get("formatI")
        or content.get("inputFormat")
        or problem.get("inputFormat")
        or ""
    ).strip()
    output_fmt = str(
        content.get("formatO")
        or content.get("outputFormat")
        or problem.get("outputFormat")
        or ""
    ).strip()
    hint = str(content.get("hint") or problem.get("hint") or "").strip()
    return background, description, input_fmt, output_fmt, hint


def _normalize_luogu_img_url(raw_url: str, base_url: str) -> str:
    cleaned = raw_url.strip().strip("<>")
    if cleaned.startswith("//"):
        return "https:" + cleaned
    return urljoin(base_url, cleaned)


def discover_luogu_image_urls(raw_html: str, *, base_url: str) -> list[str]:
    try:
        problem = extract_luogu_problem_payload(raw_html)
    except CrawlerError:
        return []
    sections = _extract_luogu_sections_raw(problem)
    urls: list[str] = []
    seen: set[str] = set()
    for text in sections:
        if not text:
            continue
        for match in _MD_IMG_URL_RE.finditer(text):
            resolved = _normalize_luogu_img_url(match.group(1), base_url)
            if resolved not in seen:
                seen.add(resolved)
                urls.append(resolved)
        for match in _HTML_IMG_SRC_RE.finditer(text):
            resolved = _normalize_luogu_img_url(match.group(1), base_url)
            if resolved not in seen:
                seen.add(resolved)
                urls.append(resolved)
    return urls


def fetch_luogu_target(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None = None,
    browser: InteractiveBrowserSession | None = None,
    from_html: Path | None = None,
    force_fetch: bool = False,
) -> dict[str, Any]:
    assert target.external_id is not None
    problem_dir = cache.target_dir("luogu", target.cache_key)

    if not force_fetch and from_html is None and cache.is_problem_complete(problem_dir):
        return {"fetched": 0, "skipped_cached": 1, "external_ids": [target.external_id]}

    if from_html is not None:
        html_file = from_html
        if html_file.is_dir():
            candidate = html_file / f"{target.external_id}.html"
            if not candidate.is_file():
                html_files = sorted(html_file.glob("*.html"))
                if not html_files:
                    raise CrawlerError("NO_HTML_FILES", f"No HTML files in {html_file}")
                candidate = html_files[0]
            html_file = candidate
        raw_html = html_file.read_text(encoding="utf-8", errors="replace")
        img_urls = discover_luogu_image_urls(raw_html, base_url=target.source_url)
        import_single_html_to_cache(
            cache,
            site="luogu",
            external_id=target.external_id,
            source_url=target.source_url,
            html_path=html_file,
            problem_dir=problem_dir,
            image_urls=img_urls,
        )
        return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}

    access_layer: AccessLayer
    if browser is not None:
        raw_html = browser.fetch_html(target.source_url)
        access_layer = "L2"
    elif http_client is not None:
        resp = http_client.get(target.source_url)
        raw_html = resp.text
        access_layer = "L1"
    else:
        raise CrawlerError("NO_FETCH_TRANSPORT", "No HTTP, browser, or HTML source configured")

    img_urls = discover_luogu_image_urls(raw_html, base_url=target.source_url)
    assets: dict[str, CachedAssetEntry] = {}
    for idx, img_url in enumerate(img_urls, start=1):
        try:
            if browser is not None:
                data, ctype = browser.fetch_bytes(img_url)
            else:
                assert http_client is not None
                data, ctype = http_client.get_bytes(img_url, referer=target.source_url)
            assets[img_url] = cache.store_raw_asset(
                problem_dir,
                original_url=img_url,
                data=data,
                content_type=ctype,
                index=idx,
            )
        except Exception as exc:
            assets[img_url] = CachedAssetEntry(
                original_url=img_url,
                local_rel=None,
                status="failed",
                error=str(exc),
            )

    cache.write_problem(
        problem_dir,
        site="luogu",
        external_id=target.external_id,
        source_url=target.source_url,
        access_layer=access_layer,
        raw_html=raw_html,
        assets=assets,
    )
    return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}


def parse_luogu_cached_problem(
    record: CachedProblemRecord,
    *,
    mappings: CrawlerMappings,
    allow_mirror: bool = False,
    allow_missing_assets: bool = False,
    force_unsupported: bool = False,
) -> ParsedProblemResult:
    problem = extract_luogu_problem_payload(record.raw_html)
    external_id = str(problem.get("pid") or record.external_id).strip()
    if not allow_mirror and not mappings.is_luogu_native(external_id):
        raise LuoguMirrorRejectedError(external_id)

    title = str(problem.get("title") or "").strip()
    if not title:
        raise CrawlerError("LUOGU_PARSE_ERROR", f"Missing problem title for {external_id}")

    background, raw_desc, raw_in, raw_out, raw_hint = _extract_luogu_sections_raw(problem)
    merged_desc = "\n\n".join(part for part in (background, raw_desc) if part)
    if not merged_desc:
        raise CrawlerError("LUOGU_PARSE_ERROR", f"Missing problem description for {external_id}")

    warnings: list[str] = []
    localizer = ProblemAssetLocalizer(
        external_id=external_id,
        problem_dir=record.problem_dir,
        cached_assets=record.assets,
        allow_missing_assets=allow_missing_assets,
    )

    def _resolve_img(src: str, alt: str) -> str:
        normalized_src = _normalize_luogu_img_url(src, record.source_url or LUOGU_BASE_URL)
        loc = localizer.localize_url(normalized_src)
        if loc is None:
            return f"*[Missing image: {alt or 'image'}]*"
        return f"![{alt}]({loc.rel_path})"

    def _resolve_svg(svg_markup: str) -> str:
        loc = localizer.localize_inline_svg(svg_markup)
        return f"![diagram]({loc.rel_path})"

    desc_res = normalize_markdown_with_embedded_html(
        merged_desc,
        base_url=record.source_url or LUOGU_BASE_URL,
        image_resolver=_resolve_img,
        inline_svg_resolver=_resolve_svg,
        section_name="description",
    )
    in_res = normalize_markdown_with_embedded_html(
        raw_in,
        base_url=record.source_url or LUOGU_BASE_URL,
        image_resolver=_resolve_img,
        inline_svg_resolver=_resolve_svg,
        section_name="input_format",
    )
    out_res = normalize_markdown_with_embedded_html(
        raw_out,
        base_url=record.source_url or LUOGU_BASE_URL,
        image_resolver=_resolve_img,
        inline_svg_resolver=_resolve_svg,
        section_name="output_format",
    )
    hint_res = normalize_markdown_with_embedded_html(
        raw_hint,
        base_url=record.source_url or LUOGU_BASE_URL,
        image_resolver=_resolve_img,
        inline_svg_resolver=_resolve_svg,
        section_name="constraints_and_hints",
    )
    for res in (desc_res, in_res, out_res, hint_res):
        for w in res.warnings:
            if w not in warnings:
                warnings.append(w)

    raw_samples = problem.get("samples") or []
    samples: list[ImporterSample] = []
    for pair in raw_samples:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            samples.append(
                ImporterSample(
                    input=str(pair[0]),
                    output=str(pair[1]),
                )
            )
        elif isinstance(pair, dict) and "input" in pair and "output" in pair:
            samples.append(
                ImporterSample(
                    input=str(pair["input"]),
                    output=str(pair["output"]),
                    explanation=str(pair["explanation"]) if pair.get("explanation") else None,
                )
            )

    limits = problem.get("limits") if isinstance(problem.get("limits"), dict) else {}
    time_vals = limits.get("time") if isinstance(limits.get("time"), list) else []
    mem_vals = limits.get("memory") if isinstance(limits.get("memory"), list) else []
    raw_time_ms = int(max(time_vals)) if time_vals else 1000
    raw_mem_kb = int(max(mem_vals)) if mem_vals else 262144
    time_limit_ms, memory_limit_kb = clamp_limits(raw_time_ms, raw_mem_kb, warnings)

    raw_tags = list(problem.get("tags") or [])
    raw_tag_strings = [str(t) for t in raw_tags]
    problem_type = str(problem.get("type") or "").strip().lower()
    if problem_type in ("interactive", "submit-answer"):
        raw_tag_strings.append(problem_type)
    if problem.get("flag") == "interactive" or problem.get("judgeType") == "interactive":
        raw_tag_strings.append("interactive")

    unsupported_reason = mappings.detect_unsupported_reason(
        tags=raw_tag_strings,
        texts=(title, desc_res.markdown, in_res.markdown, out_res.markdown, hint_res.markdown),
        sample_count=len(samples),
    )
    hints_md = hint_res.markdown
    if unsupported_reason is not None:
        if not force_unsupported:
            raise UnsupportedProblemError(external_id, unsupported_reason)
        warnings.append(f"forced_unsupported:{unsupported_reason}")
        notice = build_forced_draft_notice(unsupported_reason)
        hints_md = f"{notice}\n\n{hints_md}".strip() if hints_md else notice
        if not samples:
            samples.append(
                ImporterSample(
                    input="",
                    output="",
                    explanation="No sample I/O in source problem (imported via --force as draft).",
                )
            )

    difficulty, source_difficulty = mappings.map_luogu_difficulty(problem.get("difficulty"))
    topic_tags = mappings.map_tags(raw_tags, is_luogu=True)
    contest_series, contest_year = mappings.detect_contest_metadata(title, background)
    checker, checker_warnings = mappings.detect_checker(
        desc_res.markdown, out_res.markdown, hints_md
    )
    warnings.extend(checker_warnings)
    warnings.extend(localizer.warnings)

    item = ImporterProblemItem(
        source_platform="luogu",
        external_id=external_id,
        title=title,
        difficulty=difficulty,
        source_url=record.source_url or f"{LUOGU_BASE_URL}/problem/{external_id}",
        source_difficulty=source_difficulty,
        contest_series=contest_series,
        contest_year=contest_year,
        time_limit_ms=time_limit_ms,
        memory_limit_kb=memory_limit_kb,
        topic_tags=topic_tags,
        statement_language="zh",
        statement=ImporterStatement(
            description=desc_res.markdown,
            input_format=in_res.markdown,
            output_format=out_res.markdown,
            constraints_and_hints=hints_md,
        ),
        samples=samples,
        checker=checker,
    )
    return ParsedProblemResult(
        item=item,
        assets=dict(localizer.assets_by_rel_path),
        warnings=warnings,
    )
