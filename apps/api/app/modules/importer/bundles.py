from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

import datetime as dt

from app.core.clock import normalize_utc_naive
from app.models.contest import Contest, ContestProblem
from app.models.org_user import Organization, utc_now
from app.models.problem import Problem, TestBundle
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.importer.schemas import (
    CheckerMode,
    TestBundleCaseInfo,
    TestBundleDetailResponse,
    TestBundleListResponse,
    TestBundleSubtaskInfo,
)
from app.modules.importer.zip_safety import (
    ZipEntry,
    ZipLimits,
    ZipSafetyError,
    extract_zip_entries_safely,
    strip_single_wrapper_dir,
)
from app.modules.problems.schemas import TestBundleProvenance
from app.modules.problems.service import (
    assert_problem_editable_or_404,
    test_bundle_to_summary,
)

MAX_BUNDLE_FILE_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_BUNDLE_CASES = 500
MAX_SPJ_BYTES = 1 * 1024 * 1024
ALLOWED_CHECKER_MODES: frozenset[str] = frozenset(
    {"standard", "float_tolerance", "custom_spj"}
)
_BUNDLE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")

BUNDLE_ZIP_LIMITS = ZipLimits(
    max_archive_bytes=MAX_BUNDLE_TOTAL_BYTES,
    max_file_bytes=MAX_BUNDLE_FILE_BYTES,
    max_total_uncompressed_bytes=MAX_BUNDLE_TOTAL_BYTES,
    max_files=MAX_BUNDLE_CASES * 2 + 16,
)


class BundleValidationError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class CheckerConfig:
    mode: CheckerMode
    eps: float | None = None
    spj_source: str | None = None

    def to_manifest_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode}
        if self.mode == "float_tolerance" and self.eps is not None:
            out["eps"] = self.eps
        if self.mode == "custom_spj":
            out["spj_source"] = self.spj_source or "spj/checker.cpp"
        return out

    def to_db_config(self) -> dict[str, Any] | None:
        if self.mode == "float_tolerance" and self.eps is not None:
            return {"eps": self.eps}
        if self.mode == "custom_spj":
            return {"spj_source": self.spj_source or "spj/checker.cpp"}
        return None


@dataclass(frozen=True)
class SubtaskSpec:
    subtask_id: str
    max_score: float
    case_ids: tuple[str, ...]


@dataclass(frozen=True)
class TestCasePair:
    case_id: str
    input_bytes: bytes
    output_bytes: bytes
    subtask_id: str | None = None


@dataclass(frozen=True)
class ValidatedBundleSpec:
    cases: tuple[TestCasePair, ...]
    checker: CheckerConfig
    subtasks: tuple[SubtaskSpec, ...]
    spj_bytes: bytes | None
    total_size_bytes: int


@dataclass(frozen=True)
class MaterializedBundle:
    bundle_id: str
    version: int
    storage_path: str
    final_dir: Path
    manifest_sha256: str
    manifest: dict[str, Any]
    testcase_count: int
    total_size_bytes: int


def natural_sort_key(value: str) -> tuple[tuple[int, int | str], ...]:
    parts: list[tuple[int, int | str]] = []
    for token in _NATURAL_SPLIT_RE.split(value):
        if not token:
            continue
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.lower()))
    return tuple(parts)


def validate_bundle_segment(field: str, raw: str) -> str:
    seg = raw.strip()
    if not seg or seg in (".", ".."):
        raise BundleValidationError("INVALID_TEST_BUNDLE", f"{field} must not be empty or dot segment")
    if "\x00" in seg or "/" in seg or "\\" in seg or not _BUNDLE_SEGMENT_RE.match(seg):
        raise BundleValidationError(
            "INVALID_TEST_BUNDLE",
            f"{field} contains invalid characters: {raw!r}",
        )
    return seg


