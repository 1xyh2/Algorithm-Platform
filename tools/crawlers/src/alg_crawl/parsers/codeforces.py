from __future__ import annotations

import datetime as dt
import json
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
    UnsupportedProblemError,
)
from alg_crawl.parsers import NormalizedTarget, build_forced_draft_notice, clamp_limits

CF_BASE_URL = "https://codeforces.com"
_CF_PROBLEM_URL_RE = re.compile(
    r"codeforces\.com/(?:contest|gym|problemset/problem)/(\d+)(?:/problem)?/([A-Za-z][0-9A-Za-z]*)",
    re.IGNORECASE,
)
_CF_CONTEST_URL_RE = re.compile(
    r"codeforces\.com/(?:contest|gym)/(\d+)/?$",
    re.IGNORECASE,
)
_CF_SINGLE_ID_RE = re.compile(r"^(\d+)[/_-]?([A-Za-z][0-9A-Za-z]*)$")
_CF_CONTEST_ID_RE = re.compile(r"^(\d+)$")
_CF_TITLE_PREFIX_RE = re.compile(r"^[A-Za-z][0-9A-Za-z]*\.\s*")
_TIME_LIMIT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(seconds?|secs?|ms|milliseconds?)", re.IGNORECASE)
_MEM_LIMIT_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(megabytes?|mb|mib|kilobytes?|kb|kib|gigabytes?|gb)",
    re.IGNORECASE,
)


def normalize_codeforces_target(
    raw_target: str,
    *,
    force_contest: bool = False,
) -> NormalizedTarget:
    cleaned = raw_target.strip()
    m_prob_url = _CF_PROBLEM_URL_RE.search(cleaned)
    if m_prob_url and not force_contest:
        cid, idx = m_prob_url.group(1), m_prob_url.group(2).upper()
        ext_id = f"{cid}{idx}"
        return NormalizedTarget(
            site="codeforces",
            mode="single",
            cache_key=ext_id,
            external_id=ext_id,
            contest_id=cid,
            problem_index=idx,
            source_url=f"{CF_BASE_URL}/contest/{cid}/problem/{idx}",
        )

    m_contest_url = _CF_CONTEST_URL_RE.search(cleaned)
    if m_contest_url:
        cid = m_contest_url.group(1)
        return NormalizedTarget(
            site="codeforces",
            mode="contest",
            cache_key=cid,
            external_id=None,
            contest_id=cid,
            problem_index=None,
            source_url=f"{CF_BASE_URL}/contest/{cid}",
        )

    if force_contest or _CF_CONTEST_ID_RE.match(cleaned):
        cid_match = re.search(r"(\d+)", cleaned)
        if not cid_match:
            raise CrawlerError("INVALID_TARGET", f"Invalid Codeforces contest target: {raw_target!r}")
        cid = cid_match.group(1)
        return NormalizedTarget(
            site="codeforces",
            mode="contest",
            cache_key=cid,
            external_id=None,
            contest_id=cid,
            problem_index=None,
            source_url=f"{CF_BASE_URL}/contest/{cid}",
        )

    m_single = _CF_SINGLE_ID_RE.match(cleaned)
    if m_single:
        cid, idx = m_single.group(1), m_single.group(2).upper()
        ext_id = f"{cid}{idx}"
        return NormalizedTarget(
            site="codeforces",
            mode="single",
            cache_key=ext_id,
            external_id=ext_id,
            contest_id=cid,
            problem_index=idx,
            source_url=f"{CF_BASE_URL}/contest/{cid}/problem/{idx}",
        )

    raise CrawlerError(
        "INVALID_TARGET",
        f"Invalid Codeforces target {raw_target!r}; expected e.g. '1900A', '1900/A', '1900', or a Codeforces URL",
    )


def discover_codeforces_image_urls(raw_html: str, *, base_url: str) -> list[str]:
    soup = BeautifulSoup(raw_html, "lxml")
    stmt = soup.select_one(".problem-statement") or soup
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


