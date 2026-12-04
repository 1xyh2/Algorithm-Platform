from __future__ import annotations

import csv
import io
import os
import secrets
from collections.abc import Iterator
from http.cookies import SimpleCookie

import httpx
import pytest
from openpyxl import Workbook
from sqlalchemy import delete, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import AuditLog, Classroom, ClassStudent, ClassTeacher, Organization, User
from app.modules.auth.sessions import session_key, user_sessions_key

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=10.0, follow_redirects=False)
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
        url = f"{_api_base_url()}{path}"
        response = self._client.request(method, url, json=json, files=files, headers=req_headers)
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


def _login(client: _SessionClient, username: str, password: str) -> httpx.Response:
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def _login_and_change_password(
    cookie_name: str,
    username: str,
    temp_password: str,
    final_password: str,
) -> _SessionClient:
    client = _SessionClient(cookie_name)
    login_resp = _login(client, username, temp_password)
    assert login_resp.status_code == 200, login_resp.text
    assert login_resp.json()["user"]["must_change_password"] is True
    change_resp = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": temp_password, "new_password": final_password},
    )
    assert change_resp.status_code == 200, change_resp.text
    assert change_resp.json()["user"]["must_change_password"] is False
    return client


def _build_xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def redis_clients() -> Iterator[RedisClients]:
    settings = Settings()
    clients = create_redis_clients(settings)
    try:
        yield clients
    finally:
        clients.close()


@pytest.fixture(scope="module")
def provisioning_env(
    db_engine: Engine,
    redis_clients: RedisClients,
) -> Iterator[dict[str, object]]:
    settings = Settings()
    run_seed(db_engine, settings)
    assert settings.bootstrap_super_admin_password is not None

    created_org_ids: list[int] = []
    state: dict[str, object] = {
        "prefix": f"s2p_{secrets.token_hex(4)}",
        "cookie_name": settings.session_cookie_name,
        "super_admin_username": settings.bootstrap_super_admin_username,
        "super_admin_password": settings.bootstrap_super_admin_password.get_secret_value(),
        "created_org_ids": created_org_ids,
    }
    try:
        yield state
    finally:
        if created_org_ids:
            with Session(db_engine) as session:
                user_ids = (
                    session.execute(select(User.id).where(User.org_id.in_(created_org_ids)))
                    .scalars()
                    .all()
                )
                for uid in user_ids:
                    idx_key = user_sessions_key(uid)
                    for sid in redis_clients.cache.smembers(idx_key):
                        redis_clients.cache.delete(session_key(sid))
                    redis_clients.cache.delete(idx_key)

                audit_clauses = [AuditLog.acting_org_id.in_(created_org_ids)]
                if user_ids:
                    audit_clauses.append(AuditLog.actor_user_id.in_(user_ids))
                session.execute(delete(AuditLog).where(or_(*audit_clauses)))
                session.execute(
                    delete(ClassStudent).where(ClassStudent.org_id.in_(created_org_ids))
                )
                session.execute(
                    delete(ClassTeacher).where(ClassTeacher.org_id.in_(created_org_ids))
                )
                session.execute(delete(Classroom).where(Classroom.org_id.in_(created_org_ids)))
                session.execute(delete(User).where(User.org_id.in_(created_org_ids)))
                session.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
                session.commit()


def test_mysql_classroom_schema_constraints(
    db_engine: Engine,
    provisioning_env: dict[str, object],
) -> None:
    prefix = str(provisioning_env["prefix"])
    slug_prefix = prefix.replace("_", "-")
    created_org_ids = provisioning_env["created_org_ids"]
    assert isinstance(created_org_ids, list)

    with Session(db_engine) as session:
        org = Organization(name=f"Constraint Org {prefix}", slug=f"{slug_prefix}-ck")
        session.add(org)
        session.commit()
        created_org_ids.append(org.id)
        org_id = org.id

    with db_engine.connect() as conn:
        with pytest.raises((IntegrityError, OperationalError)) as bad_status:
            conn.execute(
                text(
                    "INSERT INTO classes (org_id, name, status) VALUES (:org_id, 'Bad Class', 'deleted')"
                ),
                {"org_id": org_id},
            )
        assert "ck_classes_status_valid" in str(bad_status.value)
        conn.rollback()

        conn.execute(
            text(
                "INSERT INTO classes (org_id, name, status) VALUES (:org_id, 'Good Class', 'active')"
            ),
            {"org_id": org_id},
        )
        conn.commit()

        with pytest.raises(IntegrityError):
            conn.execute(
                text("DELETE FROM organizations WHERE id = :org_id"),
                {"org_id": org_id},
            )
        conn.rollback()


