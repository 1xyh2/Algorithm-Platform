from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from alg_crawl.assets import ProblemAssetLocalizer
from alg_crawl.browser import InteractiveBrowserSession
from alg_crawl.cache import CachedAssetEntry, CachedProblemRecord, CrawlerCache
from alg_crawl.html_import import import_single_html_to_cache, list_saved_html_files
from alg_crawl.http_client import PoliteHttpClient
from alg_crawl.mappings import CrawlerMappings
from alg_crawl.markdown_pipeline import convert_html_to_markdown
from alg_crawl.models import (
    AccessLayer,
    CrawlerError,
    ImporterProblemItem,
    ImporterSample,
    ImporterStatement,
    ParsedProblemResult,
    StatementLang,
    UnsupportedProblemError,
)
from alg_crawl.parsers import NormalizedTarget, build_forced_draft_notice, clamp_limits

ATCODER_BASE_URL = "https://atcoder.jp"
_AT_TASK_URL_RE = re.compile(
    r"atcoder\.jp/contests/([A-Za-z0-9_-]+)/tasks/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
_AT_CONTEST_URL_RE = re.compile(
    r"atcoder\.jp/contests/([A-Za-z0-9_-]+)(?:/tasks)?/?$",
    re.IGNORECASE,
)
_AT_TASK_ID_RE = re.compile(r"^([a-zA-Z0-9-]+)[/_]([a-zA-Z0-9]+)$")
_AT_TITLE_PREFIX_RE = re.compile(r"^[A-Za-z0-9]+\s*[-–—]\s*")
_AT_TIME_RE = re.compile(
    r"(?:Time\s*Limit|実行時間制限)\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)\s*(sec|seconds?|ms)",
    re.IGNORECASE,
)
_AT_MEM_RE = re.compile(
    r"(?:Memory\s*Limit|メモリ制限)\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)\s*(MB|MiB|KB|KiB|GB)",
    re.IGNORECASE,
)
_SAMPLE_IN_RE = re.compile(r"^(?:Sample\s+Input|入力例)\s*(\d*)$", re.IGNORECASE)
_SAMPLE_OUT_RE = re.compile(r"^(?:Sample\s+Output|出力例)\s*(\d*)$", re.IGNORECASE)


def normalize_atcoder_target(
    raw_target: str,
    *,
    force_contest: bool = False,
) -> NormalizedTarget:
    cleaned = raw_target.strip()
    m_task_url = _AT_TASK_URL_RE.search(cleaned)
    if m_task_url and not force_contest:
        contest_id = m_task_url.group(1).lower()
        task_id = m_task_url.group(2).lower()
        letter = task_id.rsplit("_", 1)[-1].upper() if "_" in task_id else "A"
        return NormalizedTarget(
            site="atcoder",
            mode="single",
            cache_key=task_id,
            external_id=task_id,
            contest_id=contest_id,
            problem_index=letter,
            source_url=f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks/{task_id}",
        )

    m_contest_url = _AT_CONTEST_URL_RE.search(cleaned)
    if m_contest_url:
        contest_id = m_contest_url.group(1).lower()
        return NormalizedTarget(
            site="atcoder",
            mode="contest",
            cache_key=contest_id,
            external_id=None,
            contest_id=contest_id,
            problem_index=None,
            source_url=f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks",
        )

    if not force_contest:
        m_id = _AT_TASK_ID_RE.match(cleaned)
        if m_id:
            contest_id = m_id.group(1).lower()
            suffix = m_id.group(2).lower()
            task_id = f"{contest_id}_{suffix}"
            return NormalizedTarget(
                site="atcoder",
                mode="single",
                cache_key=task_id,
                external_id=task_id,
                contest_id=contest_id,
                problem_index=suffix.upper(),
                source_url=f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks/{task_id}",
            )

    contest_id = re.sub(r"[^A-Za-z0-9_-]+", "", cleaned).lower()
    if not contest_id:
        raise CrawlerError("INVALID_TARGET", f"Invalid AtCoder target: {raw_target!r}")
    return NormalizedTarget(
        site="atcoder",
        mode="contest",
        cache_key=contest_id,
        external_id=None,
        contest_id=contest_id,
        problem_index=None,
        source_url=f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks",
    )


def discover_atcoder_image_urls(raw_html: str, *, base_url: str) -> list[str]:
    soup = BeautifulSoup(raw_html, "lxml")
    stmt = soup.select_one("#task-statement") or soup
    urls: list[str] = []
    seen: set[str] = set()
    for img in stmt.find_all("img"):
        src = str(img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        resolved = urljoin(base_url, src)
        if resolved not in seen:
            seen.add(resolved)
            urls.append(resolved)
    return urls


def extract_atcoder_contest_tasks(raw_html: str, contest_id: str) -> list[str]:
    soup = BeautifulSoup(raw_html, "lxml")
    tasks: list[str] = []
    seen: set[str] = set()
    pat = re.compile(rf"/contests/{re.escape(contest_id)}/tasks/([A-Za-z0-9_-]+)$", re.IGNORECASE)
    for link in soup.select("table tbody a[href]"):
        href = str(link.get("href") or "")
        m = pat.search(href)
        if m:
            tid = m.group(1).lower()
            if tid not in seen:
                seen.add(tid)
                tasks.append(tid)
    return tasks


def _download_atcoder_assets(
    cache: CrawlerCache,
    problem_dir: Path,
    img_urls: list[str],
    *,
    referer: str,
    http_client: PoliteHttpClient | None,
    browser: InteractiveBrowserSession | None,
) -> dict[str, CachedAssetEntry]:
    assets: dict[str, CachedAssetEntry] = {}
    for idx, img_url in enumerate(img_urls, start=1):
        try:
            if browser is not None:
                data, ctype = browser.fetch_bytes(img_url)
            else:
                assert http_client is not None
                data, ctype = http_client.get_bytes(img_url, referer=referer)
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
    return assets


def fetch_atcoder_target(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None = None,
    browser: InteractiveBrowserSession | None = None,
    from_html: Path | None = None,
    force_fetch: bool = False,
) -> dict[str, Any]:
    if target.mode == "single":
        return _fetch_at_single(
            target,
            cache=cache,
            http_client=http_client,
            browser=browser,
            from_html=from_html,
            force_fetch=force_fetch,
        )
    return _fetch_at_contest(
        target,
        cache=cache,
        http_client=http_client,
        browser=browser,
        from_html=from_html,
        force_fetch=force_fetch,
    )


def _fetch_at_single(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None,
    browser: InteractiveBrowserSession | None,
    from_html: Path | None,
    force_fetch: bool,
) -> dict[str, Any]:
    assert target.external_id is not None and target.contest_id is not None
    problem_dir = cache.target_dir("atcoder", target.cache_key)

    if not force_fetch and from_html is None and cache.is_problem_complete(problem_dir):
        return {"fetched": 0, "skipped_cached": 1, "external_ids": [target.external_id]}

    if from_html is not None:
        html_file = from_html
        if html_file.is_dir():
            cand = html_file / f"{target.external_id}.html"
            html_file = cand if cand.is_file() else list_saved_html_files(html_file)[0]
        raw_html = html_file.read_text(encoding="utf-8", errors="replace")
        img_urls = discover_atcoder_image_urls(raw_html, base_url=target.source_url)
        import_single_html_to_cache(
            cache,
            site="atcoder",
            external_id=target.external_id,
            source_url=target.source_url,
            html_path=html_file,
            problem_dir=problem_dir,
            image_urls=img_urls,
            extra={"contest_id": target.contest_id},
        )
        return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}

    access_layer: AccessLayer
    if browser is not None:
        raw_html = browser.fetch_html(target.source_url, ready_selector="#task-statement")
        access_layer = "L2"
    elif http_client is not None:
        raw_html = http_client.get(target.source_url).text
        access_layer = "L1"
    else:
        raise CrawlerError("NO_FETCH_TRANSPORT", "No HTTP, browser, or HTML source configured")

    img_urls = discover_atcoder_image_urls(raw_html, base_url=target.source_url)
    assets = _download_atcoder_assets(
        cache,
        problem_dir,
        img_urls,
        referer=target.source_url,
        http_client=http_client,
        browser=browser,
    )
    cache.write_problem(
        problem_dir,
        site="atcoder",
        external_id=target.external_id,
        source_url=target.source_url,
        access_layer=access_layer,
        raw_html=raw_html,
        assets=assets,
        extra={"contest_id": target.contest_id},
    )
    return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}


