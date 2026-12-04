from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Literal

from alg_crawl.cache import CachedProblemRecord, CrawlerCache, atomic_write_bytes, atomic_write_text
from alg_crawl.mappings import CrawlerMappings, load_mappings
from alg_crawl.models import (
    ConversionItemReport,
    ConversionReport,
    CrawlerError,
    ImporterPackageEnvelope,
    ImporterProblemItem,
    LocalizedAsset,
    LuoguMirrorRejectedError,
    MissingAssetError,
    ParsedProblemResult,
    SiteName,
    UnsupportedProblemError,
)
from alg_crawl.parsers import normalize_site
from alg_crawl.parsers.atcoder import normalize_atcoder_target, parse_atcoder_cached_problem
from alg_crawl.parsers.codeforces import normalize_codeforces_target, parse_codeforces_cached_problem
from alg_crawl.parsers.luogu import normalize_luogu_target, parse_luogu_cached_problem


def resolve_cache_key_for_convert(
    site: SiteName,
    raw_target: str,
    *,
    cache: CrawlerCache,
    mappings: CrawlerMappings,
    allow_luogu_mirror: bool = False,
) -> str:
    direct_dir = cache.target_dir(site, raw_target)
    if (direct_dir / "meta.json").is_file() or (direct_dir / "contest_meta.json").is_file():
        return raw_target

    if site == "luogu":
        return normalize_luogu_target(
            raw_target,
            mappings=mappings,
            allow_mirror=allow_luogu_mirror,
        ).cache_key
    if site == "codeforces":
        return normalize_codeforces_target(raw_target).cache_key
    return normalize_atcoder_target(raw_target).cache_key


def _parse_single_record(
    record: CachedProblemRecord,
    *,
    mappings: CrawlerMappings,
    lang: str,
    allow_luogu_mirror: bool,
    allow_missing_assets: bool,
    force_unsupported: bool,
) -> ParsedProblemResult:
    if record.site == "luogu":
        return parse_luogu_cached_problem(
            record,
            mappings=mappings,
            allow_mirror=allow_luogu_mirror,
            allow_missing_assets=allow_missing_assets,
            force_unsupported=force_unsupported,
        )
    if record.site == "codeforces":
        return parse_codeforces_cached_problem(
            record,
            mappings=mappings,
            allow_missing_assets=allow_missing_assets,
            force_unsupported=force_unsupported,
        )
    return parse_atcoder_cached_problem(
        record,
        mappings=mappings,
        preferred_lang=lang,
        allow_missing_assets=allow_missing_assets,
        force_unsupported=force_unsupported,
    )


