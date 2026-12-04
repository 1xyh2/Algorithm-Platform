from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass

_READ_CHUNK_BYTES = 64 * 1024


class ZipSafetyError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ZipLimits:
    max_archive_bytes: int
    max_file_bytes: int
    max_total_uncompressed_bytes: int
    max_files: int = 2000


@dataclass(frozen=True)
class ZipEntry:
    rel_path: str
    data: bytes


def _is_mac_metadata_path(parts: Sequence[str]) -> bool:
    if not parts:
        return True
    if parts[0] == "__MACOSX":
        return True
    leaf = parts[-1]
    return leaf == ".DS_Store" or leaf.startswith("._")


def validate_zip_member_path(raw_name: str, *, is_dir: bool) -> str | None:
    if "\x00" in raw_name:
        raise ZipSafetyError(
            "ZIP_SLIP_DETECTED",
            "Archive entry path must not contain null bytes",
            status_code=400,
        )
    if "\\" in raw_name:
        raise ZipSafetyError(
            "ZIP_SLIP_DETECTED",
            f"Archive entry path contains forbidden backslash: {raw_name!r}",
            status_code=400,
        )
    if raw_name.startswith("/"):
        raise ZipSafetyError(
            "ZIP_SLIP_DETECTED",
            f"Archive entry path must be relative: {raw_name!r}",
            status_code=400,
        )

    trimmed = raw_name.rstrip("/") if is_dir else raw_name
    if not trimmed:
        if is_dir:
            return None
        raise ZipSafetyError("ZIP_SLIP_DETECTED", "Archive contains empty file path", status_code=400)

    parts = trimmed.split("/")
    for idx, seg in enumerate(parts):
        if seg in ("", ".", ".."):
            raise ZipSafetyError(
                "ZIP_SLIP_DETECTED",
                f"Archive entry escapes target directory: {raw_name!r}",
                status_code=400,
            )
        if idx == 0 and ":" in seg:
            raise ZipSafetyError(
                "ZIP_SLIP_DETECTED",
                f"Archive entry contains drive-prefixed path: {raw_name!r}",
                status_code=400,
            )

    if _is_mac_metadata_path(parts):
        return None
    if is_dir:
        return None
    return "/".join(parts)


