from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from alg_crawl.http_client import detect_anti_bot_challenge
from alg_crawl.models import CrawlerError, SiteName


class InteractiveBrowserSession:
    def __init__(
        self,
        site: SiteName,
        *,
        profile_dir: Path,
        wait_timeout_seconds: float = 180.0,
    ) -> None:
        self.site = site
        self.profile_dir = profile_dir
        self.wait_timeout_seconds = wait_timeout_seconds
        self._pw_cm: Any = None
        self._context: Any = None
        self._page: Any = None

    def __enter__(self) -> InteractiveBrowserSession:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise CrawlerError(
                "BROWSER_DEPENDENCY_MISSING",
                "L2 --browser mode requires the optional playwright dependency. "
                "Install it with: pip install 'alg-crawl[browser]' && playwright install chromium",
            ) from exc

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw_cm = sync_playwright().start()
        self._context = self._pw_cm.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=False,
        )
        self._page = (
            self._context.pages[0] if self._context.pages else self._context.new_page()
        )
        return self

    def __exit__(self, *args: Any) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
        if self._pw_cm is not None:
            try:
                self._pw_cm.stop()
            except Exception:
                pass

    def fetch_html(
        self,
        url: str,
        *,
        ready_selector: str | None = None,
    ) -> str:
        response = self._page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        status = response.status if response is not None else 200
        headers = dict(response.headers) if response is not None else {}
        html = self._page.content()

        challenge = detect_anti_bot_challenge(self.site, url, status, headers, html)
        if challenge is not None or (
            ready_selector is not None and self._page.locator(ready_selector).count() == 0
        ):
            print(
                f"[L2 --browser] Manual verification needed for {self.site} ({url}). "
                "Complete verification in the opened browser window; waiting...",
                file=sys.stderr,
                flush=True,
            )
            deadline = time.monotonic() + self.wait_timeout_seconds
            while time.monotonic() < deadline:
                time.sleep(1.5)
                html = self._page.content()
                still_blocked = detect_anti_bot_challenge(self.site, url, 200, {}, html)
                selector_ok = (
                    ready_selector is None or self._page.locator(ready_selector).count() > 0
                )
                if still_blocked is None and selector_ok:
                    return html
            raise CrawlerError(
                "BROWSER_VERIFICATION_TIMEOUT",
                f"Timed out waiting {self.wait_timeout_seconds:.0f}s for manual browser verification on {url}",
            )

        return html

    def fetch_bytes(self, url: str) -> tuple[bytes, str | None]:
        api_resp = self._context.request.get(url, timeout=30_000)
        if not api_resp.ok:
            raise CrawlerError(
                "BROWSER_ASSET_FETCH_FAILED",
                f"HTTP {api_resp.status} downloading asset {url} via browser context",
            )
        return api_resp.body(), api_resp.headers.get("content-type")
