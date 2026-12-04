from __future__ import annotations

import datetime as dt
import io
import json
import os
import secrets
import struct
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import ImportApiToken, Organization, Problem, ProblemStatement, TestBundle, User
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.import_tokens.crypto import hash_import_token

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class S5Env:
    settings: Settings
    engine: Engine
    suffix: str
    password: str
    super_admin: str
    super_admin_pw: str
    org_a_id: int
    org_b_id: int
    org_admin_a: str
    org_admin_a_id: int
    org_admin_a2: str
    org_admin_a2_id: int
    org_admin_b: str
    teacher_a: str
    teacher_a_id: int
    teacher_b: str
    student_a: str
    must_change_user: str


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

    def delete(self, path: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("DELETE", path, headers=headers)


def _login(cookie_name: str, username: str, password: str) -> _SessionClient:
    client = _SessionClient(cookie_name)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
    assert client.session_id is not None
    return client


def _sample_problem(ext_id: str, title: str, **overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "source_platform": "codeforces",
        "external_id": ext_id,
        "title": title,
        "difficulty": "easy",
        "time_limit_ms": 1000,
        "memory_limit_kb": 262144,
        "statement": {
            "description": "Compute $a + b$.",
            "input_format": "Two integers $a, b$.",
            "output_format": "One integer $a + b$.",
            "constraints_and_hints": "$1 \\le a, b \\le 10^9$.",
        },
        "samples": [{"input": "1 2\n", "output": "3\n"}],
    }
    item.update(overrides)
    return item


@pytest.fixture(scope="module")
def s5_env() -> Iterator[S5Env]:
    settings = Settings()
    engine: Engine = create_db_engine(settings)
    run_seed(engine, settings)
    suffix = secrets.token_hex(4)
    pw = f"S5TokPass!{suffix}"
    pw_hash = hash_password(pw)

    with Session(engine) as session:
        org_a = Organization(
            name=f"S5 Alpha {suffix}",
            slug=f"s5-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"S5 Beta {suffix}",
            slug=f"s5-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(
            org_id: int | None,
            uname: str,
            role: str,
            *,
            must_change: bool = False,
        ) -> User:
            u = User(
                org_id=org_id,
                username=uname,
                display_name=uname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=must_change,
            )
            session.add(u)
            session.flush()
            return u

        org_admin_a = mk_user(org_a.id, f"s5_oa_a_{suffix}", "org_admin")
        org_admin_a2 = mk_user(org_a.id, f"s5_oa_a2_{suffix}", "org_admin")
        org_admin_b = mk_user(org_b.id, f"s5_oa_b_{suffix}", "org_admin")
        teacher_a = mk_user(org_a.id, f"s5_ta_{suffix}", "teacher")
        teacher_b = mk_user(org_b.id, f"s5_tb_{suffix}", "teacher")
        student_a = mk_user(org_a.id, f"s5_sa_{suffix}", "student")
        must_change_user = mk_user(org_a.id, f"s5_mcp_{suffix}", "org_admin", must_change=True)
        session.commit()

        yield S5Env(
            settings=settings,
            engine=engine,
            suffix=suffix,
            password=pw,
            super_admin=settings.bootstrap_super_admin_username,
            super_admin_pw=(
                settings.bootstrap_super_admin_password.get_secret_value()
                if settings.bootstrap_super_admin_password
                else ""
            ),
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            org_admin_a=org_admin_a.username,
            org_admin_a_id=org_admin_a.id,
            org_admin_a2=org_admin_a2.username,
            org_admin_a2_id=org_admin_a2.id,
            org_admin_b=org_admin_b.username,
            teacher_a=teacher_a.username,
            teacher_a_id=teacher_a.id,
            teacher_b=teacher_b.username,
            student_a=student_a.username,
            must_change_user=must_change_user.username,
        )

    engine.dispose()


def test_token_issuance_hashing_no_store_rbac_and_cross_org_404(
    s5_env: S5Env,
) -> None:
    cookie_name = s5_env.settings.session_cookie_name

    with _login(cookie_name, s5_env.teacher_a, s5_env.password) as ta:
        assert ta.get("/api/v1/org/import-tokens").status_code == 403
        assert ta.post("/api/v1/org/import-tokens", json={"name": "Nope"}).status_code == 403
        assert ta.get("/api/v1/admin/import-tokens").status_code == 403

    with _login(cookie_name, s5_env.student_a, s5_env.password) as sa:
        assert sa.get("/api/v1/org/import-tokens").status_code == 403
        assert sa.post("/api/v1/org/import-tokens", json={"name": "Nope"}).status_code == 403
        assert sa.get("/api/v1/admin/import-tokens").status_code == 403

    with _login(cookie_name, s5_env.org_admin_a, s5_env.password) as oa:
        assert oa.get("/api/v1/admin/import-tokens").status_code == 403
        bad_vis = oa.post(
            "/api/v1/org/import-tokens",
            json={"name": "Escalated", "default_visibility": "platform_public"},
        )
        assert bad_vis.status_code == 422
        assert bad_vis.json()["code"] == "INVALID_VISIBILITY"

        past_exp = oa.post(
            "/api/v1/org/import-tokens",
            json={
                "name": "Already Expired",
                "expires_at": (utc_now() - dt.timedelta(hours=1)).isoformat() + "Z",
            },
        )
        assert past_exp.status_code == 422
        assert past_exp.json()["code"] == "INVALID_EXPIRES_AT"

        future_exp = (utc_now() + dt.timedelta(days=14)).replace(microsecond=0).isoformat() + "Z"
        r_create = oa.post(
            "/api/v1/org/import-tokens",
            json={"name": f"Org A CLI {s5_env.suffix}", "expires_at": future_exp},
        )
        assert r_create.status_code == 201, r_create.text
        assert "no-store" in (r_create.headers.get("cache-control") or "").lower()
        body = r_create.json()
        raw_token = body["token"]
        assert raw_token.startswith("alg_imp_")
        assert len(raw_token) >= 51
        assert body["token_prefix"] == raw_token[:16]
        assert body["scope"] == "problems:import"
        assert body["default_visibility"] == "org_only"
        assert body["org_id"] == s5_env.org_a_id
        assert body["status"] == "active"

        r_list = oa.get("/api/v1/org/import-tokens")
        assert r_list.status_code == 200
        listed = [it for it in r_list.json()["items"] if it["id"] == body["id"]]
        assert len(listed) == 1
        assert "token" not in listed[0]
        assert "token_hash" not in listed[0]

        with Session(s5_env.engine) as db:
            row = db.get(ImportApiToken, body["id"])
            assert row is not None
            expected_hash = hash_import_token(
                raw_token,
                s5_env.settings.session_secret_salt.get_secret_value(),
            )
            assert row.token_hash == expected_hash
            assert row.token_hash != raw_token
            assert row.token_prefix == raw_token[:16]

    with _login(cookie_name, s5_env.org_admin_b, s5_env.password) as ob:
        assert ob.delete(f"/api/v1/org/import-tokens/{body['id']}").status_code == 404
        b_list_ids = {it["id"] for it in ob.get("/api/v1/org/import-tokens").json()["items"]}
        assert body["id"] not in b_list_ids

    with _login(cookie_name, s5_env.super_admin, s5_env.super_admin_pw) as admin:
        r_admin_bad = admin.post(
            "/api/v1/admin/import-tokens",
            json={"name": "Bad Vis", "default_visibility": "org_only"},
        )
        assert r_admin_bad.status_code == 422

        r_admin_tok = admin.post(
            "/api/v1/admin/import-tokens",
            json={"name": f"Platform CLI {s5_env.suffix}"},
        )
        assert r_admin_tok.status_code == 201, r_admin_tok.text
        assert "no-store" in (r_admin_tok.headers.get("cache-control") or "").lower()
        admin_tok = r_admin_tok.json()
        assert admin_tok["org_id"] is None
        assert admin_tok["default_visibility"] == "platform_public"

        r_acting_tok = admin.post(
            "/api/v1/org/import-tokens",
            json={"name": f"Acting Org A {s5_env.suffix}", "default_visibility": "private"},
            headers={"X-Acting-Org-Id": str(s5_env.org_a_id)},
        )
        assert r_acting_tok.status_code == 201, r_acting_tok.text
        assert r_acting_tok.json()["org_id"] == s5_env.org_a_id
        assert r_acting_tok.json()["default_visibility"] == "private"


def test_bearer_vs_cookie_isolation_json_zip_import_and_revocation(
    s5_env: S5Env,
) -> None:
    cookie_name = s5_env.settings.session_cookie_name

    with _login(cookie_name, s5_env.org_admin_a, s5_env.password) as oa:
        cookie_on_machine = oa.post(
            "/api/v1/import/problems",
            json={
                "schema_version": "1.0",
                "problems": [_sample_problem(f"COOKIE_REJ_{s5_env.suffix}", "Should Reject Cookie")],
            },
        )
        assert cookie_on_machine.status_code == 401

        tok_resp = oa.post(
            "/api/v1/org/import-tokens",
            json={"name": f"Machine Import {s5_env.suffix}", "default_visibility": "org_only"},
        )
        assert tok_resp.status_code == 201
        token_id = tok_resp.json()["id"]
        bearer = tok_resp.json()["token"]

    with _login(cookie_name, s5_env.must_change_user, s5_env.password) as mcp:
        mcp_on_machine = mcp.post(
            "/api/v1/import/problems",
            json={
                "schema_version": "1.0",
                "problems": [_sample_problem(f"MCP_{s5_env.suffix}", "MCP")],
            },
        )
        assert mcp_on_machine.status_code == 401

    with httpx.Client(timeout=20.0, follow_redirects=False) as raw_client:
        auth_headers = {"Authorization": f"Bearer {bearer}"}
        for method, path in (
            ("GET", "/api/v1/auth/me"),
            ("GET", "/api/v1/problems"),
            ("GET", "/api/v1/org/import-tokens"),
            ("GET", "/api/v1/admin/import-tokens"),
            ("POST", "/api/v1/teach/problems/import"),
        ):
            r = raw_client.request(method, f"{_api_base_url()}{path}", headers=auth_headers)
            assert r.status_code == 401, f"{method} {path} accepted Bearer token: {r.status_code}"

        r_esc = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems?visibility=platform_public",
            headers=auth_headers,
            json={
                "schema_version": "1.0",
                "problems": [_sample_problem(f"ESC_{s5_env.suffix}", "Cannot Escalate")],
            },
        )
        assert r_esc.status_code == 403

        r_json = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers={**auth_headers, "X-Acting-Org-Id": str(s5_env.org_b_id)},
            json={
                "schema_version": "1.0",
                "auto_generate_tests": True,
                "auto_translate": True,
                "problems": [
                    _sample_problem(
                        f"JSON_OK_{s5_env.suffix}",
                        "Bearer JSON Imported Problem",
                        statement_language="en",
                    ),
                    {
                        "source_platform": "codeforces",
                        "external_id": f"JSON_BAD_{s5_env.suffix}",
                        "title": "Invalid Missing Samples",
                        "time_limit_ms": 1000,
                        "memory_limit_kb": 262144,
                        "statement": {
                            "description": "Missing samples",
                            "input_format": "x",
                            "output_format": "y",
                            "constraints_and_hints": "z",
                        },
                    },
                ],
            },
        )
        assert r_json.status_code == 200, r_json.text
        report = r_json.json()
        assert report["total"] == 2
        assert report["created"] == 1
        assert report["failed"] == 1
        item0 = report["items"][0]
        assert item0["status"] == "created"
        assert item0["statement_language"] == "en"
        assert item0["auto_generate_tests"] is True
        assert item0["auto_translate"] is True
        assert item0["has_test_bundle"] is False

        with Session(s5_env.engine) as db:
            created_prob = db.get(Problem, item0["problem_id"])
            assert created_prob is not None
            assert created_prob.origin_org_id == s5_env.org_a_id
            assert created_prob.visibility == "org_only"
            tok_row = db.get(ImportApiToken, token_id)
            assert tok_row is not None
            assert tok_row.last_used_at is not None

        zip_ext = f"ZIP_OK_{s5_env.suffix}"
        zip_bytes = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        "problems": [
                            _sample_problem(
                                zip_ext,
                                "Bearer ZIP Problem",
                                statement_language="en",
                                statement={
                                    "description": f"Diagram:\n\n![img](assets/{zip_ext}/fig.png)",
                                    "input_format": "Two integers.",
                                    "output_format": "Sum.",
                                    "constraints_and_hints": "$n \\le 100$.",
                                },
                            )
                        ],
                    }
                ).encode("utf-8"),
                f"assets/{zip_ext}/fig.png": _make_png(),
                f"testcases/{zip_ext}/1.in": b"4 5\n",
                f"testcases/{zip_ext}/1.out": b"9\n",
            }
        )
        r_zip = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers=auth_headers,
            files={"file": ("batch.zip", zip_bytes, "application/zip")},
        )
        assert r_zip.status_code == 200, r_zip.text
        zrep = r_zip.json()
        assert zrep["created"] == 1
        assert zrep["items"][0]["has_test_bundle"] is True
        assert zrep["items"][0]["bundle_version"] == 1

    with _login(cookie_name, s5_env.org_admin_a, s5_env.password) as oa:
        r_rev = oa.delete(f"/api/v1/org/import-tokens/{token_id}")
        assert r_rev.status_code == 200
        assert r_rev.json()["status"] == "revoked"
        assert r_rev.json()["revoked_at"] is not None

    with httpx.Client(timeout=20.0, follow_redirects=False) as raw_client:
        r_after_revoke = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers={"Authorization": f"Bearer {bearer}"},
            json={
                "schema_version": "1.0",
                "problems": [_sample_problem(f"REVOKED_{s5_env.suffix}", "Must Fail")],
            },
        )
        assert r_after_revoke.status_code == 401
        assert r_after_revoke.json()["code"] == "IMPORT_TOKEN_REVOKED"


