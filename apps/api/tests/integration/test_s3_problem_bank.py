from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import secrets
import struct
import threading
import time
import zlib
from collections.abc import Iterator
from http.cookies import SimpleCookie
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import MediaAsset, Organization, Problem, TestBundle, TopicTag, User
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import Role
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.service import attach_problem_assets
from app.worker import sweep_orphan_pending_assets

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_png() -> bytes:
    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
    raw = b"".join(b"\x00" + (b"\x25\x63\xeb" * 2) for _ in range(2))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _make_jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _make_gif() -> bytes:
    return b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"


def _make_webp() -> bytes:
    return b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x00\x30\x01\x00\x9d\x01\x2a\x01\x00\x01\x00\x00\x00\x00\x00"


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=15.0, follow_redirects=False)
        self.session_id: str | None = None

    def __enter__(self) -> _SessionClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self._client.close()

    def _sync_cookie(self, response: httpx.Response) -> None:
        for header_val in response.headers.get_list("set-cookie"):
            parsed = SimpleCookie()
            parsed.load(header_val)
            morsel = parsed.get(self._cookie_name)
            if morsel is None:
                continue
            max_age = morsel["max-age"]
            if morsel.value == "" or (max_age and str(max_age).strip() == "0"):
                self.session_id = None
            else:
                self.session_id = morsel.value

    def request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        files: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(
            method,
            f"{_api_base_url()}{path}",
            json=json,
            files=files,
            headers=req_headers,
        )
        self._sync_cookie(response)
        return response

    def get(self, path: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("GET", path, headers=headers)

    def post(
        self,
        path: str,
        *,
        json: object | None = None,
        files: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("POST", path, json=json, files=files, headers=headers)

    def patch(
        self,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("PATCH", path, json=json, headers=headers)

    def delete(self, path: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("DELETE", path, headers=headers)


def _login(cookie_name: str, username: str, password: str) -> _SessionClient:
    client = _SessionClient(cookie_name)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return client


@pytest.fixture(scope="module")
def s3_env() -> Iterator[dict[str, object]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    run_seed(engine, settings)

    suffix = secrets.token_hex(4)
    pw = "S3IntPass#2026"
    pw_hash = hash_password(pw)

    with Session(engine) as session:
        org_a = Organization(name=f"S3 Alpha {suffix}", slug=f"s3-alpha-{suffix}")
        org_b = Organization(name=f"S3 Beta {suffix}", slug=f"s3-beta-{suffix}")
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(org_id: int | None, uname: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=uname,
                display_name=uname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            session.add(u)
            session.flush()
            return u

        super_admin = mk_user(None, f"s3_sa_{suffix}", "super_admin")
        org_admin_a = mk_user(org_a.id, f"s3_oa_a_{suffix}", "org_admin")
        teacher_a1 = mk_user(org_a.id, f"s3_t_a1_{suffix}", "teacher")
        teacher_a2 = mk_user(org_a.id, f"s3_t_a2_{suffix}", "teacher")
        student_a = mk_user(org_a.id, f"s3_s_a_{suffix}", "student")
        rate_teacher = mk_user(org_a.id, f"s3_rate_{suffix}", "teacher")

        org_admin_b = mk_user(org_b.id, f"s3_oa_b_{suffix}", "org_admin")
        teacher_b = mk_user(org_b.id, f"s3_t_b_{suffix}", "teacher")
        student_b = mk_user(org_b.id, f"s3_s_b_{suffix}", "student")

        session.commit()
        ctx: dict[str, object] = {
            "settings": settings,
            "engine": engine,
            "redis": redis_clients,
            "suffix": suffix,
            "password": pw,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "super_admin": super_admin.username,
            "super_admin_id": super_admin.id,
            "org_admin_a": org_admin_a.username,
            "teacher_a1": teacher_a1.username,
            "teacher_a1_id": teacher_a1.id,
            "teacher_a2": teacher_a2.username,
            "student_a": student_a.username,
            "rate_teacher": rate_teacher.username,
            "org_admin_b": org_admin_b.username,
            "teacher_b": teacher_b.username,
            "student_b": student_b.username,
        }

    try:
        yield ctx
    finally:
        redis_clients.close()
        engine.dispose()


def _attach_dummy_test_bundle(engine: Engine, problem_id: int, uploaded_by: int, tag: str) -> int:
    bundle_id = f"bundle-{problem_id}-{tag}"
    storage_rel = f"{bundle_id}/1"
    testcases_dir = Path(Settings().testcases_dir)
    bundle_dir = testcases_dir / storage_rel
    cases_dir = bundle_dir / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    in_bytes = b"1 2\n"
    out_bytes = b"3\n"
    (cases_dir / "1.in").write_bytes(in_bytes)
    (cases_dir / "1.out").write_bytes(out_bytes)
    manifest = {
        "schema_version": "1.0",
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "1",
                "input_file": "cases/1.in",
                "output_file": "cases/1.out",
                "input_sha256": hashlib.sha256(in_bytes).hexdigest(),
                "output_sha256": hashlib.sha256(out_bytes).hexdigest(),
            }
        ],
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    (bundle_dir / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    with Session(engine) as session:
        bundle = TestBundle(
            problem_id=problem_id,
            bundle_id=bundle_id,
            version=1,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=len(in_bytes) + len(out_bytes),
            manifest_sha256=manifest_sha256,
            storage_path=storage_rel,
            uploaded_by=uploaded_by,
        )
        session.add(bundle)
        session.flush()
        problem = session.get(Problem, problem_id)
        assert problem is not None
        problem.active_test_bundle_id = bundle.id
        session.commit()
        return bundle.id


def test_mysql_schema_has_generated_column_and_ngram_fulltext(s3_env: dict[str, object]) -> None:
    engine: Engine = s3_env["engine"]  # type: ignore[assignment]
    with engine.connect() as conn:
        problems_ddl = conn.execute(text("SHOW CREATE TABLE problems")).fetchone()[1]
        stmt_ddl = conn.execute(text("SHOW CREATE TABLE problem_statements")).fetchone()[1]

    assert "dedup_scope_org_id" in problems_ddl
    assert "GENERATED ALWAYS AS" in problems_ddl
    assert "STORED" in problems_ddl
    assert "ft_problem_statements_title" in stmt_ddl
    assert "FULLTEXT" in stmt_ddl
    assert "WITH PARSER `ngram`" in stmt_ddl
    for col in ("description_md", "input_format_md", "output_format_md", "constraints_and_hints_md"):
        assert f"`{col}` mediumtext" in stmt_ddl.lower(), stmt_ddl


def test_topic_tags_seeded_and_super_admin_crud(s3_env: dict[str, object]) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]

    with (
        _login(settings.session_cookie_name, s3_env["super_admin"], pw) as sa,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as teacher,  # type: ignore[arg-type]
    ):
        tags_resp = teacher.get("/api/v1/topic-tags")
        assert tags_resp.status_code == 200
        tags = tags_resp.json()
        by_slug = {t["slug"]: t for t in tags}
        assert "data-structures" in by_slug
        assert "segment-tree" in by_slug
        assert by_slug["segment-tree"]["parent_id"] == by_slug["data-structures"]["id"]

        forbidden = teacher.post(
            "/api/v1/admin/topic-tags",
            json={"slug": f"nope-{suffix}", "name": "Nope"},
        )
        assert forbidden.status_code == 403

        created_cat = sa.post(
            "/api/v1/admin/topic-tags",
            json={"slug": f"cat-{suffix}", "name": f"自定义大类 {suffix}", "aliases": ["Custom"]},
        )
        assert created_cat.status_code == 201, created_cat.text
        cat_id = created_cat.json()["id"]

        created_child = sa.post(
            "/api/v1/admin/topic-tags",
            json={
                "parent_id": cat_id,
                "slug": f"child-{suffix}",
                "name": f"自定义算法 {suffix}",
            },
        )
        assert created_child.status_code == 201, created_child.text
        child_id = created_child.json()["id"]

        grandchild = sa.post(
            "/api/v1/admin/topic-tags",
            json={"parent_id": child_id, "slug": f"gc-{suffix}", "name": "Too Deep"},
        )
        assert grandchild.status_code == 422

        del_parent = sa.delete(f"/api/v1/admin/topic-tags/{cat_id}")
        assert del_parent.status_code == 409

        patched = sa.patch(
            f"/api/v1/admin/topic-tags/{child_id}",
            json={"name": f"已更新算法 {suffix}", "aliases": ["UpdatedAlgo"]},
        )
        assert patched.status_code == 200
        assert patched.json()["aliases"] == ["UpdatedAlgo"]

        assert sa.delete(f"/api/v1/admin/topic-tags/{child_id}").status_code == 204
        assert sa.delete(f"/api/v1/admin/topic-tags/{cat_id}").status_code == 204


def test_dedup_scope_org_id_uniqueness_public_vs_multi_org(s3_env: dict[str, object]) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]
    ext_id = f"1000A_{suffix}"

    def make_payload(visibility: str, title: str) -> dict[str, object]:
        return {
            "visibility": visibility,
            "difficulty": "medium",
            "source_platform": "codeforces",
            "external_id": ext_id,
            "statements": [{"lang": "en", "title": title, "description_md": "desc"}],
        }

    with (
        _login(settings.session_cookie_name, s3_env["super_admin"], pw) as sa,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_b"], pw) as tb,  # type: ignore[arg-type]
    ):
        r_forbid = ta.post("/api/v1/teach/problems", json=make_payload("platform_public", "No"))
        assert r_forbid.status_code == 403

        r_pub1 = sa.post("/api/v1/admin/problems", json=make_payload("platform_public", "Pub 1"))
        assert r_pub1.status_code == 201, r_pub1.text
        r_pub2 = sa.post("/api/v1/admin/problems", json=make_payload("platform_public", "Pub 2"))
        assert r_pub2.status_code == 409

        r_org_a = ta.post("/api/v1/teach/problems", json=make_payload("org_only", "Org A Copy"))
        assert r_org_a.status_code == 201, r_org_a.text
        r_org_b = tb.post("/api/v1/teach/problems", json=make_payload("org_only", "Org B Copy"))
        assert r_org_b.status_code == 201, r_org_b.text

        r_org_a_dup = ta.post("/api/v1/teach/problems", json=make_payload("private", "Org A Dup"))
        assert r_org_a_dup.status_code == 409


def test_problem_visibility_cross_org_404_and_ngram_search(s3_env: dict[str, object]) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    engine: Engine = s3_env["engine"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]

    with (
        _login(settings.session_cookie_name, s3_env["super_admin"], pw) as sa,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta1,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_a2"], pw) as ta2,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["org_admin_a"], pw) as oaa,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["student_a"], pw) as stu_a,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_b"], pw) as tb,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["student_b"], pw) as stu_b,  # type: ignore[arg-type]
    ):
        tags = {t["slug"]: t["id"] for t in sa.get("/api/v1/topic-tags").json()}
        ds_cat_id = tags["data-structures"]
        segtree_id = tags["segment-tree"]
        shortest_id = tags["shortest-path"]

        pub_resp = sa.post(
            "/api/v1/admin/problems",
            json={
                "visibility": "platform_public",
                "difficulty": "hard",
                "source_platform": "luogu",
                "external_id": f"P3372_{suffix}",
                "source_url": "https://www.luogu.com.cn/problem/P3372",
                "contest_series": "NOIP",
                "contest_year": 2025,
                "tag_ids": [segtree_id],
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"线段树区间求和模板 {suffix}",
                        "description_md": "维护 $a_1 \\dots a_n$",
                        "samples": [{"input": "5 1\n1 2 3 4 5\n", "output": "15\n"}],
                    },
                    {
                        "lang": "en",
                        "title": f"Segment Tree Range Sum {suffix}",
                        "description_md": "Maintain range sums.",
                        "samples": [{"input": "5 1\n1 2 3 4 5\n", "output": "15\n"}],
                    },
                ],
            },
        )
        assert pub_resp.status_code == 201, pub_resp.text
        pub = pub_resp.json()
        pub_code = pub["problem_code"]
        assert pub_code.startswith("P")
        assert pub["status"] == "draft"
        assert pub["has_test_bundle"] is False

        assert sa.post(f"/api/v1/admin/problems/{pub_code}/publish").status_code == 422

        assert stu_a.get(f"/api/v1/problems/{pub_code}").status_code == 404

        _attach_dummy_test_bundle(engine, pub["id"], s3_env["super_admin_id"], f"pub-{suffix}")  # type: ignore[arg-type]
        pub_ok = sa.post(f"/api/v1/admin/problems/{pub_code}/publish")
        assert pub_ok.status_code == 200, pub_ok.text
        assert pub_ok.json()["status"] == "published"

        org_a_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "medium",
                "source_platform": "codeforces",
                "external_id": f"20C_{suffix}",
                "contest_series": "CSP-S",
                "contest_year": 2024,
                "tag_ids": [shortest_id],
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"单源最短路 Dijkstra {suffix}",
                        "description_md": "求 $1$ 到 $n$ 最短路。",
                    }
                ],
            },
        )
        assert org_a_resp.status_code == 201, org_a_resp.text
        org_a_prob = org_a_resp.json()
        org_a_code = org_a_prob["problem_code"]
        _attach_dummy_test_bundle(engine, org_a_prob["id"], s3_env["teacher_a1_id"], f"oa-{suffix}")  # type: ignore[arg-type]
        assert ta1.post(f"/api/v1/teach/problems/{org_a_code}/publish").status_code == 200

        priv_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "private",
                "difficulty": "easy",
                "statements": [{"lang": "zh", "title": f"私有草稿 {suffix}", "description_md": "secret"}],
            },
        )
        assert priv_resp.status_code == 201, priv_resp.text
        priv_code = priv_resp.json()["problem_code"]

        assert ta1.get(f"/api/v1/problems/{priv_code}").status_code == 200
        assert oaa.get(f"/api/v1/problems/{priv_code}").status_code == 200
        assert ta2.get(f"/api/v1/problems/{priv_code}").status_code == 404
        assert stu_a.get(f"/api/v1/problems/{priv_code}").status_code == 404
        assert tb.get(f"/api/v1/problems/{priv_code}").status_code == 404
        assert tb.get(f"/api/v1/teach/problems/{priv_code}").status_code == 404

        assert stu_a.get(f"/api/v1/problems/{org_a_code}").status_code == 200
        assert stu_b.get(f"/api/v1/problems/{org_a_code}").status_code == 404
        assert tb.get(f"/api/v1/problems/{org_a_code}").status_code == 404
        assert tb.get(f"/api/v1/teach/problems/{org_a_code}").status_code == 404

        r_zh = stu_a.get("/api/v1/problems?q=线段树")
        assert r_zh.status_code == 200
        assert pub_code in [x["problem_code"] for x in r_zh.json()["items"]]

        r_en = stu_a.get("/api/v1/problems?q=Segment+Tree")
        assert r_en.status_code == 200
        assert pub_code in [x["problem_code"] for x in r_en.json()["items"]]

        r_sp = stu_a.get("/api/v1/problems?q=最短路")
        assert r_sp.status_code == 200
        assert org_a_code in [x["problem_code"] for x in r_sp.json()["items"]]
        r_sp_b = stu_b.get("/api/v1/problems?q=最短路")
        assert org_a_code not in [x["problem_code"] for x in r_sp_b.json()["items"]]

        r_code = stu_a.get(f"/api/v1/problems?q={pub_code}")
        assert [x["problem_code"] for x in r_code.json()["items"]] == [pub_code]
        r_cf = stu_a.get(f"/api/v1/problems?q=CF20C_{suffix}")
        assert [x["problem_code"] for x in r_cf.json()["items"]] == [org_a_code]

        r_cat = stu_a.get(f"/api/v1/problems?tag_ids={ds_cat_id}&difficulty=hard&contest_series=NOIP&contest_year=2025")
        assert r_cat.status_code == 200
        assert pub_code in [x["problem_code"] for x in r_cat.json()["items"]]

        assert ta1.post(f"/api/v1/teach/problems/{org_a_code}/archive").status_code == 200
        assert stu_a.get(f"/api/v1/problems/{org_a_code}").status_code == 404
        assert org_a_code not in [x["problem_code"] for x in stu_a.get("/api/v1/problems?q=最短路").json()["items"]]
        assert ta1.post(f"/api/v1/teach/problems/{org_a_code}/restore").status_code == 200


