from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import httpx
import pytest

from alg_crawl.cache import CrawlerCache
from alg_crawl.http_client import PoliteHttpClient
from alg_crawl.mappings import load_mappings
from alg_crawl.markdown_pipeline import assert_no_raw_html
from alg_crawl.models import LuoguMirrorRejectedError
from alg_crawl.packager import convert_cached_target
from alg_crawl.parsers.luogu import (
    fetch_luogu_target,
    normalize_luogu_target,
    parse_luogu_cached_problem,
)


def test_luogu_native_p_and_b_parsing_merges_background_and_localizes_cdn_image(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    p1001_html = (fixtures_dir / "luogu" / "P1001.html").read_text(encoding="utf-8")
    b2001_html = (fixtures_dir / "luogu" / "B2001.html").read_text(encoding="utf-8")
    png_bytes = (fixtures_dir / "assets" / "sample.png").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/problem/P1001"):
            return httpx.Response(200, text=p1001_html)
        if url.endswith("/problem/B2001"):
            return httpx.Response(200, text=b2001_html)
        if "cdn.luogu.com.cn" in url and url.endswith("sample.png"):
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404)

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    mappings = load_mappings()
    sleeps: list[float] = []

    with PoliteHttpClient(
        "luogu", transport=httpx.MockTransport(handler), sleep_fn=sleeps.append
    ) as client:
        t_p = normalize_luogu_target("https://www.luogu.com.cn/problem/p1001", mappings=mappings)
        fetch_luogu_target(t_p, cache=cache, http_client=client)
        t_b = normalize_luogu_target("b2001", mappings=mappings)
        fetch_luogu_target(t_b, cache=cache, http_client=client)

    report_p, env_p, assets_p = convert_cached_target("luogu", "P1001", cache=cache)
    assert report_p.converted == 1
    assert env_p is not None
    item = env_p.problems[0]
    assert item.source_platform == "luogu"
    assert item.external_id == "P1001"
    assert item.statement_language == "zh"
    assert item.difficulty == "easy"
    assert item.source_difficulty == "入门"
    assert item.contest_series == "NOIP"
    assert item.contest_year == 2023
    assert set(item.topic_tags) == {"模拟", "数学"}
    assert "这是题目背景" in item.statement.description
    assert "**模拟**" in item.statement.description
    assert "<b>" not in item.statement.description
    assert "给定两个整数 $a, b$" in item.statement.description
    assert "assets/P1001/" in item.statement.description
    assert "cdn.luogu.com.cn" not in item.statement.description
    assert len(assets_p) == 1
    assert next(iter(assets_p.values())).startswith(b"\x89PNG\r\n\x1a\n")
    assert item.samples[0].input == "20 30\n"
    assert item.samples[0].output == "50\n"
    assert_no_raw_html(item.statement.description)

    assert report_p.output_path is not None
    with zipfile.ZipFile(report_p.output_path, "r") as zf:
        names = set(zf.namelist())
        assert "problems.json" in names
        assert any(name.startswith("assets/P1001/") and name.endswith(".png") for name in names)

    report_b, env_b, _ = convert_cached_target("luogu", "B2001", cache=cache)
    assert report_b.converted == 1
    assert env_b is not None
    assert env_b.problems[0].external_id == "B2001"
    assert env_b.problems[0].topic_tags == ["模拟"]


def test_luogu_rejects_cf_and_at_mirrors_by_default_and_allows_with_flag(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    mappings = load_mappings()
    with pytest.raises(LuoguMirrorRejectedError):
        normalize_luogu_target("CF1900A", mappings=mappings)
    with pytest.raises(LuoguMirrorRejectedError):
        normalize_luogu_target("AT_abc350_a", mappings=mappings)

    target = normalize_luogu_target("CF1900A", mappings=mappings, allow_mirror=True)
    assert target.external_id == "CF1900A"

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    html_copy = tmp_path / "CF1900A.html"
    shutil.copy(fixtures_dir / "luogu" / "CF1900A_mirror.html", html_copy)
    fetch_luogu_target(target, cache=cache, from_html=html_copy)

    rec = cache.read_problem(cache.target_dir("luogu", "CF1900A"))
    with pytest.raises(LuoguMirrorRejectedError):
        parse_luogu_cached_problem(rec, mappings=mappings, allow_mirror=False)

    parsed = parse_luogu_cached_problem(rec, mappings=mappings, allow_mirror=True)
    assert parsed.item.external_id == "CF1900A"
    assert parsed.item.topic_tags == ["贪心"]