def test_token_invalidation_on_disabled_user_and_inactive_org(
    s5_env: S5Env,
) -> None:
    cookie_name = s5_env.settings.session_cookie_name

    with _login(cookie_name, s5_env.org_admin_a2, s5_env.password) as oa2:
        tok = oa2.post(
            "/api/v1/org/import-tokens",
            json={"name": f"Status Check {s5_env.suffix}"},
        )
        assert tok.status_code == 201
        bearer = tok.json()["token"]

    payload = {
        "schema_version": "1.0",
        "problems": [_sample_problem(f"STATUS_CHK_{s5_env.suffix}", "Status Check")],
    }
    headers = {"Authorization": f"Bearer {bearer}"}

    with httpx.Client(timeout=20.0, follow_redirects=False) as raw_client:
        try:
            with Session(s5_env.engine) as db:
                issuer = db.get(User, s5_env.org_admin_a2_id)
                assert issuer is not None
                issuer.status = "disabled"
                db.commit()

            r_disabled = raw_client.post(
                f"{_api_base_url()}/api/v1/import/problems",
                headers=headers,
                json=payload,
            )
            assert r_disabled.status_code == 401
            assert r_disabled.json()["code"] == "IMPORT_TOKEN_ISSUER_INACTIVE"

            with Session(s5_env.engine) as db:
                issuer = db.get(User, s5_env.org_admin_a2_id)
                assert issuer is not None
                issuer.status = "active"
                org = db.get(Organization, s5_env.org_a_id)
                assert org is not None
                org.status = "suspended"
                db.commit()

            r_suspended = raw_client.post(
                f"{_api_base_url()}/api/v1/import/problems",
                headers=headers,
                json=payload,
            )
            assert r_suspended.status_code == 401
            assert r_suspended.json()["code"] == "ORG_INACTIVE"

            with Session(s5_env.engine) as db:
                org = db.get(Organization, s5_env.org_a_id)
                assert org is not None
                org.status = "archived"
                db.commit()

            r_archived = raw_client.post(
                f"{_api_base_url()}/api/v1/import/problems",
                headers=headers,
                json=payload,
            )
            assert r_archived.status_code == 401
            assert r_archived.json()["code"] == "ORG_INACTIVE"
        finally:
            with Session(s5_env.engine) as db:
                issuer = db.get(User, s5_env.org_admin_a2_id)
                if issuer is not None:
                    issuer.status = "active"
                org = db.get(Organization, s5_env.org_a_id)
                if org is not None:
                    org.status = "active"
                db.commit()


