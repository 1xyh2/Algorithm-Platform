from __future__ import annotations

import datetime as dt
import io
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.db import Base
from app.core.logging import REDACTED, Redactor, configure_logging
from app.main import create_app
from app.models.audit import AuditLog
from app.models.org_user import User
from app.modules.audit.recorder import DatabaseAuditRecorder
from app.modules.auth.rbac import require_super_admin
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.ops.domain import (
    ALERT_RULE_SPECS,
    OPS_ALERT_COOLDOWN_PREFIX,
    OPS_ALERT_SNAPSHOT_KEY,
    AlertEvalContext,
    BackupFreshnessData,
    DiskUsageHealthData,
    JudgeEngineHealthData,
    MysqlHealthData,
    RedisCacheHealthData,
    RedisMqHealthData,
    RedisStreamStatsData,
    evaluate_alert_rules,
    parse_backup_status_payload,
)
from app.modules.ops.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    ApiMetricsCollector,
    record_ai_testgen_metric,
    record_ai_translation_metric,
    record_judge_verdict_metric,
    render_prometheus_metrics,
)
from app.modules.ops.service import evaluate_and_dispatch_alerts
from app.modules.ops.webhook import (
    WebhookNotification,
    WebhookValidationError,
    format_webhook_payload,
    send_webhook_notification,
    validate_webhook_url,
)
from app.worker import build_default_worker_tasks


