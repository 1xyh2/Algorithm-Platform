from __future__ import annotations

import datetime as dt
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from redis import Redis

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models.org_user import Organization, User, utc_now
from app.models.problem import Problem
from app.models.submission import Submission
from app.modules.auth.passwords import hash_password

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")
WORKER_URL = os.environ.get("INTEGRATION_WORKER_URL", "http://api-worker:8001").rstrip("/")
NGINX_URL = os.environ.get("INTEGRATION_NGINX_URL", "http://nginx:80").rstrip("/")
MOCK_WEBHOOK_ADMIN_URL = os.environ.get("MOCK_WEBHOOK_ADMIN_URL", "http://mock-webhook:9099").rstrip("/")
WEBHOOK_SECRET_CANARY = os.environ.get("WEBHOOK_SECRET_CANARY", "CANARY_WEBHOOK_SECRET_TOKEN_778899")
SUPER_ADMIN_USERNAME = os.environ.get("BOOTSTRAP_SUPER_ADMIN_USERNAME", "admin")
SUPER_ADMIN_PASSWORD = os.environ.get("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "")


def _login(client: httpx.Client, username: str, password: str) -> None:
    resp = client.post(
        f"{NGINX_URL}/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"


def _write_backup_status(completed_at: dt.datetime, snapshot_id: str) -> None:
    path = Path("/backups/last_success.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "completed_at": completed_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "snapshot_id": snapshot_id,
                "status": "ok",
            }
        ),
        encoding="utf-8",
    )
    tmp.replace(path)


def _fetch_webhook_events() -> list[dict[str, Any]]:
    resp = httpx.get(f"{MOCK_WEBHOOK_ADMIN_URL}/events", timeout=5.0)
    assert resp.status_code == 200
    return list(resp.json()["events"])


def _reset_webhook_events() -> None:
    resp = httpx.post(f"{MOCK_WEBHOOK_ADMIN_URL}/reset", timeout=5.0)
    assert resp.status_code == 200


def _wait_until(predicate: Any, *, timeout_seconds: float = 25.0, interval: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout_seconds
    last_val = None
    while time.monotonic() < deadline:
        last_val = predicate()
        if last_val:
            return last_val
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout_seconds}s (last={last_val!r})")


def _parse_metric_value(metrics_text: str, prefix: str) -> float | None:
    for line in metrics_text.splitlines():
        if line.startswith(prefix):
            parts = line.rsplit(" ", 1)
            if len(parts) == 2:
                return float(parts[1])
    return None


def test_internal_metrics_exposed_while_nginx_blocks_public_metrics() -> None:
    for _ in range(16):
        h_resp = httpx.get(f"{API_URL}/api/v1/healthz", timeout=5.0)
        assert h_resp.status_code == 200

    api_healthz_counts: list[float] = []
    api_text = ""
    for _ in range(8):
        api_resp = httpx.get(f"{API_URL}/metrics", timeout=5.0)
        assert api_resp.status_code == 200
        assert api_resp.headers["content-type"].startswith("text/plain")
        api_text = api_resp.text
        val = _parse_metric_value(
            api_text,
            'platform_http_requests_total{service="api",method="GET",path="/api/v1/healthz",status="200"} ',
        )
        assert val is not None, "api /metrics missing aggregated /api/v1/healthz counter"
        api_healthz_counts.append(val)

    assert api_healthz_counts[0] >= 16.0, f"expected >= 16 aggregated requests, got {api_healthz_counts}"
    assert api_healthz_counts == sorted(api_healthz_counts), (
        f"multi-worker /metrics counts fluctuated instead of staying monotonic: {api_healthz_counts}"
    )

    for expected in (
        "platform_service_up",
        "platform_http_requests_total",
        "platform_http_request_duration_seconds_bucket",
        "platform_db_pool_size",
        "platform_db_pool_checkedout",
        "platform_judge_inflight_jobs",
        "platform_judge_verdicts_total",
        "platform_ai_testgen_jobs_total",
        "platform_ai_translations_total",
        "platform_alert_active",
        "platform_alerts_firing_total",
        "platform_worker_heartbeat_age_seconds",
        "platform_ws_close_4408_total 0",
    ):
        assert expected in api_text, f"api /metrics missing {expected!r}"
    assert WEBHOOK_SECRET_CANARY not in api_text

    assert httpx.get(f"{WORKER_URL}/healthz", timeout=5.0).status_code == 200
    assert httpx.get(f"{WORKER_URL}/readyz", timeout=5.0).status_code == 200
    worker_resp = httpx.get(f"{WORKER_URL}/metrics", timeout=5.0)
    assert worker_resp.status_code == 200
    assert worker_resp.headers["content-type"].startswith("text/plain")
    worker_text = worker_resp.text
    for expected in (
        'platform_service_up{service="api-worker"} 1',
        'platform_http_requests_total{service="api-worker",method="GET",path="/healthz",status="200"}',
        'platform_http_request_duration_seconds_bucket{service="api-worker",method="GET",path="/healthz"',
        "platform_db_pool_size",
        "platform_worker_heartbeat_age_seconds",
        "platform_alert_active",
        "platform_ws_close_4408_total 0",
    ):
        assert expected in worker_text, f"api-worker /metrics missing {expected!r}"
    assert 'path="/metrics"' not in worker_text
    assert WEBHOOK_SECRET_CANARY not in worker_text

    nginx_metrics = httpx.get(f"{NGINX_URL}/metrics", timeout=5.0)
    assert nginx_metrics.status_code == 404, f"expected 404 on Nginx /metrics, got {nginx_metrics.status_code}"

    nginx_api_metrics = httpx.get(f"{NGINX_URL}/api/v1/metrics", timeout=5.0)
    assert nginx_api_metrics.status_code == 404


