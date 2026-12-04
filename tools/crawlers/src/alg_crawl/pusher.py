from __future__ import annotations

import json
import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from alg_crawl.assets import detect_raster_format, looks_like_svg
from alg_crawl.cache import CrawlerCache
from alg_crawl.mappings import load_mappings
from alg_crawl.markdown_pipeline import assert_no_raw_html
from alg_crawl.models import (
    MAX_ASSET_BYTES,
    MAX_IMPORT_BATCH_SIZE,
    ConflictPolicy,
    CrawlerError,
    ImporterPackageEnvelope,
    ImporterProblemItem,
    RawHtmlDetectedError,
    VisibilityMode,
)
from alg_crawl.packager import build_zip_bytes, convert_cached_directory

_SOFT_BATCH_ZIP_LIMIT_BYTES = 64 * 1024 * 1024


@dataclass
class LoadedImportPackage:
    envelope: ImporterPackageEnvelope
    assets_by_rel_path: dict[str, bytes]


@dataclass
class BatchPlan:
    batch_index: int
    items: list[ImporterProblemItem]
    assets: dict[str, bytes]


@dataclass
class PushReport:
    dry_run: bool
    api_url: str | None
    on_conflict: ConflictPolicy
    visibility: VisibilityMode | None
    auto_generate_tests: bool | None
    auto_translate: bool | None
    total: int
    batches: int
    created: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    warnings: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    batch_sizes: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "api_url": self.api_url,
            "on_conflict": self.on_conflict,
            "visibility": self.visibility,
            "auto_generate_tests": self.auto_generate_tests,
            "auto_translate": self.auto_translate,
            "total": self.total,
            "batches": self.batches,
            "batch_sizes": self.batch_sizes,
            "created": self.created,
            "updated": self.updated,
            "skipped": self.skipped,
            "failed": self.failed,
            "warnings": self.warnings,
            "items": self.items,
        }


def load_push_package(
    source_path: Path,
    *,
    mappings_path: Path | None = None,
    lang: str = "en",
    force: bool = False,
    allow_luogu_mirror: bool = False,
    allow_missing_assets: bool = False,
) -> LoadedImportPackage:
    if not source_path.exists():
        raise CrawlerError("PACKAGE_NOT_FOUND", f"Package or cache path not found: {source_path}")

    if source_path.is_dir():
        pkg_zip = source_path / "package.zip"
        if pkg_zip.is_file():
            return _load_from_zip(pkg_zip)
        prob_json = source_path / "problems.json"
        if prob_json.is_file():
            return _load_from_json(prob_json)
        pkg_json = source_path / "package.json"
        if pkg_json.is_file():
            return _load_from_json(pkg_json)
        if (source_path / "meta.json").is_file() or (source_path / "contest_meta.json").is_file():
            cache = CrawlerCache(source_path.parent.parent)
            mappings = load_mappings(mappings_path)
            report, envelope, assets = convert_cached_directory(
                source_path,
                cache=cache,
                mappings=mappings,
                lang=lang,
                force=force,
                allow_luogu_mirror=allow_luogu_mirror,
                allow_missing_assets=allow_missing_assets,
            )
            if envelope is None:
                raise CrawlerError(
                    "EMPTY_CONVERTED_PACKAGE",
                    f"No problems converted from cache directory {source_path} "
                    f"(blocked={report.blocked_unsupported}, failed={report.failed})",
                )
            return LoadedImportPackage(envelope=envelope, assets_by_rel_path=assets)
        raise CrawlerError(
            "INVALID_PACKAGE_DIR",
            f"Directory {source_path} has no package.zip, problems.json, or cache metadata",
        )

    suffix = source_path.suffix.lower()
    if suffix == ".zip":
        return _load_from_zip(source_path)
    if suffix == ".json":
        return _load_from_json(source_path)
    raise CrawlerError(
        "UNSUPPORTED_PACKAGE_FILE",
        f"Expected .zip, .json, or directory path (got {source_path})",
    )


def _load_from_zip(zip_path: Path) -> LoadedImportPackage:
    problems_raw: bytes | None = None
    assets: dict[str, bytes] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.lstrip("/")
            if name == "problems.json":
                problems_raw = zf.read(info)
            elif name.startswith("assets/"):
                assets[name] = zf.read(info)
    if problems_raw is None:
        raise CrawlerError("MISSING_PROBLEMS_JSON", f"{zip_path} does not contain problems.json")
    envelope = _parse_envelope_json(problems_raw)
    return LoadedImportPackage(envelope=envelope, assets_by_rel_path=assets)


def _load_from_json(json_path: Path) -> LoadedImportPackage:
    envelope = _parse_envelope_json(json_path.read_bytes())
    assets: dict[str, bytes] = {}
    assets_dir = json_path.parent / "assets"
    if assets_dir.is_dir():
        for file_path in sorted(assets_dir.rglob("*")):
            if file_path.is_file():
                rel = "assets/" + file_path.relative_to(assets_dir).as_posix()
                assets[rel] = file_path.read_bytes()
    return LoadedImportPackage(envelope=envelope, assets_by_rel_path=assets)