class FakeRedis:
    def __init__(
        self,
        *,
        used_memory: int = 10_000_000,
        maxmemory: int = 512_000_000,
        evicted_keys: int = 0,
        now_fn: Any = None,
    ) -> None:
        self._kv: dict[str, tuple[str, float | None]] = {}
        self._hashes: dict[str, dict[str, int]] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._groups: dict[str, list[dict[str, Any]]] = {}
        self._pending: dict[str, list[dict[str, Any]]] = {}
        self.used_memory = used_memory
        self.maxmemory = maxmemory
        self.evicted_keys = evicted_keys
        self._now_fn = now_fn or (lambda: dt.datetime.now(dt.timezone.utc).timestamp())

    def _now(self) -> float:
        return float(self._now_fn())

    def _prune(self, key: str) -> None:
        entry = self._kv.get(key)
        if entry is not None and entry[1] is not None and self._now() >= entry[1]:
            self._kv.pop(key, None)

    def ping(self) -> bool:
        return True

    def info(self, section: str | None = None) -> dict[str, Any]:
        if section == "memory":
            return {"used_memory": self.used_memory, "maxmemory": self.maxmemory}
        if section == "stats":
            return {"evicted_keys": self.evicted_keys}
        return {
            "used_memory": self.used_memory,
            "maxmemory": self.maxmemory,
            "evicted_keys": self.evicted_keys,
        }

    def get(self, key: str) -> str | None:
        self._prune(key)
        entry = self._kv.get(key)
        return entry[0] if entry is not None else None

    def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool:
        self._prune(key)
        if nx and key in self._kv:
            return False
        expires_at = (self._now() + ex) if ex is not None else None
        self._kv[key] = (str(value), expires_at)
        return True

    def exists(self, key: str) -> int:
        self._prune(key)
        return 1 if key in self._kv else 0

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self._kv:
                self._kv.pop(key, None)
                removed += 1
        return removed

    def ttl(self, key: str) -> int:
        self._prune(key)
        entry = self._kv.get(key)
        if entry is None:
            return -2
        if entry[1] is None:
            return -1
        return max(0, int(entry[1] - self._now()))

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        bucket = self._hashes.setdefault(key, {})
        bucket[field] = bucket.get(field, 0) + amount
        return bucket[field]

    def hgetall(self, key: str) -> dict[str, str]:
        return {k: str(v) for k, v in self._hashes.get(key, {}).items()}

    def incrby(self, key: str, amount: int = 1) -> int:
        cur = int(self.get(key) or "0")
        nxt = cur + amount
        self.set(key, str(nxt))
        return nxt

    def add_stream_entry(self, stream: str, entry_id: str, fields: dict[str, str] | None = None) -> None:
        self._streams.setdefault(stream, []).append((entry_id, fields or {"payload": "{}"}))

    def set_stream_group(
        self,
        stream: str,
        *,
        name: str = "judge-workers",
        pending: int = 0,
        lag: int = 0,
        last_delivered_id: str = "0-0",
        pel: list[dict[str, Any]] | None = None,
    ) -> None:
        self._groups[stream] = [
            {
                "name": name,
                "pending": pending,
                "lag": lag,
                "last-delivered-id": last_delivered_id,
            }
        ]
        self._pending[stream] = pel or []

    def xlen(self, stream: str) -> int:
        return len(self._streams.get(stream, []))

    def xinfo_groups(self, stream: str) -> list[dict[str, Any]]:
        return list(self._groups.get(stream, []))

    def xpending_range(
        self,
        stream: str,
        _group: str,
        *,
        min: str = "-",
        max: str = "+",
        count: int = 1,
    ) -> list[dict[str, Any]]:
        return list(self._pending.get(stream, []))[:count]

    def xrange(
        self,
        stream: str,
        *,
        min: str = "-",
        max: str = "+",
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        entries = list(self._streams.get(stream, []))
        if min.startswith("("):
            after_id = min[1:]
            entries = [e for e in entries if e[0] > after_id]
        if count is not None:
            entries = entries[:count]
        return entries

    def close(self) -> None:
        return


def _healthy_eval_context(**overrides: Any) -> AlertEvalContext:
    defaults: dict[str, Any] = {
        "mysql": MysqlHealthData(
            up=True,
            status="ok",
            latency_ms=2,
            threads_connected=15,
            max_connections=150,
            connection_usage_pct=10.0,
        ),
        "redis_cache": RedisCacheHealthData(
            up=True,
            status="ok",
            latency_ms=1,
            used_memory_bytes=20_000_000,
            maxmemory_bytes=512_000_000,
            memory_usage_pct=3.9,
            evicted_keys=0,
        ),
        "redis_mq": RedisMqHealthData(
            up=True,
            status="ok",
            latency_ms=1,
            used_memory_bytes=16_000_000,
            maxmemory_bytes=384_000_000,
            memory_usage_pct=4.2,
            streams={
                "high": RedisStreamStatsData(stream="judge:jobs:high"),
                "normal": RedisStreamStatsData(stream="judge:jobs:normal"),
                "low": RedisStreamStatsData(stream="judge:jobs:low"),
                "dlq": RedisStreamStatsData(stream="judge:jobs:dlq"),
            },
            dlq_length=0,
        ),
        "judge_engine": JudgeEngineHealthData(
            up=True,
            ready=True,
            sandbox_ok=True,
            status="ok",
            latency_ms=5,
            submissions_5m_total=20,
            submissions_5m_se=0,
            se_rate_5m_pct=0.0,
        ),
        "disk": DiskUsageHealthData(
            path="/data",
            status="ok",
            total_bytes=100_000_000_000,
            used_bytes=30_000_000_000,
            free_bytes=70_000_000_000,
            usage_pct=30.0,
        ),
        "backup": BackupFreshnessData(
            exists=True,
            alert_enabled=True,
            max_age_hours=26.0,
            status="ok",
            last_success_at="2026-12-04T03:30:00Z",
            age_hours=4.0,
            snapshot_id="snap_01",
        ),
        "evicted_keys_delta": 0,
        "dlq_delta": 0,
        "normal_backlog_sustained_seconds": 0.0,
        "normal_backlog_sustained_threshold_seconds": 120.0,
        "se_min_samples": 10,
        "ws_4408_count": 0,
    }
    defaults.update(overrides)
    return AlertEvalContext(**defaults)


def _outcomes_by_rule(ctx: AlertEvalContext) -> dict[str, Any]:
    return {o.rule: o for o in evaluate_alert_rules(ctx)}


def test_all_11_adr0014_alert_rules_evaluate_thresholds_and_guards() -> None:
    healthy = _outcomes_by_rule(_healthy_eval_context())
    assert len(healthy) == 11
    assert all(not o.firing for o in healthy.values())
    assert healthy["ws_4408_slow_consumer"].value == "0"

    assert _outcomes_by_rule(_healthy_eval_context(evicted_keys_delta=3))["redis_cache_evictions"].firing

    mq_79 = _healthy_eval_context(
        redis_mq=RedisMqHealthData(up=True, status="ok", memory_usage_pct=79.9)
    )
    mq_80 = _healthy_eval_context(
        redis_mq=RedisMqHealthData(up=True, status="critical", memory_usage_pct=80.0)
    )
    assert not _outcomes_by_rule(mq_79)["redis_mq_memory_high"].firing
    assert _outcomes_by_rule(mq_80)["redis_mq_memory_high"].firing

    assert _outcomes_by_rule(_healthy_eval_context(dlq_delta=1))["judge_dlq_growth"].firing

    se_below_min_samples = _healthy_eval_context(
        judge_engine=JudgeEngineHealthData(
            up=True, ready=True, sandbox_ok=True, status="ok", submissions_5m_total=5, submissions_5m_se=3
        )
    )
    assert not _outcomes_by_rule(se_below_min_samples)["judge_sandbox_unreachable_or_se_rate"].firing

    se_exact_5pct = _healthy_eval_context(
        judge_engine=JudgeEngineHealthData(
            up=True, ready=True, sandbox_ok=True, status="ok", submissions_5m_total=20, submissions_5m_se=1
        )
    )
    assert not _outcomes_by_rule(se_exact_5pct)["judge_sandbox_unreachable_or_se_rate"].firing

    se_above_5pct = _healthy_eval_context(
        judge_engine=JudgeEngineHealthData(
            up=True, ready=True, sandbox_ok=True, status="critical", submissions_5m_total=20, submissions_5m_se=2
        )
    )
    assert _outcomes_by_rule(se_above_5pct)["judge_sandbox_unreachable_or_se_rate"].firing

    sandbox_down = _healthy_eval_context(
        judge_engine=JudgeEngineHealthData(
            up=True, ready=False, sandbox_ok=False, status="critical", error="sandbox unreachable"
        )
    )
    assert _outcomes_by_rule(sandbox_down)["judge_sandbox_unreachable_or_se_rate"].firing

    disk_85 = _outcomes_by_rule(_healthy_eval_context(disk=DiskUsageHealthData(path="/data", status="ok", usage_pct=85.0)))
    assert not disk_85["data_disk_warn"].firing
    assert not disk_85["data_disk_critical"].firing

    disk_88 = _outcomes_by_rule(_healthy_eval_context(disk=DiskUsageHealthData(path="/data", status="warn", usage_pct=88.0)))
    assert disk_88["data_disk_warn"].firing
    assert not disk_88["data_disk_critical"].firing

    disk_93 = _outcomes_by_rule(_healthy_eval_context(disk=DiskUsageHealthData(path="/data", status="critical", usage_pct=93.0)))
    assert not disk_93["data_disk_warn"].firing
    assert disk_93["data_disk_critical"].firing

    backup_disabled = _outcomes_by_rule(
        _healthy_eval_context(
            backup=BackupFreshnessData(exists=False, alert_enabled=False, max_age_hours=26.0, status="missing")
        )
    )
    assert not backup_disabled["backup_stale"].firing

    backup_missing_enabled = _outcomes_by_rule(
        _healthy_eval_context(
            backup=BackupFreshnessData(exists=False, alert_enabled=True, max_age_hours=26.0, status="missing")
        )
    )
    assert backup_missing_enabled["backup_stale"].firing

    backup_stale = _outcomes_by_rule(
        _healthy_eval_context(
            backup=BackupFreshnessData(
                exists=True, alert_enabled=True, max_age_hours=26.0, status="stale", age_hours=26.5
            )
        )
    )
    assert backup_stale["backup_stale"].firing

    high_16s = _outcomes_by_rule(
        _healthy_eval_context(
            redis_mq=RedisMqHealthData(
                up=True,
                status="warn",
                streams={"high": RedisStreamStatsData(stream="judge:jobs:high", oldest_pending_age_seconds=16.0)},
            )
        )
    )
    assert high_16s["judge_high_lane_latency"].firing

    normal_short = _outcomes_by_rule(
        _healthy_eval_context(
            redis_mq=RedisMqHealthData(
                up=True,
                status="warn",
                streams={"normal": RedisStreamStatsData(stream="judge:jobs:normal", backlog=60)},
            ),
            normal_backlog_sustained_seconds=60.0,
        )
    )
    assert not normal_short["judge_normal_backlog"].firing

    normal_sustained = _outcomes_by_rule(
        _healthy_eval_context(
            redis_mq=RedisMqHealthData(
                up=True,
                status="warn",
                streams={"normal": RedisStreamStatsData(stream="judge:jobs:normal", backlog=60)},
            ),
            normal_backlog_sustained_seconds=120.0,
        )
    )
    assert normal_sustained["judge_normal_backlog"].firing

    mysql_81 = _outcomes_by_rule(
        _healthy_eval_context(
            mysql=MysqlHealthData(
                up=True, status="warn", threads_connected=122, max_connections=150, connection_usage_pct=81.3
            )
        )
    )
    assert mysql_81["mysql_connections_high"].firing


def test_parse_backup_status_payload_handles_fresh_stale_and_invalid() -> None:
    now = dt.datetime(2026, 12, 4, 12, 0, 0, tzinfo=dt.timezone.utc)
    fresh = parse_backup_status_payload(
        {"completed_at": "2026-12-04T03:30:00Z", "snapshot_id": "abc12345"},
        now=now,
        alert_enabled=True,
        max_age_hours=26.0,
    )
    assert fresh.status == "ok"
    assert fresh.age_hours == 8.5
    assert fresh.snapshot_id == "abc12345"

    stale = parse_backup_status_payload(
        {"timestamp": "2026-12-03T01:00:00Z", "snapshot": "old999"},
        now=now,
        alert_enabled=True,
        max_age_hours=26.0,
    )
    assert stale.status == "stale"
    assert stale.age_hours == 35.0

    invalid = parse_backup_status_payload(
        {"status": "ok"},
        now=now,
        alert_enabled=True,
        max_age_hours=26.0,
    )
    assert invalid.status == "invalid"


@pytest.mark.parametrize("fmt", ["json", "slack", "feishu", "dingtalk", "wecom"])
def test_webhook_payload_formatting_for_all_five_providers(fmt: Any) -> None:
    note = WebhookNotification(
        event_type="firing",
        severity="critical",
        rule="judge_dlq_growth",
        title="Judge DLQ Growth",
        summary="judge:jobs:dlq grew by 2 entries",
        timestamp="2026-12-04T12:00:00Z",
        details={"value": "delta=2"},
    )
    payload = format_webhook_payload(note, fmt)
    serialized = json.dumps(payload)
    assert "judge_dlq_growth" in serialized
    assert "Judge DLQ Growth" in serialized

    if fmt == "json":
        assert payload["source"] == "algorithm-platform"
        assert payload["event_type"] == "firing"
        assert payload["severity"] == "critical"
    elif fmt == "slack":
        assert "blocks" in payload and isinstance(payload["blocks"], list)
        assert "[CRITICAL]" in payload["text"]
    elif fmt == "feishu":
        assert payload["msg_type"] == "text"
        assert "[CRITICAL]" in payload["content"]["text"]
    elif fmt == "dingtalk":
        assert payload["msgtype"] == "markdown"
        assert "[CRITICAL]" in payload["markdown"]["text"]
    elif fmt == "wecom":
        assert payload["msgtype"] == "markdown"
        assert "[CRITICAL]" in payload["markdown"]["content"]


@pytest.mark.parametrize(
    "valid_url",
    [
        "http://localhost:9099/hook",
        "http://127.0.0.1:18080/alerts?token=abc",
        "http://mock-webhook:9099/notify",
        "https://hooks.slack.com/services/T000/B000/SECRET",
    ],
)
def test_validate_webhook_url_accepts_http_and_https(valid_url: str) -> None:
    assert validate_webhook_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///etc/passwd",
        "ftp://example.com/hook",
        "gopher://127.0.0.1:6379/_INFO",
        "javascript:alert(1)",
        "http://user:pass@example.com/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://example.com/hook\nX-Injected: 1",
    ],
)
def test_validate_webhook_url_rejects_unsafe_schemes_and_hosts(bad_url: str) -> None:
    with pytest.raises(WebhookValidationError):
        validate_webhook_url(bad_url)


