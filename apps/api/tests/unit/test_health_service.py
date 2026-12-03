from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import REDACTED, Redactor
from app.main import create_app
from app.modules.health import router as health_router
from app.modules.health.service import DependencyStatus, evaluate_readiness


def test_evaluate_readiness_ok_and_degraded_with_redaction() -> None:
    secret = "secret-db-password-42"
    redactor = Redactor([secret])

    code, ok_report = evaluate_readiness(
        probes={"mysql": lambda: None, "redis_cache": lambda: None},
        redactor=redactor,
        extra_checks={"worker_loop": lambda: DependencyStatus(status="ok", age_ms=10, max_age_ms=20000)},
    )
    assert code == 200
    assert ok_report.status == "ready"
    assert ok_report.dependencies["mysql"].status == "ok"
    assert ok_report.dependencies["worker_loop"].age_ms == 10

    def failing_mysql() -> None:
        raise ConnectionError(f"Access denied using password '{secret}'")

    code_err, err_report = evaluate_readiness(
        probes={"mysql": failing_mysql, "redis_cache": lambda: None},
        redactor=redactor,
    )
    assert code_err == 503
    assert err_report.status == "not_ready"
    assert err_report.dependencies["mysql"].status == "error"
    err_text = err_report.dependencies["mysql"].error or ""
    assert secret not in err_text
    assert REDACTED in err_text
    assert err_report.dependencies["redis_cache"].status == "ok"


def test_health_endpoints_return_200_and_503(
    sample_settings: Settings,
    monkeypatch,
) -> None:
    app = create_app(sample_settings)
    app.state.db_engine = object()
    app.state.redis_clients = type("Clients", (), {"cache": object(), "mq": object()})()
    app.state.redactor = Redactor(sample_settings.secret_values())

    monkeypatch.setattr(health_router, "check_mysql", lambda _e: None)
    monkeypatch.setattr(health_router, "check_redis", lambda _c: None)

    client = TestClient(app)
    for path in ("/healthz", "/api/v1/healthz"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "service": "api"}

    for path in ("/readyz", "/api/v1/readyz"):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"
        assert set(body["dependencies"].keys()) == {"mysql", "redis_cache", "redis_mq"}
        assert all(dep["status"] == "ok" for dep in body["dependencies"].values())

    def broken_mysql(_e) -> None:
        raise RuntimeError(f"failed with {sample_settings.mysql_password.get_secret_value()}")

    monkeypatch.setattr(health_router, "check_mysql", broken_mysql)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["dependencies"]["mysql"]["status"] == "error"
    assert sample_settings.mysql_password.get_secret_value() not in resp.text
    assert REDACTED in body["dependencies"]["mysql"]["error"]
