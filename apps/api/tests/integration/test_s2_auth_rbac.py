from __future__ import annotations

import base64
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie

import httpx
import pytest
from sqlalchemy import delete, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import AuditLog, Organization, User
from app.modules.auth.passwords import hash_password
from app.modules.auth.sessions import (
    create_session,
    delete_session,
    get_session,
    refresh_session_ttl,
    session_key,
    user_sessions_key,
)

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _nginx_base_url() -> str | None:
    raw = os.environ.get("INTEGRATION_NGINX_URL", "").strip()
    return raw.rstrip("/") if raw else None


class _SessionClient:
    def __init__(self, cookie_name: str, *, follow_redirects: bool = False) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=5.0, follow_redirects=follow_redirects)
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
        url: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(method, url, json=json, headers=req_headers)
        self._sync_cookie(response)
        return response

    def get(self, url: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("GET", url, headers=headers)

    def post(
        self,
        url: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("POST", url, json=json, headers=headers)


@dataclass
class S2Fixtures:
    prefix: str
    cookie_name: str
    super_admin_id: int
    super_admin_username: str
    super_admin_password: str
    org_a_id: int
    org_b_id: int
    org_admin_a_id: int
    org_admin_a_username: str
    teacher_a_id: int
    teacher_a_username: str
    student_a_id: int
    student_a_username: str
    student_a2_id: int
    student_a2_username: str
    disabled_student_a_id: int
    disabled_student_a_username: str
    must_change_user_id: int
    must_change_username: str
    org_admin_b_id: int
    org_admin_b_username: str
    student_b_id: int
    student_b_username: str
    default_password: str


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
def s2_fixtures(db_engine: Engine, redis_clients: RedisClients) -> Iterator[S2Fixtures]:
    settings = Settings()
    prefix = f"s2t_{secrets.token_hex(4)}"
    default_password = "InitialPass#2026"
    pw_hash = hash_password(default_password)

    first_seed = run_seed(db_engine, settings)
    second_seed = run_seed(db_engine, settings)
    assert len(first_seed) >= 2
    assert all(r.status == "unchanged" for r in second_seed)

    admin_username = settings.bootstrap_super_admin_username
    assert settings.bootstrap_super_admin_password is not None
    admin_password = settings.bootstrap_super_admin_password.get_secret_value()

    created_user_ids: list[int] = []
    created_org_ids: list[int] = []

    with Session(db_engine) as session:
        super_admin = session.execute(
            select(User).where(User.username == admin_username)
        ).scalar_one()
        assert super_admin.role == "super_admin"
        assert super_admin.org_id is None

        org_a = Organization(name=f"Org Alpha {prefix}", slug=f"{prefix}-alpha")
        org_b = Organization(name=f"Org Beta {prefix}", slug=f"{prefix}-beta")
        session.add_all([org_a, org_b])
        session.flush()
        created_org_ids.extend([org_a.id, org_b.id])

        def add_user(
            org_id: int,
            suffix: str,
            role: str,
            *,
            status: str = "active",
            must_change: bool = False,
        ) -> User:
            user = User(
                org_id=org_id,
                username=f"{prefix}_{suffix}",
                display_name=f"User {suffix}",
                password_hash=pw_hash,
                role=role,
                status=status,
                must_change_password=must_change,
            )
            session.add(user)
            session.flush()
            created_user_ids.append(user.id)
            return user

        org_admin_a = add_user(org_a.id, "org_admin_a", "org_admin")
        teacher_a = add_user(org_a.id, "teacher_a", "teacher")
        student_a = add_user(org_a.id, "student_a", "student")
        student_a2 = add_user(org_a.id, "student_a2", "student")
        disabled_student_a = add_user(org_a.id, "disabled_a", "student", status="disabled")
        must_change_user = add_user(org_a.id, "must_change_a", "student", must_change=True)

        org_admin_b = add_user(org_b.id, "org_admin_b", "org_admin")
        student_b = add_user(org_b.id, "student_b", "student")
        session.commit()

        fixtures = S2Fixtures(
            prefix=prefix,
            cookie_name=settings.session_cookie_name,
            super_admin_id=super_admin.id,
            super_admin_username=admin_username,
            super_admin_password=admin_password,
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            org_admin_a_id=org_admin_a.id,
            org_admin_a_username=org_admin_a.username,
            teacher_a_id=teacher_a.id,
            teacher_a_username=teacher_a.username,
            student_a_id=student_a.id,
            student_a_username=student_a.username,
            student_a2_id=student_a2.id,
            student_a2_username=student_a2.username,
            disabled_student_a_id=disabled_student_a.id,
            disabled_student_a_username=disabled_student_a.username,
            must_change_user_id=must_change_user.id,
            must_change_username=must_change_user.username,
            org_admin_b_id=org_admin_b.id,
            org_admin_b_username=org_admin_b.username,
            student_b_id=student_b.id,
            student_b_username=student_b.username,
            default_password=default_password,
        )

    try:
        yield fixtures
    finally:
        for uid in created_user_ids:
            idx_key = user_sessions_key(uid)
            for sid in redis_clients.cache.smembers(idx_key):
                redis_clients.cache.delete(session_key(sid))
            redis_clients.cache.delete(idx_key)
        with Session(db_engine) as session:
            audit_clauses = []
            if created_user_ids:
                audit_clauses.append(AuditLog.actor_user_id.in_(created_user_ids))
            if created_org_ids:
                audit_clauses.append(AuditLog.acting_org_id.in_(created_org_ids))
            if audit_clauses:
                session.execute(delete(AuditLog).where(or_(*audit_clauses)))
            if created_user_ids:
                session.execute(delete(User).where(User.id.in_(created_user_ids)))
            if created_org_ids:
                session.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
            session.commit()


def _login(
    client: _SessionClient,
    username: str,
    password: str,
    *,
    base_url: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    url = f"{(base_url or _api_base_url())}/api/v1/auth/login"
    return client.post(url, json={"username": username, "password": password}, headers=headers)


def test_mysql_users_and_organizations_check_constraints(
    db_engine: Engine,
    s2_fixtures: S2Fixtures,
) -> None:
    dummy_hash = hash_password("CheckConstraint#1")

    with db_engine.connect() as conn:
        with pytest.raises((IntegrityError, OperationalError)) as bad_sa_exc:
            conn.execute(
                text(
                    """
                    INSERT INTO users (org_id, username, display_name, password_hash, role, status)
                    VALUES (:org_id, :username, 'Bad SA', :pw, 'super_admin', 'active')
                    """
                ),
                {
                    "org_id": s2_fixtures.org_a_id,
                    "username": f"{s2_fixtures.prefix}_bad_sa",
                    "pw": dummy_hash,
                },
            )
        assert "ck_users_super_admin_org_scope" in str(bad_sa_exc.value)
        conn.rollback()

        with pytest.raises((IntegrityError, OperationalError)) as bad_stu_exc:
            conn.execute(
                text(
                    """
                    INSERT INTO users (org_id, username, display_name, password_hash, role, status)
                    VALUES (NULL, :username, 'Bad Student', :pw, 'student', 'active')
                    """
                ),
                {"username": f"{s2_fixtures.prefix}_bad_stu", "pw": dummy_hash},
            )
        assert "ck_users_super_admin_org_scope" in str(bad_stu_exc.value)
        conn.rollback()

        with pytest.raises((IntegrityError, OperationalError)) as bad_role_exc:
            conn.execute(
                text(
                    """
                    INSERT INTO users (org_id, username, display_name, password_hash, role, status)
                    VALUES (:org_id, :username, 'Bad Role', :pw, 'owner', 'active')
                    """
                ),
                {
                    "org_id": s2_fixtures.org_a_id,
                    "username": f"{s2_fixtures.prefix}_bad_role",
                    "pw": dummy_hash,
                },
            )
        assert "ck_users_role_valid" in str(bad_role_exc.value)
        conn.rollback()

        with pytest.raises((IntegrityError, OperationalError)) as bad_org_status_exc:
            conn.execute(
                text(
                    """
                    INSERT INTO organizations (name, slug, status)
                    VALUES ('Invalid Status Org', :slug, 'deleted')
                    """
                ),
                {"slug": f"{s2_fixtures.prefix}-bad-status"},
            )
        assert "ck_organizations_status_valid" in str(bad_org_status_exc.value)
        conn.rollback()

        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO users (org_id, username, display_name, password_hash, role, status)
                    VALUES (:org_id, :username, 'Dup Username', :pw, 'student', 'active')
                    """
                ),
                {
                    "org_id": s2_fixtures.org_b_id,
                    "username": s2_fixtures.student_a_username,
                    "pw": dummy_hash,
                },
            )
        conn.rollback()

        with pytest.raises(IntegrityError):
            conn.execute(
                text("DELETE FROM organizations WHERE id = :org_id"),
                {"org_id": s2_fixtures.org_a_id},
            )
        conn.rollback()


def test_login_cookie_attributes_sliding_ttl_and_logout(
    s2_fixtures: S2Fixtures,
    redis_clients: RedisClients,
) -> None:
    settings = Settings()

    with _SessionClient(s2_fixtures.cookie_name) as client:
        wrong_pw = _login(client, s2_fixtures.student_a_username, "WrongPass#123")
        missing_user = _login(client, f"{s2_fixtures.prefix}_does_not_exist", "WrongPass#123")
        disabled_user = _login(
            client,
            s2_fixtures.disabled_student_a_username,
            s2_fixtures.default_password,
        )
        assert wrong_pw.status_code == 401
        assert missing_user.status_code == 401
        assert disabled_user.status_code == 401
        assert wrong_pw.json() == missing_user.json() == disabled_user.json()

        https_probe = _login(
            client,
            s2_fixtures.student_a_username,
            s2_fixtures.default_password,
            headers={"X-Forwarded-Proto": "https"},
        )
        assert https_probe.status_code == 200
        set_cookie = https_probe.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
        assert "Secure" in set_cookie

        sid_https = client.session_id
        assert sid_https is not None
        padded = sid_https + "=" * (-len(sid_https) % 4)
        assert len(base64.urlsafe_b64decode(padded.encode("ascii"))) >= 32
        redis_clients.cache.delete(session_key(sid_https))
        redis_clients.cache.srem(user_sessions_key(s2_fixtures.student_a_id), sid_https)

    with _SessionClient(s2_fixtures.cookie_name) as client:
        login_resp = _login(
            client,
            s2_fixtures.student_a_username,
            s2_fixtures.default_password,
        )
        assert login_resp.status_code == 200
        body = login_resp.json()
        assert body["user"]["username"] == s2_fixtures.student_a_username
        assert body["home_path"] == "/dashboard"

        sid = client.session_id
        assert sid is not None
        s_key = session_key(sid)
        u_key = user_sessions_key(s2_fixtures.student_a_id)
        assert redis_clients.cache.exists(s_key) == 1
        assert redis_clients.cache.sismember(u_key, sid)

        redis_clients.cache.expire(s_key, 120)
        redis_clients.cache.expire(u_key, 120)
        assert redis_clients.cache.ttl(s_key) <= 120

        me_resp = client.get(
            f"{_api_base_url()}/api/v1/auth/me",
            headers={"X-Forwarded-Proto": "https"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["user"]["id"] == s2_fixtures.student_a_id
        assert redis_clients.cache.ttl(s_key) > settings.session_ttl_seconds - 60
        assert redis_clients.cache.ttl(u_key) > settings.session_ttl_seconds - 60
        me_set_cookies = me_resp.headers.get_list("set-cookie")
        assert len(me_set_cookies) == 1
        assert f"{s2_fixtures.cookie_name}={sid}" in me_set_cookies[0]
        assert f"Max-Age={settings.session_ttl_seconds}" in me_set_cookies[0]
        assert "HttpOnly" in me_set_cookies[0]
        assert "SameSite=lax" in me_set_cookies[0] or "SameSite=Lax" in me_set_cookies[0]
        assert "Secure" in me_set_cookies[0]

        logout_resp = client.post(f"{_api_base_url()}/api/v1/auth/logout")
        assert logout_resp.status_code == 200
        assert client.session_id is None
        assert redis_clients.cache.exists(s_key) == 0
        assert not redis_clients.cache.sismember(u_key, sid)

        after_logout = client.get(f"{_api_base_url()}/api/v1/auth/me")
        assert after_logout.status_code == 401
        assert after_logout.headers.get_list("set-cookie") == []


def test_atomic_session_refresh_never_resurrects_revoked_session(
    s2_fixtures: S2Fixtures,
    redis_clients: RedisClients,
) -> None:
    settings = Settings()
    uid = s2_fixtures.student_a_id
    u_key = user_sessions_key(uid)

    rec = create_session(redis_clients.cache, uid, settings.session_ttl_seconds)
    s_key = session_key(rec.session_id)
    assert get_session(redis_clients.cache, rec.session_id) is not None

    delete_session(redis_clients.cache, rec.session_id, user_id=uid)
    assert redis_clients.cache.exists(s_key) == 0
    assert not redis_clients.cache.sismember(u_key, rec.session_id)

    assert refresh_session_ttl(redis_clients.cache, rec, settings.session_ttl_seconds) is None
    assert redis_clients.cache.exists(s_key) == 0
    assert not redis_clients.cache.sismember(u_key, rec.session_id)

    with _SessionClient(s2_fixtures.cookie_name) as client:
        client.session_id = rec.session_id
        revoked_me = client.get(f"{_api_base_url()}/api/v1/auth/me")
        assert revoked_me.status_code == 401
        assert revoked_me.headers.get_list("set-cookie") == []
        assert redis_clients.cache.exists(s_key) == 0
        assert not redis_clients.cache.sismember(u_key, rec.session_id)

    rec2 = create_session(redis_clients.cache, uid, settings.session_ttl_seconds)
    s_key2 = session_key(rec2.session_id)
    try:
        redis_clients.cache.srem(u_key, rec2.session_id)
        assert redis_clients.cache.exists(s_key2) == 1
        assert not redis_clients.cache.sismember(u_key, rec2.session_id)

        assert refresh_session_ttl(redis_clients.cache, rec2, settings.session_ttl_seconds) is None
        assert not redis_clients.cache.sismember(u_key, rec2.session_id)

        with _SessionClient(s2_fixtures.cookie_name) as client:
            client.session_id = rec2.session_id
            partial_me = client.get(f"{_api_base_url()}/api/v1/auth/me")
            assert partial_me.status_code == 401
            assert partial_me.headers.get_list("set-cookie") == []
            assert not redis_clients.cache.sismember(u_key, rec2.session_id)
    finally:
        redis_clients.cache.delete(s_key2)
        redis_clients.cache.srem(u_key, rec2.session_id)


def test_must_change_password_gate_and_session_rotation(
    s2_fixtures: S2Fixtures,
) -> None:
    new_password = "RotatedPass#2026"

    with (
        _SessionClient(s2_fixtures.cookie_name) as dev1,
        _SessionClient(s2_fixtures.cookie_name) as dev2,
    ):
        r1 = _login(dev1, s2_fixtures.must_change_username, s2_fixtures.default_password)
        r2 = _login(dev2, s2_fixtures.must_change_username, s2_fixtures.default_password)
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json()["user"]["must_change_password"] is True

        me_allowed = dev1.get(f"{_api_base_url()}/api/v1/auth/me")
        assert me_allowed.status_code == 200
        assert me_allowed.json()["user"]["must_change_password"] is True

        health_allowed = dev1.get(f"{_api_base_url()}/healthz")
        assert health_allowed.status_code == 200

        for blocked_path in (
            "/api/v1/teach/context",
            "/api/v1/org/context",
            "/api/v1/admin/organizations",
            "/api/v1/nonexistent-gated-route",
        ):
            blocked = dev1.get(f"{_api_base_url()}{blocked_path}")
            assert blocked.status_code == 403, f"expected 403 for {blocked_path}, got {blocked.status_code}"
            assert blocked.json()["code"] == "MUST_CHANGE_PASSWORD"

        bad_cur = dev1.post(
            f"{_api_base_url()}/api/v1/auth/change-password",
            json={"current_password": "WrongOldPassword", "new_password": new_password},
        )
        assert bad_cur.status_code == 400
        assert bad_cur.json()["code"] == "INVALID_CURRENT_PASSWORD"

        old_dev1_sid = dev1.session_id
        changed = dev1.post(
            f"{_api_base_url()}/api/v1/auth/change-password",
            json={"current_password": s2_fixtures.default_password, "new_password": new_password},
        )
        assert changed.status_code == 200
        assert changed.json()["user"]["must_change_password"] is False
        assert changed.json()["revoked_sessions"] >= 2
        assert old_dev1_sid is not None
        assert dev1.session_id is not None and dev1.session_id != old_dev1_sid
        change_cookies = changed.headers.get_list("set-cookie")
        assert len(change_cookies) == 1
        assert f"{s2_fixtures.cookie_name}={dev1.session_id}" in change_cookies[0]
        assert old_dev1_sid not in change_cookies[0]

        dev1_me = dev1.get(f"{_api_base_url()}/api/v1/auth/me")
        assert dev1_me.status_code == 200
        assert dev1_me.json()["user"]["must_change_password"] is False

        dev2_me = dev2.get(f"{_api_base_url()}/api/v1/auth/me")
        assert dev2_me.status_code == 401

        dev1_teach = dev1.get(f"{_api_base_url()}/api/v1/teach/context")
        assert dev1_teach.status_code == 403
        assert dev1_teach.json()["code"] == "FORBIDDEN"


def test_rbac_cross_org_404_same_org_403_and_acting_org_enforcement(
    s2_fixtures: S2Fixtures,
    redis_clients: RedisClients,
) -> None:
    with (
        _SessionClient(s2_fixtures.cookie_name) as student_client,
        _SessionClient(s2_fixtures.cookie_name) as teacher_client,
        _SessionClient(s2_fixtures.cookie_name) as org_admin_a_client,
        _SessionClient(s2_fixtures.cookie_name) as super_admin_client,
    ):
        assert _login(student_client, s2_fixtures.student_a_username, s2_fixtures.default_password).status_code == 200
        assert _login(teacher_client, s2_fixtures.teacher_a_username, s2_fixtures.default_password).status_code == 200
        assert _login(org_admin_a_client, s2_fixtures.org_admin_a_username, s2_fixtures.default_password).status_code == 200
        assert _login(super_admin_client, s2_fixtures.super_admin_username, s2_fixtures.super_admin_password).status_code == 200

        assert student_client.get(f"{_api_base_url()}/api/v1/teach/context").status_code == 403
        assert student_client.get(f"{_api_base_url()}/api/v1/org/context").status_code == 403
        assert student_client.get(f"{_api_base_url()}/api/v1/admin/organizations").status_code == 403

        teach_ok = teacher_client.get(f"{_api_base_url()}/api/v1/teach/context")
        assert teach_ok.status_code == 200
        assert teach_ok.json()["organization"]["id"] == s2_fixtures.org_a_id
        assert teacher_client.get(f"{_api_base_url()}/api/v1/org/context").status_code == 403
        assert teacher_client.get(f"{_api_base_url()}/api/v1/admin/organizations").status_code == 403

        oa_teach = org_admin_a_client.get(f"{_api_base_url()}/api/v1/teach/context")
        assert oa_teach.status_code == 200
        assert oa_teach.json()["organization"]["id"] == s2_fixtures.org_a_id
        oa_org = org_admin_a_client.get(f"{_api_base_url()}/api/v1/org/context")
        assert oa_org.status_code == 200
        assert oa_org.json()["organization"]["id"] == s2_fixtures.org_a_id
        assert org_admin_a_client.get(f"{_api_base_url()}/api/v1/admin/organizations").status_code == 403

        spoof_header = org_admin_a_client.get(
            f"{_api_base_url()}/api/v1/org/context",
            headers={"X-Acting-Org-Id": str(s2_fixtures.org_b_id)},
        )
        assert spoof_header.status_code == 403
        assert spoof_header.json()["code"] == "ACTING_ORG_FORBIDDEN"

        same_org_member = org_admin_a_client.get(
            f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_a_id}"
        )
        assert same_org_member.status_code == 200
        assert same_org_member.json()["username"] == s2_fixtures.student_a_username

        cross_org_member = org_admin_a_client.get(
            f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_b_id}"
        )
        assert cross_org_member.status_code == 404
        assert cross_org_member.json()["code"] == "NOT_FOUND"

        cross_org_disable = org_admin_a_client.post(
            f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_b_id}/disable"
        )
        assert cross_org_disable.status_code == 404

        super_admin_probe = org_admin_a_client.get(
            f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.super_admin_id}"
        )
        assert super_admin_probe.status_code == 404

        missing_header_org = super_admin_client.get(f"{_api_base_url()}/api/v1/org/context")
        assert missing_header_org.status_code == 400
        assert missing_header_org.json()["code"] == "ACTING_ORG_REQUIRED"

        missing_header_teach = super_admin_client.get(f"{_api_base_url()}/api/v1/teach/context")
        assert missing_header_teach.status_code == 400
        assert missing_header_teach.json()["code"] == "ACTING_ORG_REQUIRED"

        bad_header = super_admin_client.get(
            f"{_api_base_url()}/api/v1/org/context",
            headers={"X-Acting-Org-Id": "not-an-int"},
        )
        assert bad_header.status_code == 400
        assert bad_header.json()["code"] == "INVALID_ACTING_ORG_ID"

        unknown_org_header = super_admin_client.get(
            f"{_api_base_url()}/api/v1/org/context",
            headers={"X-Acting-Org-Id": "99999999"},
        )
        assert unknown_org_header.status_code == 400
        assert unknown_org_header.json()["code"] == "INVALID_ACTING_ORG_ID"

        orgs_list = super_admin_client.get(f"{_api_base_url()}/api/v1/admin/organizations")
        assert orgs_list.status_code == 200
        org_ids = {row["id"] for row in orgs_list.json()}
        assert {s2_fixtures.org_a_id, s2_fixtures.org_b_id} <= org_ids

        enter_resp = super_admin_client.post(
            f"{_api_base_url()}/api/v1/admin/acting-org/enter",
            json={"org_id": s2_fixtures.org_a_id},
        )
        assert enter_resp.status_code == 200
        assert enter_resp.json()["actor_user_id"] == s2_fixtures.super_admin_id
        assert enter_resp.json()["acting_org"]["id"] == s2_fixtures.org_a_id

        sa_me = super_admin_client.get(
            f"{_api_base_url()}/api/v1/auth/me",
            headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
        )
        assert sa_me.status_code == 200
        assert sa_me.json()["user"]["id"] == s2_fixtures.super_admin_id
        assert sa_me.json()["is_acting_org"] is True
        assert sa_me.json()["acting_org"]["id"] == s2_fixtures.org_a_id

        sa_org_ctx = super_admin_client.get(
            f"{_api_base_url()}/api/v1/org/context",
            headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
        )
        assert sa_org_ctx.status_code == 200
        assert sa_org_ctx.json()["actor_user_id"] == s2_fixtures.super_admin_id
        assert sa_org_ctx.json()["is_acting_org"] is True
        assert sa_org_ctx.json()["organization"]["id"] == s2_fixtures.org_a_id

        sa_cross_mismatch = super_admin_client.get(
            f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_b_id}",
            headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
        )
        assert sa_cross_mismatch.status_code == 404

        with (
            _SessionClient(s2_fixtures.cookie_name) as dev_a,
            _SessionClient(s2_fixtures.cookie_name) as dev_b,
        ):
            assert _login(dev_a, s2_fixtures.student_a2_username, s2_fixtures.default_password).status_code == 200
            assert _login(dev_b, s2_fixtures.student_a2_username, s2_fixtures.default_password).status_code == 200
            assert redis_clients.cache.scard(user_sessions_key(s2_fixtures.student_a2_id)) == 2

            reset_resp = super_admin_client.post(
                f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_a2_id}/reset-password",
                headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
                json={"new_password": "AdminResetPass#2026"},
            )
            assert reset_resp.status_code == 200
            assert reset_resp.json()["must_change_password"] is True
            assert reset_resp.json()["revoked_sessions"] == 2
            assert redis_clients.cache.scard(user_sessions_key(s2_fixtures.student_a2_id)) == 0
            assert dev_a.get(f"{_api_base_url()}/api/v1/auth/me").status_code == 401
            assert dev_b.get(f"{_api_base_url()}/api/v1/auth/me").status_code == 401

        with (
            _SessionClient(s2_fixtures.cookie_name) as dev_c,
            _SessionClient(s2_fixtures.cookie_name) as dev_d,
        ):
            assert _login(dev_c, s2_fixtures.student_a2_username, "AdminResetPass#2026").status_code == 200
            assert _login(dev_d, s2_fixtures.student_a2_username, "AdminResetPass#2026").status_code == 200
            assert redis_clients.cache.scard(user_sessions_key(s2_fixtures.student_a2_id)) == 2

            disable_resp = super_admin_client.post(
                f"{_api_base_url()}/api/v1/org/members/{s2_fixtures.student_a2_id}/disable",
                headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
            )
            assert disable_resp.status_code == 200
            assert disable_resp.json()["status"] == "disabled"
            assert disable_resp.json()["revoked_sessions"] == 2
            assert redis_clients.cache.scard(user_sessions_key(s2_fixtures.student_a2_id)) == 0
            assert dev_c.get(f"{_api_base_url()}/api/v1/auth/me").status_code == 401
            assert dev_d.get(f"{_api_base_url()}/api/v1/auth/me").status_code == 401
            assert _login(dev_c, s2_fixtures.student_a2_username, "AdminResetPass#2026").status_code == 401

        exit_resp = super_admin_client.post(
            f"{_api_base_url()}/api/v1/admin/acting-org/exit",
            headers={"X-Acting-Org-Id": str(s2_fixtures.org_a_id)},
        )
        assert exit_resp.status_code == 200
        assert exit_resp.json()["actor_user_id"] == s2_fixtures.super_admin_id
        assert exit_resp.json()["exited_org_id"] == s2_fixtures.org_a_id


def test_nginx_single_origin_session_cookie_flow(s2_fixtures: S2Fixtures) -> None:
    nginx_url = _nginx_base_url()
    if not nginx_url:
        pytest.skip("INTEGRATION_NGINX_URL not set")

    with _SessionClient(s2_fixtures.cookie_name, follow_redirects=False) as client:
        unauth_dashboard = client.get(f"{nginx_url}/dashboard")
        assert unauth_dashboard.status_code in (302, 307)
        assert "/login?next=%2Fdashboard" in unauth_dashboard.headers.get("location", "")

        login_resp = _login(
            client,
            s2_fixtures.student_a_username,
            s2_fixtures.default_password,
            base_url=nginx_url,
        )
        assert login_resp.status_code == 200

        authed_dashboard = client.get(f"{nginx_url}/dashboard")
        assert authed_dashboard.status_code == 200
        assert "Algorithm Platform" in authed_dashboard.text

        forbidden_admin = client.get(f"{nginx_url}/admin")
        assert forbidden_admin.status_code in (302, 307)
        assert "/403" in forbidden_admin.headers.get("location", "")