def parse_checker_config(
    mode: str,
    *,
    eps: float | int | str | None = None,
    spj_bytes: bytes | None = None,
) -> CheckerConfig:
    normalized = (mode or "standard").strip().lower()
    if normalized not in ALLOWED_CHECKER_MODES:
        raise BundleValidationError(
            "INVALID_CHECKER_CONFIG",
            f"Unsupported checker mode: {mode!r} (expected standard, float_tolerance, or custom_spj)",
        )

    if normalized == "standard":
        return CheckerConfig(mode="standard")

    if normalized == "float_tolerance":
        if eps is None or (isinstance(eps, str) and not eps.strip()):
            raise BundleValidationError(
                "INVALID_CHECKER_CONFIG",
                "float_tolerance checker requires finite eps > 0",
            )
        if isinstance(eps, bool):
            raise BundleValidationError(
                "INVALID_CHECKER_CONFIG",
                "float_tolerance eps must be a positive number",
            )
        try:
            parsed_eps = float(eps)
        except (TypeError, ValueError) as exc:
            raise BundleValidationError(
                "INVALID_CHECKER_CONFIG",
                f"Invalid float_tolerance eps: {eps!r}",
            ) from exc
        if not math.isfinite(parsed_eps) or parsed_eps <= 0.0:
            raise BundleValidationError(
                "INVALID_CHECKER_CONFIG",
                "float_tolerance eps must be finite and > 0",
            )
        return CheckerConfig(mode="float_tolerance", eps=parsed_eps)

    if spj_bytes is None or not spj_bytes.strip():
        raise BundleValidationError(
            "INVALID_CHECKER_CONFIG",
            "custom_spj checker requires non-empty spj/checker.cpp source",
        )
    if len(spj_bytes) > MAX_SPJ_BYTES:
        raise BundleValidationError(
            "INVALID_CHECKER_CONFIG",
            f"spj/checker.cpp exceeds maximum size of {MAX_SPJ_BYTES} bytes",
            status_code=413,
        )
    try:
        spj_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleValidationError(
            "INVALID_CHECKER_CONFIG",
            "spj/checker.cpp must be valid UTF-8 text",
        ) from exc
    return CheckerConfig(mode="custom_spj", spj_source="spj/checker.cpp")


def parse_subtasks_raw(raw: Any) -> list[SubtaskSpec]:
    if raw is None:
        return []
    if isinstance(raw, str):
        trimmed = raw.strip()
        if not trimmed:
            return []
        try:
            parsed = json.loads(trimmed)
        except ValueError as exc:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"subtasks must be valid JSON: {exc}",
            ) from exc
    else:
        parsed = raw

    if not isinstance(parsed, list):
        raise BundleValidationError("INVALID_SUBTASKS", "subtasks must be a JSON array")
    if not parsed:
        return []

    subtasks: list[SubtaskSpec] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(parsed):
        if not isinstance(item, Mapping):
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask at index {idx} must be an object",
            )
        raw_id = item.get("subtask_id", item.get("id"))
        if not isinstance(raw_id, str):
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask at index {idx} missing string subtask_id",
            )
        subtask_id = validate_bundle_segment("subtask_id", raw_id)
        if subtask_id in seen_ids:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Duplicate subtask_id: {subtask_id!r}",
            )
        seen_ids.add(subtask_id)

        raw_score = item.get("max_score", item.get("points"))
        if raw_score is None or isinstance(raw_score, bool):
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask {subtask_id!r} requires numeric max_score > 0",
            )
        try:
            score = float(raw_score)
        except (TypeError, ValueError) as exc:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask {subtask_id!r} has invalid max_score: {raw_score!r}",
            ) from exc
        if not math.isfinite(score) or score <= 0:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask {subtask_id!r} max_score must be finite and > 0",
            )

        raw_cases = item.get("cases", item.get("case_ids"))
        if not isinstance(raw_cases, list) or len(raw_cases) == 0:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"Subtask {subtask_id!r} must declare at least one case ID",
            )
        case_ids: list[str] = []
        seen_in_subtask: set[str] = set()
        for raw_cid in raw_cases:
            if not isinstance(raw_cid, (str, int)) or isinstance(raw_cid, bool):
                raise BundleValidationError(
                    "INVALID_SUBTASKS",
                    f"Subtask {subtask_id!r} contains invalid case ID: {raw_cid!r}",
                )
            cid = validate_bundle_segment("case_id", str(raw_cid))
            if cid in seen_in_subtask:
                raise BundleValidationError(
                    "INVALID_SUBTASKS",
                    f"Subtask {subtask_id!r} lists duplicate case_id {cid!r}",
                )
            seen_in_subtask.add(cid)
            case_ids.append(cid)

        subtasks.append(
            SubtaskSpec(
                subtask_id=subtask_id,
                max_score=score,
                case_ids=tuple(case_ids),
            )
        )

    total_score = sum(st.max_score for st in subtasks)
    if not math.isfinite(total_score) or abs(total_score - 100.0) > 1e-6:
        raise BundleValidationError(
            "INVALID_SUBTASKS",
            f"OI subtask points must sum to 100 (got {total_score:g})",
        )
    return subtasks


