from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from redis import Redis
from redis.exceptions import AuthenticationError, ResponseError
from sqlalchemy import text

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients


pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _worker_base_url() -> str:
    return os.environ.get("INTEGRATION_WORKER_URL", "http://api-worker:8001").rstrip("/")


def _web_base_url() -> str:
    return os.environ.get("INTEGRATION_WEB_URL", "http://web:3000").rstrip("/")


def _nginx_base_url() -> str | None:
    raw = os.environ.get("INTEGRATION_NGINX_URL", "").strip()
    return raw.rstrip("/") if raw else None


def test_mysql_server_variables_and_alembic_baseline() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            rows = dict(
                conn.execute(
                    text(
                        """
                        SHOW VARIABLES WHERE Variable_name IN (
                            'character_set_server',
                            'collation_server',
                            'time_zone',
                            'ngram_token_size',
                            'max_connections',
                            'innodb_buffer_pool_size'
                        )
                        """
                    )
                ).all()
            )
            assert rows["character_set_server"] == "utf8mb4"
            assert rows["collation_server"] == "utf8mb4_0900_ai_ci"
            assert rows["time_zone"] in ("+00:00", "UTC")
            assert rows["ngram_token_size"] == "2"

            expected_max_conn = os.environ.get("EXPECTED_MYSQL_MAX_CONNECTIONS")
            if expected_max_conn:
                assert int(rows["max_connections"]) == int(expected_max_conn)

            expected_pool_bytes = os.environ.get("EXPECTED_MYSQL_BUFFER_POOL_BYTES")
            if expected_pool_bytes:
                assert int(rows["innodb_buffer_pool_size"]) == int(expected_pool_bytes)

            expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
            revision = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
            assert revision == expected_head
    finally:
        engine.dispose()


def test_redis_cache_and_mq_auth_and_persistence_policies() -> None:
    settings = Settings()
    unauth_cache = Redis(
        host=settings.redis_cache_host,
        port=settings.redis_cache_port,
        decode_responses=True,
        socket_timeout=2.0,
    )
    try:
        with pytest.raises((AuthenticationError, ResponseError)):
            unauth_cache.ping()
    finally:
        unauth_cache.close()

    unauth_mq = Redis(
        host=settings.redis_mq_host,
        port=settings.redis_mq_port,
        decode_responses=True,
        socket_timeout=2.0,
    )
    try:
        with pytest.raises((AuthenticationError, ResponseError)):
            unauth_mq.ping()
    finally:
        unauth_mq.close()

    clients = create_redis_clients(settings)
    try:
        assert clients.cache.ping() is True
        assert clients.cache.config_get("maxmemory-policy")["maxmemory-policy"] == "allkeys-lru"
        assert clients.cache.config_get("appendonly")["appendonly"] == "no"
        assert clients.cache.config_get("save")["save"] == ""
        expected_cache_maxmem = os.environ.get("EXPECTED_REDIS_CACHE_MAXMEMORY")
        if expected_cache_maxmem:
            assert int(clients.cache.config_get("maxmemory")["maxmemory"]) == int(expected_cache_maxmem)

        assert clients.mq.ping() is True
        assert clients.mq.config_get("maxmemory-policy")["maxmemory-policy"] == "noeviction"
        assert clients.mq.config_get("appendonly")["appendonly"] == "yes"
    finally:
        clients.close()


def test_api_worker_and_web_health_and_readiness_endpoints() -> None:
    settings = Settings()
    secrets = settings.secret_values()

    with httpx.Client(timeout=5.0) as client:
        for path in ("/healthz", "/api/v1/healthz"):
            resp = client.get(f"{_api_base_url()}{path}")
            assert resp.status_code == 200
            assert resp.json()["status"] == "ok"

        for path in ("/readyz", "/api/v1/readyz"):
            resp = client.get(f"{_api_base_url()}{path}")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ready"
            assert body["dependencies"]["mysql"]["status"] == "ok"
            assert body["dependencies"]["redis_cache"]["status"] == "ok"
            assert body["dependencies"]["redis_mq"]["status"] == "ok"
            for secret in secrets:
                assert secret not in resp.text

        worker_health = client.get(f"{_worker_base_url()}/healthz")
        assert worker_health.status_code == 200
        assert worker_health.json()["status"] == "ok"

        worker_ready = client.get(f"{_worker_base_url()}/readyz")
        assert worker_ready.status_code == 200
        worker_body = worker_ready.json()
        assert worker_body["status"] == "ready"
        assert worker_body["dependencies"]["mysql"]["status"] == "ok"
        assert worker_body["dependencies"]["redis_cache"]["status"] == "ok"
        assert worker_body["dependencies"]["redis_mq"]["status"] == "ok"
        assert worker_body["dependencies"]["worker_loop"]["status"] == "ok"

        if os.environ.get("SKIP_WEB_CHECK") != "1":
            web_liveness = client.get(f"{_web_base_url()}/healthz")
            assert web_liveness.status_code == 200
            assert web_liveness.json() == {"status": "ok", "service": "web"}

            web_health = client.get(f"{_web_base_url()}/api/health")
            assert web_health.status_code == 200
            web_body = web_health.json()
            assert web_body["status"] == "ok"
            assert web_body["dependencies"]["api"]["status"] == "ok"

        nginx_url = _nginx_base_url()
        if nginx_url:
            proxied_api = client.get(f"{nginx_url}/api/v1/readyz")
            assert proxied_api.status_code == 200
            assert proxied_api.json()["status"] == "ready"

            proxied_web = client.get(f"{nginx_url}/", follow_redirects=True)
            assert proxied_web.status_code == 200
            assert "Algorithm Platform" in proxied_web.text


def test_seed_cli_is_idempotent_against_real_mysql() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        first = run_seed(engine, settings)
        second = run_seed(engine, settings)
        assert len(first) >= 1
        assert len(second) == len(first)
        assert all(r.status == "unchanged" for r in second)
    finally:
        engine.dispose()


def test_mounted_data_directories_writable() -> None:
    settings = Settings()
    for raw_dir in (settings.testcases_dir, settings.assets_dir, settings.staging_dir):
        target_dir = Path(raw_dir)
        assert target_dir.is_dir(), f"missing mounted directory: {raw_dir}"
        probe = target_dir / f".s0-write-probe-{os.getpid()}"
        probe.write_text("ok\n", encoding="utf-8")
        try:
            assert probe.read_text(encoding="utf-8") == "ok\n"
        finally:
            probe.unlink(missing_ok=True)
