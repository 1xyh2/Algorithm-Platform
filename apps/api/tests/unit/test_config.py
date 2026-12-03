from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings, parse_host_port


def test_settings_builds_mysql_url_with_special_password_chars(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    special_pw = "p@ss%w/rd:with#chars"
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MYSQL_PASSWORD", special_pw)

    settings = Settings()
    url = settings.sqlalchemy_url()

    assert url.drivername == "mysql+pymysql"
    assert url.username == "algo_app"
    assert url.password == special_pw
    assert url.host == "mysql"
    assert url.port == 3306
    assert url.database == "algorithm_platform"
    assert url.query["charset"] == "utf8mb4"
    assert special_pw in settings.secret_values()


def test_settings_rejects_blank_required_secret(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MYSQL_PASSWORD", "   ")

    with pytest.raises(ValidationError):
        Settings()


def test_settings_collects_unique_secret_values(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "test-bootstrap-admin-secret")
    settings = Settings()
    secrets = settings.secret_values()
    assert "test-mysql-password-secret" in secrets
    assert "test-redis-cache-secret" in secrets
    assert "test-redis-mq-secret" in secrets
    assert "test-session-salt-secret" in secrets
    assert "test-fortune-salt-secret" in secrets
    assert "test-bootstrap-admin-secret" in secrets
    assert len(secrets) == len(set(secrets))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.0.0.0:8001", ("0.0.0.0", 8001)),
        (":8001", ("0.0.0.0", 8001)),
        ("127.0.0.1:9000", ("127.0.0.1", 9000)),
    ],
)
def test_parse_host_port_valid(raw: str, expected: tuple[str, int]) -> None:
    assert parse_host_port(raw) == expected


@pytest.mark.parametrize("raw", ["8001", "0.0.0.0:0", "0.0.0.0:70000", "0.0.0.0:abc"])
def test_parse_host_port_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_host_port(raw)