def _fetch_at_contest(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None,
    browser: InteractiveBrowserSession | None,
    from_html: Path | None,
    force_fetch: bool,
) -> dict[str, Any]:
    assert target.contest_id is not None
    contest_id = target.contest_id
    contest_dir = cache.target_dir("atcoder", contest_id)

    if from_html is not None:
        files = list_saved_html_files(from_html)
        task_ids: list[str] = []
        for html_file in files:
            if "tasks" in html_file.stem.lower():
                continue
            raw_html = html_file.read_text(encoding="utf-8", errors="replace")
            if "task-statement" not in raw_html:
                continue
            m_tid = re.match(rf"^({re.escape(contest_id)}_[A-Za-z0-9]+)", html_file.stem, re.IGNORECASE)
            task_id = m_tid.group(1).lower() if m_tid else html_file.stem.lower()
            pdir = cache.contest_problem_dir("atcoder", contest_id, task_id)
            source_url = f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks/{task_id}"
            img_urls = discover_atcoder_image_urls(raw_html, base_url=source_url)
            import_single_html_to_cache(
                cache,
                site="atcoder",
                external_id=task_id,
                source_url=source_url,
                html_path=html_file,
                problem_dir=pdir,
                image_urls=img_urls,
                extra={"contest_id": contest_id},
            )
            task_ids.append(task_id)

        if not task_ids:
            raise CrawlerError(
                "NO_CONTEST_PROBLEMS",
                f"No AtCoder task HTML files found for contest {contest_id} in {from_html}",
            )
        cache.write_contest_index(
            contest_dir,
            site="atcoder",
            contest_id=contest_id,
            contest_title=contest_id.upper(),
            source_url=target.source_url,
            access_layer="L3",
            problem_ids=task_ids,
        )
        return {"fetched": len(task_ids), "skipped_cached": 0, "external_ids": task_ids}

    access_layer: AccessLayer = "L2" if browser is not None else "L1"
    task_ids = []
    contest_html: str | None = None
    if (contest_dir / "contest_meta.json").is_file() and not force_fetch:
        task_ids = cache.read_contest(contest_dir).problem_ids

    if not task_ids:
        if browser is not None:
            contest_html = browser.fetch_html(target.source_url, ready_selector="table")
        elif http_client is not None:
            contest_html = http_client.get(target.source_url).text
        else:
            raise CrawlerError("NO_FETCH_TRANSPORT", "No HTTP, browser, or HTML source configured")
        task_ids = extract_atcoder_contest_tasks(contest_html, contest_id)
        if not task_ids:
            raise CrawlerError(
                "NO_CONTEST_PROBLEMS",
                f"No task links found on AtCoder tasks page {target.source_url}",
            )
        cache.write_contest_index(
            contest_dir,
            site="atcoder",
            contest_id=contest_id,
            contest_title=contest_id.upper(),
            source_url=target.source_url,
            access_layer=access_layer,
            problem_ids=task_ids,
            raw_html=contest_html,
        )

    fetched = 0
    skipped = 0
    for task_id in task_ids:
        pdir = cache.contest_problem_dir("atcoder", contest_id, task_id)
        if not force_fetch and cache.is_problem_complete(pdir):
            skipped += 1
            continue
        task_url = f"{ATCODER_BASE_URL}/contests/{contest_id}/tasks/{task_id}"
        if browser is not None:
            raw_html = browser.fetch_html(task_url, ready_selector="#task-statement")
        else:
            assert http_client is not None
            raw_html = http_client.get(task_url).text

        img_urls = discover_atcoder_image_urls(raw_html, base_url=task_url)
        assets = _download_atcoder_assets(
            cache,
            pdir,
            img_urls,
            referer=task_url,
            http_client=http_client,
            browser=browser,
        )
        cache.write_problem(
            pdir,
            site="atcoder",
            external_id=task_id,
            source_url=task_url,
            access_layer=access_layer,
            raw_html=raw_html,
            assets=assets,
            extra={"contest_id": contest_id},
        )
        fetched += 1

    return {"fetched": fetched, "skipped_cached": skipped, "external_ids": task_ids}


