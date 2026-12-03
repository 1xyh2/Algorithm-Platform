from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

_ASCII_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_ASSET_URL_RE = re.compile(
    r"/api/v1/assets/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_BOOLEAN_OPERATORS_RE = re.compile(r"[+\-<>()~*\"@]+")
_EXTERNAL_PREFIX_RE = re.compile(
    r"^(?:(codeforces|luogu|atcoder|local)[\s:_-]+|(cf|lg|at)(?:[\s:_-]+|(?=[0-9]|p[0-9])))(.+)$",
    re.IGNORECASE,
)

_PLATFORM_PREFIX_MAP: dict[str, str] = {
    "cf": "codeforces",
    "codeforces": "codeforces",
    "lg": "luogu",
    "luogu": "luogu",
    "at": "atcoder",
    "atcoder": "atcoder",
    "local": "local",
}

ALLOWED_SOURCE_PLATFORMS: frozenset[str] = frozenset(
    {"luogu", "codeforces", "atcoder", "local"}
)


def normalize_slug(raw: str) -> str:
    slug = raw.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(
            "Slug must be 1-63 lowercase ASCII letters, digits, or hyphens starting with alphanumeric"
        )
    return slug


def validate_source_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    trimmed = raw_url.strip()
    if not trimmed:
        return None
    if len(trimmed) > 512:
        raise ValueError("source_url must be at most 512 characters")
    if _ASCII_CONTROL_RE.search(trimmed) or "\\" in trimmed:
        raise ValueError("source_url contains invalid control characters")
    parsed = urlsplit(trimmed)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("source_url must use http:// or https:// with a valid host")
    return trimmed


def is_safe_markdown_url(raw_url: str) -> bool:
    if not raw_url:
        return False
    if _ASCII_CONTROL_RE.search(raw_url):
        return False
    trimmed = raw_url.strip()
    if not trimmed:
        return False
    if "\\" in trimmed or trimmed.startswith("//"):
        return False

    first_delim = min(
        (idx for idx in (trimmed.find("/"), trimmed.find("?"), trimmed.find("#")) if idx != -1),
        default=-1,
    )
    head = trimmed if first_delim == -1 else trimmed[:first_delim]
    if ":" not in head:
        return True

    parsed = urlsplit(trimmed)
    scheme = parsed.scheme.lower()
    if scheme in ("http", "https"):
        return trimmed.lower().startswith(f"{scheme}://") and bool(parsed.netloc)
    if scheme == "mailto":
        return trimmed.lower().startswith("mailto:") and bool(parsed.path.strip())
    return False


def sanitize_markdown_url(raw_url: str) -> str:
    return raw_url.strip() if is_safe_markdown_url(raw_url) else ""


def extract_asset_public_ids(texts: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for text_block in texts:
        if not text_block:
            continue
        for match in _ASSET_URL_RE.finditer(text_block):
            public_id = match.group(1).lower()
            if public_id not in seen:
                seen.add(public_id)
                ordered.append(public_id)
    return ordered


def build_ngram_boolean_query(raw_query: str) -> str | None:
    cleaned = _BOOLEAN_OPERATORS_RE.sub(" ", raw_query.strip())
    terms = [term for term in cleaned.split() if len(term) >= 2]
    if not terms:
        return None
    return " ".join(f'+"{term}"' for term in terms[:8])


def parse_external_search_query(raw_query: str) -> tuple[str | None, str] | None:
    trimmed = raw_query.strip()
    if not trimmed:
        return None
    match = _EXTERNAL_PREFIX_RE.match(trimmed)
    if not match:
        return None
    prefix = (match.group(1) or match.group(2) or "").lower()
    rest = match.group(3).strip()
    if not prefix or not rest:
        return None
    return _PLATFORM_PREFIX_MAP[prefix], rest


def escape_like_pattern(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
