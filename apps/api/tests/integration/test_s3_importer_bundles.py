from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import stat
import struct
import zipfile
import zlib
from collections.abc import Iterator
from http.cookies import SimpleCookie
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import MediaAsset, Organization, Problem, TestBundle, User
from app.modules.auth.passwords import hash_password

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_png() -> bytes:
    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
    raw = b"".join(b"\x00" + (b"\x25\x63\xeb" * 4) for _ in range(4))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_symlink_zip(link_name: str, target: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo(link_name)
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, target.encode("utf-8"))
    return buf.getvalue()


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=20.0, follow_redirects=False)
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
        data: object | None = None,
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
            data=data,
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
        data: object | None = None,
        files: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("POST", path, json=json, data=data, files=files, headers=headers)

    def patch(
        self,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("PATCH", path, json=json, headers=headers)


def _login(cookie_name: str, username: str, password: str) -> _SessionClient:
    client = _SessionClient(cookie_name)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return client


def _sample_item(ext_id: str, title: str, **extra: object) -> dict[str, object]:
    item: dict[str, object] = {
        "source_platform": "codeforces",
        "external_id": ext_id,
        "title": title,
        "time_limit_ms": 1000,
        "memory_limit_kb": 262144,
        "difficulty": "medium",
        "statement": {
            "description": f"Solve problem {ext_id} with $n \\le 10^5$.",
            "input_format": "Two integers $a, b$.",
            "output_format": "One integer $a + b$.",
            "constraints_and_hints": "$|a|, |b| \\le 10^9$.",
        },
        "samples": [{"input": "1 2\n", "output": "3\n"}],
    }
    item.update(extra)
    return item


@pytest.fixture(scope="module")
def importer_env() -> Iterator[dict[str, object]]:
    settings = Settings()
    engine = create_db_engine(settings)
    run_seed(engine, settings)

    suffix = secrets.token_hex(4)
    pw = "S3ImpPass#2026"
    pw_hash = hash_password(pw)

    with Session(engine) as session:
        org_a = Organization(name=f"Importer Alpha {suffix}", slug=f"imp-alpha-{suffix}")
        org_b = Organization(name=f"Importer Beta {suffix}", slug=f"imp-beta-{suffix}")
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(org_id: int | None, uname: str, role: str) -> User:
            user = User(
                org_id=org_id,
                username=uname,
                display_name=uname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            session.add(user)
            session.flush()
            return user

        sa = mk_user(None, f"imp_sa_{suffix}", "super_admin")
        oa_a = mk_user(org_a.id, f"imp_oa_a_{suffix}", "org_admin")
        t_a = mk_user(org_a.id, f"imp_t_a_{suffix}", "teacher")
        s_a = mk_user(org_a.id, f"imp_s_a_{suffix}", "student")
        t_b = mk_user(org_b.id, f"imp_t_b_{suffix}", "teacher")
        s_b = mk_user(org_b.id, f"imp_s_b_{suffix}", "student")
        session.commit()

        ctx: dict[str, object] = {
            "settings": settings,
            "engine": engine,
            "suffix": suffix,
            "password": pw,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "super_admin": sa.username,
            "org_admin_a": oa_a.username,
            "teacher_a": t_a.username,
            "student_a": s_a.username,
            "teacher_b": t_b.username,
            "student_b": s_b.username,
        }

    try:
        yield ctx
    finally:
        engine.dispose()


def test_json_and_zip_batch_partial_success_assets_bundles_and_svg_rejection(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    engine: Engine = importer_env["engine"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    org_a_id: int = importer_env["org_a_id"]  # type: ignore[assignment]

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        json_batch = {
            "schema_version": "1.0",
            "problems": [
                _sample_item(
                    f"JSON_OK_{suffix}",
                    f"Valid JSON Import {suffix}",
                    topic_tags=["线段树", "UnknownAlienTag"],
                    auto_generate_tests=True,
                ),
                {
                    "source_platform": "luogu",
                    "external_id": "",
                    "title": "Invalid Missing External ID",
                    "time_limit_ms": 1000,
                    "memory_limit_kb": 262144,
                    "statement": {
                        "description": "d",
                        "input_format": "i",
                        "output_format": "o",
                        "constraints_and_hints": "c",
                    },
                    "samples": [{"input": "1\n", "output": "1\n"}],
                },
            ],
        }
        r_json = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("batch.json", json.dumps(json_batch).encode("utf-8"), "application/json")},
            data={"on_conflict": "skip", "visibility": "org_only", "auto_generate_tests": "true"},
        )
        assert r_json.status_code == 200, r_json.text
        rep_json = r_json.json()
        assert rep_json["total"] == 2
        assert rep_json["created"] == 1
        assert rep_json["failed"] == 1
        assert rep_json["items"][0]["status"] == "created"
        assert rep_json["items"][0]["has_test_bundle"] is False
        assert any("UnknownAlienTag" in w for w in rep_json["items"][0]["warnings"])
        assert rep_json["items"][1]["status"] == "failed"

        ok_code = rep_json["items"][0]["problem_code"]
        detail = ta.get(f"/api/v1/teach/problems/{ok_code}").json()
        assert detail["status"] == "draft"
        assert detail["has_test_bundle"] is False
        assert "segment-tree" in [t["slug"] for t in detail["tags"]]

        png_bytes = _make_png()
        with Session(engine) as session:
            storage_before = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]

        good_ext = f"ZIP_OK_{suffix}"
        svg_ext = f"ZIP_SVG_{suffix}"
        zip_bytes = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        "problems": [
                            _sample_item(
                                good_ext,
                                f"Bundled Image & Cases {suffix}",
                                statement={
                                    "description": f"Look at ![fig](assets/{good_ext}/graph.png).",
                                    "input_format": "Two ints.",
                                    "output_format": "Sum.",
                                    "constraints_and_hints": "$n \\le 10^5$.",
                                },
                            ),
                            _sample_item(
                                svg_ext,
                                f"Disallowed SVG {suffix}",
                                statement={
                                    "description": f"Bad ![svg](assets/{svg_ext}/evil.svg).",
                                    "input_format": "x",
                                    "output_format": "y",
                                    "constraints_and_hints": "z",
                                },
                            ),
                        ],
                    }
                ).encode("utf-8"),
                f"assets/{good_ext}/graph.png": png_bytes,
                f"testcases/{good_ext}/1.in": b"2 3\n",
                f"testcases/{good_ext}/1.out": b"5\n",
                f"testcases/{good_ext}/2.in": b"10 15\n",
                f"testcases/{good_ext}/2.out": b"25\n",
                f"assets/{svg_ext}/evil.svg": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            }
        )
        r_zip = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("bundle.zip", zip_bytes, "application/zip")},
            data={"visibility": "org_only"},
        )
        assert r_zip.status_code == 200, r_zip.text
        rep_zip = r_zip.json()
        assert rep_zip["created"] == 1
        assert rep_zip["failed"] == 1
        assert rep_zip["items"][0]["status"] == "created"
        assert rep_zip["items"][0]["has_test_bundle"] is True
        assert rep_zip["items"][0]["bundle_version"] == 1
        assert rep_zip["items"][1]["status"] == "failed"
        assert rep_zip["items"][1]["error_code"] == "INVALID_IMAGE_FORMAT"

        zip_code = rep_zip["items"][0]["problem_code"]
        zip_detail = ta.get(f"/api/v1/teach/problems/{zip_code}").json()
        assert zip_detail["active_test_bundle"]["provenance"] == "imported"
        assert zip_detail["active_bundle_id"] == zip_detail["active_test_bundle_id"]
        desc_md = zip_detail["statements"][0]["description_md"]
        assert "/api/v1/assets/" in desc_md
        asset_url = desc_md.split("(")[1].split(")")[0]

        img_resp = ta.get(asset_url)
        assert img_resp.status_code == 200
        assert img_resp.content == png_bytes
        assert img_resp.headers["x-content-type-options"] == "nosniff"

        with Session(engine) as session:
            storage_after = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]
            assert (
                session.execute(
                    select(Problem).where(Problem.external_id == svg_ext)
                ).scalar_one_or_none()
                is None
            )
            bundle_row = session.get(TestBundle, zip_detail["active_test_bundle_id"])
            assert bundle_row is not None
            assert storage_after == storage_before + len(png_bytes) + bundle_row.total_size_bytes
            manifest_path = Path(settings.testcases_dir) / bundle_row.storage_path / "manifest.json"
            assert manifest_path.is_file()
            manifest = json.loads(manifest_path.read_text("utf-8"))
            assert manifest["schema_version"] == "1.0"
            assert len(manifest["cases"]) == 2
            assert manifest["cases"][0]["input_sha256"] == hashlib.sha256(b"2 3\n").hexdigest()


