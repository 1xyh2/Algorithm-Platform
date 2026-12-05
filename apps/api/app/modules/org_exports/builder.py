from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, selectinload

from app.models.assignment import Assignment, AssignmentProblem, AssignmentTarget
from app.models.attendance import AttendanceAuditLog, AttendanceRecord, AttendanceSession
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.community import (
    CodeTemplate,
    CodeTemplateRevision,
    CodeTemplateTopicTag,
    DiscussionReply,
    DiscussionThread,
    ModerationLog,
    TemplateComment,
)
from app.models.contest import (
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
)
from app.models.live_session import LiveSession
from app.models.org_user import Organization, User
from app.models.problem import (
    MediaAsset,
    Problem,
    ProblemTopicTag,
)
from app.models.submission import Submission
from app.modules.contests.exam import parse_proctor_alerts
from app.modules.importer.service import (
    ALLOWED_STATEMENT_LANGUAGES,
    IMPORT_ZIP_LIMITS,
    MAX_IMPORT_BATCH_SIZE,
    MAX_IMPORT_JSON_BYTES,
    MAX_IMPORT_ZIP_ARCHIVE_BYTES,
    MAX_IMPORT_ZIP_TOTAL_BYTES,
)
from app.modules.problems.asset_storage import AssetStorage

_ASSET_URL_RE = re.compile(r"/api/v1/assets/([0-9a-fA-F-]{36})")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip$")
_STREAM_CHUNK_BYTES = 64 * 1024
_DB_PAGE_SIZE = 200
_CLASS_PAGE_SIZE = 50
_VOLUME_JSON_OVERHEAD = len(b'{"schema_version":"1.0","problems":[]}\n')

_DEFAULT_VOLUME_MAX_FILES = max(16, IMPORT_ZIP_LIMITS.max_files - 10)
_DEFAULT_VOLUME_MAX_JSON_BYTES = max(1024 * 1024, MAX_IMPORT_JSON_BYTES - 256 * 1024)
_DEFAULT_VOLUME_MAX_UNCOMPRESSED_BYTES = max(4 * 1024 * 1024, MAX_IMPORT_ZIP_TOTAL_BYTES - 2 * 1024 * 1024)
_DEFAULT_VOLUME_MAX_ARCHIVE_BYTES = max(4 * 1024 * 1024, MAX_IMPORT_ZIP_ARCHIVE_BYTES - 2 * 1024 * 1024)

_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


@dataclass(frozen=True)
class BuiltOrgExportArchive:
    file_rel_path: str
    size_bytes: int
    sha256: str
    counts: dict[str, int]


@dataclass(frozen=True)
class _BuiltProblemVolume:
    path: Path
    size_bytes: int
    sha256: str
    problem_count: int
    external_ids: tuple[str, ...]


def _iso_utc(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _compact_json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _safe_expunge(db: Session, obj: Any) -> None:
    if obj is not None and obj in db:
        db.expunge(obj)


def _zip_date_time() -> tuple[int, int, int, int, int, int]:
    now = time.gmtime()
    year = max(1980, now.tm_year)
    return (year, now.tm_mon, now.tm_mday, now.tm_hour, now.tm_min, now.tm_sec)


def resolve_export_zip_path(exports_dir: str | Path, file_rel_path: str) -> Path:
    cleaned = file_rel_path.strip()
    if not _SAFE_FILENAME_RE.match(cleaned) or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"Invalid export file relative path: {file_rel_path!r}")
    root = Path(exports_dir).resolve()
    target = (root / cleaned).resolve()
    if target.parent != root:
        raise ValueError(f"Export file escapes exports root: {file_rel_path!r}")
    return target


def serialize_export_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "org_id": user.org_id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "status": user.status,
        "must_change_password": bool(user.must_change_password),
        "avatar_url": user.avatar_url,
        "preferred_language": user.preferred_language,
        "bio": user.bio,
        "created_at": _iso_utc(user.created_at),
        "updated_at": _iso_utc(user.updated_at),
    }


def _choose_export_external_id(problem: Problem, used: set[str]) -> str:
    candidate = (problem.external_id or "").strip()
    if candidate and _SAFE_SEGMENT_RE.match(candidate) and ".." not in candidate and candidate not in used:
        used.add(candidate)
        return candidate
    fallback = problem.problem_code
    if fallback not in used:
        used.add(fallback)
        return fallback
    disambiguated = f"{problem.problem_code}_{problem.id}"
    used.add(disambiguated)
    return disambiguated


