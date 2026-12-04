from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image

from alg_crawl.assets import normalize_image_bytes, rasterize_svg_to_png, sanitize_svg_bytes
from alg_crawl.markdown_pipeline import (
    assert_no_raw_html,
    convert_html_to_markdown,
    normalize_markdown_with_embedded_html,
)
from alg_crawl.models import RawHtmlDetectedError


def test_math_placeholders_protect_underscores_and_asterisks_in_html_conversion() -> None:
    html = (
        "<p>Compute $$$a_i * b_j + c_{k_1} * d_{k_2}$$$ and "
        "<var>x_1 * y_2</var> while keeping <strong>bold</strong>.</p>"
    )
    res = convert_html_to_markdown(html)
    assert "$a_i * b_j + c_{k_1} * d_{k_2}$" in res.markdown
    assert "$x_1 * y_2$" in res.markdown
    assert "**bold**" in res.markdown
    assert_no_raw_html(res.markdown)


def test_raw_html_post_check_rejects_tags_outside_code_and_allows_math_and_fences() -> None:
    safe_md = (
        "When $a < b$ and $x > y$, print `<table>`.\n\n"
        "```html\n<div class='ok'>inside fence</div>\n```\n\n"
        "$$\n0 < x < 10^9\n$$\n"
    )
    assert_no_raw_html(safe_md)

    for bad in (
        "Hello <table><tr><td>x</td></tr></table>",
        "Line break <br> here",
        "Sneaky <script>alert(1)</script>",
        "Unclosed <!-- comment",
    ):
        with pytest.raises(RawHtmlDetectedError):
            assert_no_raw_html(bad)


def test_embedded_html_in_markdown_and_literal_angle_brackets_stay_safe() -> None:
    html = "<p>Include &lt;iostream&gt; and drop <a href='javascript:alert(1)'>click</a>.</p>"
    res = convert_html_to_markdown(html)
    assert "javascript:" not in res.markdown
    assert "click" in res.markdown
    assert_no_raw_html(res.markdown)

    luogu_md = "- Item 1 with <b>bold</b>\n- Item 2 with $a < b$\n\n<table><tr><th colspan='2'>H</th></tr><tr><td>1</td><td>2</td></tr></table>"
    md_res = normalize_markdown_with_embedded_html(luogu_md)
    assert "- Item 1 with **bold**" in md_res.markdown
    assert "- Item 2 with $a < b$" in md_res.markdown
    assert "complex_table_downgraded" in md_res.warnings
    assert "<table>" not in md_res.markdown
    assert_no_raw_html(md_res.markdown)


def test_svg_sanitization_strips_scripts_and_external_href_before_png_rasterization(
    fixtures_dir: Path,
) -> None:
    raw_svg = (fixtures_dir / "assets" / "diagram.svg").read_bytes()
    sanitized = sanitize_svg_bytes(raw_svg)
    assert "<script" not in sanitized.lower()
    assert "onclick" not in sanitized.lower()

    png_bytes = rasterize_svg_to_png(raw_svg)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    img = Image.open(io.BytesIO(png_bytes))
    assert img.format == "PNG"
    assert img.size == (160, 90)


def test_oversized_image_over_5mib_is_compressed_and_flagged() -> None:
    img = Image.frombytes("RGB", (1600, 1400), os.urandom(1600 * 1400 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=0)
    raw = buf.getvalue()
    assert len(raw) > 5 * 1024 * 1024

    final_bytes, mime, ext, rasterized_svg, compressed = normalize_image_bytes(
        raw, content_type="image/png", source_ref="huge.png"
    )
    assert compressed is True
    assert rasterized_svg is False
    assert len(final_bytes) <= 5 * 1024 * 1024
    assert mime in ("image/png", "image/jpeg", "image/webp")
    assert ext in ("png", "jpg", "webp")
