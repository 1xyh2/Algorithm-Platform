from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from alg_crawl.cache import CachedAssetEntry, CrawlerCache
from alg_crawl.models import CrawlerError, SiteName

_HTML_SUFFIXES = {".html", ".htm"}


def resolve_local_saved_asset(
    html_file: Path,
    ref: str,
) -> tuple[bytes, str | None] | None:
    cleaned = unquote(ref.strip())
    if not cleaned:
        return None

    parsed = urlsplit(cleaned)
    candidates: list[Path] = []
    if not parsed.scheme:
        rel = cleaned.lstrip("./")
        candidates.append((html_file.parent / rel).resolve())
        candidates.append((html_file.parent / f"{html_file.stem}_files" / Path(rel).name).resolve())
    else:
        basename = Path(parsed.path).name
        if basename:
            candidates.append((html_file.parent / basename).resolve())
            candidates.append((html_file.parent / "assets" / basename).resolve())
            candidates.append((html_file.parent / f"{html_file.stem}_files" / basename).resolve())

    for cand in candidates:
        if cand.is_file():
            mime, _ = mimetypes.guess_type(str(cand))
            return cand.read_bytes(), mime
    return None


def import_single_html_to_cache(
    cache: CrawlerCache,
    *,
    site: SiteName,
    external_id: str,
    source_url: str,
    html_path: Path,
    problem_dir: Path,
    image_urls: list[str],
    api_meta: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, CachedAssetEntry]:
    if not html_path.is_file():
        raise CrawlerError("HTML_FILE_NOT_FOUND", f"HTML file not found: {html_path}")

    raw_html = html_path.read_text(encoding="utf-8", errors="replace")
    assets: dict[str, CachedAssetEntry] = {}
    for idx, img_url in enumerate(image_urls, start=1):
        resolved = resolve_local_saved_asset(html_path, img_url)
        if resolved is not None:
            data, content_type = resolved
            assets[img_url] = cache.store_raw_asset(
                problem_dir,
                original_url=img_url,
                data=data,
                content_type=content_type,
                index=idx,
            )
        else:
            assets[img_url] = CachedAssetEntry(
                original_url=img_url,
                local_rel=None,
                status="failed",
                error=f"Local asset not found alongside {html_path.name}",
            )

    if api_meta is None:
        sidecar = html_path.with_suffix(".meta.json")
        if sidecar.is_file():
            api_meta = json.loads(sidecar.read_text(encoding="utf-8"))

    cache.write_problem(
        problem_dir,
        site=site,
        external_id=external_id,
        source_url=source_url,
        access_layer="L3",
        raw_html=raw_html,
        api_meta=api_meta,
        assets=assets,
        extra={"source_html": str(html_path), **(extra or {})},
    )
    return assets


def list_saved_html_files(source_path: Path) -> list[Path]:
    if source_path.is_file():
        return [source_path]
    if not source_path.is_dir():
        raise CrawlerError("HTML_PATH_NOT_FOUND", f"Path not found: {source_path}")
    files = sorted(
        p
        for p in source_path.iterdir()
        if p.is_file() and p.suffix.lower() in _HTML_SUFFIXES
    )
    if not files:
        raise CrawlerError("NO_HTML_FILES", f"No .html/.htm files found in {source_path}")
    return files