def _parse_bundle_config_overlay(raw_bytes: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BundleValidationError(
            "INVALID_TEST_BUNDLE",
            f"Invalid bundle config JSON: {exc}",
        ) from exc
    if not isinstance(parsed, dict):
        raise BundleValidationError("INVALID_TEST_BUNDLE", "Bundle config JSON must be an object")
    return parsed


def build_validated_bundle_spec(
    entries: Sequence[ZipEntry],
    *,
    checker_mode: str | None = None,
    checker_eps: float | int | str | None = None,
    subtasks_raw: Any = None,
    spj_bytes: bytes | None = None,
) -> ValidatedBundleSpec:
    normalized_entries = strip_single_wrapper_dir(
        entries,
        keep_top_dirs=frozenset({"cases", "spj"}),
    )

    inputs: dict[str, bytes] = {}
    outputs: dict[str, bytes] = {}
    discovered_spj: bytes | None = None
    discovered_config: dict[str, Any] | None = None
    total_bytes = 0

    for entry in normalized_entries:
        rel = entry.rel_path
        data = entry.data

        if len(data) > MAX_BUNDLE_FILE_BYTES:
            raise BundleValidationError(
                "BUNDLE_FILE_TOO_LARGE",
                f"File {rel!r} exceeds maximum allowed size of {MAX_BUNDLE_FILE_BYTES} bytes",
                status_code=413,
            )
        total_bytes += len(data)
        if total_bytes > MAX_BUNDLE_TOTAL_BYTES:
            raise BundleValidationError(
                "BUNDLE_TOO_LARGE",
                f"Total test bundle size exceeds maximum allowed size of {MAX_BUNDLE_TOTAL_BYTES} bytes",
                status_code=413,
            )

        if rel in ("spj/checker.cpp", "checker.cpp"):
            if discovered_spj is not None:
                raise BundleValidationError(
                    "INVALID_TEST_BUNDLE",
                    "Duplicate SPJ checker.cpp found in bundle",
                )
            discovered_spj = data
            continue

        if rel in ("config.json", "checker.json"):
            discovered_config = _parse_bundle_config_overlay(data)
            continue

        if "/" in rel:
            prefix, rest = rel.split("/", 1)
            if prefix != "cases" or "/" in rest:
                raise BundleValidationError(
                    "INVALID_TEST_BUNDLE",
                    f"Unexpected nested file in test bundle: {rel!r}",
                )
            filename = rest
        else:
            filename = rel

        if filename.endswith(".in"):
            stem = validate_bundle_segment("case_id", filename[:-3])
            if stem in inputs:
                raise BundleValidationError(
                    "INVALID_TEST_BUNDLE",
                    f"Duplicate input file for case {stem!r}",
                )
            inputs[stem] = data
        elif filename.endswith(".out"):
            stem = validate_bundle_segment("case_id", filename[:-4])
            if stem in outputs:
                raise BundleValidationError(
                    "INVALID_TEST_BUNDLE",
                    f"Duplicate output file for case {stem!r}",
                )
            outputs[stem] = data
        else:
            raise BundleValidationError(
                "INVALID_TEST_BUNDLE",
                f"Unsupported file in test bundle (expected .in/.out or spj/checker.cpp): {rel!r}",
            )

    if not inputs and not outputs:
        raise BundleValidationError(
            "INVALID_TEST_BUNDLE",
            "Test bundle must contain at least one .in/.out test case pair",
        )

    missing_out = sorted(set(inputs) - set(outputs), key=natural_sort_key)
    missing_in = sorted(set(outputs) - set(inputs), key=natural_sort_key)
    if missing_out or missing_in:
        details: list[str] = []
        if missing_out:
            details.append(f"missing .out for {', '.join(missing_out[:5])}")
        if missing_in:
            details.append(f"missing .in for {', '.join(missing_in[:5])}")
        raise BundleValidationError(
            "UNPAIRED_TESTCASES",
            f"Unmatched .in/.out test cases: {'; '.join(details)}",
        )

    case_ids = sorted(inputs.keys(), key=natural_sort_key)
    if len(case_ids) > MAX_BUNDLE_CASES:
        raise BundleValidationError(
            "INVALID_TEST_BUNDLE",
            f"Test bundle exceeds maximum allowed test case count ({MAX_BUNDLE_CASES})",
        )

    resolved_mode = checker_mode
    resolved_eps = checker_eps
    resolved_subtasks_raw = subtasks_raw
    if discovered_config is not None:
        cfg_checker = discovered_config.get("checker")
        if resolved_mode is None:
            if isinstance(cfg_checker, Mapping) and isinstance(cfg_checker.get("mode"), str):
                resolved_mode = cfg_checker["mode"]
            elif isinstance(discovered_config.get("checker_type"), str):
                resolved_mode = discovered_config["checker_type"]
        if resolved_eps is None and isinstance(cfg_checker, Mapping) and "eps" in cfg_checker:
            resolved_eps = cfg_checker.get("eps")
        if resolved_subtasks_raw is None and "subtasks" in discovered_config:
            resolved_subtasks_raw = discovered_config.get("subtasks")

    effective_spj = spj_bytes if spj_bytes is not None else discovered_spj
    if effective_spj is not None and spj_bytes is not None:
        if len(effective_spj) > MAX_SPJ_BYTES:
            raise BundleValidationError(
                "INVALID_CHECKER_CONFIG",
                f"spj/checker.cpp exceeds maximum size of {MAX_SPJ_BYTES} bytes",
                status_code=413,
            )
        total_bytes += len(effective_spj)
        if total_bytes > MAX_BUNDLE_TOTAL_BYTES:
            raise BundleValidationError(
                "BUNDLE_TOO_LARGE",
                f"Total test bundle size exceeds maximum allowed size of {MAX_BUNDLE_TOTAL_BYTES} bytes",
                status_code=413,
            )

    checker = parse_checker_config(
        resolved_mode or "standard",
        eps=resolved_eps,
        spj_bytes=effective_spj if (resolved_mode or "standard").strip().lower() == "custom_spj" else None,
    )

    subtasks = parse_subtasks_raw(resolved_subtasks_raw)
    case_to_subtask: dict[str, str] = {}
    case_id_set = set(case_ids)
    if subtasks:
        for st in subtasks:
            for cid in st.case_ids:
                if cid not in case_id_set:
                    raise BundleValidationError(
                        "INVALID_SUBTASKS",
                        f"Subtask {st.subtask_id!r} references missing case {cid!r}",
                    )
                if cid in case_to_subtask:
                    raise BundleValidationError(
                        "INVALID_SUBTASKS",
                        f"Case {cid!r} is assigned to multiple subtasks ({case_to_subtask[cid]!r} and {st.subtask_id!r})",
                    )
                case_to_subtask[cid] = st.subtask_id
        unassigned = [cid for cid in case_ids if cid not in case_to_subtask]
        if unassigned:
            raise BundleValidationError(
                "INVALID_SUBTASKS",
                f"All test cases must belong to a subtask when subtasks are configured (unassigned: {', '.join(unassigned[:5])})",
            )

    pairs = tuple(
        TestCasePair(
            case_id=cid,
            input_bytes=inputs[cid],
            output_bytes=outputs[cid],
            subtask_id=case_to_subtask.get(cid),
        )
        for cid in case_ids
    )

    materialized_total = sum(len(p.input_bytes) + len(p.output_bytes) for p in pairs)
    if checker.mode == "custom_spj" and effective_spj is not None:
        materialized_total += len(effective_spj)

    return ValidatedBundleSpec(
        cases=pairs,
        checker=checker,
        subtasks=tuple(subtasks),
        spj_bytes=effective_spj if checker.mode == "custom_spj" else None,
        total_size_bytes=materialized_total,
    )


def build_validated_bundle_from_zip(
    zip_bytes: bytes,
    *,
    checker_mode: str | None = None,
    checker_eps: float | int | str | None = None,
    subtasks_raw: Any = None,
    spj_bytes: bytes | None = None,
) -> ValidatedBundleSpec:
    entries = extract_zip_entries_safely(zip_bytes, limits=BUNDLE_ZIP_LIMITS)
    return build_validated_bundle_spec(
        entries,
        checker_mode=checker_mode,
        checker_eps=checker_eps,
        subtasks_raw=subtasks_raw,
        spj_bytes=spj_bytes,
    )


def build_validated_bundle_from_files(
    files: Sequence[tuple[str, bytes]],
    *,
    checker_mode: str | None = None,
    checker_eps: float | int | str | None = None,
    subtasks_raw: Any = None,
    spj_bytes: bytes | None = None,
) -> ValidatedBundleSpec:
    entries: list[ZipEntry] = []
    seen: set[str] = set()
    for raw_name, payload in files:
        name = raw_name.strip()
        if not name or "/" in name or "\\" in name or "\x00" in name or name in (".", ".."):
            raise BundleValidationError(
                "INVALID_TEST_BUNDLE",
                f"Invalid uploaded filename: {raw_name!r}",
            )
        if name in seen:
            raise BundleValidationError(
                "INVALID_TEST_BUNDLE",
                f"Duplicate uploaded filename: {name!r}",
            )
        seen.add(name)
        entries.append(ZipEntry(rel_path=name, data=payload))
    return build_validated_bundle_spec(
        entries,
        checker_mode=checker_mode,
        checker_eps=checker_eps,
        subtasks_raw=subtasks_raw,
        spj_bytes=spj_bytes,
    )


def _write_file_synced(path: Path, data: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(path, 0o644)


def materialize_test_bundle_atomic(
    testcases_dir: str | Path,
    *,
    bundle_id: str,
    version: int,
    spec: ValidatedBundleSpec,
) -> MaterializedBundle:
    safe_bundle_id = validate_bundle_segment("bundle_id", bundle_id)
    if version < 1:
        raise BundleValidationError("INVALID_TEST_BUNDLE", "Bundle version must be >= 1")
    version_str = str(version)

    root = Path(testcases_dir).resolve()
    bundle_parent = (root / safe_bundle_id).resolve()
    try:
        bundle_parent.relative_to(root)
    except ValueError as exc:
        raise BundleValidationError("INVALID_TEST_BUNDLE", "Bundle path escapes root") from exc

    bundle_parent.mkdir(parents=True, exist_ok=True)
    os.chmod(bundle_parent, 0o755)

    final_dir = bundle_parent / version_str
    if final_dir.exists() or final_dir.is_symlink():
        raise BundleValidationError(
            "BUNDLE_VERSION_EXISTS",
            f"Test bundle directory {safe_bundle_id}/{version_str} already exists",
            status_code=409,
        )

    tmp_dir = bundle_parent / f".tmp-{version_str}-{uuid.uuid4().hex}"
    try:
        cases_dir = tmp_dir / "cases"
        cases_dir.mkdir(parents=True, exist_ok=False)
        os.chmod(tmp_dir, 0o755)
        os.chmod(cases_dir, 0o755)

        manifest_cases: list[dict[str, Any]] = []
        for pair in spec.cases:
            in_rel = f"cases/{pair.case_id}.in"
            out_rel = f"cases/{pair.case_id}.out"
            _write_file_synced(cases_dir / f"{pair.case_id}.in", pair.input_bytes)
            _write_file_synced(cases_dir / f"{pair.case_id}.out", pair.output_bytes)
            case_entry: dict[str, Any] = {
                "case_id": pair.case_id,
                "input_file": in_rel,
                "output_file": out_rel,
                "input_sha256": hashlib.sha256(pair.input_bytes).hexdigest(),
                "output_sha256": hashlib.sha256(pair.output_bytes).hexdigest(),
            }
            if pair.subtask_id is not None:
                case_entry["subtask_id"] = pair.subtask_id
            manifest_cases.append(case_entry)

        checker_manifest = spec.checker.to_manifest_dict()
        if spec.checker.mode == "custom_spj":
            assert spec.spj_bytes is not None
            spj_dir = tmp_dir / "spj"
            spj_dir.mkdir(parents=True, exist_ok=False)
            os.chmod(spj_dir, 0o755)
            _write_file_synced(spj_dir / "checker.cpp", spec.spj_bytes)
            checker_manifest["spj_sha256"] = hashlib.sha256(spec.spj_bytes).hexdigest()

        manifest: dict[str, Any] = {
            "schema_version": "1.0",
            "checker": checker_manifest,
            "cases": manifest_cases,
        }
        if spec.subtasks:
            manifest["subtasks"] = [
                {
                    "subtask_id": st.subtask_id,
                    "max_score": st.max_score,
                }
                for st in spec.subtasks
            ]

        manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        _write_file_synced(tmp_dir / "manifest.json", manifest_bytes)

        os.rename(tmp_dir, final_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return MaterializedBundle(
        bundle_id=safe_bundle_id,
        version=version,
        storage_path=f"{safe_bundle_id}/{version_str}",
        final_dir=final_dir,
        manifest_sha256=manifest_sha256,
        manifest=manifest,
        testcase_count=len(spec.cases),
        total_size_bytes=spec.total_size_bytes,
    )


def create_test_bundle_for_problem(
    db: Session,
    *,
    problem: Problem,
    uploaded_by: int,
    provenance: TestBundleProvenance,
    spec: ValidatedBundleSpec,
    testcases_dir: str | Path,
    commit: bool = True,
    charge_org_storage: bool = True,
    auth_ctx: AuthContext | None = None,
    require_org_id: int | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[TestBundle, MaterializedBundle]:
    lock_stmt = (
        select(Problem)
        .where(Problem.id == problem.id)
        .execution_options(populate_existing=True)
    )
    bind = db.get_bind()
    is_mysql = bind is not None and bind.dialect.name == "mysql"
    if is_mysql:
        lock_stmt = lock_stmt.with_for_update()
    locked_problem = db.execute(lock_stmt).scalar_one_or_none()
    if locked_problem is None:
        if commit:
            db.rollback()
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    try:
        if auth_ctx is not None:
            assert_problem_editable_or_404(
                auth_ctx,
                locked_problem,
                require_org_id=require_org_id,
            )
        elif require_org_id is not None:
            if locked_problem.origin_org_id != require_org_id:
                raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
            if locked_problem.visibility == "platform_public":
                raise ApiError(
                    403,
                    "PROBLEM_STEWARDSHIP_LOCKED",
                    "Only Super Admin may modify platform_public problems",
                )
    except ApiError:
        if commit:
            db.rollback()
        raise

    storage_org_id: int | None = None
    if (
        charge_org_storage
        and locked_problem.visibility != "platform_public"
        and locked_problem.origin_org_id is not None
    ):
        org_stmt = (
            select(Organization)
            .where(Organization.id == locked_problem.origin_org_id)
            .execution_options(populate_existing=True)
        )
        if is_mysql:
            org_stmt = org_stmt.with_for_update()
        org = db.execute(org_stmt).scalar_one_or_none()
        if org is not None:
            if (
                org.max_storage_bytes is not None
                and org.storage_used_bytes + spec.total_size_bytes > org.max_storage_bytes
            ):
                if commit:
                    db.rollback()
                raise BundleValidationError(
                    "STORAGE_QUOTA_EXCEEDED",
                    f"Organization storage quota exceeded ({org.storage_used_bytes + spec.total_size_bytes} > {org.max_storage_bytes} bytes)",
                    status_code=422,
                )
            storage_org_id = org.id

    existing_bundles_stmt = (
        select(TestBundle)
        .where(TestBundle.problem_id == locked_problem.id)
        .order_by(TestBundle.version.desc())
    )
    if is_mysql:
        existing_bundles_stmt = existing_bundles_stmt.with_for_update(read=True)
    existing_bundles = db.execute(existing_bundles_stmt).scalars().all()
    if existing_bundles:
        bundle_id = existing_bundles[0].bundle_id
        next_version = existing_bundles[0].version + 1
    else:
        bundle_id = f"prob-{locked_problem.id}"
        next_version = 1

    materialized = materialize_test_bundle_atomic(
        testcases_dir,
        bundle_id=bundle_id,
        version=next_version,
        spec=spec,
    )

    bundle = TestBundle(
        problem_id=locked_problem.id,
        bundle_id=materialized.bundle_id,
        version=materialized.version,
        provenance=provenance,
        checker_type=spec.checker.mode,
        checker_config_json=spec.checker.to_db_config(),
        testcase_count=materialized.testcase_count,
        total_size_bytes=materialized.total_size_bytes,
        manifest_sha256=materialized.manifest_sha256,
        storage_path=materialized.storage_path,
        uploaded_by=uploaded_by,
    )
    try:
        effective_now = (
            normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())
        )
        if locked_problem.active_test_bundle_id is not None:
            prev_bundle = db.get(TestBundle, locked_problem.active_test_bundle_id)
            if prev_bundle is not None:
                unpinned_stmt = (
                    select(ContestProblem)
                    .join(Contest, Contest.id == ContestProblem.contest_id)
                    .where(
                        ContestProblem.problem_id == locked_problem.id,
                        ContestProblem.pinned_at.is_(None),
                        Contest.status != "draft",
                        Contest.start_at <= effective_now,
                    )
                    .execution_options(populate_existing=True)
                )
                if is_mysql:
                    unpinned_stmt = unpinned_stmt.with_for_update()
                for cp in db.execute(unpinned_stmt).scalars().all():
                    cp.pinned_bundle_id = prev_bundle.bundle_id
                    cp.pinned_bundle_version = prev_bundle.version
                    cp.pinned_time_limit_ms = locked_problem.time_limit_ms
                    cp.pinned_memory_limit_kb = locked_problem.memory_limit_kb
                    cp.pinned_at = effective_now
                    cp.updated_at = effective_now

        db.add(bundle)
        db.flush()
        locked_problem.active_test_bundle_id = bundle.id
        if storage_org_id is not None and materialized.total_size_bytes > 0:
            db.execute(
                update(Organization)
                .where(Organization.id == storage_org_id)
                .values(
                    storage_used_bytes=Organization.storage_used_bytes
                    + materialized.total_size_bytes
                )
            )
        if commit:
            db.commit()
            db.refresh(bundle)
        else:
            db.flush()
    except Exception:
        if commit:
            db.rollback()
        shutil.rmtree(materialized.final_dir, ignore_errors=True)
        raise

    return bundle, materialized


def bundle_to_detail_response(
    problem: Problem,
    bundle: TestBundle,
    materialized: MaterializedBundle,
) -> TestBundleDetailResponse:
    summary = test_bundle_to_summary(bundle)
    cases_out = [
        TestBundleCaseInfo(
            case_id=str(c["case_id"]),
            subtask_id=str(c["subtask_id"]) if c.get("subtask_id") is not None else None,
            input_file=str(c["input_file"]),
            output_file=str(c["output_file"]),
            input_sha256=str(c["input_sha256"]),
            output_sha256=str(c["output_sha256"]),
        )
        for c in materialized.manifest.get("cases", [])
    ]
    subtasks_out = [
        TestBundleSubtaskInfo(
            subtask_id=str(st["subtask_id"]),
            max_score=float(st["max_score"]),
        )
        for st in materialized.manifest.get("subtasks", [])
    ]
    return TestBundleDetailResponse(
        **summary.model_dump(),
        problem_id=problem.id,
        problem_code=problem.problem_code,
        storage_path=bundle.storage_path,
        active_test_bundle_id=bundle.id,
        cases=cases_out,
        subtasks=subtasks_out,
    )


def list_test_bundles_for_problem(db: Session, problem: Problem) -> TestBundleListResponse:
    rows = (
        db.execute(
            select(TestBundle)
            .where(TestBundle.problem_id == problem.id)
            .options(selectinload(TestBundle.verifier))
            .order_by(TestBundle.version.desc(), TestBundle.id.desc())
        )
        .scalars()
        .all()
    )
    return TestBundleListResponse(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        active_test_bundle_id=problem.active_test_bundle_id,
        items=[test_bundle_to_summary(row) for row in rows],
    )


def verify_test_bundle_for_problem(
    db: Session,
    *,
    problem: Problem,
    bundle_id: int,
    verified_by: int,
    auth_ctx: AuthContext | None = None,
    require_org_id: int | None = None,
) -> tuple[TestBundle, bool]:
    bind = db.get_bind()
    is_mysql = bind is not None and bind.dialect.name == "mysql"

    prob_stmt = (
        select(Problem)
        .where(Problem.id == problem.id)
        .execution_options(populate_existing=True)
    )
    if is_mysql:
        prob_stmt = prob_stmt.with_for_update()
    locked_problem = db.execute(prob_stmt).scalar_one_or_none()
    if locked_problem is None:
        db.rollback()
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if auth_ctx is not None:
        try:
            assert_problem_editable_or_404(
                auth_ctx,
                locked_problem,
                require_org_id=require_org_id,
            )
        except ApiError:
            db.rollback()
            raise

    bundle_stmt = (
        select(TestBundle)
        .where(TestBundle.id == bundle_id, TestBundle.problem_id == locked_problem.id)
        .options(selectinload(TestBundle.verifier))
        .execution_options(populate_existing=True)
    )
    if is_mysql:
        bundle_stmt = bundle_stmt.with_for_update()
    bundle = db.execute(bundle_stmt).scalar_one_or_none()
    if bundle is None:
        db.rollback()
        raise ApiError(404, "TEST_BUNDLE_NOT_FOUND", "Test bundle not found")

    newly_verified = False
    if bundle.verified_at is None:
        bundle.verified_by = verified_by
        bundle.verified_at = utc_now()
        db.commit()
        newly_verified = True
        db.expire(bundle)
        bundle = db.execute(
            select(TestBundle)
            .where(TestBundle.id == bundle_id)
            .options(selectinload(TestBundle.verifier))
            .execution_options(populate_existing=True)
        ).scalar_one()
    else:
        db.rollback()

    return bundle, newly_verified


def raise_api_error_from_bundle_exc(exc: ZipSafetyError | BundleValidationError) -> ApiError:
    return ApiError(exc.status_code, exc.code, exc.message)
