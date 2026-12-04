from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from alg_crawl.models import CrawlerError, SiteName

_SITE_ALIASES: dict[str, SiteName] = {
    "luogu": "luogu",
    "lg": "luogu",
    "codeforces": "codeforces",
    "cf": "codeforces",
    "atcoder": "atcoder",
    "at": "atcoder",
}


def normalize_site(raw: str) -> SiteName:
    key = raw.strip().lower()
    resolved = _SITE_ALIASES.get(key)
    if resolved is None:
        raise CrawlerError(
            "UNSUPPORTED_SITE",
            f"Unsupported site {raw!r}; expected one of: luogu, codeforces, atcoder",
        )
    return resolved


@dataclass(frozen=True)
class NormalizedTarget:
    site: SiteName
    mode: Literal["single", "contest"]
    cache_key: str
    external_id: str | None
    contest_id: str | None
    problem_index: str | None
    source_url: str


def clamp_limits(
    time_limit_ms: int,
    memory_limit_kb: int,
    warnings: list[str],
) -> tuple[int, int]:
    clamped_time = max(100, min(30000, time_limit_ms))
    if clamped_time != time_limit_ms:
        warnings.append(f"time_limit_clamped:{time_limit_ms}->{clamped_time}")
    clamped_mem = max(16384, min(2097152, memory_limit_kb))
    if clamped_mem != memory_limit_kb:
        warnings.append(f"memory_limit_clamped:{memory_limit_kb}->{clamped_mem}")
    return clamped_time, clamped_mem


def build_forced_draft_notice(reason: str) -> str:
    return (
        f"> **Draft Warning**: Imported with `--force` despite unsupported category (`{reason}`). "
        "Review statement, checker, and test data before publishing."
    )