def _extract_atcoder_title(soup: BeautifulSoup, fallback: str) -> str:
    h2 = soup.select_one("span.h2")
    if h2 is not None:
        clone = BeautifulSoup(str(h2), "lxml")
        for btn in clone.select("a"):
            btn.decompose()
        raw = re.sub(r"\s+", " ", clone.get_text(" ")).strip()
        cleaned = _AT_TITLE_PREFIX_RE.sub("", raw).strip() or raw
        if cleaned:
            return cleaned
    if soup.title and soup.title.string:
        raw = soup.title.string.strip()
        cleaned = _AT_TITLE_PREFIX_RE.sub("", raw).strip() or raw
        if cleaned:
            return cleaned
    return fallback


def _extract_atcoder_limits(soup: BeautifulSoup) -> tuple[int, int]:
    page_text = soup.get_text(" ")
    time_ms = 2000
    mem_kb = 1048576

    mt = _AT_TIME_RE.search(page_text)
    if mt:
        val = float(mt.group(1))
        unit = mt.group(2).lower()
        time_ms = int(round(val)) if unit == "ms" else int(round(val * 1000))

    mm = _AT_MEM_RE.search(page_text)
    if mm:
        val = float(mm.group(1))
        unit = mm.group(2).lower()
        if unit.startswith("g"):
            mem_kb = int(round(val * 1024 * 1024))
        elif unit.startswith("k"):
            mem_kb = int(round(val))
        else:
            mem_kb = int(round(val * 1024))

    return time_ms, mem_kb