def build_zip_bytes(
    envelope: ImporterPackageEnvelope,
    assets_by_rel_path: dict[str, bytes],
) -> bytes:
    buf = io.BytesIO()
    payload_bytes = (
        json.dumps(
            envelope.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("problems.json", payload_bytes)
        for rel_path in sorted(assets_by_rel_path.keys()):
            zf.writestr(rel_path, assets_by_rel_path[rel_path])
    return buf.getvalue()


def convert_cached_directory(
    target_dir: Path,
    *,
    cache: CrawlerCache,
    mappings: CrawlerMappings | None = None,
    output_path: Path | None = None,
    output_format: Literal["zip", "json"] | None = None,
    lang: str = "en",
    force: bool = False,
    allow_luogu_mirror: bool = False,
    allow_missing_assets: bool = False,
) -> tuple[ConversionReport, ImporterPackageEnvelope | None, dict[str, bytes]]:
    resolved_mappings = mappings or load_mappings()
    mode = cache.detect_mode(target_dir)

    items_to_pack: list[ImporterProblemItem] = []
    packed_assets: dict[str, bytes] = {}
    item_reports: list[ConversionItemReport] = []
    converted_count = 0
    skipped_unsupported = 0
    blocked_unsupported = 0
    failed_count = 0

    if mode == "single":
        record = cache.read_problem(target_dir)
        site: SiteName = record.site
        target_label = record.external_id
        records = [record]
    else:
        contest = cache.read_contest(target_dir)
        site = contest.site
        target_label = contest.contest_id
        records = []
        for pid in contest.problem_ids:
            pdir = cache.contest_problem_dir(site, contest.contest_id, pid)
            if cache.is_problem_complete(pdir):
                records.append(cache.read_problem(pdir))

    for record in records:
        try:
            parsed = _parse_single_record(
                record,
                mappings=resolved_mappings,
                lang=lang,
                allow_luogu_mirror=allow_luogu_mirror,
                allow_missing_assets=allow_missing_assets,
                force_unsupported=(force and mode == "single"),
            )
            items_to_pack.append(parsed.item)
            for rel_path, asset in parsed.assets.items():
                if isinstance(asset, LocalizedAsset):
                    packed_assets[rel_path] = asset.data
            converted_count += 1
            item_reports.append(
                ConversionItemReport(
                    external_id=parsed.item.external_id,
                    status="converted",
                    title=parsed.item.title,
                    statement_language=parsed.item.statement_language,
                    asset_count=len(parsed.assets),
                    warnings=list(parsed.warnings),
                )
            )
        except UnsupportedProblemError as exc:
            if mode == "contest":
                skipped_unsupported += 1
                item_reports.append(
                    ConversionItemReport(
                        external_id=record.external_id,
                        status="skipped_unsupported",
                        error_code=exc.code,
                        error=exc.message,
                    )
                )
            else:
                blocked_unsupported += 1
                item_reports.append(
                    ConversionItemReport(
                        external_id=record.external_id,
                        status="blocked_unsupported",
                        error_code=exc.code,
                        error=exc.message,
                    )
                )
        except MissingAssetError as exc:
            failed_count += 1
            item_reports.append(
                ConversionItemReport(
                    external_id=record.external_id,
                    status="failed_missing_asset",
                    error_code=exc.code,
                    error=exc.message,
                )
            )
        except (LuoguMirrorRejectedError, CrawlerError) as exc:
            failed_count += 1
            item_reports.append(
                ConversionItemReport(
                    external_id=record.external_id,
                    status="failed_parse",
                    error_code=exc.code,
                    error=exc.message,
                )
            )

    envelope: ImporterPackageEnvelope | None = None
    written_path: str | None = None

    if items_to_pack:
        envelope = ImporterPackageEnvelope(schema_version="1.0", problems=items_to_pack)
        chosen_fmt = output_format
        if chosen_fmt is None:
            if output_path is not None and output_path.suffix.lower() == ".json":
                chosen_fmt = "json"
            else:
                chosen_fmt = "zip"

        if output_path is None:
            default_name = "package.json" if chosen_fmt == "json" else "package.zip"
            resolved_out = target_dir / default_name
        else:
            resolved_out = output_path

        if chosen_fmt == "zip":
            zip_bytes = build_zip_bytes(envelope, packed_assets)
            atomic_write_bytes(resolved_out, zip_bytes)
        else:
            json_text = (
                json.dumps(
                    envelope.model_dump(mode="json", exclude_none=True),
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
            atomic_write_text(resolved_out, json_text)
            for rel_path, data in packed_assets.items():
                atomic_write_bytes(resolved_out.parent / rel_path, data)
        written_path = str(resolved_out)

    report = ConversionReport(
        site=site,
        target=target_label,
        mode=mode,
        output_path=written_path,
        converted=converted_count,
        skipped_unsupported=skipped_unsupported,
        blocked_unsupported=blocked_unsupported,
        failed=failed_count,
        items=item_reports,
    )
    return report, envelope, packed_assets


def convert_cached_target(
    raw_site: str,
    raw_target: str,
    *,
    cache: CrawlerCache,
    mappings_path: Path | None = None,
    output_path: Path | None = None,
    output_format: Literal["zip", "json"] | None = None,
    lang: str = "en",
    force: bool = False,
    allow_luogu_mirror: bool = False,
    allow_missing_assets: bool = False,
) -> tuple[ConversionReport, ImporterPackageEnvelope | None, dict[str, bytes]]:
    site = normalize_site(raw_site)
    mappings = load_mappings(mappings_path)
    cache_key = resolve_cache_key_for_convert(
        site,
        raw_target,
        cache=cache,
        mappings=mappings,
        allow_luogu_mirror=allow_luogu_mirror,
    )
    target_dir = cache.target_dir(site, cache_key)
    return convert_cached_directory(
        target_dir,
        cache=cache,
        mappings=mappings,
        output_path=output_path,
        output_format=output_format,
        lang=lang,
        force=force,
        allow_luogu_mirror=allow_luogu_mirror,
        allow_missing_assets=allow_missing_assets,
    )