def _parse_envelope_json(raw_bytes: bytes) -> ImporterPackageEnvelope:
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CrawlerError("INVALID_IMPORT_JSON", f"Invalid UTF-8 JSON payload: {exc}") from exc
    if isinstance(payload, dict) and "problems" not in payload and "title" in payload:
        payload = {
            "schema_version": payload.get("schema_version", "1.0"),
            "problems": [payload],
        }
    try:
        return ImporterPackageEnvelope.model_validate(payload)
    except ValidationError as exc:
        raise CrawlerError(
            "INVALID_IMPORT_SCHEMA",
            f"Package failed Problem Importer v1 pre-validation: {exc}",
        ) from exc


def prevalidate_package(pkg: LoadedImportPackage) -> None:
    if pkg.envelope.schema_version != "1.0":
        raise CrawlerError(
            "UNSUPPORTED_SCHEMA_VERSION",
            f"Expected schema_version '1.0', got {pkg.envelope.schema_version!r}",
        )
    if not pkg.envelope.problems:
        raise CrawlerError("EMPTY_IMPORT_BATCH", "Package contains zero problems")

    for idx, item in enumerate(pkg.envelope.problems, start=1):
        label = f"item #{idx} ({item.external_id})"
        try:
            assert_no_raw_html(item.statement.description, section_name=f"{label}.description")
            assert_no_raw_html(item.statement.input_format, section_name=f"{label}.input_format")
            assert_no_raw_html(item.statement.output_format, section_name=f"{label}.output_format")
            assert_no_raw_html(
                item.statement.constraints_and_hints,
                section_name=f"{label}.constraints_and_hints",
            )
            for s_idx, sample in enumerate(item.samples, start=1):
                if sample.explanation:
                    assert_no_raw_html(
                        sample.explanation,
                        section_name=f"{label}.samples[{s_idx}].explanation",
                    )
        except RawHtmlDetectedError as exc:
            raise CrawlerError("PREVALIDATION_RAW_HTML", exc.message) from exc

    for rel_path, data in pkg.assets_by_rel_path.items():
        if not data:
            raise CrawlerError("EMPTY_ASSET", f"Bundled asset {rel_path!r} is empty")
        if len(data) > MAX_ASSET_BYTES:
            raise CrawlerError(
                "ASSET_TOO_LARGE",
                f"Bundled asset {rel_path!r} exceeds 5 MiB ({len(data)} bytes)",
            )
        if looks_like_svg(data, ref=rel_path):
            raise CrawlerError(
                "UNRASTERIZED_SVG_ASSET",
                f"Bundled asset {rel_path!r} is an SVG; must be rasterized to PNG before push",
            )
        if detect_raster_format(data) is None:
            raise CrawlerError(
                "INVALID_IMAGE_FORMAT",
                f"Bundled asset {rel_path!r} is not PNG, JPEG, WebP, or GIF",
            )


def _assets_for_item(
    external_id: str,
    assets_by_rel_path: dict[str, bytes],
) -> dict[str, bytes]:
    prefix = f"assets/{external_id}/"
    return {
        rel: data for rel, data in assets_by_rel_path.items() if rel.startswith(prefix)
    }


def plan_batches(
    pkg: LoadedImportPackage,
    *,
    batch_size: int = MAX_IMPORT_BATCH_SIZE,
) -> list[BatchPlan]:
    if not (1 <= batch_size <= MAX_IMPORT_BATCH_SIZE):
        raise CrawlerError(
            "INVALID_BATCH_SIZE",
            f"batch_size must be between 1 and {MAX_IMPORT_BATCH_SIZE} (got {batch_size})",
        )

    plans: list[BatchPlan] = []
    cur_items: list[ImporterProblemItem] = []
    cur_assets: dict[str, bytes] = {}
    cur_asset_bytes = 0

    for item in pkg.envelope.problems:
        item_assets = _assets_for_item(item.external_id, pkg.assets_by_rel_path)
        item_bytes = sum(len(b) for b in item_assets.values())
        if cur_items and (
            len(cur_items) >= batch_size
            or (cur_asset_bytes + item_bytes > _SOFT_BATCH_ZIP_LIMIT_BYTES)
        ):
            plans.append(
                BatchPlan(
                    batch_index=len(plans) + 1,
                    items=cur_items,
                    assets=cur_assets,
                )
            )
            cur_items = []
            cur_assets = {}
            cur_asset_bytes = 0

        cur_items.append(item)
        cur_assets.update(item_assets)
        cur_asset_bytes += item_bytes

    if cur_items:
        plans.append(
            BatchPlan(
                batch_index=len(plans) + 1,
                items=cur_items,
                assets=cur_assets,
            )
        )
    return plans