def _select_language_block(
    stmt_root: Tag,
    preferred_lang: str,
    warnings: list[str],
) -> tuple[Tag, StatementLang]:
    lang_en = stmt_root.select_one("span.lang-en")
    lang_ja = stmt_root.select_one("span.lang-ja")
    en_has_content = lang_en is not None and bool(lang_en.get_text(strip=True))
    ja_has_content = lang_ja is not None and bool(lang_ja.get_text(strip=True))

    if preferred_lang == "ja":
        if ja_has_content:
            assert lang_ja is not None
            return lang_ja, "ja"
        if en_has_content:
            assert lang_en is not None
            warnings.append("lang_fallback_en")
            return lang_en, "en"
        return stmt_root, "ja"

    if en_has_content:
        assert lang_en is not None
        return lang_en, "en"
    if ja_has_content:
        assert lang_ja is not None
        warnings.append("lang_fallback_ja")
        return lang_ja, "ja"
    warnings.append("lang_fallback_ja")
    return stmt_root, "ja"


def _strip_heading_and_copy_buttons(section: Tag) -> tuple[str, Tag]:
    clone = BeautifulSoup(str(section), "lxml")
    sec = clone.find("section") or clone
    heading = ""
    h3 = sec.find("h3")
    if h3 is not None:
        for btn in h3.select(".btn-copy, button, .div-btn-copy"):
            btn.decompose()
        heading = re.sub(r"\s+", " ", h3.get_text(" ")).strip()
        h3.decompose()
    for btn in sec.select(".div-btn-copy, .btn-copy, button"):
        btn.decompose()
    return heading, sec