def extract_codeforces_contest_problem_indices(raw_html: str, contest_id: str) -> list[str]:
    soup = BeautifulSoup(raw_html, "lxml")
    indices: list[str] = []
    seen: set[str] = set()
    pat = re.compile(rf"/contest/{re.escape(contest_id)}/problem/([A-Za-z][0-9A-Za-z]*)$")
    for link in soup.select("table.problems a[href]"):
        href = str(link.get("href") or "")
        m = pat.search(href)
        if m:
            idx = m.group(1).upper()
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)
    return indices


def _try_fetch_cf_standings_api(
    http_client: PoliteHttpClient,
    contest_id: str,
) -> dict[str, Any] | None:
    api_url = f"{CF_BASE_URL}/api/contest.standings?contestId={contest_id}&from=1&count=1"
    try:
        resp = http_client.get(api_url, check_challenge=True)
        payload = resp.json()
        if isinstance(payload, dict) and payload.get("status") == "OK":
            result = payload.get("result")
            if isinstance(result, dict):
                return result
    except CrawlerError:
        raise
    except Exception:
        return None
    return None


def _build_api_meta_for_problem(
    standings: dict[str, Any] | None,
    problem_index: str,
) -> dict[str, Any] | None:
    if not standings:
        return None
    contest = standings.get("contest") if isinstance(standings.get("contest"), dict) else {}
    problems = standings.get("problems") if isinstance(standings.get("problems"), list) else []
    matched = next(
        (p for p in problems if str(p.get("index") or "").upper() == problem_index.upper()),
        None,
    )
    if matched is None and not contest:
        return None
    return {"contest": contest, "problem": matched or {}}


def _download_problem_assets(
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


def fetch_codeforces_target(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None = None,
    browser: InteractiveBrowserSession | None = None,
    from_html: Path | None = None,
    force_fetch: bool = False,
) -> dict[str, Any]:
    if target.mode == "single":
        return _fetch_cf_single(
            target,
            cache=cache,
            http_client=http_client,
            browser=browser,
            from_html=from_html,
            force_fetch=force_fetch,
        )
    return _fetch_cf_contest(
        target,
        cache=cache,
        http_client=http_client,
        browser=browser,
        from_html=from_html,
        force_fetch=force_fetch,
    )


def _fetch_cf_single(
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None,
    browser: InteractiveBrowserSession | None,
    from_html: Path | None,
    force_fetch: bool,
) -> dict[str, Any]:
    assert target.external_id is not None and target.contest_id is not None and target.problem_index is not None
    problem_dir = cache.target_dir("codeforces", target.cache_key)

    if not force_fetch and from_html is None and cache.is_problem_complete(problem_dir):
        return {"fetched": 0, "skipped_cached": 1, "external_ids": [target.external_id]}

    if from_html is not None:
        html_file = from_html
        if html_file.is_dir():
            cand = html_file / f"{target.external_id}.html"
            html_file = cand if cand.is_file() else list_saved_html_files(html_file)[0]
        raw_html = html_file.read_text(encoding="utf-8", errors="replace")
        img_urls = discover_codeforces_image_urls(raw_html, base_url=target.source_url)
        standings_file = html_file.parent / f"{target.contest_id}_api_standings.json"
        api_meta: dict[str, Any] | None = None
        if standings_file.is_file():
            raw_standings = json.loads(standings_file.read_text(encoding="utf-8"))
            standings_result = raw_standings.get("result", raw_standings)
            api_meta = _build_api_meta_for_problem(standings_result, target.problem_index)
        import_single_html_to_cache(
            cache,
            site="codeforces",
            external_id=target.external_id,
            source_url=target.source_url,
            html_path=html_file,
            problem_dir=problem_dir,
            image_urls=img_urls,
            api_meta=api_meta,
        )
        return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}

    api_meta = None
    access_layer: AccessLayer
    if browser is not None:
        raw_html = browser.fetch_html(target.source_url, ready_selector=".problem-statement")
        access_layer = "L2"
    elif http_client is not None:
        standings = _try_fetch_cf_standings_api(http_client, target.contest_id)
        api_meta = _build_api_meta_for_problem(standings, target.problem_index)
        resp = http_client.get(target.source_url)
        raw_html = resp.text
        access_layer = "L1"
    else:
        raise CrawlerError("NO_FETCH_TRANSPORT", "No HTTP, browser, or HTML source configured")

    img_urls = discover_codeforces_image_urls(raw_html, base_url=target.source_url)
    assets = _download_problem_assets(
        cache,
        problem_dir,
        img_urls,
        referer=target.source_url,
        http_client=http_client,
        browser=browser,
    )
    cache.write_problem(
        problem_dir,
        site="codeforces",
        external_id=target.external_id,
        source_url=target.source_url,
        access_layer=access_layer,
        raw_html=raw_html,
        api_meta=api_meta,
        assets=assets,
    )
    return {"fetched": 1, "skipped_cached": 0, "external_ids": [target.external_id]}


