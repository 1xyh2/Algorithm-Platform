from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

_SAFE_PUBLIC_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({"png", "jpg", "webp", "gif"})


class AssetStorage:
    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()

    @property
    def root_dir(self) -> Path:
        return self._root

    def build_rel_path(self, public_id: str, extension: str) -> str:
        normalized_id = public_id.strip().lower()
        normalized_ext = extension.strip().lower().lstrip(".")
        if not _SAFE_PUBLIC_ID_RE.match(normalized_id):
            raise ValueError(f"Invalid asset public_id: {public_id!r}")
        if normalized_ext not in _ALLOWED_EXTENSIONS:
            raise ValueError(f"Invalid asset extension: {extension!r}")
        return f"{normalized_id[:2]}/{normalized_id}.{normalized_ext}"

    def resolve_path(self, rel_path: str) -> Path:
        if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
            raise ValueError(f"Unsafe relative asset path: {rel_path!r}")
        candidate = (self._root / rel_path).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise ValueError(f"Asset path escapes storage root: {rel_path!r}") from exc
        return candidate

    def write_bytes(self, rel_path: str, payload: bytes) -> Path:
        target = self.resolve_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target

    def read_bytes(self, rel_path: str) -> bytes | None:
        target = self.resolve_path(rel_path)
        if not target.is_file():
            return None
        return target.read_bytes()

    def exists(self, rel_path: str) -> bool:
        target = self.resolve_path(rel_path)
        return target.is_file()

    def delete(self, rel_path: str) -> bool:
        target = self.resolve_path(rel_path)
        try:
            target.unlink()
            return True
        except FileNotFoundError:
            return False