def test_update_statement_bilingual_stale_and_bundle_verification_end_to_end(
    s5_env: S5Env,
) -> None:
    cookie_name = s5_env.settings.session_cookie_name

    with _login(cookie_name, s5_env.org_admin_a, s5_env.password) as oa:
        org_tok = oa.post(
            "/api/v1/org/import-tokens",
            json={"name": f"Bilingual Importer {s5_env.suffix}"},
        ).json()["token"]

    with _login(cookie_name, s5_env.super_admin, s5_env.super_admin_pw) as admin:
        admin_tok = admin.post(
            "/api/v1/admin/import-tokens",
            json={"name": f"Admin Importer {s5_env.suffix}"},
        ).json()["token"]

    ext_id = f"CF_BI_{s5_env.suffix}"
    initial_zip = _make_zip(
        {
            "problems.json": json.dumps(
                {
                    "schema_version": "1.0",
                    "problems": [
                        _sample_problem(
                            ext_id,
                            "Foreign Original v1",
                            statement_language="en",
                            statement={
                                "description": "Original English v1.",
                                "input_format": "Two ints.",
                                "output_format": "One int.",
                                "constraints_and_hints": "$n \\le 10^5$.",
                            },
                        )
                    ],
                }
            ).encode("utf-8"),
            f"testcases/{ext_id}/1.in": b"2 3\n",
            f"testcases/{ext_id}/1.out": b"5\n",
        }
    )

    with httpx.Client(timeout=20.0, follow_redirects=False) as raw_client:
        r_imp = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers={"Authorization": f"Bearer {org_tok}"},
            files={"file": ("orig.zip", initial_zip, "application/zip")},
        )
        assert r_imp.status_code == 200, r_imp.text
        item = r_imp.json()["items"][0]
        problem_code = item["problem_code"]
        assert item["statement_language"] == "en"
        assert item["has_test_bundle"] is True

    with _login(cookie_name, s5_env.teacher_a, s5_env.password) as ta:
        detail = ta.get(f"/api/v1/teach/problems/{problem_code}").json()
        assert len(detail["statements"]) == 1
        assert detail["statements"][0]["lang"] == "en"
        assert detail["statements"][0]["is_original"] is True
        assert detail["statements"][0]["is_stale"] is False

        r_patch = ta.patch(
            f"/api/v1/teach/problems/{problem_code}",
            json={
                "statements": [
                    {
                        "lang": "en",
                        "title": "Foreign Original v1",
                        "description_md": "Original English v1.",
                        "input_format_md": "Two ints.",
                        "output_format_md": "One int.",
                        "constraints_and_hints_md": "$n \\le 10^5$.",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                    },
                    {
                        "lang": "zh",
                        "title": "手工翻译中文标题",
                        "description_md": "教师人工精修的中文描述。",
                        "input_format_md": "两个整数。",
                        "output_format_md": "一个整数。",
                        "constraints_and_hints_md": "$n \\le 10^5$。",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                    },
                ]
            },
        )
        assert r_patch.status_code == 200, r_patch.text

        bundles_before = ta.get(f"/api/v1/teach/problems/{problem_code}/test-bundles").json()
        bundle_id = bundles_before["items"][0]["id"]
        assert bundles_before["items"][0]["verified_by"] is None
        assert bundles_before["items"][0]["verified_at"] is None

        r_verify = ta.post(
            f"/api/v1/teach/problems/{problem_code}/test-bundles/{bundle_id}/verify"
        )
        assert r_verify.status_code == 200, r_verify.text
        vdata = r_verify.json()
        assert vdata["verified_by"] == s5_env.teacher_a_id
        assert vdata["verified_by_username"] == s5_env.teacher_a
        assert vdata["verified_at"] is not None

        r_verify_again = ta.post(
            f"/api/v1/teach/problems/{problem_code}/test-bundles/{bundle_id}/verify"
        )
        assert r_verify_again.status_code == 200
        assert r_verify_again.json()["verified_at"] == vdata["verified_at"]

        detail_with_bundle = ta.get(f"/api/v1/teach/problems/{problem_code}").json()
        assert detail_with_bundle["active_test_bundle"]["verified_by"] == s5_env.teacher_a_id
        assert detail_with_bundle["active_test_bundle"]["verified_at"] == vdata["verified_at"]

    with _login(cookie_name, s5_env.teacher_b, s5_env.password) as tb:
        assert (
            tb.post(
                f"/api/v1/teach/problems/{problem_code}/test-bundles/{bundle_id}/verify"
            ).status_code
            == 404
        )

    with _login(cookie_name, s5_env.student_a, s5_env.password) as sa:
        assert (
            sa.post(
                f"/api/v1/teach/problems/{problem_code}/test-bundles/{bundle_id}/verify"
            ).status_code
            == 403
        )

    with httpx.Client(timeout=20.0, follow_redirects=False) as raw_client:
        r_upd = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems?on_conflict=update_statement",
            headers={"Authorization": f"Bearer {org_tok}"},
            json={
                "schema_version": "1.0",
                "problems": [
                    _sample_problem(
                        ext_id,
                        "Foreign Original v2",
                        statement_language="en",
                        statement={
                            "description": "Original English v2 updated.",
                            "input_format": "Two ints v2.",
                            "output_format": "One int v2.",
                            "constraints_and_hints": "$n \\le 2 \\cdot 10^5$.",
                        },
                    )
                ],
            },
        )
        assert r_upd.status_code == 200, r_upd.text
        upd_item = r_upd.json()["items"][0]
        assert upd_item["status"] == "updated"
        assert upd_item["translation_stale"] is True

        pub_ext = f"PUB_VER_{s5_env.suffix}"
        pub_zip = _make_zip(
            {
                "problems.json": json.dumps(
                    {
                        "schema_version": "1.0",
                        "problems": [_sample_problem(pub_ext, "Public Verify Bundle")],
                    }
                ).encode("utf-8"),
                f"testcases/{pub_ext}/1.in": b"1 1\n",
                f"testcases/{pub_ext}/1.out": b"2\n",
            }
        )
        r_pub = raw_client.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers={"Authorization": f"Bearer {admin_tok}"},
            files={"file": ("pub.zip", pub_zip, "application/zip")},
        )
        assert r_pub.status_code == 200, r_pub.text
        pub_code = r_pub.json()["items"][0]["problem_code"]

    with Session(s5_env.engine) as db:
        prob = db.execute(select(Problem).where(Problem.problem_code == problem_code)).scalar_one()
        stmts = {
            s.lang: s
            for s in db.execute(
                select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
            ).scalars().all()
        }
        assert stmts["en"].is_original is True
        assert stmts["en"].is_stale is False
        assert stmts["en"].title == "Foreign Original v2"
        assert stmts["en"].description_md == "Original English v2 updated."

        assert stmts["zh"].is_original is False
        assert stmts["zh"].is_stale is True
        assert stmts["zh"].title == "手工翻译中文标题"
        assert stmts["zh"].description_md == "教师人工精修的中文描述。"
        assert stmts["zh"].translation_source == "manual"

    with _login(cookie_name, s5_env.super_admin, s5_env.super_admin_pw) as admin:
        pub_bundles = admin.get(f"/api/v1/admin/problems/{pub_code}/test-bundles").json()
        pub_bundle_id = pub_bundles["items"][0]["id"]
        r_admin_verify = admin.post(
            f"/api/v1/admin/problems/{pub_code}/test-bundles/{pub_bundle_id}/verify"
        )
        assert r_admin_verify.status_code == 200, r_admin_verify.text
        assert r_admin_verify.json()["verified_by_username"] == s5_env.super_admin
        assert r_admin_verify.json()["verified_at"] is not None

        with Session(s5_env.engine) as db:
            tb_row = db.get(TestBundle, pub_bundle_id)
            assert tb_row is not None
            assert tb_row.verified_by is not None
            assert tb_row.verified_at is not None