def test_on_conflict_skip_vs_update_statement_preserves_bundles_tags_and_visibility(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    ext_id = f"CONFLICT_{suffix}"

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        first_zip = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        **_sample_item(
                            ext_id,
                            f"Initial Title {suffix}",
                            topic_tags=["segment-tree"],
                        ),
                    }
                ).encode("utf-8"),
                f"testcases/{ext_id}/1.in": b"7 8\n",
                f"testcases/{ext_id}/1.out": b"15\n",
            }
        )
        r1 = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("first.zip", first_zip, "application/zip")},
            data={"visibility": "private"},
        )
        assert r1.status_code == 200, r1.text
        code = r1.json()["items"][0]["problem_code"]

        before = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert before["visibility"] == "private"
        assert [t["slug"] for t in before["tags"]] == ["segment-tree"]
        orig_bundle_id = before["active_test_bundle_id"]
        orig_manifest_sha = before["active_test_bundle"]["manifest_sha256"]

        skip_payload = {
            "schema_version": "1.0",
            **_sample_item(ext_id, f"Should Be Skipped {suffix}", topic_tags=["knapsack-dp"]),
        }
        r_skip = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("skip.json", json.dumps(skip_payload).encode("utf-8"), "application/json")},
            data={"on_conflict": "skip", "visibility": "org_only"},
        )
        assert r_skip.status_code == 200, r_skip.text
        assert r_skip.json()["skipped"] == 1
        after_skip = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert after_skip["title"] == f"Initial Title {suffix}"

        update_zip = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        **_sample_item(
                            ext_id,
                            f"Updated Statement Title {suffix}",
                            topic_tags=["knapsack-dp"],
                            statement={
                                "description": "Updated description text.",
                                "input_format": "Updated input.",
                                "output_format": "Updated output.",
                                "constraints_and_hints": "Updated constraints.",
                            },
                            samples=[{"input": "9 1\n", "output": "10\n"}],
                        ),
                    }
                ).encode("utf-8"),
                f"testcases/{ext_id}/1.in": b"99 1\n",
                f"testcases/{ext_id}/1.out": b"100\n",
            }
        )
        r_upd = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("update.zip", update_zip, "application/zip")},
            data={"on_conflict": "update_statement", "visibility": "org_only"},
        )
        assert r_upd.status_code == 200, r_upd.text
        assert r_upd.json()["updated"] == 1

        after_upd = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert after_upd["title"] == f"Updated Statement Title {suffix}"
        assert after_upd["statements"][0]["description_md"] == "Updated description text."
        assert after_upd["statements"][0]["samples"] == [{"input": "9 1\n", "output": "10\n", "explanation": None}]
        assert after_upd["visibility"] == "private"
        assert [t["slug"] for t in after_upd["tags"]] == ["segment-tree"]
        assert after_upd["active_test_bundle_id"] == orig_bundle_id
        assert after_upd["active_test_bundle"]["manifest_sha256"] == orig_manifest_sha

        bundles_list = ta.get(f"/api/v1/teach/problems/{code}/test-bundles").json()
        assert len(bundles_list["items"]) == 1