def test_webhook_retries_bounded_and_redacts_secret_url_in_logs(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_url = "https://hooks.example.invalid/services/T111/B222/SUPER_SECRET_HOOK_CANARY_987"
    for k, v in base_env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("ALERT_WEBHOOK_URL", secret_url)
    settings = Settings()
    assert secret_url in settings.secret_values()

    log_stream = io.StringIO()
    redactor = configure_logging(
        service_name="api-worker",
        level="info",
        secrets=settings.secret_values(),
        stream=log_stream,
    )

    attempts = {"count": 0}

    def _handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json={"ok": True})

    res = send_webhook_notification(
        url=secret_url,
        webhook_format="slack",
        notification=WebhookNotification(
            event_type="firing",
            severity="critical",
            rule="backup_stale",
            title="Backup Stale",
            summary="backup age 30h",
            timestamp="2026-12-04T12:00:00Z",
        ),
        max_retries=2,
        backoff_seconds=0.0,
        redactor=redactor,
        transport=httpx.MockTransport(_handler),
    )
    assert res.ok is True
    assert res.attempts == 2
    assert res.status_code == 200

    logging.getLogger("test.webhook").info(
        f"attempted {secret_url}",
        extra={"alert_webhook_url": secret_url},
    )
    logs_text = log_stream.getvalue()
    assert secret_url not in logs_text
    assert "SUPER_SECRET_HOOK_CANARY_987" not in logs_text
    assert REDACTED in logs_text