def detect_org_export_problems_prefix(
    raw_bytes: bytes,
    *,
    max_archive_bytes: int,
) -> str | None:
    if not raw_bytes:
        raise ZipSafetyError("EMPTY_ARCHIVE", "Uploaded ZIP archive is empty", status_code=400)
    if len(raw_bytes) > max_archive_bytes:
        raise ZipSafetyError(
            "ZIP_TOO_LARGE",
            f"ZIP archive exceeds maximum allowed size of {max_archive_bytes} bytes",
            status_code=413,
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ZipSafetyError("INVALID_ZIP", "Uploaded file is not a valid ZIP archive", status_code=400) from exc

    rel_paths: set[str] = set()
    with zf:
        for info in zf.infolist():
            rel_path = validate_zip_member_path(info.filename, is_dir=info.is_dir())
            if rel_path is not None:
                rel_paths.add(rel_path)

    if not rel_paths:
        return None
    if "problems.json" in rel_paths:
        return None
    if "problems/problems.json" in rel_paths:
        return "problems/"

    has_root_file = any("/" not in path for path in rel_paths)
    first_segments = {path.split("/", 1)[0] for path in rel_paths if "/" in path}
    if not has_root_file and len(first_segments) == 1:
        wrapper = next(iter(first_segments))
        if f"{wrapper}/problems.json" in rel_paths:
            return None
        if f"{wrapper}/problems/problems.json" in rel_paths:
            return f"{wrapper}/problems/"
    return None


def extract_zip_entries_safely(
    raw_bytes: bytes,
    *,
    limits: ZipLimits,
    prefix_filter: str | None = None,
) -> list[ZipEntry]:
    if not raw_bytes:
        raise ZipSafetyError("EMPTY_ARCHIVE", "Uploaded ZIP archive is empty", status_code=400)
    if len(raw_bytes) > limits.max_archive_bytes:
        raise ZipSafetyError(
            "ZIP_TOO_LARGE",
            f"ZIP archive exceeds maximum allowed size of {limits.max_archive_bytes} bytes",
            status_code=413,
        )

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ZipSafetyError("INVALID_ZIP", "Uploaded file is not a valid ZIP archive", status_code=400) from exc

    entries: list[ZipEntry] = []
    seen_paths: set[str] = set()
    total_uncompressed = 0

    with zf:
        for info in zf.infolist():
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == stat.S_IFLNK:
                raise ZipSafetyError(
                    "ZIP_SYMLINK_REJECTED",
                    f"Archive symlinks are forbidden: {info.filename!r}",
                    status_code=400,
                )
            if unix_mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ZipSafetyError(
                    "ZIP_SLIP_DETECTED",
                    f"Unsupported special file entry in archive: {info.filename!r}",
                    status_code=400,
                )

            rel_path = validate_zip_member_path(info.filename, is_dir=info.is_dir())
            if rel_path is None:
                continue
            if prefix_filter is not None and not rel_path.startswith(prefix_filter):
                continue

            if len(entries) >= limits.max_files:
                raise ZipSafetyError(
                    "ZIP_TOO_MANY_FILES",
                    f"ZIP archive exceeds maximum allowed file count ({limits.max_files})",
                    status_code=422,
                )

            if rel_path in seen_paths:
                raise ZipSafetyError(
                    "ZIP_DUPLICATE_ENTRY",
                    f"ZIP archive contains duplicate entry path: {rel_path!r}",
                    status_code=422,
                )
            seen_paths.add(rel_path)

            if info.file_size > limits.max_file_bytes:
                raise ZipSafetyError(
                    "ZIP_TOO_LARGE",
                    f"Archive file {rel_path!r} exceeds maximum allowed size of {limits.max_file_bytes} bytes",
                    status_code=413,
                )

            chunks: list[bytes] = []
            file_bytes = 0
            try:
                with zf.open(info, "r") as member_stream:
                    while True:
                        chunk = member_stream.read(_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        file_bytes += len(chunk)
                        if file_bytes > limits.max_file_bytes:
                            raise ZipSafetyError(
                                "ZIP_TOO_LARGE",
                                f"Archive file {rel_path!r} exceeds maximum allowed size of {limits.max_file_bytes} bytes",
                                status_code=413,
                            )
                        total_uncompressed += len(chunk)
                        if total_uncompressed > limits.max_total_uncompressed_bytes:
                            raise ZipSafetyError(
                                "ZIP_TOO_LARGE",
                                f"Uncompressed archive size exceeds maximum allowed limit of {limits.max_total_uncompressed_bytes} bytes",
                                status_code=413,
                            )
                        chunks.append(chunk)
            except (zipfile.BadZipFile, RuntimeError) as exc:
                raise ZipSafetyError(
                    "INVALID_ZIP",
                    f"Failed to read archive member {rel_path!r}: {exc}",
                    status_code=400,
                ) from exc

            entries.append(ZipEntry(rel_path=rel_path, data=b"".join(chunks)))

    return entries


def strip_single_wrapper_dir(
    entries: Sequence[ZipEntry],
    *,
    keep_top_dirs: frozenset[str] = frozenset(),
) -> list[ZipEntry]:
    if not entries:
        return []
    first_segments = {entry.rel_path.split("/", 1)[0] for entry in entries if "/" in entry.rel_path}
    has_root_file = any("/" not in entry.rel_path for entry in entries)
    if has_root_file or len(first_segments) != 1:
        return list(entries)
    wrapper = next(iter(first_segments))
    if wrapper in keep_top_dirs:
        return list(entries)
    prefix = f"{wrapper}/"
    return [ZipEntry(rel_path=entry.rel_path[len(prefix) :], data=entry.data) for entry in entries]
