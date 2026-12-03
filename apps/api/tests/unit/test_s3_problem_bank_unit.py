from __future__ import annotations

import datetime as dt
import struct
import uuid
import zlib
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models import Base, MediaAsset, Organization, Problem, User
from app.modules.auth.passwords import hash_password
from app.modules.problems.asset_gc import sweep_orphan_pending_assets
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.limits import compute_all_effective_limits, compute_effective_limits
from app.modules.problems.markdown_validation import (
    build_ngram_boolean_query,
    extract_asset_public_ids,
    is_safe_markdown_url,
    normalize_slug,
    parse_external_search_query,
    sanitize_markdown_url,
    validate_source_url,
)
from app.modules.problems.media_validation import MAX_ASSET_BYTES, detect_allowed_image_magic
from app.modules.problems.schemas import (
    MAX_STATEMENT_SECTION_MD_BYTES,
    ProblemStatementPayload,
)


def _make_minimal_png() -> bytes:
    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    idat = chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
    iend = chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def test_compute_effective_limits_default_multipliers_strict_and_overrides() -> None:
    all_default = compute_all_effective_limits(time_limit_ms=1000, memory_limit_kb=262144)
    assert all_default["cpp17"] == {"time_limit_ms": 1000, "memory_limit_kb": 262144}
    assert all_default["cpp20"] == {"time_limit_ms": 1000, "memory_limit_kb": 262144}
    assert all_default["go"] == {"time_limit_ms": 1500, "memory_limit_kb": 262144}
    assert all_default["java21"] == {"time_limit_ms": 2000, "memory_limit_kb": 393216}
    assert all_default["python3"] == {"time_limit_ms": 3000, "memory_limit_kb": 393216}

    strict_py = compute_effective_limits(
        time_limit_ms=1000,
        memory_limit_kb=262144,
        language="python3",
        strict_limits=True,
    )
    assert strict_py.time_limit_ms == 1000
    assert strict_py.memory_limit_kb == 262144

    overridden = compute_effective_limits(
        time_limit_ms=1000,
        memory_limit_kb=262144,
        language="python3",
        strict_limits=False,
        language_limit_overrides={"python3": {"time_limit_ms": 4500}},
    )
    assert overridden.time_limit_ms == 4500
    assert overridden.memory_limit_kb == 393216

    with pytest.raises(ValueError, match="Unsupported language"):
        compute_effective_limits(time_limit_ms=1000, memory_limit_kb=262144, language="rust")


def test_source_url_and_markdown_url_validation() -> None:
    assert validate_source_url(None) is None
    assert validate_source_url("   ") is None
    assert (
        validate_source_url("https://codeforces.com/problemset/problem/1000/A")
        == "https://codeforces.com/problemset/problem/1000/A"
    )
    assert validate_source_url("http://example.org/p/1") == "http://example.org/p/1"

    for bad_source in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.com/path",
        "/relative/path",
        "https://evil.com/\nheader",
    ):
        with pytest.raises(ValueError):
            validate_source_url(bad_source)

    for good_md in (
        "https://example.com/a",
        "http://example.com/a",
        "mailto:coach@example.com",
        "/api/v1/assets/11111111-2222-4333-8444-555555555555",
        "/guide.md",
        "./guide.md",
        "./figure.png",
        "../img.png",
        "assets/pic.png",
        "#section-1",
    ):
        assert is_safe_markdown_url(good_md) is True
        assert sanitize_markdown_url(good_md) == good_md

    for bad_md in (
        "",
        "javascript:alert(1)",
        "java\tscript:alert(1)",
        "\tjavascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "vbscript:alert(1)",
        "file:///etc/passwd",
        "http:evil.com",
        "custom:payload",
        "//evil.com/x.png",
        "/\\evil.com",
    ):
        assert is_safe_markdown_url(bad_md) is False
        assert sanitize_markdown_url(bad_md) == ""