def test_evaluator_loop_tracks_deltas_sustained_backlog_cooldown_and_resolution(
    base_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [dt.datetime(2026, 12, 4, 12, 0, 0, tzinfo=dt.timezone.utc)]
    webhook_url = "http://mock-webhook.local:9099/hook/SECRET_TOKEN_123"
    backups_dir = tmp_path / "backups"
    backups_dir.mkdir()
    backup_file = backups_dir / "last_success.json"
    backup_file.write_text(
        json.dumps({"completed_at": "2026-12-04T10:00:00Z", "snapshot_id": "snap-fresh"}),
        encoding="utf-8",
    )

    for k, v in base_env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("DATA_DISK_PATH", str(tmp_path))
    monkeypatch.setenv("BACKUP_ALERT_ENABLED", "true")
    monkeypatch.setenv("BACKUP_MAX_AGE_HOURS", "26")
    monkeypatch.setenv("ALERT_WEBHOOK_URL", webhook_url)
    monkeypatch.setenv("ALERT_WEBHOOK_FORMAT", "json")
    monkeypatch.setenv("ALERT_COOLDOWN_SECONDS", "900")
    monkeypatch.setenv("ALERT_NORMAL_BACKLOG_SUSTAINED_SECONDS", "120")

    settings = Settings()
    redactor = Redactor(settings.secret_values())
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    fake_cache: Any = FakeRedis(evicted_keys=5, now_fn=lambda: clock[0].timestamp())
    fake_mq: Any = FakeRedis(now_fn=lambda: clock[0].timestamp())
    delivered_payloads: list[dict[str, Any]] = []

    def _probe_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            return httpx.Response(200, json={"status": "ready", "dependencies": {"judge_sandbox": {"status": "ok"}}})
        if request.url.path == "/v1/languages":
            return httpx.Response(200, json={"languages": [{"id": "cpp20", "name": "C++20"}]})
        return httpx.Response(404)

    def _webhook_handler(request: httpx.Request) -> httpx.Response:
        delivered_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"received": True})

    probe_transport = httpx.MockTransport(_probe_handler)
    webhook_transport = httpx.MockTransport(_webhook_handler)

    r1 = evaluate_and_dispatch_alerts(
        settings=settings,
        db_engine=engine,
        redis_cache=fake_cache,
        redis_mq=fake_mq,
        redactor=redactor,
        now=clock[0],
        probe_transport=probe_transport,
        webhook_transport=webhook_transport,
        webhook_backoff_seconds=0.0,
    )
    assert r1.evicted_keys_delta == 0
    assert r1.dlq_delta == 0
    assert delivered_payloads == []
    assert fake_cache.get(OPS_ALERT_SNAPSHOT_KEY) is not None

    fake_cache.evicted_keys = 8
    fake_mq.add_stream_entry("judge:jobs:dlq", "1700000000000-0")
    fake_mq.set_stream_group("judge:jobs:normal", pending=10, lag=50)
    backup_file.write_text(
        json.dumps({"completed_at": "2026-12-02T00:00:00Z", "snapshot_id": "snap-stale"}),
        encoding="utf-8",
    )
    clock[0] += dt.timedelta(seconds=30)

    r2 = evaluate_and_dispatch_alerts(
        settings=settings,
        db_engine=engine,
        redis_cache=fake_cache,
        redis_mq=fake_mq,
        redactor=redactor,
        now=clock[0],
        probe_transport=probe_transport,
        webhook_transport=webhook_transport,
        webhook_backoff_seconds=0.0,
    )
    firing_r2 = {a.rule for a in r2.alerts if a.status == "firing"}
    assert {"redis_cache_evictions", "judge_dlq_growth", "backup_stale"} <= firing_r2
    assert "judge_normal_backlog" not in firing_r2
    assert len(delivered_payloads) == 3
    assert fake_cache.ttl(f"{OPS_ALERT_COOLDOWN_PREFIX}backup_stale") > 0

    delivered_payloads.clear()
    fake_mq.add_stream_entry("judge:jobs:dlq", "1700000001000-0")
    clock[0] += dt.timedelta(seconds=125)

    r3 = evaluate_and_dispatch_alerts(
        settings=settings,
        db_engine=engine,
        redis_cache=fake_cache,
        redis_mq=fake_mq,
        redactor=redactor,
        now=clock[0],
        probe_transport=probe_transport,
        webhook_transport=webhook_transport,
        webhook_backoff_seconds=0.0,
    )
    assert "backup_stale" in r3.suppressed_rules
    assert "judge_dlq_growth" in r3.suppressed_rules
    firing_r3 = {a.rule for a in r3.alerts if a.status == "firing"}
    assert "judge_normal_backlog" in firing_r3
    event_map = {(p["rule"], p["event_type"]) for p in delivered_payloads}
    assert ("judge_normal_backlog", "firing") in event_map
    assert ("redis_cache_evictions", "resolved") in event_map
    assert ("backup_stale", "firing") not in event_map
    assert ("judge_dlq_growth", "firing") not in event_map

    delivered_payloads.clear()
    backup_file.write_text(
        json.dumps({"completed_at": "2026-12-04T11:30:00Z", "snapshot_id": "snap-new"}),
        encoding="utf-8",
    )
    fake_mq.set_stream_group("judge:jobs:normal", pending=0, lag=0)
    clock[0] += dt.timedelta(seconds=30)

    r4 = evaluate_and_dispatch_alerts(
        settings=settings,
        db_engine=engine,
        redis_cache=fake_cache,
        redis_mq=fake_mq,
        redactor=redactor,
        now=clock[0],
        probe_transport=probe_transport,
        webhook_transport=webhook_transport,
        webhook_backoff_seconds=0.0,
    )
    resolved_rules = {p["rule"] for p in delivered_payloads if p["event_type"] == "resolved"}
    assert {"backup_stale", "judge_dlq_growth", "judge_normal_backlog"} <= resolved_rules
    assert fake_cache.ttl(f"{OPS_ALERT_COOLDOWN_PREFIX}backup_stale") == -2
    assert all(a.status == "ok" for a in r4.alerts)