def test_zip_slip_and_symlink_rejected_in_importer_and_test_bundles(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        traversal_zip = _make_zip({"../escape.json": b"{}"})
        symlink_zip = _make_symlink_zip("problems.json", "/etc/passwd")

        r_imp_trav = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("trav.zip", traversal_zip, "application/zip")},
        )
        assert r_imp_trav.status_code == 400
        assert r_imp_trav.json()["code"] == "ZIP_SLIP_DETECTED"

        r_imp_sym = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("sym.zip", symlink_zip, "application/zip")},
        )
        assert r_imp_sym.status_code == 400
        assert r_imp_sym.json()["code"] == "ZIP_SYMLINK_REJECTED"

        prob = ta.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "statements": [{"lang": "en", "title": f"Zip Guard {suffix}", "description_md": "ok"}],
            },
        ).json()
        code = prob["problem_code"]

        r_bnd_trav = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={"file": ("bad.zip", _make_zip({"cases/../../etc/passwd": b"x"}), "application/zip")},
        )
        assert r_bnd_trav.status_code == 400
        assert r_bnd_trav.json()["code"] == "ZIP_SLIP_DETECTED"

        r_bnd_sym = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={"file": ("sym.zip", _make_symlink_zip("cases/1.in", "/etc/passwd"), "application/zip")},
        )
        assert r_bnd_sym.status_code == 400
        assert r_bnd_sym.json()["code"] == "ZIP_SYMLINK_REJECTED"