def test_system_health_rbac_live_subsystems_and_test_webhook_audit() -> None:
    assert SUPER_ADMIN_PASSWORD, "BOOTSTRAP_SUPER_ADMIN_PASSWORD is required"
    _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1), "snap-live-ok")

    unauth = httpx.get(f"{NGINX_URL}/api/v1/admin/system/health", timeout=5.0)
    assert unauth.status_code == 401

    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:6]
    pw = "OpsTestPass#2026"
    pw_hash = hash_password(pw)

    with session_factory() as db:
        org = Organization(name=f"Ops RBAC Org {suffix}", slug=f"ops-rbac-{suffix}", status="active")
        db.add(org)
        db.flush()
        for role_name in ("org_admin", "teacher", "student"):
            db.add(
                User(
                    org_id=org.id,
                    username=f"ops_{role_name}_{suffix}",
                    display_name=f"Ops {role_name}",
                    role=role_name,
                    status="active",
                    password_hash=pw_hash,
                    must_change_password=False,
                )
            )
        db.commit()

    for role_name in ("org_admin", "teacher", "student"):
        with httpx.Client(timeout=10.0) as client:
            _login(client, f"ops_{role_name}_{suffix}", pw)
            h = client.get(f"{NGINX_URL}/api/v1/admin/system/health")
            assert h.status_code == 403, f"{role_name} expected 403 on health, got {h.status_code}"
            tw = client.post(f"{NGINX_URL}/api/v1/admin/system/alerts/test-webhook")
            assert tw.status_code == 403, f"{role_name} expected 403 on test-webhook, got {tw.status_code}"

    _reset_webhook_events()
    with httpx.Client(timeout=10.0) as admin_client:
        _login(admin_client, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)
        health_resp = admin_client.get(f"{NGINX_URL}/api/v1/admin/system/health")
        assert health_resp.status_code == 200, health_resp.text
        assert WEBHOOK_SECRET_CANARY not in health_resp.text
        data = health_resp.json()

        assert data["subsystems"]["mysql"]["up"] is True
        assert data["subsystems"]["mysql"]["max_connections"] == 150
        assert data["subsystems"]["mysql"]["threads_connected"] >= 1
        assert data["subsystems"]["redis_cache"]["up"] is True
        assert data["subsystems"]["redis_mq"]["up"] is True
        assert set(data["subsystems"]["redis_mq"]["streams"].keys()) >= {"high", "normal", "low", "dlq"}
        assert data["subsystems"]["judge_engine"]["up"] is True
        assert data["subsystems"]["judge_engine"]["ready"] is True
        assert data["subsystems"]["judge_engine"]["sandbox_ok"] is True
        lang_ids = {l["id"] for l in data["subsystems"]["judge_engine"]["languages"]}
        assert {"cpp17", "cpp20", "python3", "java21", "go"} <= lang_ids
        assert data["subsystems"]["api_worker"]["up"] is True
        assert data["subsystems"]["api_worker"]["ready"] is True
        assert data["subsystems"]["api_worker"]["heartbeat_age_seconds"] is not None
        assert data["subsystems"]["api_worker"]["heartbeat_age_seconds"] < 20.0
        assert data["subsystems"]["disk"]["total_bytes"] > 0
        assert data["backup"]["exists"] is True
        assert data["backup"]["status"] == "ok"
        assert data["backup"]["snapshot_id"] == "snap-live-ok"
        assert data["alerts"]["total_rules"] == 11
        assert len(data["alerts"]["items"]) == 11
        assert data["webhook"]["configured"] is True

        tw_resp = admin_client.post(f"{NGINX_URL}/api/v1/admin/system/alerts/test-webhook")
        assert tw_resp.status_code == 200, tw_resp.text
        assert WEBHOOK_SECRET_CANARY not in tw_resp.text
        tw_body = tw_resp.json()
        assert tw_body["delivered"] is True
        assert tw_body["status_code"] == 200
        assert tw_body["attempts"] == 1

        events = _fetch_webhook_events()
        assert any(
            e["body"].get("event_type") == "test" and e["body"].get("rule") == "test_webhook"
            for e in events
        ), events

        audit_resp = admin_client.get(
            f"{NGINX_URL}/api/v1/admin/audit-logs",
            params={"action": "system.alert_test_webhook"},
        )
        assert audit_resp.status_code == 200
        assert WEBHOOK_SECRET_CANARY not in audit_resp.text
        assert audit_resp.json()["total"] >= 1


