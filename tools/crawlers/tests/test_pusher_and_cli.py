from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path

import httpx
import pytest

from alg_crawl.cli import main as cli_main
from alg_crawl.models import (
    CrawlerError,
    ImporterPackageEnvelope,
    ImporterProblemItem,
    ImporterSample,
    ImporterStatement,
)
from alg_crawl.pusher import (
    LoadedImportPackage,
    format_push_summary,
    load_push_package,
    prevalidate_package,
    push_package,
)


def _make_problem(idx: int, *, desc: str | None = None) -> ImporterProblemItem:
    return ImporterProblemItem(
        source_platform="codeforces",
        external_id=f"1900P{idx}",
        title=f"Problem {idx}",
        difficulty="easy",
        source_url=f"https://codeforces.com/contest/1900/problem/P{idx}",
        time_limit_ms=1000,
        memory_limit_kb=262144,
        topic_tags=["模拟"],
        statement_language="en",
        statement=ImporterStatement(
            description=desc or f"Given $n = {idx}$, print $n$.",
            input_format="One integer $n$.",
            output_format="One integer.",
            constraints_and_hints="$1 \\le n \\le 100$.",
        ),
        samples=[ImporterSample(input="1\n", output="1\n")],
    )


def test_prevalidate_rejects_raw_html_and_unrasterized_svg_before_http(
    fixtures_dir: Path,
) -> None:
    bad_html_pkg = LoadedImportPackage(
        envelope=ImporterPackageEnvelope(problems=[_make_problem(1, desc="Hello <table></table>")]),
        assets_by_rel_path={},
    )
    with pytest.raises(CrawlerError) as exc_info:
        prevalidate_package(bad_html_pkg)
    assert exc_info.value.code == "PREVALIDATION_RAW_HTML"

    svg_bytes = (fixtures_dir / "assets" / "diagram.svg").read_bytes()
    bad_svg_pkg = LoadedImportPackage(
        envelope=ImporterPackageEnvelope(problems=[_make_problem(1)]),
        assets_by_rel_path={"assets/1900P1/diagram.svg": svg_bytes},
    )
    with pytest.raises(CrawlerError) as exc_svg:
        prevalidate_package(bad_svg_pkg)
    assert exc_svg.value.code == "UNRASTERIZED_SVG_ASSET"


def test_push_dry_run_and_auto_batching_over_100_items(fixtures_dir: Path) -> None:
    png_bytes = (fixtures_dir / "assets" / "sample.png").read_bytes()
    problems = [_make_problem(i) for i in range(1, 206)]
    assets = {
        "assets/1900P1/a.png": png_bytes,
        "assets/1900P205/b.png": png_bytes,
    }
    pkg = LoadedImportPackage(
        envelope=ImporterPackageEnvelope(problems=problems),
        assets_by_rel_path=assets,
    )

    dry_report = push_package(pkg, dry_run=True)
    assert dry_report.dry_run is True
    assert dry_report.total == 205
    assert dry_report.batches == 3
    assert dry_report.batch_sizes == [100, 100, 5]

    captured_batches: list[dict] = []

    def mock_api(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/import/problems"
        assert request.headers["authorization"] == "Bearer alg_imp_secret_test_token_123456"
        ctype = request.headers.get("content-type", "")
        if "multipart/form-data" in ctype:
            raw_body = request.content
            zip_start = raw_body.find(b"PK\x03\x04")
            assert zip_start != -1
            zip_end = raw_body.rfind(b"\r\n--")
            zf = zipfile.ZipFile(io.BytesIO(raw_body[zip_start:zip_end]))
            data = json.loads(zf.read("problems.json").decode("utf-8"))
            asset_names = [n for n in zf.namelist() if n.startswith("assets/")]
            captured_batches.append({"count": len(data["problems"]), "assets": asset_names})
        else:
            data = json.loads(request.content.decode("utf-8"))
            captured_batches.append({"count": len(data["problems"]), "assets": []})

        n = len(data["problems"])
        return httpx.Response(
            200,
            json={
                "schema_version": "1.0",
                "on_conflict": "update_statement",
                "total": n,
                "created": n,
                "updated": 0,
                "skipped": 0,
                "failed": 0,
                "warnings": [],
                "items": [
                    {
                        "index": i,
                        "source_platform": p["source_platform"],
                        "external_id": p["external_id"],
                        "title": p["title"],
                        "status": "created",
                        "problem_code": f"P{1000 + i}",
                    }
                    for i, p in enumerate(data["problems"])
                ],
                "imported_at": "2026-12-04T00:00:00Z",
            },
        )

    report = push_package(
        pkg,
        api_url="http://api.local:8000",
        token="alg_imp_secret_test_token_123456",
        on_conflict="update_statement",
        visibility="platform_public",
        auto_generate_tests=True,
        auto_translate=True,
        transport=httpx.MockTransport(mock_api),
    )
    assert report.created == 205
    assert report.failed == 0
    assert report.batches == 3
    assert [b["count"] for b in captured_batches] == [100, 100, 5]
    assert captured_batches[0]["assets"] == ["assets/1900P1/a.png"]
    assert captured_batches[1]["assets"] == []
    assert captured_batches[2]["assets"] == ["assets/1900P205/b.png"]

    summary = format_push_summary(report)
    assert "alg_imp_secret_test_token_123456" not in summary
    assert "alg_imp_secret_test_token_123456" not in json.dumps(report.to_dict())


def test_cli_fetch_from_html_convert_and_push_dry_run(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    saved = tmp_path / "atcoder_saved"
    saved.mkdir()
    shutil.copy(
        fixtures_dir / "atcoder" / "abc350_b_ja_only_table_svg.html",
        saved / "abc350_b.html",
    )
    shutil.copy(fixtures_dir / "assets" / "diagram.svg", saved / "diagram.svg")
    cache_dir = tmp_path / ".crawler-cache"
    out_zip = tmp_path / "abc350_b.zip"
    conv_report_path = tmp_path / "conv_report.json"
    push_report_path = tmp_path / "push_report.json"

    rc_fetch = cli_main(
        [
            "fetch",
            "atcoder",
            "abc350_b",
            "--from-html",
            str(saved / "abc350_b.html"),
            "--cache-dir",
            str(cache_dir),
        ]
    )
    assert rc_fetch == 0

    rc_convert = cli_main(
        [
            "convert",
            "atcoder",
            "abc350_b",
            "--cache-dir",
            str(cache_dir),
            "--output",
            str(out_zip),
            "--report-json",
            str(conv_report_path),
        ]
    )
    assert rc_convert == 0
    assert out_zip.is_file()
    conv_json = json.loads(conv_report_path.read_text(encoding="utf-8"))
    assert conv_json["converted"] == 1

    loaded = load_push_package(out_zip)
    assert loaded.envelope.problems[0].external_id == "abc350_b"
    assert any(k.endswith(".png") for k in loaded.assets_by_rel_path)

    rc_push = cli_main(
        [
            "push",
            str(out_zip),
            "--dry-run",
            "--report-json",
            str(push_report_path),
        ]
    )
    assert rc_push == 0
    push_json = json.loads(push_report_path.read_text(encoding="utf-8"))
    assert push_json["dry_run"] is True
    assert push_json["total"] == 1

    rc_shorthand = cli_main(
        [
            "fetch",
            "atcoder",
            "abc350_b",
            "--from-html",
            str(saved / "abc350_b.html"),
            "--cache-dir",
            str(tmp_path / ".cache2"),
            "--push",
            "--dry-run",
        ]
    )
    assert rc_shorthand == 0
