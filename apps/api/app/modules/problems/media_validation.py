from __future__ import annotations

import hashlib
from dataclasses import dataclass

MAX_ASSET_BYTES = 5 * 1024 * 1024
ASSET_UPLOAD_RATE_LIMIT = 30
ASSET_UPLOAD_RATE_WINDOW_SECONDS = 3600

ALLOWED_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF87A_MAGIC = b"GIF87a"
_GIF89A_MAGIC = b"GIF89a"


@dataclass(frozen=True)
class DetectedImage:
    mime_type: str
    extension: str
    size_bytes: int
    sha256: str


def _looks_like_svg_or_xml(data: bytes) -> bool:
    head = data[:512].lstrip().lower()
    return (
        head.startswith(b"<svg")
        or head.startswith(b"<?xml")
        or head.startswith(b"<!doctype svg")
        or b"<svg" in head
    )


def detect_allowed_image_magic(
    data: bytes,
    *,
    max_bytes: int = MAX_ASSET_BYTES,
) -> DetectedImage:
    if not data:
        raise ValueError("Uploaded image file is empty")
    if len(data) > max_bytes:
        raise ValueError(f"Image exceeds maximum allowed size of {max_bytes} bytes")
    if _looks_like_svg_or_xml(data):
        raise ValueError("SVG images are strictly rejected; upload PNG, JPEG, WebP, or GIF")

    mime_type: str | None = None
    extension: str | None = None

    if data.startswith(_PNG_MAGIC):
        mime_type, extension = "image/png", "png"
    elif data.startswith(_JPEG_MAGIC):
        mime_type, extension = "image/jpeg", "jpg"
    elif data.startswith(_GIF87A_MAGIC) or data.startswith(_GIF89A_MAGIC):
        mime_type, extension = "image/gif", "gif"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime_type, extension = "image/webp", "webp"

    if mime_type is None or extension is None:
        raise ValueError("Unsupported image format; only PNG, JPEG, WebP, and GIF are allowed")

    return DetectedImage(
        mime_type=mime_type,
        extension=extension,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