def test_immutable_test_bundle_versioning_spec1_manifest_publish_gate_and_cross_org_404(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    tc_root = Path(settings.testcases_dir)

    with (
        _login(settings.session_cookie_name, importer_env["super_admin"], pw) as sa,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, importer_env["student_a"], pw) as stu_a,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, importer_env["teacher_b"], pw) as tb,  # type: ignore[arg-type]
        _login(settings.session_cookie_name, importer_env["student_b"], pw) as stu_b,  # type: ignore[arg-type]
    ):
        prob_resp = ta.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "medium",
                "statements": [
                    {
                        "lang": "en",
                        "title": f"Immutable Bundle Problem {suffix}",
                        "description_md": "Sum pairs.",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                    }
                ],
            },
        )
        assert prob_resp.status_code == 201, prob_resp.text
        code = prob_resp.json()["problem_code"]

        r_pub_422 = ta.post(f"/api/v1/teach/problems/{code}/publish")
        assert r_pub_422.status_code == 422
        assert r_pub_422.json()["code"] == "TEST_BUNDLE_REQUIRED"

        r_patch_422 = ta.patch(f"/api/v1/teach/problems/{code}", json={"status": "published"})
        assert r_patch_422.status_code == 422
        assert r_patch_422.json()["code"] == "TEST_BUNDLE_REQUIRED"

        assert tb.get(f"/api/v1/teach/problems/{code}/test-bundles").status_code == 404
        assert (
            tb.post(
                f"/api/v1/teach/problems/{code}/test-bundles",
                files=[
                    ("files", ("1.in", b"1\n", "text/plain")),
                    ("files", ("1.out", b"1\n", "text/plain")),
                ],
            ).status_code
            == 404
        )
        assert tb.post(f"/api/v1/teach/problems/{code}/publish").status_code == 404

        assert stu_a.post(f"/api/v1/teach/problems/{code}/publish").status_code == 403
        assert (
            stu_a.post(
                f"/api/v1/teach/problems/{code}/test-bundles",
                files=[
                    ("files", ("1.in", b"1\n", "text/plain")),
                    ("files", ("1.out", b"1\n", "text/plain")),
                ],
            ).status_code
            == 403
        )

        r_v1 = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files=[
                ("files", ("10.in", b"10 10\n", "text/plain")),
                ("files", ("10.out", b"20\n", "text/plain")),
                ("files", ("2.in", b"2 2\n", "text/plain")),
                ("files", ("2.out", b"4\n", "text/plain")),
                ("files", ("1.in", b"1 1\n", "text/plain")),
                ("files", ("1.out", b"2\n", "text/plain")),
            ],
            data={"checker_type": "standard"},
        )
        assert r_v1.status_code == 201, r_v1.text
        v1 = r_v1.json()
        assert v1["version"] == 1
        assert v1["provenance"] == "manual"
        assert [c["case_id"] for c in v1["cases"]] == ["1", "2", "10"]

        v1_dir = tc_root / v1["storage_path"]
        v1_manifest_bytes = (v1_dir / "manifest.json").read_bytes()
        assert hashlib.sha256(v1_manifest_bytes).hexdigest() == v1["manifest_sha256"]
        v1_case1_bytes = (v1_dir / "cases" / "1.in").read_bytes()
        assert v1_case1_bytes == b"1 1\n"

        v2_zip = _make_zip(
            {
                "cases/1.in": b"1.0\n",
                "cases/1.out": b"1.000000\n",
                "cases/2.in": b"2.5\n",
                "cases/2.out": b"2.500000\n",
            }
        )
        r_v2 = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={"file": ("v2.zip", v2_zip, "application/zip")},
            data={
                "checker_type": "float_tolerance",
                "checker_eps": "1e-6",
                "subtasks_json": json.dumps(
                    [
                        {"subtask_id": "st1", "max_score": 40, "cases": ["1"]},
                        {"subtask_id": "st2", "max_score": 60, "cases": ["2"]},
                    ]
                ),
            },
        )
        assert r_v2.status_code == 201, r_v2.text
        v2 = r_v2.json()
        assert v2["version"] == 2
        assert v2["checker_type"] == "float_tolerance"
        assert (v1_dir / "manifest.json").read_bytes() == v1_manifest_bytes
        assert (v1_dir / "cases" / "1.in").read_bytes() == v1_case1_bytes

        v2_manifest = json.loads((tc_root / v2["storage_path"] / "manifest.json").read_text("utf-8"))
        assert v2_manifest["checker"] == {"mode": "float_tolerance", "eps": 1e-6}
        assert v2_manifest["subtasks"] == [
            {"subtask_id": "st1", "max_score": 40.0},
            {"subtask_id": "st2", "max_score": 60.0},
        ]
        assert [c["subtask_id"] for c in v2_manifest["cases"]] == ["st1", "st2"]

        v3_zip = _make_zip(
            {
                "cases/1.in": b"5\n",
                "cases/1.out": b"5\n",
                "spj/checker.cpp": b"int main() { return 0; }\n",
            }
        )
        r_v3 = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={"file": ("v3.zip", v3_zip, "application/zip")},
            data={"checker_type": "custom_spj"},
        )
        assert r_v3.status_code == 201, r_v3.text
        v3 = r_v3.json()
        assert v3["version"] == 3
        assert (tc_root / v3["storage_path"] / "spj" / "checker.cpp").is_file()
        assert (v1_dir / "manifest.json").read_bytes() == v1_manifest_bytes

        history = ta.get(f"/api/v1/teach/problems/{code}/test-bundles").json()
        assert [b["version"] for b in history["items"]] == [3, 2, 1]
        assert history["active_test_bundle_id"] == v3["id"]

        r_pub_ok = ta.post(f"/api/v1/teach/problems/{code}/publish")
        assert r_pub_ok.status_code == 200, r_pub_ok.text
        assert r_pub_ok.json()["status"] == "published"
        assert stu_a.get(f"/api/v1/problems/{code}").status_code == 200
        assert stu_b.get(f"/api/v1/problems/{code}").status_code == 404

        admin_imp = sa.post(
            "/api/v1/admin/problems/import",
            json={
                "schema_version": "1.0",
                **_sample_item(f"ADMIN_PUB_{suffix}", f"Admin Imported Public {suffix}"),
            },
        )
        assert admin_imp.status_code == 200, admin_imp.text
        pub_code = admin_imp.json()["items"][0]["problem_code"]
        pub_detail = sa.get(f"/api/v1/admin/problems/{pub_code}").json()
        assert pub_detail["visibility"] == "platform_public"
        assert pub_detail["origin_org_id"] is None
        assert sa.post(f"/api/v1/admin/problems/{pub_code}/publish").status_code == 422

        r_pub_bnd = sa.post(
            f"/api/v1/admin/problems/{pub_code}/test-bundles",
            files={"file": ("pub.zip", _make_zip({"1.in": b"1 2\n", "1.out": b"3\n"}), "application/zip")},
        )
        assert r_pub_bnd.status_code == 201, r_pub_bnd.text
        assert sa.post(f"/api/v1/admin/problems/{pub_code}/publish").status_code == 200
        assert stu_a.get(f"/api/v1/problems/{pub_code}").status_code == 200
        assert stu_b.get(f"/api/v1/problems/{pub_code}").status_code == 200


