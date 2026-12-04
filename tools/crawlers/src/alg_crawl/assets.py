from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from lxml import etree
from PIL import Image

from alg_crawl.cache import CachedAssetEntry
from alg_crawl.models import (
    MAX_ASSET_BYTES,
    CrawlerError,
    LocalizedAsset,
    MissingAssetError,
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF87A_MAGIC = b"GIF87a"
_GIF89A_MAGIC = b"GIF89a"
_DANGEROUS_SVG_TAGS = frozenset(
    {"script", "foreignobject", "iframe", "object", "embed", "audio", "video"}
)
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_DOCTYPE_OR_ENTITY_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b[^>]*>", re.IGNORECASE | re.DOTALL)


def looks_like_svg(data: bytes, content_type: str | None = None, ref: str = "") -> bool:
    if content_type and "svg" in content_type.lower():
        return True
    head = data[:1024].lstrip().lower()
    if (
        head.startswith(b"<svg")
        or head.startswith(b"<!doctype svg")
        or (head.startswith(b"<?xml") and b"<svg" in head)
        or b"<svg" in head
    ):
        return True
    if ref and Path(urlsplit(ref).path).suffix.lower() == ".svg":
        return head.startswith(b"<")
    return False


def detect_raster_format(data: bytes) -> tuple[str, str] | None:
    if data.startswith(_PNG_MAGIC):
        return "image/png", "png"
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg", "jpg"
    if data.startswith(_GIF87A_MAGIC) or data.startswith(_GIF89A_MAGIC):
        return "image/gif", "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def sanitize_svg_bytes(raw_svg: bytes) -> str:
    text = raw_svg.decode("utf-8", errors="replace")
    text = _DOCTYPE_OR_ENTITY_RE.sub("", text)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    root = etree.fromstring(text.encode("utf-8"), parser=parser)
    if root is None:
        raise CrawlerError("INVALID_SVG", "Unable to parse SVG XML payload")

    to_remove: list[etree._Element] = []
    for elem in root.iter():
        if not isinstance(elem.tag, str):
            continue
        local = elem.tag.rsplit("}", 1)[-1].lower()
        if local in _DANGEROUS_SVG_TAGS:
            to_remove.append(elem)
            continue
        for attr_name in list(elem.attrib.keys()):
            attr_local = attr_name.rsplit("}", 1)[-1].lower()
            attr_val = str(elem.attrib[attr_name]).strip()
            if attr_local.startswith("on"):
                del elem.attrib[attr_name]
            elif attr_local == "href":
                if attr_val and not attr_val.startswith("#"):
                    del elem.attrib[attr_name]

    for elem in to_remove:
        parent = elem.getparent()
        if parent is not None:
            parent.remove(elem)

    if "xmlns" not in root.attrib and not str(root.tag).startswith("{"):
        root.attrib["xmlns"] = "http://www.w3.org/2000/svg"

    return etree.tostring(root, encoding="unicode")


def rasterize_svg_to_png(raw_svg: bytes) -> bytes:
    sanitized = sanitize_svg_bytes(raw_svg)
    png_bytes: bytes | None = None
    last_err: Exception | None = None

    try:
        import resvg_py

        png_bytes = bytes(resvg_py.svg_to_bytes(svg_string=sanitized))
    except Exception as exc:
        last_err = exc

    if png_bytes is None:
        try:
            import cairosvg

            png_bytes = cairosvg.svg2png(bytestring=sanitized.encode("utf-8"))
        except Exception as exc:
            last_err = exc

    if not png_bytes or not png_bytes.startswith(_PNG_MAGIC):
        raise CrawlerError(
            "SVG_RASTERIZATION_FAILED",
            f"Failed to rasterize SVG to PNG: {last_err}",
        )
    return png_bytes


def compress_image_to_limit(
    data: bytes,
    mime_type: str,
    extension: str,
    *,
    max_bytes: int = MAX_ASSET_BYTES,
) -> tuple[bytes, str, str, bool]:
    if len(data) <= max_bytes:
        return data, mime_type, extension, False

    img = Image.open(io.BytesIO(data))
    has_alpha = img.mode in ("RGBA", "LA") or (
        img.mode == "P" and "transparency" in img.info
    )

    if extension == "png":
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True, compress_level=9)
        candidate = buf.getvalue()
        if len(candidate) <= max_bytes:
            return candidate, "image/png", "png", True

    target_format = "WEBP" if has_alpha else "JPEG"
    target_mime = "image/webp" if has_alpha else "image/jpeg"
    target_ext = "webp" if has_alpha else "jpg"
    working = img.convert("RGBA" if has_alpha else "RGB")
    candidate = data

    for scale_step in range(5):
        if scale_step > 0:
            new_w = max(64, int(working.width * 0.8))
            new_h = max(64, int(working.height * 0.8))
            working = working.resize((new_w, new_h), Image.Resampling.LANCZOS)
        for quality in (85, 75, 65, 55, 45):
            buf = io.BytesIO()
            save_kwargs = {"quality": quality, "optimize": True}
            if target_format == "WEBP":
                save_kwargs = {"quality": quality, "method": 4}
            working.save(buf, format=target_format, **save_kwargs)
            candidate = buf.getvalue()
            if len(candidate) <= max_bytes:
                return candidate, target_mime, target_ext, True

    return candidate, target_mime, target_ext, True