def test_full_provisioning_chain_rbac_isolation_and_bulk_import(
    db_engine: Engine,
    redis_clients: RedisClients,
    provisioning_env: dict[str, object],
) -> None:
    prefix = str(provisioning_env["prefix"])
    slug_prefix = prefix.replace("_", "-")
    cookie_name = str(provisioning_env["cookie_name"])
    sa_user = str(provisioning_env["super_admin_username"])
    sa_pass = str(provisioning_env["super_admin_password"])
    created_org_ids = provisioning_env["created_org_ids"]
    assert isinstance(created_org_ids, list)

    with _SessionClient(cookie_name) as sa_client:
        assert _login(sa_client, sa_user, sa_pass).status_code == 200

        bad_tz = sa_client.post(
            "/api/v1/admin/organizations",
            json={
                "name": "Bad TZ Org",
                "slug": f"{slug_prefix}-bad-tz",
                "timezone": "Mars/Olympus",
                "initial_admin": {
                    "username": f"{prefix}_bad_tz_admin",
                    "display_name": "Bad TZ Admin",
                },
            },
        )
        assert bad_tz.status_code == 400

        rollback_slug = f"{slug_prefix}-atomic-rollback"
        rollback_resp = sa_client.post(
            "/api/v1/admin/organizations",
            json={
                "name": "Rollback Org",
                "slug": rollback_slug,
                "timezone": "Asia/Shanghai",
                "initial_admin": {
                    "username": sa_user,
                    "display_name": "Colliding Admin",
                },
            },
        )
        assert rollback_resp.status_code == 409, rollback_resp.text
        with Session(db_engine) as session:
            orphan = session.execute(
                select(Organization).where(Organization.slug == rollback_slug)
            ).scalar_one_or_none()
            assert orphan is None

        org_a_resp = sa_client.post(
            "/api/v1/admin/organizations",
            json={
                "name": f"Academy Alpha {prefix}",
                "slug": f"{slug_prefix}-alpha",
                "timezone": "Asia/Shanghai",
                "initial_admin": {
                    "username": f"{prefix}_oa_a",
                    "display_name": "Admin Alpha",
                },
            },
        )
        assert org_a_resp.status_code == 201, org_a_resp.text
        assert org_a_resp.headers.get("cache-control") == "no-store"
        org_a_data = org_a_resp.json()
        org_a_id = org_a_data["organization"]["id"]
        created_org_ids.append(org_a_id)
        oa_a_user = org_a_data["initial_admin"]
        oa_a_temp_pw = org_a_data["credential_receipt"]["temporary_password"]
        assert oa_a_user["must_change_password"] is True
        assert oa_a_temp_pw in org_a_data["credential_receipt"]["credentials_csv"]

        patch_org = sa_client.patch(
            f"/api/v1/admin/organizations/{org_a_id}",
            json={"name": f"Academy Alpha Updated {prefix}", "timezone": "UTC"},
        )
        assert patch_org.status_code == 200
        assert patch_org.json()["timezone"] == "UTC"
        assert sa_client.patch(
            f"/api/v1/admin/organizations/{org_a_id}",
            json={"timezone": "Asia/Shanghai"},
        ).status_code == 200

        org_b_resp = sa_client.post(
            "/api/v1/admin/organizations",
            json={
                "name": f"Academy Beta {prefix}",
                "slug": f"{slug_prefix}-beta",
                "timezone": "Asia/Shanghai",
                "initial_admin": {
                    "username": f"{prefix}_oa_b",
                    "display_name": "Admin Beta",
                },
            },
        )
        assert org_b_resp.status_code == 201, org_b_resp.text
        org_b_id = org_b_resp.json()["organization"]["id"]
        created_org_ids.append(org_b_id)
        oa_b_temp_pw = org_b_resp.json()["credential_receipt"]["temporary_password"]

        extra_oa_resp = sa_client.post(
            "/api/v1/admin/org-admins",
            json={
                "org_id": org_a_id,
                "username": f"{prefix}_oa_a2",
                "display_name": "Co-Admin Alpha",
            },
        )
        assert extra_oa_resp.status_code == 201
        extra_oa_id = extra_oa_resp.json()["user"]["id"]
        extra_oa_pw = extra_oa_resp.json()["credential_receipt"]["temporary_password"]

        assert (
            sa_client.patch(
                f"/api/v1/admin/org-admins/{extra_oa_id}",
                json={"display_name": "Co-Admin Alpha Edited"},
            ).status_code
            == 200
        )

        with _SessionClient(cookie_name) as extra_oa_session:
            assert _login(extra_oa_session, f"{prefix}_oa_a2", extra_oa_pw).status_code == 200
            reset_oa = sa_client.post(f"/api/v1/admin/org-admins/{extra_oa_id}/reset-password")
            assert reset_oa.status_code == 200
            assert reset_oa.json()["revoked_sessions"] >= 1
            assert reset_oa.json()["must_change_password"] is True
            assert extra_oa_session.get("/api/v1/auth/me").status_code == 401
            new_oa_pw = reset_oa.json()["temporary_password"]

            assert _login(extra_oa_session, f"{prefix}_oa_a2", new_oa_pw).status_code == 200
            disable_oa = sa_client.post(f"/api/v1/admin/org-admins/{extra_oa_id}/disable")
            assert disable_oa.status_code == 200
            assert disable_oa.json()["status"] == "disabled"
            assert disable_oa.json()["revoked_sessions"] >= 1
            assert extra_oa_session.get("/api/v1/auth/me").status_code == 401
            assert _login(extra_oa_session, f"{prefix}_oa_a2", new_oa_pw).status_code == 401

            assert sa_client.post(f"/api/v1/admin/org-admins/{extra_oa_id}/enable").status_code == 200
            assert _login(extra_oa_session, f"{prefix}_oa_a2", new_oa_pw).status_code == 200

        with _SessionClient(cookie_name) as oa_a_gated:
            assert _login(oa_a_gated, oa_a_user["username"], oa_a_temp_pw).status_code == 200
            blocked = oa_a_gated.get("/api/v1/org/classes")
            assert blocked.status_code == 403
            assert blocked.json()["code"] == "MUST_CHANGE_PASSWORD"

        oa_a_client = _login_and_change_password(
            cookie_name,
            oa_a_user["username"],
            oa_a_temp_pw,
            "OrgAdminAlpha#2026",
        )
        oa_b_client = _login_and_change_password(
            cookie_name,
            f"{prefix}_oa_b",
            oa_b_temp_pw,
            "OrgAdminBeta#2026",
        )

        try:
            t1_resp = oa_a_client.post(
                "/api/v1/org/teachers",
                json={"username": f"{prefix}_t1", "display_name": "Teacher One"},
            )
            assert t1_resp.status_code == 201
            t1_id = t1_resp.json()["user"]["id"]
            t1_temp_pw = t1_resp.json()["credential_receipt"]["temporary_password"]

            t2_resp = oa_a_client.post(
                "/api/v1/org/teachers",
                json={"username": f"{prefix}_t2", "display_name": "Teacher Two"},
            )
            assert t2_resp.status_code == 201
            t2_id = t2_resp.json()["user"]["id"]

            s1_resp = oa_a_client.post(
                "/api/v1/org/students",
                json={"username": f"{prefix}_s1", "display_name": "Student One"},
            )
            assert s1_resp.status_code == 201
            s1_id = s1_resp.json()["user"]["id"]
            s1_temp_pw = s1_resp.json()["credential_receipt"]["temporary_password"]

            s2_resp = oa_a_client.post(
                "/api/v1/org/students",
                json={"username": f"{prefix}_s2", "display_name": "Student Two"},
            )
            assert s2_resp.status_code == 201
            s2_id = s2_resp.json()["user"]["id"]

            t_b_resp = oa_b_client.post(
                "/api/v1/org/teachers",
                json={"username": f"{prefix}_tb", "display_name": "Teacher Beta"},
            )
            assert t_b_resp.status_code == 201
            t_b_id = t_b_resp.json()["user"]["id"]

            s_b_resp = oa_b_client.post(
                "/api/v1/org/students",
                json={"username": f"{prefix}_sb", "display_name": "Student Beta"},
            )
            assert s_b_resp.status_code == 201
            s_b_id = s_b_resp.json()["user"]["id"]

            cls_b_resp = oa_b_client.post(
                "/api/v1/org/classes",
                json={
                    "name": "Beta Class 1",
                    "lead_teacher_id": t_b_id,
                    "student_ids": [s_b_id],
                },
            )
            assert cls_b_resp.status_code == 201
            cls_b_id = cls_b_resp.json()["id"]

            assert (
                oa_a_client.patch(
                    f"/api/v1/org/users/{s1_id}",
                    json={"display_name": "Student One Renamed"},
                ).json()["display_name"]
                == "Student One Renamed"
            )

            s1_dev1 = _login_and_change_password(
                cookie_name, f"{prefix}_s1", s1_temp_pw, "StudentOne#2026"
            )
            s1_dev2 = _SessionClient(cookie_name)
            try:
                assert _login(s1_dev2, f"{prefix}_s1", "StudentOne#2026").status_code == 200
                assert redis_clients.cache.scard(user_sessions_key(s1_id)) == 2

                org_reset = oa_a_client.post(f"/api/v1/org/users/{s1_id}/reset-password")
                assert org_reset.status_code == 200
                assert org_reset.json()["must_change_password"] is True
                assert org_reset.json()["revoked_sessions"] == 2
                assert redis_clients.cache.scard(user_sessions_key(s1_id)) == 0
                assert s1_dev1.get("/api/v1/auth/me").status_code == 401
                assert s1_dev2.get("/api/v1/auth/me").status_code == 401
                s1_after_reset_pw = org_reset.json()["temporary_password"]
            finally:
                s1_dev1._client.close()
                s1_dev2._client.close()

            s1_dev3 = _login_and_change_password(
                cookie_name, f"{prefix}_s1", s1_after_reset_pw, "StudentOneV2#2026"
            )
            try:
                dis = oa_a_client.post(f"/api/v1/org/users/{s1_id}/disable")
                assert dis.status_code == 200
                assert dis.json()["status"] == "disabled"
                assert dis.json()["revoked_sessions"] >= 1
                assert s1_dev3.get("/api/v1/auth/me").status_code == 401
                assert _login(s1_dev3, f"{prefix}_s1", "StudentOneV2#2026").status_code == 401

                with Session(db_engine) as session:
                    db_s1 = session.get(User, s1_id)
                    assert db_s1 is not None and db_s1.status == "disabled"

                ena = oa_a_client.post(f"/api/v1/org/users/{s1_id}/enable")
                assert ena.status_code == 200
                assert ena.json()["status"] == "active"
                assert _login(s1_dev3, f"{prefix}_s1", "StudentOneV2#2026").status_code == 200
                assert s1_dev3.post("/api/v1/auth/logout").status_code == 200
            finally:
                s1_dev3._client.close()

            cls_a1_resp = oa_a_client.post(
                "/api/v1/org/classes",
                json={
                    "name": "Alpha Class 1",
                    "lead_teacher_id": t1_id,
                    "teacher_ids": [t2_id],
                    "student_ids": [s1_id],
                },
            )
            assert cls_a1_resp.status_code == 201
            cls_a1_id = cls_a1_resp.json()["id"]

            cls_a2_resp = oa_a_client.post(
                "/api/v1/org/classes",
                json={"name": "Alpha Class 2 (Unassigned to T1)", "lead_teacher_id": t2_id},
            )
            assert cls_a2_resp.status_code == 201
            cls_a2_id = cls_a2_resp.json()["id"]

            assert (
                oa_a_client.post(
                    f"/api/v1/org/classes/{cls_a2_id}/students",
                    json={"student_id": s1_id},
                ).status_code
                == 200
            )
            s1_detail = oa_a_client.get(f"/api/v1/org/users/{s1_id}").json()
            assert {c["id"] for c in s1_detail["classes"]} == {cls_a1_id, cls_a2_id}

            assert (
                oa_a_client.delete(f"/api/v1/org/classes/{cls_a2_id}/students/{s1_id}").status_code
                == 200
            )

            bad_teacher = oa_a_client.post(
                f"/api/v1/org/classes/{cls_a1_id}/teachers",
                json={"teacher_id": s1_id, "is_lead": False},
            )
            assert bad_teacher.status_code == 400

            cls_arch_resp = oa_a_client.post(
                "/api/v1/org/classes",
                json={"name": "Archive Target Class"},
            )
            assert cls_arch_resp.status_code == 201
            cls_arch_id = cls_arch_resp.json()["id"]
            assert oa_a_client.patch(
                f"/api/v1/org/classes/{cls_arch_id}",
                json={"name": "Archive Target Class Renamed"},
            ).status_code == 200
            arch = oa_a_client.post(f"/api/v1/org/classes/{cls_arch_id}/archive")
            assert arch.status_code == 200
            assert arch.json()["status"] == "archived"
            with Session(db_engine) as session:
                db_arch = session.get(Classroom, cls_arch_id)
                assert db_arch is not None and db_arch.status == "archived"
            assert (
                oa_a_client.post(
                    f"/api/v1/org/classes/{cls_arch_id}/students",
                    json={"student_id": s2_id},
                ).status_code
                == 400
            )
            assert oa_a_client.post(f"/api/v1/org/classes/{cls_arch_id}/restore").status_code == 200

            oa_teach_classes = oa_a_client.get("/api/v1/teach/classes")
            assert oa_teach_classes.status_code == 200
            assert {c["id"] for c in oa_teach_classes.json()} >= {cls_a1_id, cls_a2_id, cls_arch_id}

            sa_acting_headers = {"X-Acting-Org-Id": str(org_a_id)}
            sa_cls_resp = sa_client.post(
                "/api/v1/org/classes",
                json={"name": "Super Admin Audited Class"},
                headers=sa_acting_headers,
            )
            assert sa_cls_resp.status_code == 201

            for method, path, body in (
                ("GET", f"/api/v1/org/users/{s_b_id}", None),
                ("PATCH", f"/api/v1/org/users/{s_b_id}", {"display_name": "Probe"}),
                ("POST", f"/api/v1/org/users/{s_b_id}/reset-password", {}),
                ("POST", f"/api/v1/org/users/{s_b_id}/disable", None),
                ("POST", f"/api/v1/org/users/{s_b_id}/enable", None),
                (
                    "POST",
                    "/api/v1/org/students",
                    {
                        "username": f"{prefix}_cross_enroll",
                        "display_name": "Cross",
                        "class_ids": [cls_b_id],
                    },
                ),
                ("GET", f"/api/v1/org/classes/{cls_b_id}", None),
                ("PATCH", f"/api/v1/org/classes/{cls_b_id}", {"name": "Probe"}),
                ("POST", f"/api/v1/org/classes/{cls_b_id}/archive", None),
                ("POST", f"/api/v1/org/classes/{cls_b_id}/restore", None),
                (
                    "POST",
                    f"/api/v1/org/classes/{cls_b_id}/teachers",
                    {"teacher_id": t1_id, "is_lead": False},
                ),
                (
                    "POST",
                    f"/api/v1/org/classes/{cls_a1_id}/teachers",
                    {"teacher_id": t_b_id, "is_lead": False},
                ),
                ("DELETE", f"/api/v1/org/classes/{cls_a1_id}/teachers/{t_b_id}", None),
                (
                    "POST",
                    f"/api/v1/org/classes/{cls_b_id}/students",
                    {"student_id": s1_id},
                ),
                (
                    "POST",
                    f"/api/v1/org/classes/{cls_a1_id}/students",
                    {"student_id": s_b_id},
                ),
                ("DELETE", f"/api/v1/org/classes/{cls_a1_id}/students/{s_b_id}", None),
            ):
                resp = oa_a_client.request(method, path, json=body)
                assert resp.status_code == 404, f"{method} {path} expected 404, got {resp.status_code}: {resp.text}"

            t_zero_resp = oa_a_client.post(
                "/api/v1/org/teachers",
                json={"username": f"{prefix}_t0", "display_name": "Teacher Unassigned"},
            )
            assert t_zero_resp.status_code == 201
            t_zero_temp_pw = t_zero_resp.json()["credential_receipt"]["temporary_password"]

            assert (
                oa_a_client.post(
                    f"/api/v1/org/classes/{cls_a2_id}/students",
                    json={"student_id": s1_id},
                ).status_code
                == 200
            )
            assert (
                oa_a_client.post(
                    f"/api/v1/org/classes/{cls_a2_id}/students",
                    json={"student_id": s2_id},
                ).status_code
                == 200
            )

            t1_client = _login_and_change_password(
                cookie_name, f"{prefix}_t1", t1_temp_pw, "TeacherOne#2026"
            )
            t_zero_client = _login_and_change_password(
                cookie_name, f"{prefix}_t0", t_zero_temp_pw, "TeacherZero#2026"
            )
            try:
                t1_classes = t1_client.get("/api/v1/teach/classes")
                assert t1_classes.status_code == 200
                assert [c["id"] for c in t1_classes.json()] == [cls_a1_id]

                t1_students = t1_client.get("/api/v1/teach/students")
                assert t1_students.status_code == 200
                t1_students_by_id = {u["id"]: u for u in t1_students.json()}
                assert [c["id"] for c in t1_students_by_id[s1_id]["classes"]] == [cls_a1_id]
                assert t1_students_by_id[s2_id]["classes"] == []
                assert all(
                    cls_a2_id not in {c["id"] for c in u["classes"]}
                    for u in t1_students.json()
                )
                assert "Alpha Class 2" not in t1_students.text

                t_zero_students = t_zero_client.get("/api/v1/teach/students")
                assert t_zero_students.status_code == 200
                assert all(u["classes"] == [] for u in t_zero_students.json())

                oa_students = oa_a_client.get("/api/v1/teach/students")
                assert oa_students.status_code == 200
                oa_students_by_id = {u["id"]: u for u in oa_students.json()}
                assert {c["id"] for c in oa_students_by_id[s1_id]["classes"]} == {
                    cls_a1_id,
                    cls_a2_id,
                }
                assert {c["id"] for c in oa_students_by_id[s2_id]["classes"]} == {cls_a2_id}

                sa_students = sa_client.get("/api/v1/teach/students", headers=sa_acting_headers)
                assert sa_students.status_code == 200
                sa_students_by_id = {u["id"]: u for u in sa_students.json()}
                assert {c["id"] for c in sa_students_by_id[s1_id]["classes"]} == {
                    cls_a1_id,
                    cls_a2_id,
                }
                assert {c["id"] for c in sa_students_by_id[s2_id]["classes"]} == {cls_a2_id}

                assert t1_client.get(f"/api/v1/teach/classes/{cls_a2_id}").status_code == 403
                assert (
                    t1_client.delete(
                        f"/api/v1/teach/classes/{cls_a2_id}/students/{s2_id}"
                    ).status_code
                    == 403
                )
                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a2_id}/students/enroll",
                        json={"student_id": s2_id},
                    ).status_code
                    == 403
                )
                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a2_id}/students",
                        json={"username": f"{prefix}_unauth_s", "display_name": "Nope"},
                    ).status_code
                    == 403
                )
                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a2_id}/students/{s1_id}/reset-password"
                    ).status_code
                    == 403
                )
                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a2_id}/students/bulk-import",
                        files={
                            "file": (
                                "unauth.csv",
                                b"username,display_name\nx_unauth,Unauth\n",
                                "text/csv",
                            )
                        },
                    ).status_code
                    == 403
                )

                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a1_id}/students/{s2_id}/reset-password"
                    ).status_code
                    == 403
                )

                not_enrolled_remove = t1_client.delete(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/{s2_id}"
                )
                assert not_enrolled_remove.status_code == 404
                assert not_enrolled_remove.json()["code"] == "ENROLLMENT_NOT_FOUND"

                for method, path, body, files in (
                    ("GET", f"/api/v1/teach/classes/{cls_b_id}", None, None),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_b_id}/students",
                        {"username": f"{prefix}_cross_new", "display_name": "Cross New"},
                        None,
                    ),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_b_id}/students/enroll",
                        {"student_id": s1_id},
                        None,
                    ),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_a1_id}/students/enroll",
                        {"student_id": s_b_id},
                        None,
                    ),
                    ("DELETE", f"/api/v1/teach/classes/{cls_b_id}/students/{s_b_id}", None, None),
                    ("DELETE", f"/api/v1/teach/classes/{cls_a1_id}/students/{s_b_id}", None, None),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_b_id}/students/{s_b_id}/reset-password",
                        {},
                        None,
                    ),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_a1_id}/students/{s_b_id}/reset-password",
                        {},
                        None,
                    ),
                    (
                        "POST",
                        f"/api/v1/teach/classes/{cls_b_id}/students/bulk-import",
                        None,
                        {"file": ("probe.csv", b"username,display_name\np_1,Probe\n", "text/csv")},
                    ),
                ):
                    resp = t1_client.request(method, path, json=body, files=files)
                    assert resp.status_code == 404, f"Teacher {method} {path} expected 404, got {resp.status_code}"

                with (
                    _SessionClient(cookie_name) as s1_a,
                    _SessionClient(cookie_name) as s1_b,
                ):
                    assert _login(s1_a, f"{prefix}_s1", "StudentOneV2#2026").status_code == 200
                    assert _login(s1_b, f"{prefix}_s1", "StudentOneV2#2026").status_code == 200
                    assert redis_clients.cache.scard(user_sessions_key(s1_id)) == 2

                    t_reset = t1_client.post(
                        f"/api/v1/teach/classes/{cls_a1_id}/students/{s1_id}/reset-password"
                    )
                    assert t_reset.status_code == 200
                    assert t_reset.headers.get("cache-control") == "no-store"
                    assert t_reset.json()["must_change_password"] is True
                    assert t_reset.json()["revoked_sessions"] == 2
                    assert s1_a.get("/api/v1/auth/me").status_code == 401
                    assert s1_b.get("/api/v1/auth/me").status_code == 401

                assert (
                    t1_client.post(
                        f"/api/v1/teach/classes/{cls_a1_id}/students/enroll",
                        json={"student_id": s2_id},
                    ).status_code
                    == 200
                )
                assert (
                    t1_client.delete(
                        f"/api/v1/teach/classes/{cls_a1_id}/students/{s2_id}"
                    ).status_code
                    == 200
                )
                second_remove = t1_client.delete(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/{s2_id}"
                )
                assert second_remove.status_code == 404
                assert second_remove.json()["code"] == "ENROLLMENT_NOT_FOUND"
                with Session(db_engine) as session:
                    assert session.get(User, s2_id) is not None

                bad_quote_csv = (
                    "username,display_name\n"
                    f'{prefix}_bad_quote_ok,Should Not Create\n'
                    f'{prefix}_bad_quote_err,"Unclosed Quote\n'
                ).encode("utf-8")
                bad_quote_resp = t1_client.post(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/bulk-import",
                    files={"file": ("broken.csv", bad_quote_csv, "text/csv")},
                )
                assert bad_quote_resp.status_code == 422, bad_quote_resp.text
                assert bad_quote_resp.json()["code"] == "INVALID_CSV_FILE"
                with Session(db_engine) as session:
                    assert (
                        session.execute(
                            select(User).where(User.username == f"{prefix}_bad_quote_ok")
                        ).scalar_one_or_none()
                        is None
                    )

                sparse_wb = Workbook()
                sparse_ws = sparse_wb.active
                assert sparse_ws is not None
                sparse_ws.append(["username", "display_name"])
                sparse_ws["A1000000"] = "sparse_boom"
                sparse_buf = io.BytesIO()
                sparse_wb.save(sparse_buf)
                sparse_resp = t1_client.post(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/bulk-import",
                    files={
                        "file": (
                            "sparse.xlsx",
                            sparse_buf.getvalue(),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    },
                )
                assert sparse_resp.status_code == 422, sparse_resp.text
                assert sparse_resp.json()["code"] == "TOO_MANY_ROWS"

                single_resp = t1_client.post(
                    f"/api/v1/teach/classes/{cls_a1_id}/students",
                    json={"username": f"{prefix}_single", "display_name": "Single Enrolled"},
                )
                assert single_resp.status_code == 201
                assert single_resp.json()["user"]["must_change_password"] is True

                csv_bytes = (
                    "username,display_name,initial_password\n"
                    f"{prefix}_csv_1,CSV One,\n"
                    f"{prefix}_csv_2,=FormulaName,CsvCustom#2026\n"
                    f"{prefix}_csv_1,Dup In File,\n"
                    f"{prefix}_s1,Dup In DB,\n"
                    "bad username,Invalid User,\n"
                    f"{prefix}_csv_bad_name,   ,\n"
                ).encode("utf-8")
                csv_import = t1_client.post(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/bulk-import",
                    files={"file": ("students.csv", csv_bytes, "text/csv")},
                )
                assert csv_import.status_code == 200, csv_import.text
                assert csv_import.headers.get("cache-control") == "no-store"
                csv_body = csv_import.json()
                assert csv_body["total_rows"] == 6
                assert csv_body["created_count"] == 2
                assert csv_body["failed_count"] == 4
                assert [c["username"] for c in csv_body["created"]] == [
                    f"{prefix}_csv_1",
                    f"{prefix}_csv_2",
                ]
                assert {e["row_number"] for e in csv_body["failed"]} == {4, 5, 6, 7}

                parsed_receipt = list(csv.reader(io.StringIO(csv_body["credentials_csv"])))
                assert parsed_receipt[2][1] == "'=FormulaName"

                gen_pw = csv_body["created"][0]["temporary_password"]
                with _SessionClient(cookie_name) as imp_client:
                    imp_login = _login(imp_client, f"{prefix}_csv_1", gen_pw)
                    assert imp_login.status_code == 200
                    assert imp_login.json()["user"]["must_change_password"] is True

                xlsx_bytes = _build_xlsx(
                    [
                        ["username", "display_name", "initial_password"],
                        [f"{prefix}_xlsx_1", "Excel One", None],
                        [f"{prefix}_xlsx_2", "Excel Two", "ExcelPass#2026"],
                        [f"{prefix}_csv_1", "Already Exists", None],
                        [f"{prefix}_xlsx_weak", "Weak Pass", "short"],
                    ]
                )
                xlsx_import = t1_client.post(
                    f"/api/v1/teach/classes/{cls_a1_id}/students/bulk-import",
                    files={
                        "file": (
                            "roster.xlsx",
                            xlsx_bytes,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    },
                )
                assert xlsx_import.status_code == 200, xlsx_import.text
                xlsx_body = xlsx_import.json()
                assert xlsx_body["total_rows"] == 4
                assert xlsx_body["created_count"] == 2
                assert xlsx_body["failed_count"] == 2
                assert [c["username"] for c in xlsx_body["created"]] == [
                    f"{prefix}_xlsx_1",
                    f"{prefix}_xlsx_2",
                ]
                assert {e["row_number"] for e in xlsx_body["failed"]} == {4, 5}

                xlsx_gen_pw = xlsx_body["created"][0]["temporary_password"]
                with _SessionClient(cookie_name) as xlsx_student:
                    assert _login(xlsx_student, f"{prefix}_xlsx_1", xlsx_gen_pw).status_code == 200

                roster = t1_client.get(f"/api/v1/teach/classes/{cls_a1_id}").json()
                enrolled_usernames = {s["username"] for s in roster["students"]}
                assert {
                    f"{prefix}_s1",
                    f"{prefix}_single",
                    f"{prefix}_csv_1",
                    f"{prefix}_csv_2",
                    f"{prefix}_xlsx_1",
                    f"{prefix}_xlsx_2",
                } <= enrolled_usernames
            finally:
                t1_client._client.close()
                t_zero_client._client.close()
        finally:
            oa_a_client._client.close()
            oa_b_client._client.close()