def test_publish_gate_rejects_missing_or_corrupt_bundle_files_on_post_and_patch(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    tc_root = Path(settings.testcases_dir)

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        prob_resp = ta.post(
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "medium",
                "statements": [
                    {
                        "lang": "en",
                        "title": f"Corrupt Bundle Gate {suffix}",
                        "description_md": "Verify disk integrity before publish.",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                    }
                ],
            },
        )
        assert prob_resp.status_code == 201, prob_resp.text
        code = prob_resp.json()["problem_code"]

        bnd_resp = ta.post(
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={
                "file": (
                    "spj.zip",
                    _make_zip(
                        {
                            "cases/1.in": b"1 2\n",
                            "cases/1.out": b"3\n",
                            "spj/checker.cpp": b"int main() { return 0; }\n",
                        }
                    ),
                    "application/zip",
                )
            },
            data={"checker_type": "custom_spj"},
        )
        assert bnd_resp.status_code == 201, bnd_resp.text
        bundle_dir = tc_root / bnd_resp.json()["storage_path"]
        assert (bundle_dir / "manifest.json").is_file()

        out_file = bundle_dir / "cases" / "1.out"
        out_file.unlink()
        assert (bundle_dir / "manifest.json").is_file()

        r_post = ta.post(f"/api/v1/teach/problems/{code}/publish")
        assert r_post.status_code == 422, r_post.text
        assert r_post.json()["code"] == "TEST_BUNDLE_CORRUPT"

        r_patch = ta.patch(f"/api/v1/teach/problems/{code}", json={"status": "published"})
        assert r_patch.status_code == 422, r_patch.text
        assert r_patch.json()["code"] == "TEST_BUNDLE_CORRUPT"

        out_file.write_bytes(b"tampered\n")
        assert ta.post(f"/api/v1/teach/problems/{code}/publish").status_code == 422
        assert (
            ta.patch(f"/api/v1/teach/problems/{code}", json={"status": "published"}).status_code
            == 422
        )

        out_file.write_bytes(b"3\n")
        spj_file = bundle_dir / "spj" / "checker.cpp"
        spj_file.unlink()
        assert ta.post(f"/api/v1/teach/problems/{code}/publish").status_code == 422
        assert (
            ta.patch(f"/api/v1/teach/problems/{code}", json={"status": "published"}).status_code
            == 422
        )

        detail_after = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert detail_after["status"] == "draft"


