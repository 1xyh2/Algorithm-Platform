from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping
from urllib.parse import urlsplit

from alg_crawl.models import AccessLayer, SiteName

DEFAULT_CACHE_DIR = ".crawler-cache"
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sanitize_cache_segment(raw: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", raw.strip()).strip("._")
    return cleaned or "target"


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, payload: Any) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_text(path, encoded)


@dataclass
class CachedAssetEntry:
    original_url: str
    local_rel: str | None
    content_type: str | None = None
    sha256: str | None = None
    status: Literal["ok", "failed"] = "ok"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_url": self.original_url,
            "local_rel": self.local_rel,
            "content_type": self.content_type,
            "sha256": self.sha256,
            "status": self.status,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CachedAssetEntry:
        return cls(
            original_url=str(data["original_url"]),
            local_rel=data.get("local_rel"),
            content_type=data.get("content_type"),
            sha256=data.get("sha256"),
            status="failed" if data.get("status") == "failed" else "ok",
            error=data.get("error"),
        )


@dataclass
class CachedProblemRecord:
    site: SiteName
    external_id: str
    source_url: str
    access_layer: AccessLayer
    fetched_at: str
    problem_dir: Path
    raw_html: str
    api_meta: dict[str, Any] | None = None
    assets: dict[str, CachedAssetEntry] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CachedContestRecord:
    site: SiteName
    contest_id: str
    contest_title: str | None
    source_url: str
    access_layer: AccessLayer
    fetched_at: str
    contest_dir: Path
    problem_ids: list[str]
    api_standings: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class CrawlerCache:
    def __init__(self, root: str | Path = DEFAULT_CACHE_DIR) -> None:
        self.root = Path(root)

    def target_dir(self, site: SiteName, target: str) -> Path:
        return self.root / site / sanitize_cache_segment(target)

    def contest_problem_dir(self, site: SiteName, contest_id: str, external_id: str) -> Path:
        return self.target_dir(site, contest_id) / "problems" / sanitize_cache_segment(external_id)

    def is_problem_complete(self, problem_dir: Path) -> bool:
        meta_path = problem_dir / "meta.json"
        raw_path = problem_dir / "raw.html"
        if not (meta_path.is_file() and raw_path.is_file()):
            return False
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return meta.get("status") == "complete"

    def write_problem(
        self,
        problem_dir: Path,
        *,
        site: SiteName,
        external_id: str,
        source_url: str,
        access_layer: AccessLayer,
        raw_html: str,
        api_meta: Mapping[str, Any] | None = None,
        assets: Mapping[str, CachedAssetEntry] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        problem_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(problem_dir / "raw.html", raw_html)
        if api_meta is not None:
            atomic_write_json(problem_dir / "api_meta.json", dict(api_meta))
        manifest = {url: entry.to_dict() for url, entry in (assets or {}).items()}
        atomic_write_json(problem_dir / "assets_manifest.json", manifest)
        meta = {
            "schema_version": 1,
            "mode": "single",
            "status": "complete",
            "site": site,
            "external_id": external_id,
            "source_url": source_url,
            "access_layer": access_layer,
            "fetched_at": utc_now_iso(),
            "extra": dict(extra or {}),
        }
        atomic_write_json(problem_dir / "meta.json", meta)

    def store_raw_asset(
        self,
        problem_dir: Path,
        *,
        original_url: str,
        data: bytes,
        content_type: str | None,
        index: int,
    ) -> CachedAssetEntry:
        ext = _guess_extension(original_url, content_type)
        digest = hashlib.sha256(data).hexdigest()
        filename = f"{index:03d}_{digest[:12]}{ext}"
        rel_path = f"raw_assets/{filename}"
        atomic_write_bytes(problem_dir / rel_path, data)
        return CachedAssetEntry(
            original_url=original_url,
            local_rel=rel_path,
            content_type=content_type,
            sha256=digest,
            status="ok",
        )

    def write_contest_index(
        self,
        contest_dir: Path,
        *,
        site: SiteName,
        contest_id: str,
        contest_title: str | None,
        source_url: str,
        access_layer: AccessLayer,
        problem_ids: list[str],
        raw_html: str | None = None,
        api_standings: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        contest_dir.mkdir(parents=True, exist_ok=True)
        if raw_html is not None:
            atomic_write_text(contest_dir / "contest.html", raw_html)
        if api_standings is not None:
            atomic_write_json(contest_dir / "api_standings.json", dict(api_standings))
        meta = {
            "schema_version": 1,
            "mode": "contest",
            "site": site,
            "contest_id": contest_id,
            "contest_title": contest_title,
            "source_url": source_url,
            "access_layer": access_layer,
            "problem_ids": problem_ids,
            "fetched_at": utc_now_iso(),
            "extra": dict(extra or {}),
        }
        atomic_write_json(contest_dir / "contest_meta.json", meta)

    def read_problem(self, problem_dir: Path) -> CachedProblemRecord:
        meta = json.loads((problem_dir / "meta.json").read_text(encoding="utf-8"))
        raw_html = (problem_dir / "raw.html").read_text(encoding="utf-8")
        api_meta_path = problem_dir / "api_meta.json"
        api_meta = (
            json.loads(api_meta_path.read_text(encoding="utf-8"))
            if api_meta_path.is_file()
            else None
        )
        manifest_path = problem_dir / "assets_manifest.json"
        assets: dict[str, CachedAssetEntry] = {}
        if manifest_path.is_file():
            raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for url, entry in raw_manifest.items():
                assets[url] = CachedAssetEntry.from_dict(entry)
        return CachedProblemRecord(
            site=meta["site"],
            external_id=meta["external_id"],
            source_url=meta.get("source_url", ""),
            access_layer=meta.get("access_layer", "L1"),
            fetched_at=meta.get("fetched_at", ""),
            problem_dir=problem_dir,
            raw_html=raw_html,
            api_meta=api_meta,
            assets=assets,
            extra=meta.get("extra") or {},
        )

    def read_contest(self, contest_dir: Path) -> CachedContestRecord:
        meta = json.loads((contest_dir / "contest_meta.json").read_text(encoding="utf-8"))
        standings_path = contest_dir / "api_standings.json"
        api_standings = (
            json.loads(standings_path.read_text(encoding="utf-8"))
            if standings_path.is_file()
            else None
        )
        return CachedContestRecord(
            site=meta["site"],
            contest_id=meta["contest_id"],
            contest_title=meta.get("contest_title"),
            source_url=meta.get("source_url", ""),
            access_layer=meta.get("access_layer", "L1"),
            fetched_at=meta.get("fetched_at", ""),
            contest_dir=contest_dir,
            problem_ids=list(meta.get("problem_ids") or []),
            api_standings=api_standings,
            extra=meta.get("extra") or {},
        )

    def detect_mode(self, target_dir: Path) -> Literal["single", "contest"]:
        if (target_dir / "contest_meta.json").is_file():
            return "contest"
        if (target_dir / "meta.json").is_file():
            return "single"
        raise FileNotFoundError(
            f"Cache directory {target_dir} does not contain meta.json or contest_meta.json"
        )


def _guess_extension(url: str, content_type: str | None) -> str:
    if content_type:
        ct = content_type.split(";", 1)[0].strip().lower()
        ct_map = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/gif": ".gif",
            "image/webp": ".webp",
            "image/svg+xml": ".svg",
        }
        if ct in ct_map:
            return ct_map[ct]
    path = urlsplit(url).path
    suffix = Path(path).suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"):
        return ".jpg" if suffix == ".jpeg" else suffix
    return ".bin"