def test_prometheus_metrics_rendering_and_ws_4408_stub() -> None:
    fake_cache: Any = FakeRedis()
    collector = ApiMetricsCollector()
    collector.observe_http_request(method="GET", path="/api/v1/healthz", status_code=200, duration_seconds=0.012)
    record_judge_verdict_metric(fake_cache, "AC")
    record_judge_verdict_metric(fake_cache, "SE")
    record_ai_testgen_metric(fake_cache, "succeeded")
    record_ai_translation_metric(fake_cache, "succeeded")

    text = render_prometheus_metrics(
        service_name="api",
        redis_cache=fake_cache,
        http_collector=collector,
        worker_heartbeat_age_seconds=1.5,
    )
    assert 'platform_http_requests_total{method="GET",path="/api/v1/healthz",status="200"} 1' in text
    assert 'platform_http_request_duration_seconds_bucket{method="GET",path="/api/v1/healthz",le="+Inf"} 1' in text
    assert 'platform_judge_verdicts_total{verdict="AC"} 1' in text
    assert 'platform_judge_verdicts_total{verdict="SE"} 1' in text
    assert 'platform_ai_testgen_jobs_total{status="succeeded"} 1' in text
    assert 'platform_ai_translations_total{status="succeeded"} 1' in text
    assert "platform_worker_heartbeat_age_seconds 1.5" in text
    assert "platform_ws_close_4408_total 0" in text
    for spec in ALERT_RULE_SPECS:
        assert f'platform_alert_active{{rule="{spec.rule}",severity="{spec.severity}"}}' in text