def test_statement_payload_enforces_utf8_byte_cap() -> None:
    zh_24k = "测" * 24_000
    assert len(zh_24k.encode("utf-8")) == 72_000
    valid = ProblemStatementPayload(
        lang="zh",
        title="多字节长度测试",
        input_format_md=zh_24k,
        output_format_md=zh_24k,
        constraints_and_hints_md=zh_24k,
    )
    assert valid.input_format_md == zh_24k

    zh_over_cap = "测" * ((MAX_STATEMENT_SECTION_MD_BYTES // 3) + 10)
    assert len(zh_over_cap) < MAX_STATEMENT_SECTION_MD_BYTES
    assert len(zh_over_cap.encode("utf-8")) > MAX_STATEMENT_SECTION_MD_BYTES
    with pytest.raises(ValueError, match="UTF-8 bytes"):
        ProblemStatementPayload(
            lang="zh",
            title="超限测试",
            input_format_md=zh_over_cap,
        )


def test_extract_asset_ids_ngram_query_and_external_search_parsing() -> None:
    id1 = "11111111-2222-4333-8444-555555555555"
    id2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    found = extract_asset_public_ids(
        [
            f"![fig1](/api/v1/assets/{id1.upper()}) and again /api/v1/assets/{id1}",
            f"second ![fig2](/api/v1/assets/{id2}) and invalid /api/v1/assets/not-a-uuid",
        ]
    )
    assert found == [id1, id2]

    assert build_ngram_boolean_query("线段树") == '+"线段树"'
    assert build_ngram_boolean_query("Segment Tree") == '+"Segment" +"Tree"'
    assert build_ngram_boolean_query("+线段树 -foo*") == '+"线段树" +"foo"'
    assert build_ngram_boolean_query("a") is None

    assert parse_external_search_query("CF1000A") == ("codeforces", "1000A")
    assert parse_external_search_query("luogu P1000") == ("luogu", "P1000")
    assert parse_external_search_query("atcoder:abc300_a") == ("atcoder", "abc300_a")
    assert parse_external_search_query("线段树") is None

    assert normalize_slug(" Segment-Tree ") == "segment-tree"
    with pytest.raises(ValueError):
        normalize_slug("../bad_slug")


def test_detect_allowed_image_magic_accepts_four_formats_and_rejects_svg_and_oversized() -> None:
    png_bytes = _make_minimal_png()
    png = detect_allowed_image_magic(png_bytes)
    assert png.mime_type == "image/png"
    assert png.extension == "png"
    assert png.size_bytes == len(png_bytes)

    jpg = detect_allowed_image_magic(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01")
    assert (jpg.mime_type, jpg.extension) == ("image/jpeg", "jpg")

    gif = detect_allowed_image_magic(b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
    assert (gif.mime_type, gif.extension) == ("image/gif", "gif")

    webp = detect_allowed_image_magic(b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00")
    assert (webp.mime_type, webp.extension) == ("image/webp", "webp")

    for bad_payload in (
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
        b"<?xml version='1.0'?><svg></svg>",
        b"<!DOCTYPE svg PUBLIC '-//W3C//DTD SVG 1.1//EN'><svg/>",
        b"<html><body>not an image</body></html>",
        b"random plain text bytes",
    ):
        with pytest.raises(ValueError):
            detect_allowed_image_magic(bad_payload)

    oversized = png_bytes + (b"\x00" * (MAX_ASSET_BYTES - len(png_bytes) + 1))
    with pytest.raises(ValueError, match="maximum allowed size"):
        detect_allowed_image_magic(oversized)


def test_asset_storage_atomic_roundtrip_and_path_traversal_guard(tmp_path: Path) -> None:
    storage = AssetStorage(tmp_path)
    public_id = str(uuid.uuid4())
    rel_path = storage.build_rel_path(public_id, "png")
    payload = _make_minimal_png()

    written = storage.write_bytes(rel_path, payload)
    assert written.is_file()
    assert storage.exists(rel_path) is True
    assert storage.read_bytes(rel_path) == payload
    assert storage.delete(rel_path) is True
    assert storage.delete(rel_path) is False
    assert storage.exists(rel_path) is False

    for bad_path in ("../escape.png", "/etc/passwd", "aa/../../escape.png", "aa\\bb.png"):
        with pytest.raises(ValueError):
            storage.resolve_path(bad_path)

    with pytest.raises(ValueError):
        storage.build_rel_path("not-a-uuid", "png")
    with pytest.raises(ValueError):
        storage.build_rel_path(public_id, "svg")


def test_sweep_orphan_pending_assets_is_deterministic_and_idempotent(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    storage = AssetStorage(tmp_path)
    now = dt.datetime(2026, 12, 5, 12, 0, 0)
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            org = Organization(name="Test Org", slug="test-org")
            session.add(org)
            session.flush()
            teacher = User(
                org_id=org.id,
                username="gc_teacher",
                display_name="GC Teacher",
                password_hash=hash_password("TeacherPass#123"),
                role="teacher",
                status="active",
            )
            session.add(teacher)
            session.flush()
            problem = Problem(
                problem_code="P1001",
                visibility="org_only",
                status="draft",
                origin_org_id=org.id,
                created_by=teacher.id,
                difficulty="easy",
            )
            session.add(problem)
            session.flush()

            payload = _make_minimal_png()
            old_id = str(uuid.uuid4())
            fresh_id = str(uuid.uuid4())
            attached_id = str(uuid.uuid4())

            old_rel = storage.build_rel_path(old_id, "png")
            fresh_rel = storage.build_rel_path(fresh_id, "png")
            attached_rel = storage.build_rel_path(attached_id, "png")
            storage.write_bytes(old_rel, payload)
            storage.write_bytes(fresh_rel, payload)
            storage.write_bytes(attached_rel, payload)

            session.add_all(
                [
                    MediaAsset(
                        public_id=old_id,
                        org_id=org.id,
                        uploaded_by=teacher.id,
                        mime_type="image/png",
                        size_bytes=len(payload),
                        sha256="a" * 64,
                        storage_rel_path=old_rel,
                        status="pending",
                        created_at=now - dt.timedelta(hours=25),
                    ),
                    MediaAsset(
                        public_id=fresh_id,
                        org_id=org.id,
                        uploaded_by=teacher.id,
                        mime_type="image/png",
                        size_bytes=len(payload),
                        sha256="b" * 64,
                        storage_rel_path=fresh_rel,
                        status="pending",
                        created_at=now - dt.timedelta(hours=23),
                    ),
                    MediaAsset(
                        public_id=attached_id,
                        org_id=org.id,
                        uploaded_by=teacher.id,
                        problem_id=problem.id,
                        mime_type="image/png",
                        size_bytes=len(payload),
                        sha256="c" * 64,
                        storage_rel_path=attached_rel,
                        status="attached",
                        created_at=now - dt.timedelta(hours=48),
                        attached_at=now - dt.timedelta(hours=47),
                    ),
                ]
            )
            session.commit()

            swept_1 = sweep_orphan_pending_assets(session, storage, now=now, max_age_hours=24)
            swept_2 = sweep_orphan_pending_assets(session, storage, now=now, max_age_hours=24)

            assert swept_1 == 1
            assert swept_2 == 0
            assert storage.exists(old_rel) is False
            assert storage.exists(fresh_rel) is True
            assert storage.exists(attached_rel) is True

            statuses = {
                row.public_id: row.status
                for row in session.execute(select(MediaAsset)).scalars().all()
            }
            assert statuses == {
                old_id: "deleted",
                fresh_id: "pending",
                attached_id: "attached",
            }
    finally:
        engine.dispose()
