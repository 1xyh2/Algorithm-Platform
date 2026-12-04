from __future__ import annotations

import logging
import os
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.modules.importer.bundles import validate_bundle_segment
from app.modules.judge_transport.contract import CaseResultData
from app.modules.testcase_gen.domain import MAX_CASE_FILE_BYTES

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


class StagingPathError(ValueError):
    pass


@dataclass(frozen=True)
class StagingGcReport:
    scanned_entries: int
    removed_entries: int
    bytes_freed: int


def _validate_rel_parts(rel_path: str) -> list[str]:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or rel_path.startswith("/")
        or "\\" in rel_path
        or "\x00" in rel_path
    ):
        raise StagingPathError(f"Invalid staging relative path: {rel_path!r}")
    parts = rel_path.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise StagingPathError(f"Staging path contains forbidden segment: {rel_path!r}")
    return parts


def _ensure_staging_root(staging_root: str | Path) -> Path:
    root = Path(staging_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_atomic_file(target_path: Path, data: bytes) -> None:
    tmp_path = target_path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def prepare_job_staging_dirs(staging_root: str | Path, job_uuid: str) -> tuple[Path, Path]:
    safe_uuid = validate_bundle_segment("job_uuid", job_uuid)
    root = _ensure_staging_root(staging_root)
    job_dir = (root / safe_uuid).resolve()
    try:
        job_dir.relative_to(root)
    except ValueError as exc:
        raise StagingPathError("Job staging directory escapes root") from exc
    in_dir = job_dir / "in"
    out_dir = job_dir / "out"
    for directory in (job_dir, in_dir, out_dir):
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o755)
    return in_dir, out_dir


def write_staged_input(
    staging_root: str | Path,
    job_uuid: str,
    case_id: str,
    data: bytes,
    *,
    max_bytes: int = MAX_CASE_FILE_BYTES,
) -> str:
    safe_uuid = validate_bundle_segment("job_uuid", job_uuid)
    safe_case_id = validate_bundle_segment("case_id", case_id)
    if len(data) > max_bytes:
        raise StagingPathError(
            f"Staged input {safe_case_id}.in exceeds {max_bytes} bytes ({len(data)} bytes)"
        )
    in_dir, _ = prepare_job_staging_dirs(staging_root, safe_uuid)
    _write_atomic_file(in_dir / f"{safe_case_id}.in", data)
    return f"{safe_uuid}/in/{safe_case_id}.in"


def write_staged_output(
    staging_root: str | Path,
    job_uuid: str,
    case_id: str,
    data: bytes,
    *,
    max_bytes: int = MAX_CASE_FILE_BYTES,
) -> str:
    safe_uuid = validate_bundle_segment("job_uuid", job_uuid)
    safe_case_id = validate_bundle_segment("case_id", case_id)
    if len(data) > max_bytes:
        raise StagingPathError(
            f"Staged output {safe_case_id}.out exceeds {max_bytes} bytes ({len(data)} bytes)"
        )
    _, out_dir = prepare_job_staging_dirs(staging_root, safe_uuid)
    _write_atomic_file(out_dir / f"{safe_case_id}.out", data)
    return f"{safe_uuid}/out/{safe_case_id}.out"