def test_worker_default_tasks_include_system_alert_evaluator(sample_settings: Settings) -> None:
    tasks = build_default_worker_tasks(sample_settings)
    task_map = {t.name: t for t in tasks}
    assert "system_alert_evaluator" in task_map
    assert task_map["system_alert_evaluator"].interval_seconds == sample_settings.alert_eval_interval_seconds


def test_admin_system_endpoints_auth_metrics_and_test_webhook_audit(
    base_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for k, v in base_env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("DATA_DISK_PATH", str(tmp_path))

    settings = Settings()
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    fake_cache = FakeRedis()
    fake_mq = FakeRedis()

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.session_factory = session_factory
    app.state.redactor = Redactor(settings.secret_values())
    app.state.audit_recorder = DatabaseAuditRecorder(session_factory=session_factory, redactor=app.state.redactor)

    class _FakeClients:
        cache = fake_cache
        mq = fake_mq

    app.state.redis_clients = _FakeClients()

    client = TestClient(app)

    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert metrics_resp.headers["content-type"].startswith("text/plain")
    assert PROMETHEUS_CONTENT_TYPE.split(";")[0] in metrics_resp.headers["content-type"]
    assert "platform_ws_close_4408_total 0" in metrics_resp.text

    unauth_health = client.get("/api/v1/admin/system/health")
    assert unauth_health.status_code == 401

    with session_factory() as db:
        admin_user = User(
            username="ops_admin",
            display_name="Ops Admin",
            role="super_admin",
            status="active",
            password_hash="x",
        )
        db.add(admin_user)
        db.commit()
        db.refresh(admin_user)
        admin_id = admin_user.id

    def _fake_super_admin() -> AuthContext:
        return AuthContext(
            actor_user=ActorUser(
                id=admin_id,
                org_id=None,
                org_name=None,
                username="ops_admin",
                display_name="Ops Admin",
                role=Role.SUPER_ADMIN,
                status=UserStatus.ACTIVE,
                must_change_password=False,
                avatar_url=None,
                preferred_language="cpp20",
                bio=None,
            ),
            effective_org_id=None,
            is_acting_org=False,
            session_id="sess-test",
        )

    app.dependency_overrides[require_super_admin] = _fake_super_admin

    unconfigured = client.post("/api/v1/admin/system/alerts/test-webhook")
    assert unconfigured.status_code == 400
    assert unconfigured.json()["code"] == "ALERT_WEBHOOK_NOT_CONFIGURED"

    bad_scheme_settings = settings.model_copy(
        update={"alert_webhook_url": SecretStr("file:///etc/passwd")}
    )
    app.state.settings = bad_scheme_settings
    invalid_resp = client.post("/api/v1/admin/system/alerts/test-webhook")
    assert invalid_resp.status_code == 422
    assert invalid_resp.json()["code"] == "INVALID_ALERT_WEBHOOK_URL"

    secret_webhook = "http://mock-webhook.local:9099/hook/CANARY_SECRET_XYZ"
    configured_settings = settings.model_copy(
        update={"alert_webhook_url": SecretStr(secret_webhook)}
    )
    app.state.settings = configured_settings
    app.state.redactor = Redactor(configured_settings.secret_values())

    captured: list[dict[str, Any]] = []

    def _fake_send(**kwargs: Any) -> Any:
        captured.append(kwargs)
        from app.modules.ops.webhook import WebhookDeliveryResult

        return WebhookDeliveryResult(
            ok=True,
            format="json",
            status_code=200,
            attempts=1,
            sent_at="2026-12-04T12:00:00Z",
        )

    monkeypatch.setattr("app.modules.ops.router.send_webhook_notification", _fake_send)
    ok_resp = client.post("/api/v1/admin/system/alerts/test-webhook")
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["delivered"] is True
    assert body["format"] == "json"
    assert secret_webhook not in json.dumps(body)
    assert "CANARY_SECRET_XYZ" not in json.dumps(body)
    assert len(captured) == 1

    with session_factory() as db:
        rows = db.query(AuditLog).filter(AuditLog.action == "system.alert_test_webhook").all()
        assert len(rows) == 1
        assert rows[0].actor_user_id == admin_id
        assert secret_webhook not in json.dumps(rows[0].summary_json)