def _fetch_cf_contest(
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
    contest_dir = cache.target_dir("codeforces", contest_id)

    if from_html is not None:
        files = list_saved_html_files(from_html)
        standings_result: dict[str, Any] | None = None
        if from_html.is_dir():
            for cand_name in (f"{contest_id}_api_standings.json", "api_standings.json"):
                cand_path = from_html / cand_name
                if cand_path.is_file():
                    raw_st = json.loads(cand_path.read_text(encoding="utf-8"))
                    standings_result = raw_st.get("result", raw_st)
                    break

        problem_ids: list[str] = []
        for html_file in files:
            m_idx = re.match(
                rf"^(?:{re.escape(contest_id)})?[_-]?([A-Za-z][0-9A-Za-z]*)",
                html_file.stem,
                re.IGNORECASE,
            )
            if not m_idx or "contest" in html_file.stem.lower():
                continue
            idx = m_idx.group(1).upper()
            ext_id = f"{contest_id}{idx}"
            raw_html = html_file.read_text(encoding="utf-8", errors="replace")
            if "problem-statement" not in raw_html:
                continue
            pdir = cache.contest_problem_dir("codeforces", contest_id, ext_id)
            source_url = f"{CF_BASE_URL}/contest/{contest_id}/problem/{idx}"
            img_urls = discover_codeforces_image_urls(raw_html, base_url=source_url)
            api_meta = _build_api_meta_for_problem(standings_result, idx)
            import_single_html_to_cache(
                cache,
                site="codeforces",
                external_id=ext_id,
                source_url=source_url,
                html_path=html_file,
                problem_dir=pdir,
                image_urls=img_urls,
                api_meta=api_meta,
            )
            problem_ids.append(ext_id)

        if not problem_ids:
            raise CrawlerError(
                "NO_CONTEST_PROBLEMS",
                f"No Codeforces problem HTML files found for contest {contest_id} in {from_html}",
            )
        contest_title = (
            str((standings_result.get("contest") or {}).get("name"))
            if standings_result and isinstance(standings_result.get("contest"), dict)
            else None
        )
        cache.write_contest_index(
            contest_dir,
            site="codeforces",
            contest_id=contest_id,
            contest_title=contest_title,
            source_url=target.source_url,
            access_layer="L3",
            problem_ids=problem_ids,
            api_standings=standings_result,
        )
        return {"fetched": len(problem_ids), "skipped_cached": 0, "external_ids": problem_ids}

    standings_result = None
    contest_html: str | None = None
    contest_title: str | None = None
    indices: list[str] = []
    access_layer: AccessLayer = "L2" if browser is not None else "L1"

    if (contest_dir / "contest_meta.json").is_file() and not force_fetch:
        existing_contest = cache.read_contest(contest_dir)
        standings_result = existing_contest.api_standings
        contest_title = existing_contest.contest_title
        for ext_id in existing_contest.problem_ids:
            if ext_id.startswith(contest_id):
                indices.append(ext_id[len(contest_id) :])

    if not indices:
        if browser is not None:
            contest_html = browser.fetch_html(target.source_url, ready_selector="table.problems")
            indices = extract_codeforces_contest_problem_indices(contest_html, contest_id)
        elif http_client is not None:
            standings_result = _try_fetch_cf_standings_api(http_client, contest_id)
            if standings_result and isinstance(standings_result.get("problems"), list):
                contest_obj = standings_result.get("contest") or {}
                contest_title = str(contest_obj.get("name") or "") or None
                indices = [
                    str(p["index"]).upper()
                    for p in standings_result["problems"]
                    if p.get("index")
                ]
            if not indices:
                contest_html = http_client.get(target.source_url).text
                indices = extract_codeforces_contest_problem_indices(contest_html, contest_id)
        else:
            raise CrawlerError("NO_FETCH_TRANSPORT", "No HTTP, browser, or HTML source configured")

        if not indices:
            raise CrawlerError(
                "NO_CONTEST_PROBLEMS",
                f"Could not discover problems for Codeforces contest {contest_id}",
            )
        cache.write_contest_index(
            contest_dir,
            site="codeforces",
            contest_id=contest_id,
            contest_title=contest_title,
            source_url=target.source_url,
            access_layer=access_layer,
            problem_ids=[f"{contest_id}{idx}" for idx in indices],
            raw_html=contest_html,
            api_standings=standings_result,
        )

    fetched = 0
    skipped = 0
    all_ext_ids: list[str] = []
    for idx in indices:
        ext_id = f"{contest_id}{idx}"
        all_ext_ids.append(ext_id)
        pdir = cache.contest_problem_dir("codeforces", contest_id, ext_id)
        if not force_fetch and cache.is_problem_complete(pdir):
            skipped += 1
            continue
        prob_url = f"{CF_BASE_URL}/contest/{contest_id}/problem/{idx}"
        if browser is not None:
            raw_html = browser.fetch_html(prob_url, ready_selector=".problem-statement")
        else:
            assert http_client is not None
            raw_html = http_client.get(prob_url).text

        img_urls = discover_codeforces_image_urls(raw_html, base_url=prob_url)
        assets = _download_problem_assets(
            cache,
            pdir,
            img_urls,
            referer=prob_url,
            http_client=http_client,
            browser=browser,
        )
        api_meta = _build_api_meta_for_problem(standings_result, idx)
        cache.write_problem(
            pdir,
            site="codeforces",
            external_id=ext_id,
            source_url=prob_url,
            access_layer=access_layer,
            raw_html=raw_html,
            api_meta=api_meta,
            assets=assets,
        )
        fetched += 1

    return {"fetched": fetched, "skipped_cached": skipped, "external_ids": all_ext_ids}


def _strip_property_title(tag: Tag | None) -> str:
    if tag is None:
        return ""
    clone = BeautifulSoup(str(tag), "lxml")
    for pt in clone.select(".property-title"):
        pt.decompose()
    return re.sub(r"\s+", " ", clone.get_text(" ")).strip()


def _parse_cf_time_limit_ms(text: str) -> int:
    m = _TIME_LIMIT_RE.search(text)
    if not m:
        return 2000
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("m"):
        return int(round(val))
    return int(round(val * 1000))


def _parse_cf_memory_limit_kb(text: str) -> int:
    m = _MEM_LIMIT_RE.search(text)
    if not m:
        return 262144
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("g"):
        return int(round(val * 1024 * 1024))
    if unit.startswith("k"):
        return int(round(val))
    return int(round(val * 1024))


def _extract_cf_pre_text(pre_tag: Tag) -> str:
    clone = BeautifulSoup(str(pre_tag), "lxml")
    pre = clone.find("pre") or clone
    line_divs = pre.find_all("div", class_="test-example-line")
    if line_divs:
        lines = [div.get_text().replace("\r\n", "\n").rstrip("\n") for div in line_divs]
        return "\n".join(lines).strip("\n") + "\n"
    for br in pre.find_all("br"):
        br.replace_with("\n")
    raw = pre.get_text().replace("\r\n", "\n").replace("\r", "\n")
    return raw.strip("\n") + "\n" if raw.strip("\n") else ""


def _extract_cf_samples(stmt: Tag) -> list[ImporterSample]:
    sample_root = stmt.select_one(".sample-tests .sample-test") or stmt.select_one(".sample-tests")
    if sample_root is None:
        return []
    inputs = sample_root.select(".input pre")
    outputs = sample_root.select(".output pre")
    samples: list[ImporterSample] = []
    for in_pre, out_pre in zip(inputs, outputs):
        samples.append(
            ImporterSample(
                input=_extract_cf_pre_text(in_pre),
                output=_extract_cf_pre_text(out_pre),
            )
        )
    return samples


def _strip_section_title(section: Tag) -> Tag:
    clone = BeautifulSoup(str(section), "lxml")
    for title_div in clone.select(".section-title"):
        title_div.decompose()
    return clone


def parse_codeforces_cached_problem(
    record: CachedProblemRecord,
    *,
    mappings: CrawlerMappings,
    allow_missing_assets: bool = False,
    force_unsupported: bool = False,
) -> ParsedProblemResult:
    soup = BeautifulSoup(record.raw_html, "lxml")
    stmt = soup.select_one(".problem-statement")
    if stmt is None:
        raise CrawlerError(
            "CF_STATEMENT_NOT_FOUND",
            f"Could not find .problem-statement in cached HTML for {record.external_id}",
        )

    header = stmt.select_one(".header")
    raw_title = ""
    if header is not None:
        title_el = header.select_one(".title")
        if title_el is not None:
            raw_title = re.sub(r"\s+", " ", title_el.get_text(" ")).strip()
    api_problem = (record.api_meta or {}).get("problem") if isinstance(record.api_meta, dict) else {}
    api_contest = (record.api_meta or {}).get("contest") if isinstance(record.api_meta, dict) else {}
    cleaned_title = _CF_TITLE_PREFIX_RE.sub("", raw_title).strip() or raw_title
    if not cleaned_title and isinstance(api_problem, dict):
        cleaned_title = str(api_problem.get("name") or "").strip()
    if not cleaned_title:
        cleaned_title = record.external_id

    warnings: list[str] = []
    time_text = _strip_property_title(header.select_one(".time-limit") if header else None)
    mem_text = _strip_property_title(header.select_one(".memory-limit") if header else None)
    time_limit_ms, memory_limit_kb = clamp_limits(
        _parse_cf_time_limit_ms(time_text),
        _parse_cf_memory_limit_kb(mem_text),
        warnings,
    )

    input_file = _strip_property_title(header.select_one(".input-file") if header else None)
    output_file = _strip_property_title(header.select_one(".output-file") if header else None)
    file_io_notice = ""
    is_nonstandard_io = (
        (input_file and input_file.lower() != "standard input")
        or (output_file and output_file.lower() != "standard output")
    )
    if is_nonstandard_io:
        warnings.append("file_io_detected")
        in_label = input_file or "standard input"
        out_label = output_file or "standard output"
        file_io_notice = (
            f"> **File I/O Warning**: Original Codeforces problem specifies `{in_label}` / `{out_label}`. "
            "On this platform, read from standard input (`stdin`) and write to standard output (`stdout`)."
        )

    localizer = ProblemAssetLocalizer(
        external_id=record.external_id,
        problem_dir=record.problem_dir,
        cached_assets=record.assets,
        allow_missing_assets=allow_missing_assets,
    )
    base_url = record.source_url or CF_BASE_URL

    def _resolve_img(src: str, alt: str) -> str:
        resolved = urljoin(base_url, src)
        loc = localizer.localize_url(resolved)
        if loc is None:
            return f"*[Missing image: {alt or 'image'}]*"
        return f"![{alt}]({loc.rel_path})"

    def _resolve_svg(svg_markup: str) -> str:
        loc = localizer.localize_inline_svg(svg_markup)
        return f"![diagram]({loc.rel_path})"

    desc_blocks: list[Tag] = []
    input_sec: Tag | None = None
    output_sec: Tag | None = None
    note_sec: Tag | None = None
    interaction_detected = False

    for child in stmt.find_all(recursive=False):
        if not isinstance(child, Tag):
            continue
        classes = set(child.get("class") or [])
        if "header" in classes or "sample-tests" in classes:
            continue
        if "input-specification" in classes:
            input_sec = child
        elif "output-specification" in classes:
            output_sec = child
        elif "note" in classes:
            note_sec = child
        else:
            sec_title = child.select_one(".section-title")
            if sec_title is not None and "interaction" in sec_title.get_text().lower():
                interaction_detected = True
            desc_blocks.append(child)

    desc_html = "".join(str(b) for b in desc_blocks)
    desc_res = convert_html_to_markdown(
        desc_html,
        base_url=base_url,
        image_resolver=_resolve_img,
        inline_svg_resolver=_resolve_svg,
        section_name="description",
    )
    in_res = (
        convert_html_to_markdown(
            _strip_section_title(input_sec),
            base_url=base_url,
            image_resolver=_resolve_img,
            inline_svg_resolver=_resolve_svg,
            section_name="input_format",
        )
        if input_sec is not None
        else None
    )
    out_res = (
        convert_html_to_markdown(
            _strip_section_title(output_sec),
            base_url=base_url,
            image_resolver=_resolve_img,
            inline_svg_resolver=_resolve_svg,
            section_name="output_format",
        )
        if output_sec is not None
        else None
    )
    note_res = (
        convert_html_to_markdown(
            _strip_section_title(note_sec),
            base_url=base_url,
            image_resolver=_resolve_img,
            inline_svg_resolver=_resolve_svg,
            section_name="constraints_and_hints",
        )
        if note_sec is not None
        else None
    )

    for res in (desc_res, in_res, out_res, note_res):
        if res is not None:
            for w in res.warnings:
                if w not in warnings:
                    warnings.append(w)

    hints_parts = [p for p in (note_res.markdown if note_res else "", file_io_notice) if p]
    hints_md = "\n\n".join(hints_parts)
    in_md = in_res.markdown if in_res else ""
    out_md = out_res.markdown if out_res else ""

    samples = _extract_cf_samples(stmt)

    raw_tags: list[str] = []
    if isinstance(api_problem, dict) and isinstance(api_problem.get("tags"), list):
        raw_tags.extend(str(t) for t in api_problem["tags"])
    for tag_box in soup.select(".tag-box"):
        txt = tag_box.get_text(" ").strip()
        if txt and not txt.startswith("*"):
            raw_tags.append(txt)
    if interaction_detected:
        raw_tags.append("interactive")

    unsupported_reason = mappings.detect_unsupported_reason(
        tags=raw_tags,
        texts=(cleaned_title, desc_res.markdown, in_md, out_md, hints_md),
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

    rating: int | None = None
    if isinstance(api_problem, dict) and isinstance(api_problem.get("rating"), int):
        rating = api_problem["rating"]
    else:
        for tag_box in soup.select(".tag-box"):
            txt = tag_box.get_text(" ").strip()
            if txt.startswith("*") and txt[1:].isdigit():
                rating = int(txt[1:])
                break

    difficulty, source_difficulty = mappings.map_codeforces_difficulty(rating)
    topic_tags = mappings.map_tags(raw_tags)

    contest_name = str(api_contest.get("name") or "") if isinstance(api_contest, dict) else ""
    contest_series, contest_year = mappings.detect_contest_metadata(contest_name, cleaned_title)
    if contest_year is None and isinstance(api_contest, dict):
        start_ts = api_contest.get("startTimeSeconds")
        if isinstance(start_ts, int) and start_ts > 0:
            contest_year = dt.datetime.fromtimestamp(start_ts, tz=dt.timezone.utc).year

    checker, checker_warnings = mappings.detect_checker(desc_res.markdown, out_md, hints_md)
    warnings.extend(checker_warnings)
    warnings.extend(localizer.warnings)

    item = ImporterProblemItem(
        source_platform="codeforces",
        external_id=record.external_id,
        title=cleaned_title,
        difficulty=difficulty,
        source_url=record.source_url,
        source_difficulty=source_difficulty,
        contest_series=contest_series,
        contest_year=contest_year,
        time_limit_ms=time_limit_ms,
        memory_limit_kb=memory_limit_kb,
        topic_tags=topic_tags,
        statement_language="en",
        statement=ImporterStatement(
            description=desc_res.markdown,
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