def _extract_sample_pre_and_explanation(sec: Tag) -> tuple[str, Tag]:
    pre = sec.find("pre")
    sample_text = ""
    if pre is not None:
        raw = pre.get_text().replace("\r\n", "\n").replace("\r", "\n")
        sample_text = raw.strip("\n") + "\n" if raw.strip("\n") else ""
        pre.decompose()
    return sample_text, sec


def parse_atcoder_cached_problem(
    record: CachedProblemRecord,
    *,
    mappings: CrawlerMappings,
    preferred_lang: str = "en",
    allow_missing_assets: bool = False,
    force_unsupported: bool = False,
) -> ParsedProblemResult:
    soup = BeautifulSoup(record.raw_html, "lxml")
    stmt_root = soup.select_one("#task-statement")
    if stmt_root is None:
        raise CrawlerError(
            "ATCODER_STATEMENT_NOT_FOUND",
            f"Could not find #task-statement in cached HTML for {record.external_id}",
        )

    warnings: list[str] = []
    lang_block, resolved_lang = _select_language_block(stmt_root, preferred_lang, warnings)
    title = _extract_atcoder_title(soup, fallback=record.external_id)

    raw_time_ms, raw_mem_kb = _extract_atcoder_limits(soup)
    time_limit_ms, memory_limit_kb = clamp_limits(raw_time_ms, raw_mem_kb, warnings)

    localizer = ProblemAssetLocalizer(
        external_id=record.external_id,
        problem_dir=record.problem_dir,
        cached_assets=record.assets,
        allow_missing_assets=allow_missing_assets,
    )
    base_url = record.source_url or ATCODER_BASE_URL

    def _resolve_img(src: str, alt: str) -> str:
        resolved = urljoin(base_url, src)
        loc = localizer.localize_url(resolved)
        if loc is None:
            return f"*[Missing image: {alt or 'image'}]*"
        return f"![{alt}]({loc.rel_path})"

    def _resolve_svg(svg_markup: str) -> str:
        loc = localizer.localize_inline_svg(svg_markup)
        return f"![diagram]({loc.rel_path})"

    sections = lang_block.select(".part section")
    if not sections:
        sections = lang_block.find_all("section")

    desc_parts: list[str] = []
    in_parts: list[str] = []
    out_parts: list[str] = []
    hint_parts: list[str] = []
    sample_slots: dict[int, dict[str, Any]] = {}
    auto_in_idx = 0
    auto_out_idx = 0
    interactive_section_seen = False

    def _convert_section(tag: Tag, sec_name: str) -> str:
        res = convert_html_to_markdown(
            tag,
            base_url=base_url,
            image_resolver=_resolve_img,
            inline_svg_resolver=_resolve_svg,
            section_name=sec_name,
        )
        for w in res.warnings:
            if w not in warnings:
                warnings.append(w)
        return res.markdown

    for sec in sections:
        heading, body = _strip_heading_and_copy_buttons(sec)
        h_low = heading.lower()

        m_sin = _SAMPLE_IN_RE.match(heading)
        if m_sin:
            auto_in_idx += 1
            slot_idx = int(m_sin.group(1)) if m_sin.group(1) else auto_in_idx
            sample_text, rem = _extract_sample_pre_and_explanation(body)
            slot = sample_slots.setdefault(slot_idx, {"input": "", "output": "", "explanation": []})
            slot["input"] = sample_text
            if rem.get_text(strip=True) or rem.find("img") or rem.find("svg"):
                rem_md = _convert_section(rem, f"sample_{slot_idx}_explanation")
                if rem_md:
                    slot["explanation"].append(rem_md)
            continue

        m_sout = _SAMPLE_OUT_RE.match(heading)
        if m_sout:
            auto_out_idx += 1
            slot_idx = int(m_sout.group(1)) if m_sout.group(1) else auto_out_idx
            sample_text, rem = _extract_sample_pre_and_explanation(body)
            slot = sample_slots.setdefault(slot_idx, {"input": "", "output": "", "explanation": []})
            slot["output"] = sample_text
            if rem.get_text(strip=True) or rem.find("img") or rem.find("svg"):
                rem_md = _convert_section(rem, f"sample_{slot_idx}_explanation")
                if rem_md:
                    slot["explanation"].append(rem_md)
            continue

        if h_low in ("problem statement", "statement") or heading == "問題文":
            md = _convert_section(body, "description")
            if md:
                desc_parts.append(md)
        elif h_low in ("constraints", "constraint") or heading == "制約":
            md = _convert_section(body, "constraints_and_hints")
            if md:
                hint_parts.append(md)
        elif h_low == "input" or heading == "入力":
            md = _convert_section(body, "input_format")
            if md:
                in_parts.append(md)
        elif h_low == "output" or heading == "出力":
            md = _convert_section(body, "output_format")
            if md:
                out_parts.append(md)
        elif h_low in ("input and output", "interaction") or heading == "入出力":
            interactive_section_seen = True
            md = _convert_section(body, "input_format")
            if md:
                in_parts.append(md)
        else:
            md = _convert_section(body, "constraints_and_hints")
            if md:
                prefix = f"### {heading}\n\n" if heading else ""
                hint_parts.append(f"{prefix}{md}")

    desc_md = "\n\n".join(desc_parts).strip()
    if not desc_md:
        desc_md = _convert_section(lang_block, "description")
    in_md = "\n\n".join(in_parts).strip()
    out_md = "\n\n".join(out_parts).strip()
    hints_md = "\n\n".join(hint_parts).strip()

    samples: list[ImporterSample] = []
    for slot_idx in sorted(sample_slots.keys()):
        slot = sample_slots[slot_idx]
        expl = "\n\n".join(slot["explanation"]).strip() or None
        samples.append(
            ImporterSample(
                input=slot["input"],
                output=slot["output"],
                explanation=expl,
            )
        )

    detect_tags = ["interactive"] if interactive_section_seen else []
    unsupported_reason = mappings.detect_unsupported_reason(
        tags=detect_tags,
        texts=(title, desc_md, in_md, out_md, hints_md),
        sample_count=len(samples),
    )
    if unsupported_reason is not None:
        if not force_unsupported:
            raise UnsupportedProblemError(record.external_id, unsupported_reason)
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

    contest_id = str(
        record.extra.get("contest_id")
        or (record.external_id.rsplit("_", 1)[0] if "_" in record.external_id else record.external_id)
    ).lower()
    task_letter = record.external_id.rsplit("_", 1)[-1].upper() if "_" in record.external_id else "A"
    difficulty, source_difficulty = mappings.map_atcoder_difficulty(contest_id, task_letter)

    contest_title_el = soup.select_one(".contest-title")
    contest_title_txt = contest_title_el.get_text(" ", strip=True) if contest_title_el else ""
    contest_series, contest_year = mappings.detect_contest_metadata(
        contest_id, contest_title_txt, title
    )

    checker, checker_warnings = mappings.detect_checker(desc_md, out_md, hints_md)
    warnings.extend(checker_warnings)
    warnings.extend(localizer.warnings)

    item = ImporterProblemItem(
        source_platform="atcoder",
        external_id=record.external_id,
        title=title,
        difficulty=difficulty,
        source_url=record.source_url,
        source_difficulty=source_difficulty,
        contest_series=contest_series,
        contest_year=contest_year,
        time_limit_ms=time_limit_ms,
        memory_limit_kb=memory_limit_kb,
        topic_tags=[],
        statement_language=resolved_lang,
        statement=ImporterStatement(
            description=desc_md,
            input_format=in_md,
            output_format=out_md,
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