def push_package(
    pkg: LoadedImportPackage,
    *,
    api_url: str | None = None,
    token: str | None = None,
    on_conflict: ConflictPolicy = "skip",
    visibility: VisibilityMode | None = None,
    auto_generate_tests: bool | None = None,
    auto_translate: bool | None = None,
    batch_size: int = MAX_IMPORT_BATCH_SIZE,
    dry_run: bool = False,
    timeout: float = 60.0,
    transport: httpx.BaseTransport | None = None,
) -> PushReport:
    prevalidate_package(pkg)
    batches = plan_batches(pkg, batch_size=batch_size)
    resolved_api_url = (api_url or os.environ.get("ALG_API_URL") or "").strip().rstrip("/") or None

    report = PushReport(
        dry_run=dry_run,
        api_url=resolved_api_url,
        on_conflict=on_conflict,
        visibility=visibility,
        auto_generate_tests=auto_generate_tests,
        auto_translate=auto_translate,
        total=len(pkg.envelope.problems),
        batches=len(batches),
        batch_sizes=[len(b.items) for b in batches],
    )

    if dry_run:
        for idx, item in enumerate(pkg.envelope.problems):
            report.items.append(
                {
                    "index": idx,
                    "source_platform": item.source_platform,
                    "external_id": item.external_id,
                    "title": item.title,
                    "status": "dry_run_valid",
                    "statement_language": item.statement_language,
                }
            )
        return report

    if not resolved_api_url:
        raise CrawlerError(
            "MISSING_API_URL",
            "Pass --api-url or set ALG_API_URL when pushing without --dry-run",
        )
    resolved_token = (token or os.environ.get("ALG_IMPORT_TOKEN") or "").strip()
    if not resolved_token:
        raise CrawlerError(
            "MISSING_IMPORT_TOKEN",
            "Pass --token or set ALG_IMPORT_TOKEN when pushing without --dry-run",
        )

    endpoint = f"{resolved_api_url}/api/v1/import/problems"
    headers = {"Authorization": f"Bearer {resolved_token}"}

    with httpx.Client(timeout=timeout, transport=transport) as client:
        offset = 0
        for batch in batches:
            batch_envelope = ImporterPackageEnvelope(
                schema_version="1.0",
                on_conflict=on_conflict,
                auto_generate_tests=auto_generate_tests,
                auto_translate=auto_translate,
                problems=batch.items,
            )
            params: dict[str, str] = {"on_conflict": on_conflict}
            if visibility is not None:
                params["visibility"] = visibility
            if auto_generate_tests is not None:
                params["auto_generate_tests"] = "true" if auto_generate_tests else "false"
            if auto_translate is not None:
                params["auto_translate"] = "true" if auto_translate else "false"

            if batch.assets:
                zip_bytes = build_zip_bytes(batch_envelope, batch.assets)
                response = client.post(
                    endpoint,
                    headers=headers,
                    data=params,
                    files={
                        "file": (
                            f"import_batch_{batch.batch_index}.zip",
                            zip_bytes,
                            "application/zip",
                        )
                    },
                )
            else:
                response = client.post(
                    endpoint,
                    headers={**headers, "Content-Type": "application/json"},
                    params=params,
                    content=json.dumps(
                        batch_envelope.model_dump(mode="json", exclude_none=True),
                        ensure_ascii=False,
                    ).encode("utf-8"),
                )

            if response.status_code >= 400:
                body_preview = response.text[:500]
                raise CrawlerError(
                    "PUSH_HTTP_ERROR",
                    f"Batch {batch.batch_index}/{len(batches)} rejected with HTTP {response.status_code}: {body_preview}",
                )

            try:
                body = response.json()
            except ValueError as exc:
                raise CrawlerError(
                    "PUSH_INVALID_RESPONSE",
                    f"Server returned non-JSON response on batch {batch.batch_index}: {exc}",
                ) from exc

            report.created += int(body.get("created", 0))
            report.updated += int(body.get("updated", 0))
            report.skipped += int(body.get("skipped", 0))
            report.failed += int(body.get("failed", 0))
            report.warnings.extend(body.get("warnings") or [])
            for item_rep in body.get("items") or []:
                entry = dict(item_rep)
                entry["index"] = offset + int(entry.get("index", 0))
                report.items.append(entry)
            offset += len(batch.items)

    return report


def format_push_summary(report: PushReport) -> str:
    mode_label = "DRY-RUN" if report.dry_run else "PUSH"
    lines = [
        f"[{mode_label}] total={report.total} batches={report.batches} "
        f"batch_sizes={report.batch_sizes} on_conflict={report.on_conflict}"
    ]
    if not report.dry_run:
        lines.append(
            f"  created={report.created} updated={report.updated} "
            f"skipped={report.skipped} failed={report.failed}"
        )
    for item in report.items:
        ext_id = item.get("external_id") or "?"
        status = item.get("status") or "unknown"
        code = item.get("problem_code")
        code_part = f" -> {code}" if code else ""
        err_part = f" ({item.get('error_code')}: {item.get('error')})" if item.get("error") else ""
        lines.append(f"  - [{status}] {ext_id}{code_part}{err_part}")
    if report.warnings:
        lines.append(f"  warnings ({len(report.warnings)}):")
        for warn in report.warnings:
            lines.append(f"    * {warn}")
    return "\n".join(lines)