def test_media_assets_magic_bytes_size_rate_limit_auth_storage_and_gc(
    s3_env: dict[str, object],
) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    engine: Engine = s3_env["engine"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]
    org_a_id: int = s3_env["org_a_id"]  # type: ignore[assignment]

    png = _make_png()
    jpg = _make_jpeg()
    gif = _make_gif()
    webp = _make_webp()

    with (
        _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta1,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["student_a"], pw) as stu_a,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["teacher_b"], pw) as tb,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["student_b"], pw) as stu_b,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, s3_env["rate_teacher"], pw) as rate_t,  # type: ignore[arg-type]
    ):
        r_stu_up = stu_a.post("/api/v1/assets", files={"file": ("a.png", png, "image/png")})
        assert r_stu_up.status_code == 403

        for fname, payload, expected_mime in (
            ("a.png", png, "image/png"),
            ("b.jpg", jpg, "image/jpeg"),
            ("c.webp", webp, "image/webp"),
            ("d.gif", gif, "image/gif"),
        ):
            r = ta1.post("/api/v1/assets", files={"file": (fname, payload, "application/octet-stream")})
            assert r.status_code == 201, f"{fname}: {r.text}"
            assert r.json()["mime_type"] == expected_mime

        svg_payload = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        r_svg = ta1.post("/api/v1/assets", files={"file": ("disguised.png", svg_payload, "image/png")})
        assert r_svg.status_code == 400
        assert r_svg.json()["code"] == "INVALID_IMAGE_FORMAT"

        oversized = png + (b"\x00" * (5 * 1024 * 1024))
        r_big = ta1.post("/api/v1/assets", files={"file": ("huge.png", oversized, "image/png")})
        assert r_big.status_code == 413

        with Session(engine) as session:
            before_storage = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]

        up = ta1.post("/api/v1/assets", files={"file": ("diagram.png", png, "image/png")})
        assert up.status_code == 201
        asset_id = up.json()["public_id"]
        asset_url = up.json()["url"]

        r_pend_t = ta1.get(asset_url)
        assert r_pend_t.status_code == 200
        assert r_pend_t.headers["x-content-type-options"] == "nosniff"
        assert "private" in r_pend_t.headers["cache-control"].lower()
        assert "no-store" in r_pend_t.headers["cache-control"].lower()
        assert r_pend_t.headers["pragma"].lower() == "no-cache"
        assert "cookie" in r_pend_t.headers["vary"].lower()
        assert r_pend_t.headers["content-type"].startswith("image/png")
        assert stu_a.get(asset_url).status_code == 404
        assert tb.get(asset_url).status_code == 404

        r_hijack = tb.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {"lang": "zh", "title": "Hijack", "description_md": f"![x]({asset_url})"}
                ],
            },
        )
        assert r_hijack.status_code == 404

        prob_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"带图题目 {suffix}",
                        "description_md": f"如图所示：\n\n![fig]({asset_url})",
                    }
                ],
            },
        )
        assert prob_resp.status_code == 201, prob_resp.text
        prob = prob_resp.json()

        with Session(engine) as session:
            after_storage = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]
            asset_row = session.execute(
                select(MediaAsset).where(MediaAsset.public_id == asset_id)
            ).scalar_one()
            assert asset_row.status == "attached"
            assert asset_row.problem_id == prob["id"]
            assert asset_row.attached_at is not None
        assert after_storage == before_storage + len(png)

        resave = ta1.patch(
            f"/api/v1/teach/problems/{prob['problem_code']}",
            json={
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"带图题目更新 {suffix}",
                        "description_md": f"如图所示：\n\n![fig]({asset_url})",
                    }
                ]
            },
        )
        assert resave.status_code == 200
        with Session(engine) as session:
            assert session.get(Organization, org_a_id).storage_used_bytes == after_storage  # type: ignore[union-attr]

        assert stu_a.get(asset_url).status_code == 404

        _attach_dummy_test_bundle(engine, prob["id"], s3_env["teacher_a1_id"], f"img-{suffix}")  # type: ignore[arg-type]
        assert ta1.post(f"/api/v1/teach/problems/{prob['problem_code']}/publish").status_code == 200

        r_stu_ok = stu_a.get(asset_url)
        assert r_stu_ok.status_code == 200
        assert r_stu_ok.content == png
        assert r_stu_ok.headers["x-content-type-options"] == "nosniff"
        assert "private" in r_stu_ok.headers["cache-control"].lower()
        assert "no-store" in r_stu_ok.headers["cache-control"].lower()
        assert r_stu_ok.headers["pragma"].lower() == "no-cache"
        assert "cookie" in r_stu_ok.headers["vary"].lower()
        assert stu_b.get(asset_url).status_code == 404
        assert tb.get(asset_url).status_code == 404

        for i in range(30):
            r_ok = rate_t.post("/api/v1/assets", files={"file": (f"r{i}.png", png, "image/png")})
            assert r_ok.status_code == 201, f"upload #{i + 1} failed: {r_ok.text}"
        r_limited = rate_t.post("/api/v1/assets", files={"file": ("r31.png", png, "image/png")})
        assert r_limited.status_code == 429
        assert int(r_limited.headers.get("retry-after", "0")) >= 1

        orphan_up = ta1.post("/api/v1/assets", files={"file": ("orphan.png", png, "image/png")})
        assert orphan_up.status_code == 201
        orphan_id = orphan_up.json()["public_id"]

        storage = AssetStorage(settings.assets_dir)
        with Session(engine) as session:
            orphan_row = session.execute(
                select(MediaAsset).where(MediaAsset.public_id == orphan_id)
            ).scalar_one()
            orphan_rel = orphan_row.storage_rel_path
            assert storage.exists(orphan_rel) is True
            orphan_row.created_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(
                hours=25
            )
            session.commit()

            swept = sweep_orphan_pending_assets(session, storage, max_age_hours=24)
            assert swept >= 1

        assert storage.exists(orphan_rel) is False
        assert ta1.get(f"/api/v1/assets/{orphan_id}").status_code == 404
        assert stu_a.get(asset_url).status_code == 200


