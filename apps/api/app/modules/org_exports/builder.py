from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.attendance import AttendanceAuditLog, AttendanceRecord, AttendanceSession
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.org_user import Organization, User
from app.models.problem import (
    MediaAsset,
    Problem,
    ProblemTopicTag,
)
from app.models.submission import Submission
from app.modules.importer.service import ALLOWED_STATEMENT_LANGUAGES
from app.modules.problems.asset_storage import AssetStorage

_ASSET_URL_RE = re.compile(r"/api/v1/assets/([0-9a-fA-F-]{36})")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip$")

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


def _iso_utc(value: dt.datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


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


def _build_classes_payload(db: Session, org_id: int) -> list[dict[str, Any]]:
    classrooms = (
        db.execute(
            select(Classroom)
            .where(Classroom.org_id == org_id)
            .order_by(Classroom.id.asc())
        )
        .scalars()
        .all()
    )
    if not classrooms:
        return []

    class_ids = [cls.id for cls in classrooms]
    teachers_by_class: dict[int, list[dict[str, Any]]] = {cid: [] for cid in class_ids}
    students_by_class: dict[int, list[dict[str, Any]]] = {cid: [] for cid in class_ids}

    for link, teacher in db.execute(
        select(ClassTeacher, User)
        .join(User, User.id == ClassTeacher.teacher_id)
        .where(ClassTeacher.class_id.in_(class_ids))
        .order_by(ClassTeacher.class_id.asc(), User.id.asc())
    ).all():
        teachers_by_class[link.class_id].append(
            {
                "user_id": teacher.id,
                "username": teacher.username,
                "display_name": teacher.display_name,
                "role": teacher.role,
                "is_lead": bool(link.is_lead),
                "assigned_at": _iso_utc(link.assigned_at),
            }
        )

    for link, student in db.execute(
        select(ClassStudent, User)
        .join(User, User.id == ClassStudent.student_id)
        .where(ClassStudent.class_id.in_(class_ids))
        .order_by(ClassStudent.class_id.asc(), User.id.asc())
    ).all():
        students_by_class[link.class_id].append(
            {
                "user_id": student.id,
                "username": student.username,
                "display_name": student.display_name,
                "enrolled_at": _iso_utc(link.enrolled_at),
            }
        )

    return [
        {
            "id": cls.id,
            "org_id": cls.org_id,
            "name": cls.name,
            "status": cls.status,
            "created_at": _iso_utc(cls.created_at),
            "updated_at": _iso_utc(cls.updated_at),
            "teachers": teachers_by_class.get(cls.id, []),
            "students": students_by_class.get(cls.id, []),
        }
        for cls in classrooms
    ]


def _build_problems_entries(
    db: Session,
    *,
    org_id: int,
    assets_dir: str | Path,
    testcases_dir: str | Path,
) -> tuple[list[tuple[str, bytes]], int]:
    problems = (
        db.execute(
            select(Problem)
            .where(Problem.origin_org_id == org_id)
            .options(
                selectinload(Problem.statements),
                selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
                selectinload(Problem.active_test_bundle),
            )
            .order_by(Problem.id.asc())
        )
        .scalars()
        .all()
    )
    if not problems:
        empty_json = _json_bytes({"schema_version": "1.0", "problems": []})
        return [("problems/problems.json", empty_json)], 0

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
    asset_storage = AssetStorage(assets_dir)
    tc_root = Path(testcases_dir).resolve()

    used_ext_ids: set[str] = set()
    export_items: list[dict[str, Any]] = []
    extra_files: list[tuple[str, bytes]] = []
    added_paths: set[str] = set()

    for problem in problems:
        ext_id = _choose_export_external_id(problem, used_ext_ids)
        source_platform = problem.source_platform or "local"

        def _rewrite_md(md_text: str) -> str:
            def _sub(match: re.Match[str]) -> str:
                pid = match.group(1).lower()
                asset = assets_by_public_id.get(pid)
                if asset is None:
                    return match.group(0)
                ext = _MIME_TO_EXT.get(asset.mime_type) or Path(asset.storage_rel_path).suffix or ".bin"
                rel_asset_name = f"{pid}{ext}"
                zip_asset_path = f"problems/assets/{ext_id}/{rel_asset_name}"
                if zip_asset_path not in added_paths:
                    raw = asset_storage.read_bytes(asset.storage_rel_path)
                    if raw is None:
                        return match.group(0)
                    extra_files.append((zip_asset_path, raw))
                    added_paths.add(zip_asset_path)
                return f"assets/{ext_id}/{rel_asset_name}"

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
                            zip_tc_path = f"problems/testcases/{ext_id}/{rel_case_file}"
                            if zip_tc_path not in added_paths:
                                extra_files.append((zip_tc_path, src_path.read_bytes()))
                                added_paths.add(zip_tc_path)

                    if bundle.checker_type == "custom_spj":
                        spj_candidates = (
                            bundle_dir / "spj" / "checker.cpp",
                            bundle_dir / "spj.cpp",
                        )
                        for cand in spj_candidates:
                            resolved_spj = cand.resolve()
                            if bundle_dir in resolved_spj.parents and resolved_spj.is_file():
                                zip_spj_path = f"problems/testcases/{ext_id}/spj/checker.cpp"
                                if zip_spj_path not in added_paths:
                                    extra_files.append((zip_spj_path, resolved_spj.read_bytes()))
                                    added_paths.add(zip_spj_path)
                                break

        export_items.append(item_obj)

    entries: list[tuple[str, bytes]] = [
        (
            "problems/problems.json",
            _json_bytes({"schema_version": "1.0", "problems": export_items}),
        )
    ]
    entries.extend(extra_files)
    return entries, len(export_items)


def _build_attendance_entries(db: Session, org_id: int) -> tuple[list[tuple[str, bytes]], int, int]:
    sessions = (
        db.execute(
            select(AttendanceSession)
            .where(AttendanceSession.org_id == org_id)
            .order_by(AttendanceSession.id.asc())
        )
        .scalars()
        .all()
    )
    records = (
        db.execute(
            select(AttendanceRecord)
            .where(AttendanceRecord.org_id == org_id)
            .order_by(AttendanceRecord.id.asc())
        )
        .scalars()
        .all()
    )
    session_ids = [s.id for s in sessions]
    audit_rows: list[AttendanceAuditLog] = []
    if session_ids:
        audit_rows = (
            db.execute(
                select(AttendanceAuditLog)
                .where(AttendanceAuditLog.session_id.in_(session_ids))
                .order_by(AttendanceAuditLog.id.asc())
            )
            .scalars()
            .all()
        )

    sessions_payload = [
        {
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
        for s in sessions
    ]
    records_payload = [
        {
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
        for r in records
    ]
    audits_payload = [
        {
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
        for a in audit_rows
    ]
    return (
        [
            ("attendance/sessions.json", _json_bytes(sessions_payload)),
            ("attendance/records.json", _json_bytes(records_payload)),
            ("attendance/audit_logs.json", _json_bytes(audits_payload)),
        ],
        len(sessions_payload),
        len(records_payload),
    )


def _build_submissions_entries(db: Session, org_id: int) -> tuple[list[tuple[str, bytes]], int]:
    rows = (
        db.execute(
            select(Submission)
            .where(Submission.org_id == org_id)
            .options(
                selectinload(Submission.detail),
                selectinload(Submission.user),
                selectinload(Submission.problem),
            )
            .order_by(Submission.id.asc())
        )
        .scalars()
        .all()
    )
    payload = [
        {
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
        for sub in rows
    ]
    return [("submissions/submissions.json", _json_bytes(payload))], len(payload)


def build_org_export_zip_atomic(
    db: Session,
    *,
    org: Organization,
    public_id: str,
    exports_dir: str | Path,
    assets_dir: str | Path,
    testcases_dir: str | Path,
) -> BuiltOrgExportArchive:
    exports_root = Path(exports_dir)
    exports_root.mkdir(parents=True, exist_ok=True)

    file_rel_path = f"{public_id}.zip"
    final_path = resolve_export_zip_path(exports_root, file_rel_path)

    org_payload = {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "timezone": org.timezone,
        "status": org.status,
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

    users = (
        db.execute(
            select(User).where(User.org_id == org.id).order_by(User.id.asc())
        )
        .scalars()
        .all()
    )
    users_payload = [serialize_export_user(u) for u in users]
    classes_payload = _build_classes_payload(db, org.id)
    problem_entries, problem_count = _build_problems_entries(
        db,
        org_id=org.id,
        assets_dir=assets_dir,
        testcases_dir=testcases_dir,
    )
    attendance_entries, session_count, record_count = _build_attendance_entries(db, org.id)
    submission_entries, submission_count = _build_submissions_entries(db, org.id)

    all_entries: list[tuple[str, bytes]] = [
        ("organization.json", _json_bytes(org_payload)),
        ("classes.json", _json_bytes(classes_payload)),
        ("users.json", _json_bytes(users_payload)),
        *problem_entries,
        *attendance_entries,
        *submission_entries,
    ]

    counts = {
        "classes": len(classes_payload),
        "users": len(users_payload),
        "problems": problem_count,
        "attendance_sessions": session_count,
        "attendance_records": record_count,
        "submissions": submission_count,
    }

    manifest_files = [
        {
            "path": rel_path,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        for rel_path, data in all_entries
    ]
    manifest_payload = {
        "schema_version": "1.0",
        "export_public_id": public_id,
        "org_id": org.id,
        "org_slug": org.slug,
        "org_name": org.name,
        "org_status": org.status,
        "exported_at": _iso_utc(dt.datetime.now(dt.timezone.utc)),
        "counts": counts,
        "files": manifest_files,
    }

    tmp_path = exports_root / f".tmp-{public_id}-{secrets.token_hex(6)}.zip"
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", _json_bytes(manifest_payload))
            for rel_path, data in all_entries:
                zf.writestr(rel_path, data)
        with open(tmp_path, "rb") as fh:
            os.fsync(fh.fileno())
            hasher = hashlib.sha256()
            size_bytes = 0
            while True:
                chunk = fh.read(64 * 1024)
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

    return BuiltOrgExportArchive(
        file_rel_path=file_rel_path,
        size_bytes=size_bytes,
        sha256=hasher.hexdigest(),
        counts=counts,
    )