def test_update_statement_preserves_judge_limits_strict_limits_and_difficulty_e2e(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    ext_id = f"PRESERVE_{suffix}"

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        initial = {
            "schema_version": "1.0",
            **_sample_item(
                ext_id,
                f"Strict Easy Problem {suffix}",
                difficulty="easy",
                time_limit_ms=2500,
                memory_limit_kb=524288,
                strict_limits=True,
                language_limit_overrides={"python3": {"time_limit_ms": 4800}},
                topic_tags=["segment-tree"],
                source_url="https://codeforces.com/problemset/problem/1000/A",
            ),
        }
        r1 = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("init.json", json.dumps(initial).encode("utf-8"), "application/json")},
            data={"visibility": "private"},
        )
        assert r1.status_code == 200, r1.text
        code = r1.json()["items"][0]["problem_code"]

        reimport_item = _sample_item(
            ext_id,
            f"Updated Strict Easy Problem {suffix}",
            time_limit_ms=1000,
            memory_limit_kb=262144,
            topic_tags=["knapsack-dp"],
            source_url="https://codeforces.com/contest/1000/problem/A",
            statement={
                "description": "Updated problem statement only.",
                "input_format": "Updated input.",
                "output_format": "Updated output.",
                "constraints_and_hints": "Updated constraints.",
            },
            samples=[{"input": "5 6\n", "output": "11\n"}],
        )
        reimport_item.pop("difficulty", None)
        reimport_item.pop("strict_limits", None)
        reimport_item.pop("language_limit_overrides", None)

        r2 = ta.post(
            "/api/v1/teach/problems/import",
            files={
                "file": (
                    "reimport.json",
                    json.dumps({"schema_version": "1.0", **reimport_item}).encode("utf-8"),
                    "application/json",
                )
            },
            data={"on_conflict": "update_statement", "visibility": "org_only"},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["updated"] == 1

        detail = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert detail["title"] == f"Updated Strict Easy Problem {suffix}"
        assert detail["statements"][0]["description_md"] == "Updated problem statement only."
        assert detail["source_url"] == "https://codeforces.com/contest/1000/problem/A"
        assert detail["difficulty"] == "easy"
        assert detail["strict_limits"] is True
        assert detail["time_limit_ms"] == 2500
        assert detail["memory_limit_kb"] == 524288
        assert detail["language_limit_overrides"] == {
            "python3": {"time_limit_ms": 4800, "memory_limit_kb": None}
        }
        assert detail["visibility"] == "private"
        assert [t["slug"] for t in detail["tags"]] == ["segment-tree"]


def test_zip_import_rewrites_reference_style_markdown_image_definitions(
    importer_env: dict[str, object],
) -> None:
    settings: Settings = importer_env["settings"]  # type: ignore[assignment]
    engine: Engine = importer_env["engine"]  # type: ignore[assignment]
    pw: str = importer_env["password"]  # type: ignore[assignment]
    suffix: str = importer_env["suffix"]  # type: ignore[assignment]
    org_a_id: int = importer_env["org_a_id"]  # type: ignore[assignment]
    ext_id = f"REFIMG_{suffix}"
    png_bytes = _make_png()

    with _login(settings.session_cookie_name, importer_env["teacher_a"], pw) as ta:  # type: ignore[arg-type]
        with Session(engine) as session:
            storage_before = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]

        zip_bytes = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        **_sample_item(
                            ext_id,
                            f"Ref Style Diagram {suffix}",
                            statement={
                                "description": (
                                    f"See ![diagram][fig] below.\n\n"
                                    f'[fig]: assets/{ext_id}/diagram.png "Grid Diagram"'
                                ),
                                "input_format": "Two integers.",
                                "output_format": "Sum.",
                                "constraints_and_hints": "$n \\le 10^5$.",
                            },
                        ),
                    }
                ).encode("utf-8"),
                f"assets/{ext_id}/diagram.png": png_bytes,
            }
        )
        resp = ta.post(
            "/api/v1/teach/problems/import",
            files={"file": ("refimg.zip", zip_bytes, "application/zip")},
            data={"visibility": "org_only"},
        )
        assert resp.status_code == 200, resp.text
        rep = resp.json()
        assert rep["created"] == 1
        code = rep["items"][0]["problem_code"]
        prob_id = rep["items"][0]["problem_id"]

        detail = ta.get(f"/api/v1/teach/problems/{code}").json()
        desc = detail["statements"][0]["description_md"]
        assert "![diagram][fig]" in desc
        assert f"assets/{ext_id}/diagram.png" not in desc

        with Session(engine) as session:
            attached = (
                session.execute(select(MediaAsset).where(MediaAsset.problem_id == prob_id))
                .scalars()
                .all()
            )
            assert len(attached) == 1
            assert attached[0].status == "attached"
            asset_url = f"/api/v1/assets/{attached[0].public_id}"
            assert f'[fig]: {asset_url} "Grid Diagram"' in desc
            storage_after = session.get(Organization, org_a_id).storage_used_bytes  # type: ignore[union-attr]
            assert storage_after == storage_before + len(png_bytes)

        img_resp = ta.get(asset_url)
        assert img_resp.status_code == 200
        assert img_resp.content == png_bytes
        assert img_resp.headers["x-content-type-options"] == "nosniff"