def test_patch_problem_returns_fresh_statements_and_tags_after_delete_and_replace(
    s3_env: dict[str, object],
) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]

    with _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta1:  # type: ignore[arg-type]
        tags = {t["slug"]: t["id"] for t in ta1.get("/api/v1/topic-tags").json()}
        segtree_id = tags["segment-tree"]
        shortest_id = tags["shortest-path"]
        knapsack_id = tags["knapsack-dp"]

        created_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "medium",
                "tag_ids": [segtree_id],
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"原始中文标题 {suffix}",
                        "description_md": "old zh desc",
                    },
                    {
                        "lang": "en",
                        "title": f"Original English Title {suffix}",
                        "description_md": "old en desc",
                    },
                ],
            },
        )
        assert created_resp.status_code == 201, created_resp.text
        created = created_resp.json()
        code = created["problem_code"]
        assert sorted(created["available_langs"]) == ["en", "zh"]
        assert [t["id"] for t in created["tags"]] == [segtree_id]

        updated_title = f"仅保留中文标题 {suffix}"
        patch_resp = ta1.patch(
            f"/api/v1/teach/problems/{code}",
            json={
                "tag_ids": [shortest_id, knapsack_id],
                "statements": [
                    {
                        "lang": "zh",
                        "title": updated_title,
                        "description_md": "updated zh desc",
                    }
                ],
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()

        assert patched["available_langs"] == ["zh"]
        assert [s["lang"] for s in patched["statements"]] == ["zh"]
        assert patched["statements"][0]["title"] == updated_title
        assert patched["statements"][0]["description_md"] == "updated zh desc"
        assert {t["id"] for t in patched["tags"]} == {shortest_id, knapsack_id}
        assert segtree_id not in {t["id"] for t in patched["tags"]}

        fetched_resp = ta1.get(f"/api/v1/teach/problems/{code}")
        assert fetched_resp.status_code == 200, fetched_resp.text
        fetched = fetched_resp.json()
        assert patched["available_langs"] == fetched["available_langs"]
        assert patched["statements"] == fetched["statements"]
        assert patched["tags"] == fetched["tags"]


def test_multibyte_chinese_statement_sections_succeed_and_overcap_returns_422(
    s3_env: dict[str, object],
) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]

    zh_24k = "测" * 24_000
    assert len(zh_24k.encode("utf-8")) == 72_000
    zh_24k_updated = "题" * 24_000
    zh_over_cap = "超" * 90_000
    assert len(zh_over_cap.encode("utf-8")) == 270_000

    with _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta1:  # type: ignore[arg-type]
        create_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"长中文题面测试 {suffix}",
                        "description_md": "短题面",
                        "input_format_md": zh_24k,
                        "output_format_md": zh_24k,
                        "constraints_and_hints_md": zh_24k,
                    }
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert created["statements"][0]["input_format_md"] == zh_24k
        assert created["statements"][0]["output_format_md"] == zh_24k
        assert created["statements"][0]["constraints_and_hints_md"] == zh_24k

        patch_resp = ta1.patch(
            f"/api/v1/teach/problems/{created['problem_code']}",
            json={
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"长中文题面更新 {suffix}",
                        "description_md": "短题面",
                        "input_format_md": zh_24k_updated,
                        "output_format_md": zh_24k,
                        "constraints_and_hints_md": zh_24k,
                    }
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert patch_resp.json()["statements"][0]["input_format_md"] == zh_24k_updated

        overcap_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"超长字节限制测试 {suffix}",
                        "description_md": "ok",
                        "input_format_md": zh_over_cap,
                    }
                ],
            },
        )
        assert overcap_resp.status_code == 422, overcap_resp.text


