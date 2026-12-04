from __future__ import annotations

import shutil
from pathlib import Path

import httpx

from alg_crawl.cache import CrawlerCache
from alg_crawl.http_client import PoliteHttpClient
from alg_crawl.markdown_pipeline import assert_no_raw_html
from alg_crawl.packager import convert_cached_target
from alg_crawl.parsers.codeforces import fetch_codeforces_target, normalize_codeforces_target


def test_codeforces_modern_statement_samples_math_styles_and_headings(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    work_dir = tmp_path / "saved"
    work_dir.mkdir()
    shutil.copy(fixtures_dir / "codeforces" / "1900A_modern.html", work_dir / "1900A.html")
    shutil.copy(
        fixtures_dir / "codeforces" / "1900_api_standings.json",
        work_dir / "1900_api_standings.json",
    )
    shutil.copy(fixtures_dir / "assets" / "sample.png", work_dir / "sample.png")

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_codeforces_target("1900/A")
    assert target.external_id == "1900A"
    fetch_codeforces_target(target, cache=cache, from_html=work_dir / "1900A.html")

    report, env, assets = convert_cached_target("codeforces", "1900A", cache=cache)
    assert report.converted == 1
    assert env is not None
    item = env.problems[0]

    assert item.title == "Cover in Water"
    assert item.statement_language == "en"
    assert item.difficulty == "easy"
    assert item.source_difficulty == "CF 800"
    assert item.contest_series == "Codeforces Round"
    assert item.contest_year == 2023
    assert set(item.topic_tags) == {"贪心", "模拟"}
    assert item.time_limit_ms == 1000
    assert item.memory_limit_kb == 262144

    assert "**minimum**" in item.statement.description
    assert "*optimal*" in item.statement.description
    assert "*no wasted moves*" in item.statement.description
    assert "`#`" in item.statement.description
    assert "$a_i \\le b_i$" in item.statement.description
    assert "$$\n\\sum_{i=1}^{n} x_i < 10^9\n$$" in item.statement.description
    assert "assets/1900A/" in item.statement.description
    assert len(assets) == 1

    assert not item.statement.input_format.startswith("Input")
    assert not item.statement.output_format.startswith("Output")
    assert not item.statement.constraints_and_hints.startswith("Note")
    assert item.samples[0].input == "2\n3\n...\n4\n.##.\n"
    assert item.samples[0].output == "2\n2\n"

    for sec in (
        item.statement.description,
        item.statement.input_format,
        item.statement.output_format,
        item.statement.constraints_and_hints,
    ):
        assert_no_raw_html(sec)


def test_codeforces_legacy_br_samples_and_tex_span_conversion(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_codeforces_target("https://codeforces.com/problemset/problem/100/A")
    fetch_codeforces_target(
        target,
        cache=cache,
        from_html=fixtures_dir / "codeforces" / "100A_legacy_br_texspan.html",
    )

    report, env, _ = convert_cached_target("codeforces", "100A", cache=cache)
    assert report.converted == 1
    assert env is not None
    item = env.problems[0]

    assert item.time_limit_ms == 2500
    assert item.memory_limit_kb == 65536
    assert item.difficulty == "medium"
    assert item.source_difficulty == "CF 1500"
    assert "$1 \\le n \\le 10^{5}$" in item.statement.description
    assert "$a_{1}, a_{2}, \\dots , a_{n}$" in item.statement.description or "$a_{1}, a_{2}, \\dots, a_{n}$" in item.statement.description
    assert "| Case | Limit |" in item.statement.description
    assert "<table>" not in item.statement.description
    assert item.samples[0].input == "4 4 2\n1 2 3 4\n"
    assert item.samples[0].output == "YES\n"


def test_codeforces_file_io_warning_float_checker_and_interactive_handling(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    cache = CrawlerCache(tmp_path / ".crawler-cache")

    t_e = normalize_codeforces_target("1900E")
    fetch_codeforces_target(
        t_e, cache=cache, from_html=fixtures_dir / "codeforces" / "1900E_fileio_float.html"
    )
    rep_e, env_e, _ = convert_cached_target("codeforces", "1900E", cache=cache)
    assert rep_e.converted == 1
    assert env_e is not None
    item_e = env_e.problems[0]
    assert item_e.difficulty == "hard"
    assert "fence.in" in item_e.statement.constraints_and_hints
    assert "fence.out" in item_e.statement.constraints_and_hints
    assert "file_io_detected" in rep_e.items[0].warnings
    assert item_e.checker is not None
    assert item_e.checker.mode == "float_tolerance"
    assert item_e.checker.eps == 1e-6

    t_f = normalize_codeforces_target("1900F")
    fetch_codeforces_target(
        t_f, cache=cache, from_html=fixtures_dir / "codeforces" / "1900F_interactive.html"
    )
    rep_blocked, env_blocked, _ = convert_cached_target("codeforces", "1900F", cache=cache)
    assert rep_blocked.blocked_unsupported == 1
    assert env_blocked is None

    rep_forced, env_forced, _ = convert_cached_target(
        "codeforces", "1900F", cache=cache, force=True
    )
    assert rep_forced.converted == 1
    assert env_forced is not None
    assert "Draft Warning" in env_forced.problems[0].statement.constraints_and_hints
    assert any("forced_unsupported:interactive" in w for w in rep_forced.items[0].warnings)


def test_codeforces_contest_fetch_resume_and_skip_interactive(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    standings = (fixtures_dir / "codeforces" / "1900_api_standings.json").read_text(encoding="utf-8")
    html_a = (fixtures_dir / "codeforces" / "1900A_modern.html").read_text(encoding="utf-8")
    html_e = (fixtures_dir / "codeforces" / "1900E_fileio_float.html").read_text(encoding="utf-8")
    html_f = (fixtures_dir / "codeforces" / "1900F_interactive.html").read_text(encoding="utf-8")
    png_bytes = (fixtures_dir / "assets" / "sample.png").read_bytes()

    requested_urls: list[str] = []
    fail_on_e_first = {"triggered": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        if "/api/contest.standings" in url:
            return httpx.Response(200, text=standings, headers={"content-type": "application/json"})
        if url.endswith("/problem/A"):
            return httpx.Response(200, text=html_a)
        if url.endswith("/problem/E"):
            if not fail_on_e_first["triggered"]:
                fail_on_e_first["triggered"] = True
                return httpx.Response(403, text="Forbidden")
            return httpx.Response(200, text=html_e)
        if url.endswith("/problem/F"):
            return httpx.Response(200, text=html_f)
        if url.endswith("sample.png"):
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404)

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_codeforces_target("1900")
    assert target.mode == "contest"

    with PoliteHttpClient(
        "codeforces", transport=httpx.MockTransport(handler), sleep_fn=lambda _: None
    ) as client:
        try:
            fetch_codeforces_target(target, cache=cache, http_client=client)
            raise AssertionError("Expected 403 halt on problem E")
        except Exception as exc:
            assert getattr(exc, "code", None) == "ANTI_BOT_CHALLENGE"

    assert cache.is_problem_complete(cache.contest_problem_dir("codeforces", "1900", "1900A"))
    assert not cache.is_problem_complete(cache.contest_problem_dir("codeforces", "1900", "1900E"))

    requested_urls.clear()
    with PoliteHttpClient(
        "codeforces", transport=httpx.MockTransport(handler), sleep_fn=lambda _: None
    ) as client:
        res = fetch_codeforces_target(target, cache=cache, http_client=client)

    assert res["skipped_cached"] == 1
    assert res["fetched"] == 2
    assert not any(url.endswith("/problem/A") for url in requested_urls)

    report, env, _ = convert_cached_target("codeforces", "1900", cache=cache)
    assert report.converted == 2
    assert report.skipped_unsupported == 1
    assert env is not None
    assert [p.external_id for p in env.problems] == ["1900A", "1900E"]
    statuses = {it.external_id: it.status for it in report.items}
    assert statuses == {
        "1900A": "converted",
        "1900E": "converted",
        "1900F": "skipped_unsupported",
    }