def test_real_worker_alert_firing_cooldown_dedup_and_resolution() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    redis_cache = Redis(
        host=settings.redis_cache_host,
        port=settings.redis_cache_port,
        password=settings.redis_cache_password.get_secret_value(),
        decode_responses=True,
    )
    redis_mq = Redis(
        host=settings.redis_mq_host,
        port=settings.redis_mq_port,
        password=settings.redis_mq_password.get_secret_value(),
        decode_responses=True,
    )

    _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1), "snap-clean")
    aged_ts = utc_now() - dt.timedelta(minutes=10)
    with session_factory() as db:
        db.query(Submission).filter(
            Submission.is_terminal.is_(True),
            Submission.verdict == "SE",
        ).update(
            {"created_at": aged_ts, "finished_at": aged_ts},
            synchronize_session=False,
        )
        db.commit()

    with httpx.Client(timeout=10.0) as admin_client:
        _login(admin_client, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)

        def _baseline_ok() -> bool:
            resp = admin_client.get(f"{NGINX_URL}/api/v1/admin/system/health")
            if resp.status_code != 200:
                return False
            d = resp.json()
            if d["alerts"]["source"] != "worker_snapshot":
                return False
            by_rule = {i["rule"]: i for i in d["alerts"]["items"]}
            return (
                by_rule["backup_stale"]["status"] == "ok"
                and by_rule["judge_dlq_growth"]["status"] == "ok"
                and by_rule["judge_sandbox_unreachable_or_se_rate"]["status"] == "ok"
            )

        _wait_until(_baseline_ok, timeout_seconds=20.0)
        baseline_health = admin_client.get(f"{NGINX_URL}/api/v1/admin/system/health").json()
        existing_5m_total = int(
            baseline_health["subsystems"]["judge_engine"].get("submissions_5m_total", 0)
        )
        se_to_insert = max(2, int(existing_5m_total * 0.15) + 2)
        total_to_insert = max(12, se_to_insert + 10)
        target_rules = {"backup_stale", "judge_dlq_growth", "judge_sandbox_unreachable_or_se_rate"}
        redis_cache.delete(*(f"ops:alerts:cooldown:{rule}" for rule in target_rules))
        _reset_webhook_events()

        _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30), "snap-stale-30h")
        redis_mq.xadd("judge:jobs:dlq", {"job_id": f"dlq_{uuid.uuid4().hex[:8]}", "reason": "integration_test"})

        inserted_submission_ids: list[int] = []
        with session_factory() as db:
            admin_user = db.query(User).filter(User.username == SUPER_ADMIN_USERNAME).first()
            assert admin_user is not None
            suffix = uuid.uuid4().hex[:6]
            problem = Problem(
                problem_code=f"OPSSE{suffix}",
                visibility="platform_public",
                origin_org_id=None,
                status="published",
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
                created_by=admin_user.id,
            )
            db.add(problem)
            db.flush()
            now_naive = utc_now()
            for idx in range(total_to_insert):
                verdict = "SE" if idx < se_to_insert else "AC"
                sub = Submission(
                    org_id=None,
                    user_id=admin_user.id,
                    problem_id=problem.id,
                    judge_job_id=f"sub_{uuid.uuid4().hex[:24]}",
                    context_type="practice",
                    language="cpp20",
                    bundle_id="b_ops_test",
                    bundle_version=1,
                    status="finished",
                    verdict=verdict,
                    is_terminal=True,
                    created_at=now_naive,
                    finished_at=now_naive,
                )
                db.add(sub)
                db.flush()
                inserted_submission_ids.append(sub.id)
            db.commit()

        def _all_three_fired() -> bool:
            events = _fetch_webhook_events()
            fired = {
                e["body"].get("rule")
                for e in events
                if e["body"].get("event_type") == "firing"
            }
            return target_rules <= fired

        _wait_until(_all_three_fired, timeout_seconds=25.0)

        health_firing = admin_client.get(f"{NGINX_URL}/api/v1/admin/system/health").json()
        by_rule = {i["rule"]: i for i in health_firing["alerts"]["items"]}
        assert by_rule["backup_stale"]["status"] == "firing"
        assert by_rule["backup_stale"]["cooldown_active"] is True
        assert by_rule["judge_sandbox_unreachable_or_se_rate"]["status"] == "firing"
        assert health_firing["subsystems"]["judge_engine"]["submissions_5m_se"] >= 2

        worker_metrics = httpx.get(f"{WORKER_URL}/metrics", timeout=5.0).text
        assert 'platform_alert_active{rule="backup_stale",severity="critical"} 1' in worker_metrics
        assert 'platform_alert_active{rule="judge_sandbox_unreachable_or_se_rate",severity="critical"} 1' in worker_metrics

        redis_mq.xadd("judge:jobs:dlq", {"job_id": f"dlq_{uuid.uuid4().hex[:8]}", "reason": "cooldown_probe"})
        time.sleep(7.0)

        events_after_cooldown = _fetch_webhook_events()
        for rule in ("backup_stale", "judge_sandbox_unreachable_or_se_rate", "judge_dlq_growth"):
            firing_count = sum(
                1
                for e in events_after_cooldown
                if e["body"].get("rule") == rule and e["body"].get("event_type") == "firing"
            )
            assert firing_count == 1, f"expected 15m cooldown to dedup {rule}, got {firing_count} deliveries"

        _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5), "snap-recovered")
        with session_factory() as db:
            db.query(Submission).filter(Submission.id.in_(inserted_submission_ids)).update(
                {"verdict": "AC"},
                synchronize_session=False,
            )
            db.commit()

        def _recovered_webhooks() -> bool:
            events = _fetch_webhook_events()
            resolved = {
                e["body"].get("rule")
                for e in events
                if e["body"].get("event_type") == "resolved"
            }
            return {"backup_stale", "judge_sandbox_unreachable_or_se_rate"} <= resolved

        _wait_until(_recovered_webhooks, timeout_seconds=25.0)
        assert redis_cache.ttl("ops:alerts:cooldown:backup_stale") > 0

        _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30), "snap-flap")

        def _backup_flapped_firing() -> bool:
            d = admin_client.get(f"{NGINX_URL}/api/v1/admin/system/health").json()
            by_rule_now = {i["rule"]: i for i in d["alerts"]["items"]}
            return by_rule_now["backup_stale"]["status"] == "firing"

        _wait_until(_backup_flapped_firing, timeout_seconds=20.0)
        time.sleep(4.0)
        flap_events = _fetch_webhook_events()
        backup_firing_count = sum(
            1
            for e in flap_events
            if e["body"].get("rule") == "backup_stale" and e["body"].get("event_type") == "firing"
        )
        assert backup_firing_count == 1, (
            f"expected cooldown to survive recovery and suppress flapping backup_stale, got {backup_firing_count}"
        )

        _write_backup_status(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5), "snap-final-ok")
        _wait_until(_baseline_ok, timeout_seconds=20.0)
    redis_cache.close()
    redis_mq.close()
    engine.dispose()
