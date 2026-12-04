from __future__ import annotations

import json
import random
from pathlib import Path

import httpx
import pytest

from alg_crawl.http_client import (
    PoliteHttpClient,
    load_cookies_from_file,
    resolve_site_cookies,
)
from alg_crawl.models import AntiBotChallengeError, RateLimitExceededError


def test_polite_pacing_uses_site_specific_jitter_bounds() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>ok</html>")

    cf_sleeps: list[float] = []
    with PoliteHttpClient(
        "codeforces",
        transport=httpx.MockTransport(ok_handler),
        sleep_fn=cf_sleeps.append,
        rng=random.Random(7),
    ) as client:
        client.get("https://codeforces.com/1")
        client.get("https://codeforces.com/2")
        client.get("https://codeforces.com/3")

    assert len(cf_sleeps) == 2
    assert all(1.5 <= s <= 3.0 for s in cf_sleeps)

    at_sleeps: list[float] = []
    with PoliteHttpClient(
        "atcoder",
        transport=httpx.MockTransport(ok_handler),
        sleep_fn=at_sleeps.append,
        rng=random.Random(7),
    ) as client:
        client.get("https://atcoder.jp/1")
        client.get("https://atcoder.jp/2")

    assert len(at_sleeps) == 1
    assert 0.8 <= at_sleeps[0] <= 1.5


def test_429_and_503_retry_after_and_exponential_backoff_max_3_attempts() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def flaky_handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "4"}, text="rate limited")
        if calls["n"] == 2:
            return httpx.Response(503, text="temporarily unavailable")
        return httpx.Response(200, text="<html>recovered</html>")

    with PoliteHttpClient(
        "atcoder",
        transport=httpx.MockTransport(flaky_handler),
        sleep_fn=sleeps.append,
        rng=random.Random(1),
    ) as client:
        resp = client.get("https://atcoder.jp/contests/abc350/tasks/abc350_a")

    assert resp.status_code == 200
    assert calls["n"] == 3
    assert sleeps[0] == 4.0

    exhausted_calls = {"n": 0}

    def always_429(request: httpx.Request) -> httpx.Response:
        exhausted_calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "1"}, text="busy")

    with PoliteHttpClient(
        "codeforces",
        transport=httpx.MockTransport(always_429),
        sleep_fn=lambda _: None,
    ) as client:
        with pytest.raises(RateLimitExceededError) as exc_info:
            client.get("https://codeforces.com/contest/1900")
    assert exhausted_calls["n"] == 3
    assert exc_info.value.attempts == 3


@pytest.mark.parametrize(
    ("status_code", "headers", "body"),
    [
        (403, {}, "<html>Forbidden</html>"),
        (
            503,
            {"cf-mitigated": "challenge"},
            "<html><title>Just a moment...</title><div class='cf-turnstile'></div></html>",
        ),
        (
            200,
            {},
            "<html><script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script><div id='_cf_chl_opt'>Just a moment...</div></html>",
        ),
    ],
)
def test_immediate_halt_on_403_or_cloudflare_with_zero_retries(
    status_code: int, headers: dict[str, str], body: str
) -> None:
    calls = {"n": 0}

    def blocked_handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(status_code, headers=headers, text=body)

    with PoliteHttpClient(
        "codeforces",
        transport=httpx.MockTransport(blocked_handler),
        sleep_fn=lambda _: None,
    ) as client:
        with pytest.raises(AntiBotChallengeError) as exc_info:
            client.get("https://codeforces.com/contest/1900/problem/A")

    assert calls["n"] == 1
    assert "--browser" in exc_info.value.message
    assert "--from-html" in exc_info.value.message


def test_cookie_file_netscape_json_and_env_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    netscape = tmp_path / "cookies.txt"
    netscape.write_text(
        "# Netscape HTTP Cookie File\n"
        ".luogu.com.cn\tTRUE\t/\tTRUE\t1999999999\t__client_id\tabc123\n"
        "#HttpOnly_.luogu.com.cn\tTRUE\t/\tTRUE\t1999999999\t_uid\t42\n",
        encoding="utf-8",
    )
    loaded = load_cookies_from_file(netscape)
    assert [(c.name, c.value) for c in loaded] == [("__client_id", "abc123"), ("_uid", "42")]

    json_file = tmp_path / "cookies.json"
    json_file.write_text(json.dumps({"REVEL_SESSION": "sess_val"}), encoding="utf-8")
    monkeypatch.setenv("ALG_CRAWL_COOKIES_ATCODER", "lang=en")
    resolved = resolve_site_cookies("atcoder", cookie_file=json_file)
    names = {c.name: c.value for c in resolved}
    assert names["lang"] == "en"
    assert names["REVEL_SESSION"] == "sess_val"


def test_l2_browser_session_reports_missing_playwright_cleanly(tmp_path: Path) -> None:
    from alg_crawl.browser import InteractiveBrowserSession
    from alg_crawl.models import CrawlerError

    with pytest.raises(CrawlerError) as exc_info:
        with InteractiveBrowserSession("codeforces", profile_dir=tmp_path / "profile"):
            pass
    assert exc_info.value.code == "BROWSER_DEPENDENCY_MISSING"
    assert "playwright" in exc_info.value.message.lower()


def test_sample_less_and_submit_answer_blocked_in_single_and_forced_as_draft(
    tmp_path: Path,
) -> None:
    from alg_crawl.cache import CrawlerCache
    from alg_crawl.packager import convert_cached_target
    from alg_crawl.parsers.codeforces import fetch_codeforces_target, normalize_codeforces_target

    html_no_samples = (
        '<html><body><div class="problem-statement">'
        '<div class="header"><div class="title">G. Output Only</div>'
        '<div class="time-limit">1 second</div><div class="memory-limit">256 megabytes</div></div>'
        '<div><p>This is a submit-answer problem with no sample tests.</p></div>'
        '<div class="input-specification"><div class="section-title">Input</div><p>None.</p></div>'
        '<div class="output-specification"><div class="section-title">Output</div><p>Print answer.</p></div>'
        "</div></body></html>"
    )
    saved = tmp_path / "1900G.html"
    saved.write_text(html_no_samples, encoding="utf-8")

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_codeforces_target("1900G")
    fetch_codeforces_target(target, cache=cache, from_html=saved)

    rep_blocked, env_blocked, _ = convert_cached_target("codeforces", "1900G", cache=cache)
    assert rep_blocked.blocked_unsupported == 1
    assert env_blocked is None

    rep_forced, env_forced, _ = convert_cached_target(
        "codeforces", "1900G", cache=cache, force=True
    )
    assert rep_forced.converted == 1
    assert env_forced is not None
    assert len(env_forced.problems[0].samples) == 1
    assert "Draft Warning" in env_forced.problems[0].statement.constraints_and_hints
