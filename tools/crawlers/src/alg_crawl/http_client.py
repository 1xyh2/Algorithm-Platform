from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from alg_crawl.models import (
    AntiBotChallengeError,
    CrawlerError,
    RateLimitExceededError,
    SiteName,
)

SITE_DELAY_BOUNDS: dict[SiteName, tuple[float, float]] = {
    "luogu": (1.5, 3.0),
    "codeforces": (1.5, 3.0),
    "atcoder": (0.8, 1.5),
}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_CLOUDFLARE_MARKERS = (
    "cf-browser-verification",
    "cf-turnstile",
    "turnstile/v0/api.js",
    "_cf_chl_opt",
    "cdn-cgi/challenge-platform",
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "just a moment...",
)

_LUOGU_CHALLENGE_MARKERS = (
    "请完成安全验证",
    "aliyun-waf",
    "acw_sc__v2",
)


@dataclass(frozen=True)
class LoadedCookie:
    name: str
    value: str
    domain: str | None = None
    path: str = "/"


def load_cookies_from_file(path: str | Path) -> list[LoadedCookie]:
    raw = Path(path).read_text(encoding="utf-8").strip()
    if not raw:
        return []
    return parse_cookie_payload(raw)


def parse_cookie_payload(raw: str) -> list[LoadedCookie]:
    text = raw.strip()
    if not text:
        return []

    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise CrawlerError("INVALID_COOKIE_FILE", f"Invalid JSON cookie input: {exc}") from exc
        if isinstance(parsed, dict):
            return [
                LoadedCookie(name=str(k).strip(), value=str(v))
                for k, v in parsed.items()
                if str(k).strip()
            ]
        if isinstance(parsed, list):
            out: list[LoadedCookie] = []
            for entry in parsed:
                if isinstance(entry, dict) and entry.get("name") is not None:
                    out.append(
                        LoadedCookie(
                            name=str(entry["name"]).strip(),
                            value=str(entry.get("value", "")),
                            domain=str(entry["domain"]) if entry.get("domain") else None,
                            path=str(entry.get("path") or "/"),
                        )
                    )
            return out
        raise CrawlerError("INVALID_COOKIE_FILE", "JSON cookies must be an object or array")

    lines = text.splitlines()
    netscape_cookies: list[LoadedCookie] = []
    saw_netscape = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#HttpOnly_"):
            stripped = stripped[len("#HttpOnly_") :]
        elif stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) >= 7:
            saw_netscape = True
            domain, _flag, cookie_path, _secure, _exp, name, value = parts[:7]
            if name.strip():
                netscape_cookies.append(
                    LoadedCookie(
                        name=name.strip(),
                        value=value,
                        domain=domain.lstrip(".") or None,
                        path=cookie_path or "/",
                    )
                )
    if saw_netscape:
        return netscape_cookies

    header_cookies: list[LoadedCookie] = []
    for segment in text.replace("\n", ";").split(";"):
        item = segment.strip()
        if not item or "=" not in item:
            continue
        name, value = item.split("=", 1)
        if name.strip():
            header_cookies.append(LoadedCookie(name=name.strip(), value=value.strip()))
    return header_cookies


def resolve_site_cookies(
    site: SiteName,
    cookie_file: str | Path | None = None,
) -> list[LoadedCookie]:
    cookies: list[LoadedCookie] = []
    env_file = os.environ.get("ALG_CRAWL_COOKIE_FILE")
    if env_file and Path(env_file).is_file():
        cookies.extend(load_cookies_from_file(env_file))
    env_site_raw = os.environ.get(f"ALG_CRAWL_COOKIES_{site.upper()}")
    if env_site_raw:
        cookies.extend(parse_cookie_payload(env_site_raw))
    if cookie_file is not None:
        cookies.extend(load_cookies_from_file(cookie_file))
    return cookies