class _StreamingZipWriter:
    def __init__(self, zf: zipfile.ZipFile) -> None:
        self._zf = zf
        self.manifest_files: list[dict[str, Any]] = []
        self._added_paths: set[str] = set()

    def has_path(self, rel_path: str) -> bool:
        return rel_path in self._added_paths

    def current_compressed_bytes(self) -> int:
        fp = self._zf.fp
        return int(fp.tell()) if fp is not None else 0

    def _open_member(self, rel_path: str, *, compress_type: int | None = None) -> IO[bytes]:
        if compress_type is None:
            return self._zf.open(rel_path, "w")
        info = zipfile.ZipInfo(filename=rel_path, date_time=_zip_date_time())
        info.compress_type = compress_type
        return self._zf.open(info, "w")

    def write_bytes(self, rel_path: str, data: bytes) -> None:
        self._added_paths.add(rel_path)
        with self._open_member(rel_path) as dest:
            dest.write(data)
        self.manifest_files.append(
            {
                "path": rel_path,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )

    def write_stream(
        self,
        rel_path: str,
        src: IO[bytes],
        *,
        compress_type: int | None = None,
    ) -> tuple[int, str]:
        self._added_paths.add(rel_path)
        hasher = hashlib.sha256()
        total = 0
        with self._open_member(rel_path, compress_type=compress_type) as dest:
            while True:
                chunk = src.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                dest.write(chunk)
                hasher.update(chunk)
                total += len(chunk)
        digest = hasher.hexdigest()
        self.manifest_files.append(
            {
                "path": rel_path,
                "size_bytes": total,
                "sha256": digest,
            }
        )
        return total, digest

    def write_file(
        self,
        rel_path: str,
        src_path: Path,
        *,
        compress_type: int | None = None,
    ) -> bool:
        if not src_path.is_file():
            return False
        with open(src_path, "rb") as src:
            self.write_stream(rel_path, src, compress_type=compress_type)
        return True

    def write_json_array(self, rel_path: str, items: Iterator[dict[str, Any]]) -> int:
        self._added_paths.add(rel_path)
        hasher = hashlib.sha256()
        total_bytes = 0
        count = 0

        def _emit(dest: IO[bytes], raw: bytes) -> None:
            nonlocal total_bytes
            dest.write(raw)
            hasher.update(raw)
            total_bytes += len(raw)

        with self._open_member(rel_path) as dest:
            first = True
            for item in items:
                if first:
                    _emit(dest, b"[\n")
                    first = False
                else:
                    _emit(dest, b",\n")
                encoded = json.dumps(item, ensure_ascii=False).encode("utf-8")
                _emit(dest, b"  " + encoded)
                count += 1
            if first:
                _emit(dest, b"[]\n")
            else:
                _emit(dest, b"\n]\n")

        self.manifest_files.append(
            {
                "path": rel_path,
                "size_bytes": total_bytes,
                "sha256": hasher.hexdigest(),
            }
        )
        return count


class _ProblemVolumeBuilder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._zf = zipfile.ZipFile(path, mode="w", compression=zipfile.ZIP_DEFLATED)
        self._added_paths: set[str] = set()
        self.items: list[dict[str, Any]] = []
        self.external_ids: list[str] = []
        self.file_count = 1
        self.json_bytes = _VOLUME_JSON_OVERHEAD
        self.files_uncompressed_bytes = 0
        self.uncompressed_bytes = _VOLUME_JSON_OVERHEAD
        self._closed = False

    def current_compressed_bytes(self) -> int:
        fp = self._zf.fp
        return int(fp.tell()) if fp is not None else 0

    def add_problem(
        self,
        *,
        item_obj: dict[str, Any],
        item_json_bytes: int,
        ext_id: str,
        files_to_copy: list[tuple[str, Path, int]],
    ) -> None:
        for rel_path, src_path, _size in files_to_copy:
            if rel_path in self._added_paths or not src_path.is_file():
                continue
            self._added_paths.add(rel_path)
            written = 0
            with open(src_path, "rb") as src, self._zf.open(rel_path, "w") as dest:
                while True:
                    chunk = src.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    dest.write(chunk)
                    written += len(chunk)
            self.file_count += 1
            self.files_uncompressed_bytes += written
            self.uncompressed_bytes += written

        separator_bytes = 1 if self.items else 0
        self.items.append(item_obj)
        self.external_ids.append(ext_id)
        self.json_bytes += item_json_bytes + separator_bytes
        self.uncompressed_bytes += item_json_bytes + separator_bytes

    def finish(
        self,
        *,
        max_files: int,
        max_json_bytes: int,
        max_uncompressed_bytes: int,
        max_archive_bytes: int,
    ) -> _BuiltProblemVolume:
        if not self._closed:
            payload_bytes = _compact_json_bytes({"schema_version": "1.0", "problems": self.items})
            if len(payload_bytes) > max_json_bytes:
                self.close_abort()
                raise ValueError(
                    f"Problem export volume problems.json ({len(payload_bytes)} bytes) exceeds "
                    f"Importer v1 limit ({max_json_bytes} bytes)"
                )
            total_uncompressed = self.files_uncompressed_bytes + len(payload_bytes)
            if self.file_count > max_files:
                self.close_abort()
                raise ValueError(
                    f"Problem export volume file count ({self.file_count}) exceeds "
                    f"Importer v1 limit ({max_files})"
                )
            if total_uncompressed > max_uncompressed_bytes:
                self.close_abort()
                raise ValueError(
                    f"Problem export volume uncompressed size ({total_uncompressed} bytes) exceeds "
                    f"Importer v1 limit ({max_uncompressed_bytes} bytes)"
                )
            with self._zf.open("problems.json", "w") as dest:
                dest.write(payload_bytes)
            self._zf.close()
            self._closed = True
        hasher = hashlib.sha256()
        size_bytes = 0
        with open(self.path, "rb") as fh:
            while True:
                chunk = fh.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                size_bytes += len(chunk)
                hasher.update(chunk)
        if size_bytes > max_archive_bytes:
            raise ValueError(
                f"Problem export volume archive size ({size_bytes} bytes) exceeds "
                f"Importer v1 limit ({max_archive_bytes} bytes)"
            )
        return _BuiltProblemVolume(
            path=self.path,
            size_bytes=size_bytes,
            sha256=hasher.hexdigest(),
            problem_count=len(self.items),
            external_ids=tuple(self.external_ids),
        )

    def close_abort(self) -> None:
        if not self._closed:
            self._zf.close()
            self._closed = True


def _iter_users(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(User)
                .where(User.org_id == org_id, User.id > last_id)
                .order_by(User.id.asc())
                .limit(_DB_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for user in rows:
            last_id = user.id
            yield serialize_export_user(user)
            _safe_expunge(db, user)


def _write_classes_json_streaming(
    db: Session,
    writer: _StreamingZipWriter,
    org_id: int,
) -> int:
    rel_path = "classes.json"
    writer._added_paths.add(rel_path)
    hasher = hashlib.sha256()
    total_bytes = 0
    class_count = 0

    def _emit(dest: IO[bytes], raw: bytes) -> None:
        nonlocal total_bytes
        dest.write(raw)
        hasher.update(raw)
        total_bytes += len(raw)

    with writer._open_member(rel_path) as dest:
        first_class = True
        last_class_id = 0
        while True:
            classrooms = (
                db.execute(
                    select(Classroom)
                    .where(Classroom.org_id == org_id, Classroom.id > last_class_id)
                    .order_by(Classroom.id.asc())
                    .limit(_CLASS_PAGE_SIZE)
                )
                .scalars()
                .all()
            )
            if not classrooms:
                break

            for cls in classrooms:
                last_class_id = cls.id
                if first_class:
                    _emit(dest, b"[\n")
                    first_class = False
                else:
                    _emit(dest, b",\n")

                prefix_fields = {
                    "id": cls.id,
                    "org_id": cls.org_id,
                    "name": cls.name,
                    "status": cls.status,
                    "created_at": _iso_utc(cls.created_at),
                    "updated_at": _iso_utc(cls.updated_at),
                }
                prefix_json = json.dumps(prefix_fields, ensure_ascii=False)
                _emit(dest, b"  " + prefix_json[:-1].encode("utf-8") + b', "teachers": [')

                first_teacher = True
                last_teacher_id = 0
                while True:
                    t_rows = db.execute(
                        select(
                            User.id,
                            User.username,
                            User.display_name,
                            User.role,
                            ClassTeacher.is_lead,
                            ClassTeacher.assigned_at,
                        )
                        .join(User, User.id == ClassTeacher.teacher_id)
                        .where(
                            ClassTeacher.class_id == cls.id,
                            User.id > last_teacher_id,
                        )
                        .order_by(User.id.asc())
                        .limit(_DB_PAGE_SIZE)
                    ).all()
                    if not t_rows:
                        break
                    for uid, uname, dname, urole, is_lead, assigned_at in t_rows:
                        last_teacher_id = int(uid)
                        if not first_teacher:
                            _emit(dest, b", ")
                        first_teacher = False
                        _emit(
                            dest,
                            json.dumps(
                                {
                                    "user_id": int(uid),
                                    "username": str(uname),
                                    "display_name": str(dname),
                                    "role": str(urole),
                                    "is_lead": bool(is_lead),
                                    "assigned_at": _iso_utc(assigned_at),
                                },
                                ensure_ascii=False,
                            ).encode("utf-8"),
                        )

                _emit(dest, b'], "students": [')
                first_student = True
                last_student_id = 0
                while True:
                    s_rows = db.execute(
                        select(
                            User.id,
                            User.username,
                            User.display_name,
                            ClassStudent.enrolled_at,
                        )
                        .join(User, User.id == ClassStudent.student_id)
                        .where(
                            ClassStudent.class_id == cls.id,
                            User.id > last_student_id,
                        )
                        .order_by(User.id.asc())
                        .limit(_DB_PAGE_SIZE)
                    ).all()
                    if not s_rows:
                        break
                    for uid, uname, dname, enrolled_at in s_rows:
                        last_student_id = int(uid)
                        if not first_student:
                            _emit(dest, b", ")
                        first_student = False
                        _emit(
                            dest,
                            json.dumps(
                                {
                                    "user_id": int(uid),
                                    "username": str(uname),
                                    "display_name": str(dname),
                                    "enrolled_at": _iso_utc(enrolled_at),
                                },
                                ensure_ascii=False,
                            ).encode("utf-8"),
                        )

                _emit(dest, b"]}")
                class_count += 1
                _safe_expunge(db, cls)

        if first_class:
            _emit(dest, b"[]\n")
        else:
            _emit(dest, b"\n]\n")

    writer.manifest_files.append(
        {
            "path": rel_path,
            "size_bytes": total_bytes,
            "sha256": hasher.hexdigest(),
        }
    )
    return class_count


def _build_problem_volumes(
    db: Session,
    *,
    org_id: int,
    public_id: str,
    exports_root: Path,
    assets_dir: str | Path,
    testcases_dir: str | Path,
    max_problems_per_volume: int,
    max_volume_files: int,
    max_volume_json_bytes: int,
    max_volume_uncompressed_bytes: int,
    max_volume_archive_bytes: int,
    temp_paths: list[Path],
) -> tuple[int, list[_BuiltProblemVolume]]:
    asset_storage = AssetStorage(assets_dir)
    tc_root = Path(testcases_dir).resolve()
    used_ext_ids: set[str] = set()
    volumes: list[_BuiltProblemVolume] = []
    current_vol: _ProblemVolumeBuilder | None = None
    total_problems = 0

    def _open_new_volume() -> _ProblemVolumeBuilder:
        vol_idx = len(volumes) + 1
        vol_tmp = exports_root / f".tmp-{public_id}-vol-{vol_idx:03d}-{secrets.token_hex(4)}.zip"
        temp_paths.append(vol_tmp)
        return _ProblemVolumeBuilder(vol_tmp)

    try:
        last_problem_id = 0
        while True:
            problems = (
                db.execute(
                    select(Problem)
                    .where(Problem.origin_org_id == org_id, Problem.id > last_problem_id)
                    .options(
                        selectinload(Problem.statements),
                        selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
                        selectinload(Problem.active_test_bundle),
                    )
                    .order_by(Problem.id.asc())
                    .limit(50)
                )
                .scalars()
                .all()
            )
            if not problems:
                break

            problem_ids = [p.id for p in problems]
            attached_assets = (
                db.execute(
                    select(MediaAsset).where(
                        MediaAsset.problem_id.in_(problem_ids),
                        MediaAsset.status == "attached",
                    )
                )
                .scalars()
                .all()
            )
            assets_by_public_id: dict[str, MediaAsset] = {
                asset.public_id.lower(): asset for asset in attached_assets
            }

            for problem in problems:
                last_problem_id = problem.id
                ext_id = _choose_export_external_id(problem, used_ext_ids)
                source_platform = problem.source_platform or "local"
                planned_files: dict[str, tuple[Path, int]] = {}

                def _rewrite_md(md_text: str) -> str:
                    def _sub(match: re.Match[str]) -> str:
                        pid = match.group(1).lower()
                        asset = assets_by_public_id.get(pid)
                        if asset is None:
                            return match.group(0)
                        ext = _MIME_TO_EXT.get(asset.mime_type) or Path(asset.storage_rel_path).suffix or ".bin"
                        rel_asset_name = f"{pid}{ext}"
                        vol_asset_path = f"assets/{ext_id}/{rel_asset_name}"
                        if vol_asset_path not in planned_files:
                            try:
                                src_path = asset_storage.resolve_path(asset.storage_rel_path)
                            except ValueError:
                                return match.group(0)
                            if not src_path.is_file():
                                return match.group(0)
                            try:
                                file_size = src_path.stat().st_size
                            except OSError:
                                return match.group(0)
                            planned_files[vol_asset_path] = (src_path, file_size)
                        return vol_asset_path

                    return _ASSET_URL_RE.sub(_sub, md_text)

                ordered_stmts = sorted(problem.statements, key=lambda s: (not bool(s.is_original), s.id))
                primary_stmt = ordered_stmts[0] if ordered_stmts else None

                exported_stmts: list[dict[str, Any]] = []
                for stmt in ordered_stmts:
                    samples_out: list[dict[str, Any]] = []
                    for sample in stmt.samples_json or []:
                        if not isinstance(sample, dict):
                            continue
                        entry: dict[str, Any] = {
                            "input": str(sample.get("input", "")),
                            "output": str(sample.get("output", "")),
                        }
                        if isinstance(sample.get("explanation"), str) and sample["explanation"]:
                            entry["explanation"] = _rewrite_md(sample["explanation"])
                        samples_out.append(entry)
                    stmt_obj: dict[str, Any] = {
                        "lang": stmt.lang,
                        "title": stmt.title,
                        "description": _rewrite_md(stmt.description_md),
                        "input_format": _rewrite_md(stmt.input_format_md),
                        "output_format": _rewrite_md(stmt.output_format_md),
                        "constraints_and_hints": _rewrite_md(stmt.constraints_and_hints_md),
                        "samples": samples_out,
                        "is_original": bool(stmt.is_original),
                    }
                    if stmt.translation_source in ("ai_deepseek", "manual"):
                        stmt_obj["translation_source"] = stmt.translation_source
                    exported_stmts.append(stmt_obj)

                item_obj: dict[str, Any] = {
                    "source_platform": source_platform,
                    "external_id": ext_id,
                    "problem_code": problem.problem_code,
                    "visibility": problem.visibility,
                    "status": problem.status,
                    "title": primary_stmt.title if primary_stmt is not None else problem.problem_code,
                    "difficulty": problem.difficulty,
                    "time_limit_ms": int(problem.time_limit_ms),
                    "memory_limit_kb": int(problem.memory_limit_kb),
                    "strict_limits": bool(problem.strict_limits),
                    "topic_tags": [link.tag.slug for link in problem.tag_links if link.tag is not None],
                    "statements": exported_stmts,
                }
                if primary_stmt is not None and primary_stmt.lang in ALLOWED_STATEMENT_LANGUAGES:
                    item_obj["statement_language"] = primary_stmt.lang
                if problem.source_url:
                    item_obj["source_url"] = problem.source_url
                if problem.source_difficulty:
                    item_obj["source_difficulty"] = problem.source_difficulty
                if problem.contest_series:
                    item_obj["contest_series"] = problem.contest_series
                if problem.contest_year is not None:
                    item_obj["contest_year"] = int(problem.contest_year)
                if problem.language_limit_overrides_json:
                    item_obj["language_limit_overrides"] = problem.language_limit_overrides_json

                bundle = problem.active_test_bundle
                if bundle is not None:
                    bundle_dir = (tc_root / bundle.storage_path).resolve()
                    manifest_path = bundle_dir / "manifest.json"
                    if tc_root in bundle_dir.parents and manifest_path.is_file():
                        try:
                            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            manifest = None
                        if isinstance(manifest, dict):
                            checker_obj: dict[str, Any] = {"mode": bundle.checker_type}
                            if (
                                bundle.checker_type == "float_tolerance"
                                and isinstance(bundle.checker_config_json, dict)
                                and bundle.checker_config_json.get("eps") is not None
                            ):
                                checker_obj["eps"] = bundle.checker_config_json["eps"]
                            item_obj["checker"] = checker_obj
                            if isinstance(manifest.get("subtasks"), list) and manifest["subtasks"]:
                                item_obj["subtasks"] = manifest["subtasks"]

                            for case_entry in manifest.get("cases") or []:
                                if not isinstance(case_entry, dict):
                                    continue
                                for field_name in ("input_file", "output_file"):
                                    rel_case_file = case_entry.get(field_name)
                                    if not isinstance(rel_case_file, str) or not rel_case_file:
                                        continue
                                    src_path = (bundle_dir / rel_case_file).resolve()
                                    if bundle_dir not in src_path.parents or not src_path.is_file():
                                        continue
                                    vol_tc_path = f"testcases/{ext_id}/{rel_case_file}"
                                    if vol_tc_path not in planned_files:
                                        try:
                                            planned_files[vol_tc_path] = (src_path, src_path.stat().st_size)
                                        except OSError:
                                            continue

                            if bundle.checker_type == "custom_spj":
                                for cand in (
                                    bundle_dir / "spj" / "checker.cpp",
                                    bundle_dir / "spj.cpp",
                                ):
                                    resolved_spj = cand.resolve()
                                    if bundle_dir in resolved_spj.parents and resolved_spj.is_file():
                                        vol_spj_path = f"testcases/{ext_id}/spj/checker.cpp"
                                        if vol_spj_path not in planned_files:
                                            try:
                                                planned_files[vol_spj_path] = (
                                                    resolved_spj,
                                                    resolved_spj.stat().st_size,
                                                )
                                            except OSError:
                                                pass
                                        break

                files_list = [(rel_p, src_p, fsize) for rel_p, (src_p, fsize) in planned_files.items()]
                item_json_bytes = len(
                    json.dumps(item_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                added_files_count = len(files_list)
                added_files_bytes = sum(fsize for _, _, fsize in files_list)
                single_problem_uncompressed = item_json_bytes + added_files_bytes

                if _VOLUME_JSON_OVERHEAD + item_json_bytes > max_volume_json_bytes:
                    raise ValueError(
                        f"Problem {problem.problem_code!r} JSON ({_VOLUME_JSON_OVERHEAD + item_json_bytes} bytes) "
                        f"exceeds Importer v1 limit ({max_volume_json_bytes} bytes)"
                    )
                if 1 + added_files_count > max_volume_files:
                    raise ValueError(
                        f"Problem {problem.problem_code!r} file count ({1 + added_files_count}) exceeds "
                        f"Importer v1 limit ({max_volume_files})"
                    )
                if _VOLUME_JSON_OVERHEAD + single_problem_uncompressed > max_volume_uncompressed_bytes:
                    raise ValueError(
                        f"Problem {problem.problem_code!r} uncompressed size "
                        f"({_VOLUME_JSON_OVERHEAD + single_problem_uncompressed} bytes) "
                        f"exceeds Importer v1 limit ({max_volume_uncompressed_bytes} bytes)"
                    )

                if current_vol is None:
                    current_vol = _open_new_volume()
                elif len(current_vol.items) > 0:
                    next_json_bytes = current_vol.json_bytes + item_json_bytes + 1
                    next_uncompressed = current_vol.uncompressed_bytes + single_problem_uncompressed + 1
                    next_file_count = current_vol.file_count + added_files_count
                    zip_metadata_overhead = next_file_count * 256 + 1024
                    projected_archive_bytes = (
                        current_vol.current_compressed_bytes()
                        + next_json_bytes
                        + added_files_bytes
                        + zip_metadata_overhead
                    )
                    if (
                        len(current_vol.items) + 1 > max_problems_per_volume
                        or next_file_count > max_volume_files
                        or next_json_bytes > max_volume_json_bytes
                        or next_uncompressed > max_volume_uncompressed_bytes
                        or projected_archive_bytes > max_volume_archive_bytes
                    ):
                        volumes.append(
                            current_vol.finish(
                                max_files=max_volume_files,
                                max_json_bytes=max_volume_json_bytes,
                                max_uncompressed_bytes=max_volume_uncompressed_bytes,
                                max_archive_bytes=max_volume_archive_bytes,
                            )
                        )
                        current_vol = _open_new_volume()

                current_vol.add_problem(
                    item_obj=item_obj,
                    item_json_bytes=item_json_bytes,
                    ext_id=ext_id,
                    files_to_copy=files_list,
                )
                total_problems += 1

                for stmt in problem.statements:
                    _safe_expunge(db, stmt)
                for link in problem.tag_links:
                    _safe_expunge(db, link)
                _safe_expunge(db, problem)

            for asset in attached_assets:
                _safe_expunge(db, asset)

        if current_vol is not None:
            volumes.append(
                current_vol.finish(
                    max_files=max_volume_files,
                    max_json_bytes=max_volume_json_bytes,
                    max_uncompressed_bytes=max_volume_uncompressed_bytes,
                    max_archive_bytes=max_volume_archive_bytes,
                )
            )
            current_vol = None
    except Exception:
        if current_vol is not None:
            current_vol.close_abort()
        raise

    return total_problems, volumes


def _iter_attendance_sessions(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(AttendanceSession)
                .where(AttendanceSession.org_id == org_id, AttendanceSession.id > last_id)
                .order_by(AttendanceSession.id.asc())
                .limit(_DB_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for s in rows:
            last_id = s.id
            yield {
                "id": s.id,
                "org_id": s.org_id,
                "class_id": s.class_id,
                "title": s.title,
                "status": s.status,
                "opens_at": _iso_utc(s.opens_at),
                "late_until": _iso_utc(s.late_until),
                "closes_at": _iso_utc(s.closes_at),
                "closed_at": _iso_utc(s.closed_at),
                "created_by": s.created_by,
                "created_at": _iso_utc(s.created_at),
                "updated_at": _iso_utc(s.updated_at),
            }
            _safe_expunge(db, s)


def _iter_attendance_records(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(AttendanceRecord)
                .where(AttendanceRecord.org_id == org_id, AttendanceRecord.id > last_id)
                .order_by(AttendanceRecord.id.asc())
                .limit(_DB_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for r in rows:
            last_id = r.id
            yield {
                "id": r.id,
                "session_id": r.session_id,
                "org_id": r.org_id,
                "student_id": r.student_id,
                "status": r.status,
                "checked_in_at": _iso_utc(r.checked_in_at),
                "note": r.note,
                "updated_by": r.updated_by,
                "created_at": _iso_utc(r.created_at),
                "updated_at": _iso_utc(r.updated_at),
            }
            _safe_expunge(db, r)


def _iter_attendance_audits(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(AttendanceAuditLog)
                .where(AttendanceAuditLog.org_id == org_id, AttendanceAuditLog.id > last_id)
                .order_by(AttendanceAuditLog.id.asc())
                .limit(_DB_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for a in rows:
            last_id = a.id
            yield {
                "id": a.id,
                "org_id": a.org_id,
                "session_id": a.session_id,
                "record_id": a.record_id,
                "student_id": a.student_id,
                "from_status": a.from_status,
                "to_status": a.to_status,
                "actor_user_id": a.actor_user_id,
                "note": a.note,
                "created_at": _iso_utc(a.created_at),
            }
            _safe_expunge(db, a)


def _iter_submissions(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(Submission)
                .where(Submission.org_id == org_id, Submission.id > last_id)
                .options(
                    selectinload(Submission.detail),
                    selectinload(Submission.user),
                    selectinload(Submission.problem),
                )
                .order_by(Submission.id.asc())
                .limit(_DB_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for sub in rows:
            last_id = sub.id
            yield {
                "id": sub.id,
                "org_id": sub.org_id,
                "user_id": sub.user_id,
                "username": sub.user.username if sub.user is not None else None,
                "problem_id": sub.problem_id,
                "problem_code": sub.problem.problem_code if sub.problem is not None else None,
                "judge_job_id": sub.judge_job_id,
                "context_type": sub.context_type,
                "context_id": sub.context_id,
                "language": sub.language,
                "bundle_id": sub.bundle_id,
                "bundle_version": sub.bundle_version,
                "status": sub.status,
                "verdict": sub.verdict,
                "time_ms": sub.time_ms,
                "memory_kb": sub.memory_kb,
                "raw_score": sub.raw_score,
                "max_score": sub.max_score,
                "passed_cases": sub.passed_cases,
                "total_cases": sub.total_cases,
                "is_terminal": bool(sub.is_terminal),
                "created_at": _iso_utc(sub.created_at),
                "finished_at": _iso_utc(sub.finished_at),
                "source_code": sub.detail.source_code if sub.detail is not None else None,
                "compile_output": sub.detail.compile_output if sub.detail is not None else None,
                "case_results": sub.detail.case_results_json if sub.detail is not None else None,
                "error_message": sub.detail.error_message if sub.detail is not None else None,
            }
            _safe_expunge(db, sub.detail)
            _safe_expunge(db, sub)


def _iter_assignments(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(Assignment)
                .where(Assignment.org_id == org_id, Assignment.id > last_id)
                .options(
                    selectinload(Assignment.creator),
                    selectinload(Assignment.problem_links).selectinload(AssignmentProblem.problem),
                    selectinload(Assignment.targets).selectinload(AssignmentTarget.classroom),
                    selectinload(Assignment.targets).selectinload(AssignmentTarget.student),
                )
                .order_by(Assignment.id.asc())
                .limit(_CLASS_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for asgn in rows:
            last_id = asgn.id
            ordered_links = sorted(
                asgn.problem_links,
                key=lambda link: (int(link.sort_order), int(link.problem_id)),
            )
            class_targets = sorted(
                (
                    t
                    for t in asgn.targets
                    if t.target_type == "class" and t.class_id is not None
                ),
                key=lambda t: int(t.class_id or 0),
            )
            student_targets = sorted(
                (
                    t
                    for t in asgn.targets
                    if t.target_type == "student" and t.student_id is not None
                ),
                key=lambda t: int(t.student_id or 0),
            )
            yield {
                "id": asgn.id,
                "org_id": asgn.org_id,
                "title": asgn.title,
                "description": asgn.description,
                "created_by": asgn.created_by,
                "created_by_username": asgn.creator.username if asgn.creator is not None else None,
                "status": asgn.status,
                "published_at": _iso_utc(asgn.published_at),
                "due_at": _iso_utc(asgn.due_at),
                "hard_deadline": bool(asgn.hard_deadline),
                "created_at": _iso_utc(asgn.created_at),
                "updated_at": _iso_utc(asgn.updated_at),
                "problems": [
                    {
                        "problem_id": link.problem_id,
                        "problem_code": (
                            link.problem.problem_code if link.problem is not None else None
                        ),
                        "sort_order": int(link.sort_order),
                    }
                    for link in ordered_links
                ],
                "targets": {
                    "classes": [
                        {
                            "class_id": t.class_id,
                            "class_name": t.classroom.name if t.classroom is not None else None,
                        }
                        for t in class_targets
                    ],
                    "students": [
                        {
                            "student_id": t.student_id,
                            "username": t.student.username if t.student is not None else None,
                            "display_name": (
                                t.student.display_name if t.student is not None else None
                            ),
                        }
                        for t in student_targets
                    ],
                },
            }
            for link in asgn.problem_links:
                _safe_expunge(db, link)
            for t in asgn.targets:
                _safe_expunge(db, t)
            _safe_expunge(db, asgn)


def _iter_contests(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    last_id = 0
    while True:
        rows = (
            db.execute(
                select(Contest)
                .where(Contest.org_id == org_id, Contest.id > last_id)
                .options(
                    selectinload(Contest.creator),
                    selectinload(Contest.target_classes).selectinload(
                        ContestTargetClass.classroom
                    ),
                    selectinload(Contest.problem_links).selectinload(ContestProblem.problem),
                    selectinload(Contest.participants).selectinload(ContestParticipant.user),
                )
                .order_by(Contest.id.asc())
                .limit(_CLASS_PAGE_SIZE)
            )
            .scalars()
            .all()
        )
        if not rows:
            break
        for contest in rows:
            last_id = contest.id
            ordered_classes = sorted(
                contest.target_classes,
                key=lambda item: int(item.class_id),
            )
            ordered_problems = sorted(
                contest.problem_links,
                key=lambda item: (int(item.sort_order), int(item.id)),
            )
            finalized_participants = sorted(
                (p for p in contest.participants if bool(p.is_finalized)),
                key=lambda p: (
                    0 if p.final_rank is not None else 1,
                    int(p.final_rank) if p.final_rank is not None else 10**9,
                    int(p.user_id),
                ),
            )
            yield {
                "id": contest.id,
                "org_id": contest.org_id,
                "title": contest.title,
                "description": contest.description,
                "created_by": contest.created_by,
                "created_by_username": (
                    contest.creator.username if contest.creator is not None else None
                ),
                "scoring_mode": contest.scoring_mode,
                "enrollment_mode": contest.enrollment_mode,
                "has_access_code": bool(contest.access_code),
                "status": contest.status,
                "start_at": _iso_utc(contest.start_at),
                "end_at": _iso_utc(contest.end_at),
                "freeze_minutes_before_end": int(contest.freeze_minutes_before_end),
                "unfrozen_at": _iso_utc(contest.unfrozen_at),
                "upsolving_enabled": bool(contest.upsolving_enabled),
                "is_exam_mode": bool(contest.is_exam_mode),
                "hide_standings_from_students": bool(contest.hide_standings_from_students),
                "disclose_exam_rank_to_students": bool(contest.disclose_exam_rank_to_students),
                "lock_workspace_tree": bool(contest.lock_workspace_tree),
                "single_device_lock": bool(contest.single_device_lock),
                "announcements": list(contest.announcements_json or []),
                "standings_version": int(contest.standings_version),
                "finalized_at": _iso_utc(contest.finalized_at),
                "created_at": _iso_utc(contest.created_at),
                "updated_at": _iso_utc(contest.updated_at),
                "target_classes": [
                    {
                        "class_id": tc.class_id,
                        "class_name": tc.classroom.name if tc.classroom is not None else None,
                    }
                    for tc in ordered_classes
                ],
                "problems": [
                    {
                        "problem_id": cp.problem_id,
                        "problem_code": cp.problem.problem_code if cp.problem is not None else None,
                        "label": cp.label,
                        "sort_order": int(cp.sort_order),
                        "max_score": int(cp.max_score),
                        "wrong_penalty": int(cp.wrong_penalty),
                        "pinned_bundle_id": cp.pinned_bundle_id,
                        "pinned_bundle_version": cp.pinned_bundle_version,
                        "pinned_time_limit_ms": cp.pinned_time_limit_ms,
                        "pinned_memory_limit_kb": cp.pinned_memory_limit_kb,
                        "pinned_at": _iso_utc(cp.pinned_at),
                    }
                    for cp in ordered_problems
                ],
                "participants": [
                    {
                        "user_id": part.user_id,
                        "username": part.user.username if part.user is not None else None,
                        "display_name": part.user.display_name if part.user is not None else None,
                        "enrolled_via": part.enrolled_via,
                        "participation_status": part.participation_status,
                        "submission_count": int(part.submission_count),
                        "score": int(part.score),
                        "solved_count": int(part.solved_count),
                        "penalty": int(part.penalty),
                        "last_effective_at": _iso_utc(part.last_effective_at),
                        "final_rank": part.final_rank,
                        "total_participants": part.total_participants,
                        "final_score": part.final_score,
                        "is_finalized": bool(part.is_finalized),
                        "finalized_at": _iso_utc(part.finalized_at),
                        "joined_at": _iso_utc(part.joined_at),
                        "proctor_alert_count": len(parse_proctor_alerts(part.proctor_alerts_json)),
                    }
                    for part in finalized_participants
                ],
            }
            for tc in contest.target_classes:
                _safe_expunge(db, tc)
            for cp in contest.problem_links:
                _safe_expunge(db, cp)
            for part in contest.participants:
                _safe_expunge(db, part)
            _safe_expunge(db, contest)


def _export_rows(db: Session, query: Select) -> Iterator[dict[str, Any]]:
    for row in db.execute(query).mappings():
        yield {
            key: _iso_utc(value) if isinstance(value, dt.datetime) else value
            for key, value in row.items()
        }


def _org_pages(
    db: Session,
    query: Select,
    model: type[CodeTemplate | DiscussionThread | ModerationLog | LiveSession],
    org_id: int,
) -> Iterator[dict[int, dict[str, Any]]]:
    last_id = 0
    while True:
        batch = (
            query.where(model.org_id == org_id, model.id > last_id)
            .order_by(model.id)
            .limit(_DB_PAGE_SIZE)
        )
        page = {row["id"]: row for row in _export_rows(db, batch)}
        if not page:
            return
        yield page
        last_id = max(page)


def _iter_code_templates(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    template = CodeTemplate
    query = select(
        template.id, template.org_id, template.author_id, template.title, template.language,
        template.code, template.notes, template.free_tags_json.label("free_tags"),
        template.visibility, template.is_verified, template.verified_by, template.verified_at,
        template.current_revision_no, template.upvote_count, template.deleted_at,
        template.deleted_by, template.created_at, template.updated_at,
    )
    for page in _org_pages(db, query, template, org_id):
        for record in page.values():
            record["topic_tag_ids"] = []
            record["revisions"] = []
            record["comments"] = []
        link = CodeTemplateTopicTag
        for template_id, tag_id in db.execute(
            select(link.template_id, link.tag_id)
            .where(link.template_id.in_(page))
            .order_by(link.template_id, link.tag_id)
        ):
            page[template_id]["topic_tag_ids"].append(tag_id)
        revision = CodeTemplateRevision
        revisions = (
            select(
                revision.id, revision.template_id, revision.revision_no, revision.editor_id,
                revision.title, revision.language, revision.code, revision.notes,
                revision.change_note, revision.created_at,
            )
            .where(revision.org_id == org_id, revision.template_id.in_(page))
            .order_by(revision.template_id, revision.revision_no)
        )
        for row in _export_rows(db, revisions):
            page[row["template_id"]]["revisions"].append(row)
        comment = TemplateComment
        comments = (
            select(
                comment.id, comment.template_id, comment.author_id, comment.root_comment_id,
                comment.reply_to_user_id, comment.content, comment.upvote_count,
                comment.deleted_at, comment.deleted_by, comment.created_at, comment.updated_at,
            )
            .where(comment.org_id == org_id, comment.template_id.in_(page))
            .order_by(comment.template_id, comment.id)
        )
        for row in _export_rows(db, comments):
            page[row["template_id"]]["comments"].append(row)
        yield from page.values()


def _iter_discussions(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    thread = DiscussionThread
    query = select(
        thread.id, thread.org_id, thread.scope_type, thread.problem_id, thread.class_id,
        thread.category, thread.author_id, thread.title, thread.content, thread.is_pinned,
        thread.is_locked, thread.accepted_reply_id, thread.reply_count, thread.upvote_count,
        thread.last_activity_at, thread.deleted_at, thread.deleted_by, thread.created_at,
        thread.updated_at,
    )
    for page in _org_pages(db, query, thread, org_id):
        for record in page.values():
            record["replies"] = []
        reply = DiscussionReply
        replies = (
            select(
                reply.id, reply.thread_id, reply.author_id, reply.root_reply_id,
                reply.reply_to_user_id, reply.content, reply.upvote_count, reply.deleted_at,
                reply.deleted_by, reply.created_at, reply.updated_at,
            )
            .where(reply.org_id == org_id, reply.thread_id.in_(page))
            .order_by(reply.thread_id, reply.id)
        )
        for row in _export_rows(db, replies):
            page[row["thread_id"]]["replies"].append(row)
        yield from page.values()


def _iter_moderation_logs(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    log = ModerationLog
    query = select(
        log.id, log.org_id, log.actor_user_id, log.action, log.target_type, log.target_id,
        log.reason, log.created_at,
    )
    for page in _org_pages(db, query, log, org_id):
        yield from page.values()


def _iter_live_sessions(db: Session, org_id: int) -> Iterator[dict[str, Any]]:
    live = LiveSession
    query = select(
        live.id, live.public_id, live.org_id, live.class_id, live.started_by, live.ended_by,
        live.title, live.status, live.end_reason, live.resumed_from_snapshot_id, live.started_at,
        live.ended_at, live.created_at, live.updated_at,
    )
    for page in _org_pages(db, query, live, org_id):
        yield from page.values()


def build_org_export_zip_atomic(
    db: Session,
    *,
    org: Organization,
    public_id: str,
    exports_dir: str | Path,
    assets_dir: str | Path,
    testcases_dir: str | Path,
    max_problems_per_volume: int = MAX_IMPORT_BATCH_SIZE,
    max_volume_files: int = _DEFAULT_VOLUME_MAX_FILES,
    max_volume_json_bytes: int = _DEFAULT_VOLUME_MAX_JSON_BYTES,
    max_volume_uncompressed_bytes: int = _DEFAULT_VOLUME_MAX_UNCOMPRESSED_BYTES,
    max_volume_archive_bytes: int = _DEFAULT_VOLUME_MAX_ARCHIVE_BYTES,
) -> BuiltOrgExportArchive:
    exports_root = Path(exports_dir)
    exports_root.mkdir(parents=True, exist_ok=True)

    file_rel_path = f"{public_id}.zip"
    final_path = resolve_export_zip_path(exports_root, file_rel_path)

    org_id = org.id
    org_slug = org.slug
    org_name = org.name
    org_status = org.status
    org_payload = {
        "id": org_id,
        "name": org_name,
        "slug": org_slug,
        "timezone": org.timezone,
        "status": org_status,
        "max_students": org.max_students,
        "max_teachers": org.max_teachers,
        "max_classes": org.max_classes,
        "max_storage_bytes": org.max_storage_bytes,
        "max_concurrent_submissions": org.max_concurrent_submissions,
        "max_low_inflight": org.max_low_inflight,
        "storage_used_bytes": int(org.storage_used_bytes),
        "created_at": _iso_utc(org.created_at),
        "updated_at": _iso_utc(org.updated_at),
    }

    tmp_path = exports_root / f".tmp-{public_id}-{secrets.token_hex(6)}.zip"
    volume_tmp_paths: list[Path] = []
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            writer = _StreamingZipWriter(zf)
            writer.write_bytes("organization.json", _json_bytes(org_payload))

            class_count = _write_classes_json_streaming(db, writer, org_id)

            user_count = writer.write_json_array("users.json", _iter_users(db, org_id))
            session_count = writer.write_json_array(
                "attendance/sessions.json", _iter_attendance_sessions(db, org_id)
            )
            record_count = writer.write_json_array(
                "attendance/records.json", _iter_attendance_records(db, org_id)
            )
            writer.write_json_array(
                "attendance/audit_logs.json", _iter_attendance_audits(db, org_id)
            )
            submission_count = writer.write_json_array(
                "submissions/submissions.json", _iter_submissions(db, org_id)
            )
            assignment_count = writer.write_json_array(
                "assignments.json", _iter_assignments(db, org_id)
            )
            contest_count = writer.write_json_array(
                "contests.json", _iter_contests(db, org_id)
            )

            phase3_counts = {
                name: writer.write_json_array(f"{name}.json", records)
                for name, records in (
                    ("code_templates", _iter_code_templates(db, org_id)),
                    ("discussions", _iter_discussions(db, org_id)),
                    ("moderation_logs", _iter_moderation_logs(db, org_id)),
                    ("live_sessions", _iter_live_sessions(db, org_id)),
                )
            }

            outer_bytes_before_problems = writer.current_compressed_bytes()
            problem_count, built_volumes = _build_problem_volumes(
                db,
                org_id=org_id,
                public_id=public_id,
                exports_root=exports_root,
                assets_dir=assets_dir,
                testcases_dir=testcases_dir,
                max_problems_per_volume=max_problems_per_volume,
                max_volume_files=max_volume_files,
                max_volume_json_bytes=max_volume_json_bytes,
                max_volume_uncompressed_bytes=max_volume_uncompressed_bytes,
                max_volume_archive_bytes=max_volume_archive_bytes,
                temp_paths=volume_tmp_paths,
            )

            problem_import_volumes: list[str] = []
            if not built_volumes:
                writer.write_bytes(
                    "problems/problems.json",
                    _json_bytes({"schema_version": "1.0", "problems": []}),
                )
            elif len(built_volumes) == 1:
                only_vol = built_volumes[0]
                with zipfile.ZipFile(only_vol.path, "r") as vzf:
                    for info in vzf.infolist():
                        if info.is_dir():
                            continue
                        with vzf.open(info, "r") as src:
                            writer.write_stream(f"problems/{info.filename}", src)
                if outer_bytes_before_problems + only_vol.size_bytes > max_volume_archive_bytes:
                    vol_rel = "problems/volumes/problems_part_001.zip"
                    writer.write_file(vol_rel, only_vol.path, compress_type=zipfile.ZIP_STORED)
                    problem_import_volumes.append(vol_rel)
                else:
                    problem_import_volumes.append("problems/")
            else:
                index_entries: list[dict[str, Any]] = []
                for idx, vol in enumerate(built_volumes, start=1):
                    vol_rel = f"problems/volumes/problems_part_{idx:03d}.zip"
                    writer.write_file(vol_rel, vol.path, compress_type=zipfile.ZIP_STORED)
                    problem_import_volumes.append(vol_rel)
                    index_entries.append(
                        {
                            "path": vol_rel,
                            "problem_count": vol.problem_count,
                            "size_bytes": vol.size_bytes,
                            "sha256": vol.sha256,
                            "external_ids": list(vol.external_ids),
                        }
                    )
                writer.write_bytes(
                    "problems/index.json",
                    _json_bytes(
                        {
                            "schema_version": "1.0",
                            "total_problems": problem_count,
                            "volumes": index_entries,
                        }
                    ),
                )

            counts = {
                "classes": class_count,
                "users": user_count,
                "problems": problem_count,
                "attendance_sessions": session_count,
                "attendance_records": record_count,
                "submissions": submission_count,
                "assignments": assignment_count,
                "contests": contest_count,
                **phase3_counts,
            }
            manifest_payload = {
                "schema_version": "1.0",
                "export_public_id": public_id,
                "org_id": org_id,
                "org_slug": org_slug,
                "org_name": org_name,
                "org_status": org_status,
                "exported_at": _iso_utc(dt.datetime.now(dt.timezone.utc)),
                "assignments_count": assignment_count,
                "contests_count": contest_count,
                "counts": counts,
                "problem_import_volumes": problem_import_volumes,
                "files": writer.manifest_files,
            }
            zf.writestr("manifest.json", _json_bytes(manifest_payload))

        with open(tmp_path, "rb") as fh:
            os.fsync(fh.fileno())
            hasher = hashlib.sha256()
            size_bytes = 0
            while True:
                chunk = fh.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                size_bytes += len(chunk)
                hasher.update(chunk)
        os.replace(tmp_path, final_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        for vol_tmp in volume_tmp_paths:
            try:
                vol_tmp.unlink(missing_ok=True)
            except OSError:
                pass

    return BuiltOrgExportArchive(
        file_rel_path=file_rel_path,
        size_bytes=size_bytes,
        sha256=hasher.hexdigest(),
        counts=counts,
    )
