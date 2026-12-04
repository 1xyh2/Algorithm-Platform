from __future__ import annotations

import shutil
from pathlib import Path

import httpx

from alg_crawl.cache import CrawlerCache
from alg_crawl.http_client import PoliteHttpClient
from alg_crawl.markdown_pipeline import assert_no_raw_html
from alg_crawl.packager import convert_cached_target
from alg_crawl.parsers.atcoder import fetch_atcoder_target, normalize_atcoder_target


def test_atcoder_lang_en_default_ja_override_pre_var_blockquote_and_sample_explanations(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_atcoder_target("abc350_a")
    fetch_atcoder_target(
        target, cache=cache, from_html=fixtures_dir / "atcoder" / "abc350_a_en_ja.html"
    )

    rep_en, env_en, _ = convert_cached_target("atcoder", "abc350_a", cache=cache, lang="en")
    assert rep_en.converted == 1
    assert env_en is not None
    item = env_en.problems[0]

    assert item.external_id == "abc350_a"
    assert item.title == "Past ABCs"
    assert item.statement_language == "en"
    assert item.difficulty == "easy"
    assert item.source_difficulty == "ABC-A"
    assert item.contest_series == "AtCoder ABC"
    assert item.time_limit_ms == 2000
    assert item.memory_limit_kb == 1048576

    assert "$S$" in item.statement.description
    assert "$$\n1 \\le k \\le 349, k \\ne 316\n$$" in item.statement.description
    assert "```text\nABC001 .. ABC349 (except ABC316)\n```" in item.statement.description

    assert "$A_{1}$" in item.statement.constraints_and_hints
    assert "$1 \\le A_i \\le 10^9$" in item.statement.constraints_and_hints

    assert "```" not in item.statement.input_format
    assert "> $N$ $S$" in item.statement.input_format
    assert "> $A_1$ $A_2$ $\\ldots$ $A_N$" in item.statement.input_format

    assert len(item.samples) == 2
    assert item.samples[0].input == "1 ABC349\n42\n"
    assert item.samples[0].output == "Yes\n"
    assert item.samples[0].explanation is not None
    assert "`ABC349`" in item.samples[0].explanation
    assert "$349 \\le 349$" in item.samples[0].explanation
    assert item.samples[1].explanation is not None
    assert "not held" in item.samples[1].explanation

    for sec in (
        item.statement.description,
        item.statement.input_format,
        item.statement.output_format,
        item.statement.constraints_and_hints,
        item.samples[0].explanation or "",
    ):
        assert_no_raw_html(sec)

    rep_ja, env_ja, _ = convert_cached_target("atcoder", "abc350_a", cache=cache, lang="ja")
    assert rep_ja.converted == 1
    assert env_ja is not None
    assert env_ja.problems[0].statement_language == "ja"
    assert "過去のコンテスト名" in env_ja.problems[0].statement.description


def test_atcoder_ja_fallback_complex_table_downgrade_svg_rasterization_and_missing_asset(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    saved = tmp_path / "saved_with_svg"
    saved.mkdir()
    shutil.copy(
        fixtures_dir / "atcoder" / "abc350_b_ja_only_table_svg.html",
        saved / "abc350_b.html",
    )
    shutil.copy(fixtures_dir / "assets" / "diagram.svg", saved / "diagram.svg")

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_atcoder_target("abc350/b")
    fetch_atcoder_target(target, cache=cache, from_html=saved / "abc350_b.html")

    rep, env, assets = convert_cached_target("atcoder", "abc350_b", cache=cache, lang="en")
    assert rep.converted == 1
    assert env is not None
    item = env.problems[0]

    assert item.statement_language == "ja"
    assert "lang_fallback_ja" in rep.items[0].warnings
    assert "complex_table_downgraded" in rep.items[0].warnings
    assert "<table>" not in item.statement.description
    assert "```text" in item.statement.description
    assert "状態" in item.statement.description

    assert len(assets) == 1
    asset_rel, asset_bytes = next(iter(assets.items()))
    assert asset_rel.startswith("assets/abc350_b/")
    assert asset_rel.endswith(".png")
    assert asset_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert f"![Teeth diagram]({asset_rel})" in item.statement.description
    assert "<svg" not in item.statement.description
    assert_no_raw_html(item.statement.description)

    saved_missing = tmp_path / "saved_missing_svg"
    saved_missing.mkdir()
    shutil.copy(
        fixtures_dir / "atcoder" / "abc350_b_ja_only_table_svg.html",
        saved_missing / "abc350_b.html",
    )
    cache2 = CrawlerCache(tmp_path / ".cache-missing")
    fetch_atcoder_target(target, cache=cache2, from_html=saved_missing / "abc350_b.html")

    rep_fail, env_fail, _ = convert_cached_target("atcoder", "abc350_b", cache=cache2)
    assert rep_fail.failed == 1
    assert rep_fail.items[0].status == "failed_missing_asset"
    assert env_fail is None

    rep_allow, env_allow, assets_allow = convert_cached_target(
        "atcoder", "abc350_b", cache=cache2, allow_missing_assets=True
    )
    assert rep_allow.converted == 1
    assert env_allow is not None
    assert assets_allow == {}
    assert any(w.startswith("missing_asset:") for w in rep_allow.items[0].warnings)
    assert "*[Missing image: Teeth diagram]*" in env_allow.problems[0].statement.description
    assert_no_raw_html(env_allow.problems[0].statement.description)


def test_atcoder_contest_fetch_and_skip_interactive(fixtures_dir: Path, tmp_path: Path) -> None:
    tasks_html = (fixtures_dir / "atcoder" / "abc350_tasks.html").read_text(encoding="utf-8")
    html_a = (fixtures_dir / "atcoder" / "abc350_a_en_ja.html").read_text(encoding="utf-8")
    html_b = (fixtures_dir / "atcoder" / "abc350_b_ja_only_table_svg.html").read_text(encoding="utf-8")
    html_c = (fixtures_dir / "atcoder" / "abc350_c_interactive.html").read_text(encoding="utf-8")
    svg_bytes = (fixtures_dir / "assets" / "diagram.svg").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/contests/abc350/tasks"):
            return httpx.Response(200, text=tasks_html)
        if url.endswith("/tasks/abc350_a"):
            return httpx.Response(200, text=html_a)
        if url.endswith("/tasks/abc350_b"):
            return httpx.Response(200, text=html_b)
        if url.endswith("/tasks/abc350_c"):
            return httpx.Response(200, text=html_c)
        if url.endswith("diagram.svg"):
            return httpx.Response(200, content=svg_bytes, headers={"content-type": "image/svg+xml"})
        return httpx.Response(404)

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_atcoder_target("abc350")
    assert target.mode == "contest"

    with PoliteHttpClient(
        "atcoder", transport=httpx.MockTransport(handler), sleep_fn=lambda _: None
    ) as client:
        res = fetch_atcoder_target(target, cache=cache, http_client=client)

    assert res["fetched"] == 3
    report, env, assets = convert_cached_target("atcoder", "abc350", cache=cache)
    assert report.converted == 2
    assert report.skipped_unsupported == 1
    assert env is not None
    assert [p.external_id for p in env.problems] == ["abc350_a", "abc350_b"]
    assert any(k.startswith("assets/abc350_b/") and k.endswith(".png") for k in assets)