def test_orphan_gc_skips_asset_attached_between_discovery_and_claim(
    s3_env: dict[str, object],
) -> None:
    settings: Settings = s3_env["settings"]  # type: ignore[assignment]
    engine: Engine = s3_env["engine"]  # type: ignore[assignment]
    pw: str = s3_env["password"]  # type: ignore[assignment]
    suffix: str = s3_env["suffix"]  # type: ignore[assignment]
    teacher_a1_id: int = s3_env["teacher_a1_id"]  # type: ignore[assignment]

    png = _make_png()
    storage = AssetStorage(settings.assets_dir)

    with _login(settings.session_cookie_name, s3_env["teacher_a1"], pw) as ta1:  # type: ignore[arg-type]
        up = ta1.post("/api/v1/assets", files={"file": ("race.png", png, "image/png")})
        assert up.status_code == 201, up.text
        asset_id = up.json()["public_id"]
        asset_url = up.json()["url"]

        prob_resp = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {"lang": "zh", "title": f"并发竞态测试 {suffix}", "description_md": "init"}
                ],
            },
        )
        assert prob_resp.status_code == 201, prob_resp.text
        prob = prob_resp.json()

        with Session(engine) as prep_session:
            row = prep_session.execute(
                select(MediaAsset).where(MediaAsset.public_id == asset_id)
            ).scalar_one()
            rel_path = row.storage_rel_path
            row.created_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(
                hours=25
            )
            prep_session.commit()

        assert storage.exists(rel_path) is True

        gc_outcome: dict[str, object] = {}

        def _run_gc() -> None:
            try:
                with Session(engine) as gc_session:
                    gc_outcome["swept"] = sweep_orphan_pending_assets(
                        gc_session, storage, max_age_hours=24
                    )
            except Exception as exc:  # pragma: no cover
                gc_outcome["error"] = exc

        with Session(engine) as attach_session:
            prob_row = attach_session.get(Problem, prob["id"])
            assert prob_row is not None
            attached = attach_problem_assets(
                attach_session,
                problem=prob_row,
                actor_user_id=teacher_a1_id,
                actor_role=Role.TEACHER,
                markdown_texts=[f"![race]({asset_url})"],
            )
            assert len(attached) == 1

            gc_thread = threading.Thread(target=_run_gc, daemon=True)
            gc_thread.start()

            gc_blocked_on_claim = False
            deadline = time.monotonic() + 5.0
            with engine.connect() as observer_conn:
                while time.monotonic() < deadline:
                    info_rows = (
                        observer_conn.execute(
                            text(
                                "SELECT INFO FROM information_schema.processlist "
                                "WHERE INFO LIKE '%UPDATE media_assets%'"
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if any("status" in str(info) and "deleted" in str(info) for info in info_rows):
                        gc_blocked_on_claim = True
                        break
                    time.sleep(0.025)

            attach_session.commit()
            gc_thread.join(timeout=10.0)

        assert gc_blocked_on_claim is True, "expected GC to discover candidate and wait on row claim"
        assert "error" not in gc_outcome, gc_outcome.get("error")
        assert gc_outcome.get("swept") == 0
        assert storage.exists(rel_path) is True

        with Session(engine) as verify_session:
            final_asset = verify_session.execute(
                select(MediaAsset).where(MediaAsset.public_id == asset_id)
            ).scalar_one()
            assert final_asset.status == "attached"
            assert final_asset.problem_id == prob["id"]

        fetch_after = ta1.get(asset_url)
        assert fetch_after.status_code == 200
        assert fetch_after.content == png

        up2 = ta1.post("/api/v1/assets", files={"file": ("race-swept.png", png, "image/png")})
        assert up2.status_code == 201, up2.text
        asset2_id = up2.json()["public_id"]
        asset2_url = up2.json()["url"]
        with Session(engine) as session2:
            row2 = session2.execute(
                select(MediaAsset).where(MediaAsset.public_id == asset2_id)
            ).scalar_one()
            rel2 = row2.storage_rel_path
            row2.created_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(
                hours=25
            )
            session2.commit()
            assert sweep_orphan_pending_assets(session2, storage, max_age_hours=24) == 1

        assert storage.exists(rel2) is False
        r_attach_deleted = ta1.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "zh",
                        "title": f"已回收图片测试 {suffix}",
                        "description_md": f"![gone]({asset2_url})",
                    }
                ],
            },
        )
        assert r_attach_deleted.status_code == 404
        assert r_attach_deleted.json()["code"] == "ASSET_NOT_FOUND"