def read_staging_file_bytes(
    staging_root: str | Path,
    rel_path: str,
    *,
    max_bytes: int = MAX_CASE_FILE_BYTES,
) -> bytes:
    parts = _validate_rel_parts(rel_path)
    root = Path(staging_root).resolve()
    cur = root
    for seg in parts[:-1]:
        cur = cur / seg
        st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise StagingPathError(f"Staging directory invalid for {rel_path!r}")
    candidate = cur / parts[-1]
    st = os.lstat(candidate)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise StagingPathError(f"Staging path is not a regular file: {rel_path!r}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise StagingPathError(f"Staging file escapes root: {rel_path!r}") from exc

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(resolved, flags)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise StagingPathError(f"Staging path is not a regular file: {rel_path!r}")
        if fst.st_size > max_bytes:
            raise StagingPathError(
                f"Staging file {rel_path!r} exceeds {max_bytes} bytes ({fst.st_size} bytes)"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise StagingPathError(f"Staging file {rel_path!r} exceeds {max_bytes} bytes")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def read_batch_case_output_bytes(
    staging_root: str | Path,
    case: CaseResultData,
    *,
    max_bytes: int = MAX_CASE_FILE_BYTES,
) -> bytes:
    if case.output_path:
        return read_staging_file_bytes(staging_root, case.output_path, max_bytes=max_bytes)
    if case.stdout_truncated:
        raise StagingPathError(
            f"Case {case.case_id!r} stdout was truncated without staged output_path"
        )
    data = case.stdout.encode("utf-8")
    if len(data) > max_bytes:
        raise StagingPathError(
            f"Case {case.case_id!r} inline stdout exceeds {max_bytes} bytes ({len(data)} bytes)"
        )
    return data


def list_staged_input_files(
    staging_root: str | Path,
    job_uuid: str,
) -> list[tuple[str, str]]:
    safe_uuid = validate_bundle_segment("job_uuid", job_uuid)
    root = Path(staging_root).resolve()
    in_dir = (root / safe_uuid / "in").resolve()
    try:
        in_dir.relative_to(root)
    except ValueError as exc:
        raise StagingPathError("Staged input directory escapes root") from exc
    if not in_dir.is_dir():
        return []

    found: list[tuple[str, str]] = []
    for entry in os.scandir(in_dir):
        if entry.is_symlink() or not entry.is_file():
            continue
        if not entry.name.endswith(".in"):
            continue
        case_id = validate_bundle_segment("case_id", entry.name[:-3])
        found.append((case_id, f"{safe_uuid}/in/{entry.name}"))
    found.sort(key=lambda item: item[0])
    return found


def cleanup_job_staging_dir(staging_root: str | Path, job_uuid: str) -> None:
    try:
        safe_uuid = validate_bundle_segment("job_uuid", job_uuid)
    except Exception:
        return
    root = Path(staging_root).resolve()
    target = (root / safe_uuid).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return
    if target == root:
        return
    try:
        st = os.lstat(target)
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode):
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(target, ignore_errors=True)


def cleanup_transient_batch_dir(staging_root: str | Path, batch_job_id: str) -> None:
    if not batch_job_id or not batch_job_id.startswith("br_"):
        return
    try:
        safe_id = validate_bundle_segment("batch_job_id", batch_job_id)
    except Exception:
        return
    root = Path(staging_root).resolve()
    target = (root / safe_id).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return
    if target == root:
        return
    try:
        st = os.lstat(target)
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode):
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(target, ignore_errors=True)


def _tree_stats_no_follow(path: Path) -> tuple[float, int]:
    st = os.lstat(path)
    latest_mtime = st.st_mtime
    total_bytes = st.st_size if stat.S_ISREG(st.st_mode) else 0
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return latest_mtime, total_bytes

    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if est.st_mtime > latest_mtime:
                        latest_mtime = est.st_mtime
                    if stat.S_ISDIR(est.st_mode) and not stat.S_ISLNK(est.st_mode):
                        stack.append(Path(entry.path))
                    elif stat.S_ISREG(est.st_mode):
                        total_bytes += est.st_size
        except OSError:
            continue
    return latest_mtime, total_bytes


def purge_expired_staging_dirs(
    staging_root: str | Path,
    *,
    ttl_hours: int = 24,
    now_ts: float | None = None,
) -> StagingGcReport:
    root = Path(staging_root).resolve()
    if not root.is_dir():
        return StagingGcReport(scanned_entries=0, removed_entries=0, bytes_freed=0)

    cutoff = (now_ts if now_ts is not None else time.time()) - (ttl_hours * 3600.0)
    scanned = 0
    removed = 0
    bytes_freed = 0

    with os.scandir(root) as it:
        for entry in it:
            scanned += 1
            entry_path = Path(entry.path)
            try:
                est = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            if stat.S_ISLNK(est.st_mode):
                if est.st_mtime < cutoff:
                    try:
                        entry_path.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
                continue

            latest_mtime, entry_bytes = _tree_stats_no_follow(entry_path)
            if latest_mtime >= cutoff:
                continue

            try:
                if stat.S_ISDIR(est.st_mode):
                    shutil.rmtree(entry_path)
                else:
                    entry_path.unlink(missing_ok=True)
                removed += 1
                bytes_freed += entry_bytes
            except OSError:
                logger.warning(
                    "failed to purge expired staging entry",
                    extra={"staging_entry": entry.name},
                )

    return StagingGcReport(
        scanned_entries=scanned,
        removed_entries=removed,
        bytes_freed=bytes_freed,
    )


def run_staging_gc_once(ctx: WorkerContext) -> None:
    staging_dir = ctx.settings.effective_testgen_staging_dir()
    report = purge_expired_staging_dirs(
        staging_dir,
        ttl_hours=ctx.settings.testgen_staging_ttl_hours,
    )
    logger.info(
        "testcase_gen staging GC completed",
        extra={
            "staging_dir": staging_dir,
            "ttl_hours": ctx.settings.testgen_staging_ttl_hours,
            "scanned_entries": report.scanned_entries,
            "removed_entries": report.removed_entries,
            "bytes_freed": report.bytes_freed,
        },
    )
