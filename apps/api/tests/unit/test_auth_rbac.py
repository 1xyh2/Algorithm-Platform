from __future__ import annotations

import base64
import io
import json
import logging

import pytest
from starlette.requests import Request

from app.core.config import Settings
from app.core.logging import configure_logging
from app.modules.auth.audit import AuditEvent, StructuredLogAuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import (
    hash_password,
    validate_password_policy,
    verify_password,
)
from app.modules.auth.rbac import (
    assert_same_org_or_404,
    parse_acting_org_header,
    should_set_secure_cookie,
)
from app.modules.auth.sessions import generate_session_id
from app.modules.auth.types import (
    ActorUser,
    AuthContext,
    Role,
    UserStatus,
    role_home_path,
)


def _make_request(scheme: str = "http", headers: list[tuple[bytes, bytes]] | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "scheme": scheme,
        "path": "/api/v1/auth/login",
        "headers": headers or [],
    }
    return Request(scope)


def test_password_hash_verify_and_policy() -> None:
    hashed = hash_password("StrongPass#2026")
    assert hashed.startswith("$argon2id$")
    assert verify_password("StrongPass#2026", hashed) is True
    assert verify_password("WrongPass#2026", hashed) is False
    assert verify_password("anything", "not-a-valid-hash") is False

    validate_password_policy("ValidPass#1")
    with pytest.raises(ValueError, match="at least 8"):
        validate_password_policy("short7")
    with pytest.raises(ValueError, match="at most 128"):
        validate_password_policy("x" * 129)
    with pytest.raises(ValueError, match="blank"):
        validate_password_policy("        ")


def test_session_id_has_at_least_256_bits_entropy() -> None:
    token = generate_session_id()
    padded = token + "=" * (-len(token) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    assert len(raw) >= 32
    assert token != generate_session_id()


def test_role_hierarchy_and_home_paths() -> None:
    def make_ctx(role: Role) -> AuthContext:
        actor = ActorUser(
            id=1,
            org_id=None if role == Role.SUPER_ADMIN else 10,
            org_name=None if role == Role.SUPER_ADMIN else "Org 10",
            username=role.value,
            display_name=role.value,
            role=role,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        )
        return AuthContext(
            actor_user=actor,
            effective_org_id=actor.org_id,
            is_acting_org=False,
            session_id="sid",
        )

    assert make_ctx(Role.STUDENT).has_role_at_least(Role.STUDENT) is True
    assert make_ctx(Role.STUDENT).has_role_at_least(Role.TEACHER) is False
    assert make_ctx(Role.TEACHER).has_role_at_least(Role.TEACHER) is True
    assert make_ctx(Role.TEACHER).has_role_at_least(Role.ORG_ADMIN) is False
    assert make_ctx(Role.ORG_ADMIN).has_role_at_least(Role.TEACHER) is True
    assert make_ctx(Role.ORG_ADMIN).has_role_at_least(Role.ORG_ADMIN) is True
    assert make_ctx(Role.ORG_ADMIN).has_role_at_least(Role.SUPER_ADMIN) is False
    assert make_ctx(Role.SUPER_ADMIN).has_role_at_least(Role.SUPER_ADMIN) is True

    assert role_home_path(Role.STUDENT) == "/dashboard"
    assert role_home_path(Role.TEACHER) == "/teach"
    assert role_home_path(Role.ORG_ADMIN) == "/org"
    assert role_home_path(Role.SUPER_ADMIN) == "/admin"


def test_should_set_secure_cookie(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)

    monkeypatch.setenv("COOKIE_SECURE", "true")
    secure_settings = Settings()
    assert should_set_secure_cookie(_make_request("http"), secure_settings) is True

    monkeypatch.setenv("COOKIE_SECURE", "false")
    http_settings = Settings()
    assert should_set_secure_cookie(_make_request("http"), http_settings) is False
    assert should_set_secure_cookie(_make_request("https"), http_settings) is True
    assert (
        should_set_secure_cookie(
            _make_request("http", headers=[(b"x-forwarded-proto", b"https")]),
            http_settings,
        )
        is True
    )


def test_parse_acting_org_header_and_same_org_boundary() -> None:
    assert parse_acting_org_header(None) is None
    assert parse_acting_org_header("   ") is None
    assert parse_acting_org_header("42") == 42

    for bad in ("0", "-5", "abc", "12.3", "1 2"):
        with pytest.raises(ApiError) as exc_info:
            parse_acting_org_header(bad)
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "INVALID_ACTING_ORG_ID"

    assert_same_org_or_404(10, 10)
    for mismatched in (None, 11):
        with pytest.raises(ApiError) as exc_info:
            assert_same_org_or_404(mismatched, 10)
        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "NOT_FOUND"


def test_audit_recorder_emits_structured_redacted_json() -> None:
    buf = io.StringIO()
    configure_logging(
        service_name="api",
        level="info",
        secrets=("super-secret-canary",),
        stream=buf,
    )
    recorder = StructuredLogAuditRecorder(logging.getLogger("app.audit.test"))
    recorder.record(
        AuditEvent(
            event_type="org_context.enter",
            actor_user_id=1,
            actor_username="admin",
            actor_role="super_admin",
            target_org_id=7,
            resource_type="organization",
            resource_id="7",
            metadata={"org_slug": "xinghuo-oi", "secret_note": "super-secret-canary"},
        )
    )

    raw = buf.getvalue().strip()
    assert "super-secret-canary" not in raw
    entry = json.loads(raw)
    assert entry["audit"] is True
    assert entry["event_type"] == "org_context.enter"
    assert entry["actor_user_id"] == 1
    assert entry["actor_role"] == "super_admin"
    assert entry["target_org_id"] == 7
    assert entry["metadata"]["org_slug"] == "xinghuo-oi"
    assert entry["metadata"]["secret_note"] == "[REDACTED]"
