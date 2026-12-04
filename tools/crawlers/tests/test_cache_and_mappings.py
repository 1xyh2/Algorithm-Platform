from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from alg_crawl.cache import CrawlerCache
from alg_crawl.mappings import default_mappings_path
from alg_crawl.packager import convert_cached_target
from alg_crawl.parsers.codeforces import fetch_codeforces_target, normalize_codeforces_target


def test_offline_reconversion_reflects_edited_mappings_yaml_with_zero_network(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    saved = tmp_path / "cf_saved"
    saved.mkdir()
    shutil.copy(
        fixtures_dir / "codeforces" / "100A_legacy_br_texspan.html",
        saved / "100A.html",
    )

    cache = CrawlerCache(tmp_path / ".crawler-cache")
    target = normalize_codeforces_target("100A")
    fetch_codeforces_target(target, cache=cache, from_html=saved / "100A.html")

    rep1, env1, _ = convert_cached_target("codeforces", "100A", cache=cache)
    assert rep1.converted == 1
    assert env1 is not None
    assert env1.problems[0].difficulty == "medium"
    assert env1.problems[0].topic_tags == ["数学"]

    base_path = default_mappings_path()
    assert base_path is not None
    edited = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    edited["codeforces"]["rating_thresholds"]["easy_max"] = 1600
    edited["tags"]["aliases"]["math"] = "数论"
    custom_mappings = tmp_path / "custom_mappings.yaml"
    custom_mappings.write_text(yaml.safe_dump(edited, allow_unicode=True), encoding="utf-8")

    rep2, env2, _ = convert_cached_target(
        "codeforces",
        "100A",
        cache=cache,
        mappings_path=custom_mappings,
    )
    assert rep2.converted == 1
    assert env2 is not None
    assert env2.problems[0].difficulty == "easy"
    assert env2.problems[0].topic_tags == ["数论"]