def detect_anti_bot_challenge(
    site: SiteName,
    url: str,
    status_code: int,
    headers: httpx.Headers | dict[str, str],
    body_text: str,
) -> AntiBotChallengeError | None:
    lower_headers = {k.lower(): v for k, v in headers.items()}
    if status_code == 403:
        return AntiBotChallengeError(site, url, status_code, "HTTP 403 Forbidden")
    if lower_headers.get("cf-mitigated", "").lower() == "challenge":
        return AntiBotChallengeError(site, url, status_code, "Cloudflare challenge header")

    sample = body_text[:32768].lower()
    if any(marker in sample for marker in _CLOUDFLARE_MARKERS):
        if (
            "cloudflare" in sample
            or "cf-turnstile" in sample
            or "_cf_chl_opt" in sample
            or "cdn-cgi/challenge-platform" in sample
        ):
            return AntiBotChallengeError(site, url, status_code, "Cloudflare anti-bot challenge page")

    if site == "luogu" and "_feinjection" not in sample and "lentille-context" not in sample:
        if any(marker in sample for marker in _LUOGU_CHALLENGE_MARKERS):
            return AntiBotChallengeError(site, url, status_code, "Luogu security verification challenge")

    return None


def parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    cleaned = header_value.strip()
    if not cleaned:
        return None
    try:
        seconds = float(cleaned)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        target = email.utils.parsedate_to_datetime(cleaned)
        if target.tzinfo is None:
            target = target.replace(tzinfo=dt.timezone.utc)
        delta = (target - dt.datetime.now(dt.timezone.utc)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


class PoliteHttpClient:
    def __init__(
        self,
        site: SiteName,
        *,
        cookies: list[LoadedCookie] | None = None,
        timeout: float = 30.0,
        max_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.site = site
        self.max_attempts = max(1, max_attempts)
        self._sleep = sleep_fn
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._request_count = 0

        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        }
        if extra_headers:
            headers.update(extra_headers)

        jar = httpx.Cookies()
        for cookie in cookies or []:
            if cookie.domain:
                jar.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path)
            else:
                jar.set(cookie.name, cookie.value, path=cookie.path)

        self._client = httpx.Client(
            headers=headers,
            cookies=jar,
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def __enter__(self) -> PoliteHttpClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _pace_before_request(self) -> None:
        if self._request_count > 0:
            low, high = SITE_DELAY_BOUNDS[self.site]
            self._sleep(self._rng.uniform(low, high))
        self._request_count += 1

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        check_challenge: bool = True,
    ) -> httpx.Response:
        with self._lock:
            last_status = 0
            for attempt in range(1, self.max_attempts + 1):
                self._pace_before_request()
                response = self._client.get(url, headers=headers)
                last_status = response.status_code

                if check_challenge:
                    content_type = (response.headers.get("content-type") or "").lower()
                    body_text = (
                        response.text
                        if (
                            response.status_code in (200, 403, 503)
                            and (not content_type or "html" in content_type or "text" in content_type)
                        )
                        else ""
                    )
                    challenge = detect_anti_bot_challenge(
                        self.site,
                        str(response.url),
                        response.status_code,
                        response.headers,
                        body_text,
                    )
                    if challenge is not None:
                        raise challenge

                if response.status_code in (429, 503):
                    if attempt >= self.max_attempts:
                        raise RateLimitExceededError(
                            self.site, url, response.status_code, attempt
                        )
                    retry_after = parse_retry_after(response.headers.get("retry-after"))
                    backoff = (
                        retry_after
                        if retry_after is not None
                        else (2.0**attempt) + self._rng.uniform(0.25, 0.75)
                    )
                    self._sleep(backoff)
                    continue

                if response.status_code >= 400:
                    raise CrawlerError(
                        "HTTP_ERROR",
                        f"HTTP {response.status_code} while fetching {url}",
                    )
                return response

            raise RateLimitExceededError(self.site, url, last_status, self.max_attempts)

    def get_bytes(self, url: str, *, referer: str | None = None) -> tuple[bytes, str | None]:
        req_headers: dict[str, str] = {"Accept": "image/*,*/*;q=0.8"}
        if referer:
            req_headers["Referer"] = referer
        parsed = urlsplit(url)
        is_same_origin = (
            (self.site == "luogu" and "luogu" in parsed.netloc.lower())
            or (self.site == "codeforces" and "codeforces" in parsed.netloc.lower())
            or (self.site == "atcoder" and "atcoder" in parsed.netloc.lower())
        )
        response = self.get(url, headers=req_headers, check_challenge=is_same_origin)
        return response.content, response.headers.get("content-type")