def normalize_image_bytes(
    raw_bytes: bytes,
    *,
    content_type: str | None = None,
    source_ref: str = "",
    max_bytes: int = MAX_ASSET_BYTES,
) -> tuple[bytes, str, str, bool, bool]:
    if not raw_bytes:
        raise CrawlerError("EMPTY_ASSET", f"Asset {source_ref!r} is empty")

    rasterized_svg = False
    if looks_like_svg(raw_bytes, content_type=content_type, ref=source_ref):
        raw_bytes = rasterize_svg_to_png(raw_bytes)
        mime_type, ext = "image/png", "png"
        rasterized_svg = True
    else:
        detected = detect_raster_format(raw_bytes)
        if detected is not None:
            mime_type, ext = detected
        else:
            try:
                img = Image.open(io.BytesIO(raw_bytes))
                buf = io.BytesIO()
                img.convert("RGBA" if "A" in img.getbands() else "RGB").save(
                    buf, format="PNG", optimize=True
                )
                raw_bytes = buf.getvalue()
                mime_type, ext = "image/png", "png"
            except Exception as exc:
                raise CrawlerError(
                    "UNSUPPORTED_ASSET_FORMAT",
                    f"Asset {source_ref!r} is not a supported image format: {exc}",
                ) from exc

    final_bytes, final_mime, final_ext, compressed = compress_image_to_limit(
        raw_bytes, mime_type, ext, max_bytes=max_bytes
    )
    return final_bytes, final_mime, final_ext, rasterized_svg, compressed


class ProblemAssetLocalizer:
    def __init__(
        self,
        *,
        external_id: str,
        problem_dir: Path,
        cached_assets: Mapping[str, CachedAssetEntry],
        allow_missing_assets: bool = False,
        max_asset_bytes: int = MAX_ASSET_BYTES,
    ) -> None:
        self.external_id = external_id
        self.problem_dir = problem_dir
        self.cached_assets = cached_assets
        self.allow_missing_assets = allow_missing_assets
        self.max_asset_bytes = max_asset_bytes
        self.localized_by_url: dict[str, LocalizedAsset] = {}
        self.assets_by_rel_path: dict[str, LocalizedAsset] = {}
        self.warnings: list[str] = []
        self._inline_counter = 0

    def _make_filename(self, source_ref: str, data: bytes, ext: str) -> str:
        raw_name = Path(urlsplit(source_ref).path).stem if source_ref else "image"
        stem = _SAFE_STEM_RE.sub("_", raw_name).strip("_")[:40] or "image"
        short_hash = hashlib.sha256(data).hexdigest()[:8]
        return f"{stem}_{short_hash}.{ext}"

    def localize_url(self, url: str) -> LocalizedAsset | None:
        cleaned = url.strip()
        if cleaned in self.localized_by_url:
            return self.localized_by_url[cleaned]

        entry = self.cached_assets.get(cleaned)
        if entry is None:
            for key, cand in self.cached_assets.items():
                if key.strip() == cleaned:
                    entry = cand
                    break

        if entry is None or entry.status != "ok" or not entry.local_rel:
            reason = entry.error if (entry and entry.error) else "asset not present in local cache"
            if self.allow_missing_assets:
                self.warnings.append(f"missing_asset:{cleaned}")
                return None
            raise MissingAssetError(self.external_id, cleaned, reason)

        asset_file = self.problem_dir / entry.local_rel
        if not asset_file.is_file():
            if self.allow_missing_assets:
                self.warnings.append(f"missing_asset:{cleaned}")
                return None
            raise MissingAssetError(
                self.external_id, cleaned, f"cached file {entry.local_rel} missing on disk"
            )

        raw_bytes = asset_file.read_bytes()
        try:
            data, mime, ext, rasterized_svg, compressed = normalize_image_bytes(
                raw_bytes,
                content_type=entry.content_type,
                source_ref=cleaned,
                max_bytes=self.max_asset_bytes,
            )
        except CrawlerError as exc:
            if self.allow_missing_assets:
                self.warnings.append(f"missing_asset:{cleaned}")
                return None
            raise MissingAssetError(self.external_id, cleaned, exc.message) from exc

        filename = self._make_filename(cleaned, data, ext)
        rel_path = f"assets/{self.external_id}/{filename}"
        localized = LocalizedAsset(
            rel_path=rel_path,
            filename=filename,
            data=data,
            mime_type=mime,
            original_url=cleaned,
            rasterized_from_svg=rasterized_svg,
            compressed=compressed,
        )
        self.localized_by_url[cleaned] = localized
        self.assets_by_rel_path[rel_path] = localized
        if compressed:
            if len(data) > self.max_asset_bytes:
                self.warnings.append(f"asset_exceeds_5mib:{filename}")
            else:
                self.warnings.append(f"asset_compressed_over_5mib:{filename}")
        return localized

    def localize_inline_svg(self, svg_markup: str) -> LocalizedAsset:
        self._inline_counter += 1
        data, mime, ext, rasterized_svg, compressed = normalize_image_bytes(
            svg_markup.encode("utf-8"),
            content_type="image/svg+xml",
            source_ref=f"inline_svg_{self._inline_counter}.svg",
            max_bytes=self.max_asset_bytes,
        )
        filename = self._make_filename(f"inline_svg_{self._inline_counter}", data, ext)
        rel_path = f"assets/{self.external_id}/{filename}"
        localized = LocalizedAsset(
            rel_path=rel_path,
            filename=filename,
            data=data,
            mime_type=mime,
            original_url=f"inline:svg:{self._inline_counter}",
            rasterized_from_svg=rasterized_svg,
            compressed=compressed,
        )
        self.assets_by_rel_path[rel_path] = localized
        if compressed:
            if len(data) > self.max_asset_bytes:
                self.warnings.append(f"asset_exceeds_5mib:{filename}")
            else:
                self.warnings.append(f"asset_compressed_over_5mib:{filename}")
        return localized
