from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import mysql as mysql_dialect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.db import Base
from app.core.logging import Redactor
from app.core.redis_clients import (
    create_async_redis_realtime,
    create_sync_redis_realtime,
)
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestTargetClass,
    LiveSession,
    LiveWhiteboardSnapshot,
    MediaAsset,
    Organization,
    Problem,
    User,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.live_sessions.domain import (
    MAX_CODE_SNAPSHOT_BYTES,
    WS_OUTBOUND_QUEUE_CAP,
    BoundedOutboundQueue,
    EnqueueOutcome,
    FramePriority,
    LiveDomainError,
    OutboundFrame,
    RoleInSession,
    SlidingWindowRateLimiter,
    StageMode,
    classify_outbound_frame,
    compute_stage_fallback,
    extract_whiteboard_asset_uuids,
    is_valid_ws_origin,
    merge_whiteboard_elements,
    payload_contains_data_image,
    sanitize_stage_for_student,
    sanitize_student_outbound_payload,
    whiteboard_scene_has_elements,
)
from app.modules.live_sessions.hub import SessionHub, WsConnection
from app.modules.live_sessions.schemas import CreateLiveSessionRequest
from app.modules.live_sessions.service import create_live_session, end_live_session_internal
from app.modules.live_sessions.watchdog import (
    purge_expired_whiteboard_snapshots,
    sweep_stale_live_sessions,
)
from app.modules.live_sessions.ws_protocol import (
    parse_client_envelope,
    validate_annotation_payload,
    validate_code_bytes,
    validate_grid_subscribe_ids,
    validate_stage_set_payload,
    validate_wb_elements_delta_payload,
)
from app.modules.ops.domain import (
    OPS_METRICS_WS_4408_EVENTS_KEY,
    OPS_METRICS_WS_4408_KEY,
    AlertEvalContext,
    BackupFreshnessData,
    DiskUsageHealthData,
    JudgeEngineHealthData,
    MysqlHealthData,
    RedisCacheHealthData,
    RedisMqHealthData,
    evaluate_alert_rules,
)
from app.modules.ops.metrics import (
    record_ws_close_4408_metric,
    record_ws_close_4408_metric_async,
    render_prometheus_metrics,
)
from app.modules.ops.service import evaluate_and_dispatch_alerts
from app.modules.orgs.service import transition_organization_status
from app.modules.problems.asset_gc import sweep_orphan_pending_assets
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.assets_service import (
    attach_assets_to_target,
    authorize_media_asset_read,
    enforce_asset_upload_allowed,
    is_asset_attached_to_class_live_resource,
    register_asset_target_authorizer,
)
from app.worker import build_default_worker_tasks
from tests.unit.test_s6_ops_metrics_alerts_unit import FakeRedis


def _make_settings(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    **overrides: str,
) -> Settings:
    for k, v in base_env.items():
        monkeypatch.setenv(k, v)
    for k, v in overrides.items():
        monkeypatch.setenv(k, v)
    return Settings()


def _make_memory_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _ctx_for(user: User, *, acting_org_id: int | None = None) -> AuthContext:
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name="Org",
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=False,
        avatar_url=None,
        preferred_language="cpp20",
        bio=None,
    )
    return AuthContext(
        actor_user=actor,
        effective_org_id=acting_org_id if acting_org_id is not None else user.org_id,
        is_acting_org=acting_org_id is not None,
        session_id="sess-1",
    )


def test_redis_realtime_url_isolation_and_secret_redaction(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s_default = _make_settings(base_env, monkeypatch, REDIS_REALTIME_URL="")
    assert s_default.effective_redis_realtime_url() is None
    sync_default = create_sync_redis_realtime(s_default)
    async_default = create_async_redis_realtime(s_default)
    assert sync_default.connection_pool.connection_kwargs["host"] == "redis-cache"
    assert async_default.connection_pool.connection_kwargs["host"] == "redis-cache"
    sync_default.close()

    with pytest.raises(ValidationError, match="redis-mq"):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_REALTIME_URL="redis://:secret@redis-mq:6379/0",
        )

    with pytest.raises(ValidationError, match="redis-mq"):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_REALTIME_URL="redis://redis%2Dmq:6379/0",
        )

    with pytest.raises(ValidationError, match="redis-mq"):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_REALTIME_URL="redis://redis-mq:6379?db=0",
        )

    with pytest.raises(ValidationError, match="redis-mq"):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_MQ_HOST="10.0.0.50",
            REDIS_MQ_PORT="6380",
            REDIS_REALTIME_URL="redis://:pw@10.0.0.50:6380/2",
        )

    with pytest.raises(ValidationError, match="redis-mq"):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_CACHE_HOST="10.0.0.50",
            REDIS_CACHE_PORT="6379",
            REDIS_CACHE_DB="0",
            REDIS_MQ_HOST="10.0.0.50",
            REDIS_MQ_PORT="6379",
            REDIS_MQ_DB="1",
            REDIS_REALTIME_URL="redis://:pw@10.0.0.50:6379?db=1",
        )

    s_same_host_other_db = _make_settings(
        base_env,
        monkeypatch,
        REDIS_CACHE_HOST="10.0.0.50",
        REDIS_CACHE_PORT="6379",
        REDIS_CACHE_DB="0",
        REDIS_MQ_HOST="10.0.0.50",
        REDIS_MQ_PORT="6379",
        REDIS_MQ_DB="1",
        REDIS_REALTIME_URL="redis://:pw@10.0.0.50:6379?db=0",
    )
    assert s_same_host_other_db.effective_redis_realtime_url() == "redis://:pw@10.0.0.50:6379?db=0"

    s_unix = _make_settings(
        base_env,
        monkeypatch,
        REDIS_REALTIME_URL="unix:///tmp/redis-realtime.sock?db=1",
    )
    assert s_unix.effective_redis_realtime_url() == "unix:///tmp/redis-realtime.sock?db=1"

    with pytest.raises(ValidationError):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_REALTIME_URL="http://redis-realtime:6379/0",
        )

    s_dedicated = _make_settings(
        base_env,
        monkeypatch,
        REDIS_REALTIME_URL="redis://:rt%40secret%2Fpw@redis-realtime:6381/1",
    )
    secrets = s_dedicated.secret_values()
    assert "rt%40secret%2Fpw" in secrets
    assert "rt@secret/pw" in secrets
    assert "redis://:rt%40secret%2Fpw@redis-realtime:6381/1" in secrets
    redactor = Redactor(secrets)
    assert "rt@secret/pw" not in redactor.redact_text("failed auth with rt@secret/pw")
    assert "rt%40secret%2Fpw" not in redactor.redact_text("url redis://:rt%40secret%2Fpw@redis-realtime:6381/1")
    sync_rt = create_sync_redis_realtime(s_dedicated)
    async_rt = create_async_redis_realtime(s_dedicated)
    assert sync_rt.connection_pool.connection_kwargs["host"] == "redis-realtime"
    assert sync_rt.connection_pool.connection_kwargs["port"] == 6381
    assert sync_rt.connection_pool.connection_kwargs["db"] == 1
    assert async_rt.connection_pool.connection_kwargs["host"] == "redis-realtime"
    sync_rt.close()


@pytest.mark.parametrize(
    ("origin", "host", "scheme", "expected"),
    [
        ("http://127.0.0.1:8080", "127.0.0.1:8080", "http", True),
        ("http://example.com", "example.com:80", "http", True),
        ("https://example.com", "example.com:443", "https", True),
        ("https://example.com", "example.com", "wss", True),
        ("https://evil.example", "example.com", "https", False),
        ("http://example.com", "example.com", "https", False),
        ("null", "example.com", "http", False),
        ("", "example.com", "http", False),
        (None, "example.com", "http", False),
        ("http://example.com/path", "example.com", "http", False),
        ("http://127.0.0.1:8080", "localhost:8080", "http", False),
    ],
)
def test_ws_origin_cswsh_validation(
    origin: str | None,
    host: str | None,
    scheme: str,
    expected: bool,
) -> None:
    assert is_valid_ws_origin(origin, host, scheme=scheme) is expected


def test_ws_origin_allows_configured_public_origin_behind_port_stripping_nginx(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings(
        base_env,
        monkeypatch,
        APP_BASE_URL="http://127.0.0.1:18580/",
    )
    allowed = settings.trusted_ws_origins()
    assert allowed == ("http://127.0.0.1:18580",)
    assert is_valid_ws_origin("http://127.0.0.1:18580", "127.0.0.1", scheme="http", allowed_origins=allowed) is True
    assert is_valid_ws_origin("http://127.0.0.1:9999", "127.0.0.1", scheme="http", allowed_origins=allowed) is False
    assert is_valid_ws_origin("http://evil.example", "127.0.0.1", scheme="http", allowed_origins=allowed) is False
    assert is_valid_ws_origin("https://127.0.0.1:18580", "127.0.0.1", scheme="http", allowed_origins=allowed) is False
    assert is_valid_ws_origin("http://api:8000", "api:8000", scheme="http", allowed_origins=allowed) is True


def test_stage_fallback_and_anonymous_pii_masking() -> None:
    stage = {
        "mode": StageMode.SHOWCASE_CODE.value,
        "student_id": 42,
        "anonymous": True,
        "anonymous_label": "Student #3",
        "custom_run": {"job_id": "cr_1", "student_id": 42, "student_username": "alice_secret"},
        "updated_at": "2026-12-06T00:00:00.000Z",
    }
    student_view = sanitize_stage_for_student(
        stage,
        code_snapshot={"code": "print(1)", "language": "python3", "revision": 2},
        annotations=[],
        student_display_name="Alice Real Name",
    )
    assert student_view["student_id"] is None
    assert student_view["anonymous"] is True
    assert student_view["student_display_label"] == "Student #3"
    assert "Alice" not in json.dumps(student_view)
    assert "alice_secret" not in json.dumps(student_view)
    assert student_view["custom_run"]["student_id"] is None

    changed, after_stop = compute_stage_fallback(stage, 42)
    assert changed is True
    assert after_stop["mode"] == StageMode.IDLE.value
    assert after_stop["student_id"] is None

    split_stage = {**stage, "mode": StageMode.SPLIT.value}
    changed2, after_split = compute_stage_fallback(split_stage, 42)
    assert changed2 is True
    assert after_split["mode"] == StageMode.WHITEBOARD.value
    assert after_split["student_id"] is None

    unchanged, same = compute_stage_fallback(split_stage, 99)
    assert unchanged is False
    assert same["mode"] == StageMode.SPLIT.value


def test_whiteboard_merge_limits_and_base64_rejection() -> None:
    elem_v1 = {"id": "e1", "type": "rectangle", "version": 1, "versionNonce": 10}
    elem_v2 = {"id": "e1", "type": "rectangle", "version": 2, "versionNonce": 1}
    elem_stale = {"id": "e1", "type": "rectangle", "version": 1, "versionNonce": 999}

    merged, files, accepted = merge_whiteboard_elements({}, [elem_v1])
    assert len(accepted) == 1
    merged, files, accepted = merge_whiteboard_elements(merged, [elem_v2, elem_stale])
    assert merged["e1"]["version"] == 2
    assert len(accepted) == 1
    assert whiteboard_scene_has_elements({"page-1": {"elements": merged}}) is True

    with pytest.raises(LiveDomainError) as exc_b64:
        merge_whiteboard_elements(
            {},
            [{"id": "img1", "version": 1, "dataURL": "data:image/png;base64,iVBORw0KGgo="}],
        )
    assert exc_b64.value.code == "WB_BASE64_IMAGE_FORBIDDEN"
    assert payload_contains_data_image({"nested": [{"x": "DATA:IMAGE/jpeg;base64,abc"}]}) is True

    asset_uuid = str(uuid.uuid4())
    uuids = extract_whiteboard_asset_uuids(
        [{"id": "e2", "version": 1, "customData": {"asset_public_id": asset_uuid}}],
        {"f1": {"url": f"/api/v1/assets/{asset_uuid}"}},
    )
    assert uuids == [asset_uuid]

    big_text = "x" * 2048
    with pytest.raises(LiveDomainError) as exc_size:
        merge_whiteboard_elements(
            {},
            [{"id": "big", "version": 1, "text": big_text}],
            max_page_bytes=1024,
        )
    assert exc_size.value.code == "WB_PAGE_SIZE_LIMIT_EXCEEDED"


def test_bounded_outbound_queue_shedding_and_4408_overflow() -> None:
    q = BoundedOutboundQueue(maxsize=WS_OUTBOUND_QUEUE_CAP)
    for idx in range(30):
        assert q.enqueue(OutboundFrame("wb.elements_delta", {"i": idx}, FramePriority.CRITICAL)) == EnqueueOutcome.ENQUEUED
    assert q.enqueue(OutboundFrame("wb.pointer", {"x": 1}, FramePriority.VOLATILE_POINTER)) == EnqueueOutcome.ENQUEUED
    assert q.enqueue(OutboundFrame("wb.viewport", {"zoom": 1}, FramePriority.SUPERSEDABLE_VIEWPORT, "wb.viewport")) == EnqueueOutcome.ENQUEUED
    assert len(q) == 32

    assert (
        q.enqueue(OutboundFrame("wb.elements_delta", {"i": 30}, FramePriority.CRITICAL))
        == EnqueueOutcome.SHED_VOLATILE
    )
    assert len(q) == 32

    assert (
        q.enqueue(OutboundFrame("wb.pointer", {"x": 2}, FramePriority.VOLATILE_POINTER))
        == EnqueueOutcome.SHED_VOLATILE
    )
    assert len(q) == 32

    assert (
        q.enqueue(OutboundFrame("wb.viewport", {"zoom": 2}, FramePriority.SUPERSEDABLE_VIEWPORT, "wb.viewport"))
        == EnqueueOutcome.SHED_SUPERSEDED
    )
    assert len(q) == 32

    assert (
        q.enqueue(OutboundFrame("wb.elements_delta", {"i": 31}, FramePriority.CRITICAL))
        == EnqueueOutcome.SHED_VOLATILE
    )
    assert len(q) == 32

    assert (
        q.enqueue(OutboundFrame("stage.updated", {"mode": "idle"}, FramePriority.CRITICAL))
        == EnqueueOutcome.OVERFLOW
    )

    q2 = BoundedOutboundQueue(maxsize=2)
    p1, k1 = classify_outbound_frame("code.grid_patch", {"student_id": 7})
    assert q2.enqueue(OutboundFrame("code.grid_patch", {"student_id": 7, "rev": 1}, p1, k1)) == EnqueueOutcome.ENQUEUED
    assert q2.enqueue(OutboundFrame("stage.updated", {"mode": "idle"}, FramePriority.CRITICAL)) == EnqueueOutcome.ENQUEUED
    assert q2.enqueue(OutboundFrame("code.grid_patch", {"student_id": 7, "rev": 2}, p1, k1)) == EnqueueOutcome.SHED_SUPERSEDED
    first = q2.pop_left()
    second = q2.pop_left()
    assert first is not None and first.msg_type == "code.grid_patch" and first.payload["rev"] == 2
    assert second is not None and second.msg_type == "stage.updated"

    q_burst = BoundedOutboundQueue(maxsize=WS_OUTBOUND_QUEUE_CAP)
    for rev in range(1, 5):
        for sid in range(1, 13):
            prio, key = classify_outbound_frame("code.grid_patch", {"student_id": sid})
            outcome = q_burst.enqueue(
                OutboundFrame("code.grid_patch", {"student_id": sid, "rev": rev}, prio, key)
            )
            assert outcome in (EnqueueOutcome.ENQUEUED, EnqueueOutcome.SHED_SUPERSEDED)
    assert len(q_burst) == 12
    for idx in range(20):
        assert (
            q_burst.enqueue(OutboundFrame("wb.elements_delta", {"i": idx}, FramePriority.CRITICAL))
            == EnqueueOutcome.ENQUEUED
        )
    assert len(q_burst) == 32
    assert (
        q_burst.enqueue(OutboundFrame("stage.updated", {"mode": "showcase_code"}, FramePriority.CRITICAL))
        == EnqueueOutcome.SHED_VOLATILE
    )
    assert len(q_burst) == 32

    q_prio = BoundedOutboundQueue(maxsize=32)
    for idx in range(29):
        assert q_prio.enqueue(OutboundFrame("wb.elements_delta", {"i": idx}, FramePriority.CRITICAL)) == EnqueueOutcome.ENQUEUED
    assert q_prio.enqueue(OutboundFrame("wb.pointer", {"x": 1}, FramePriority.VOLATILE_POINTER)) == EnqueueOutcome.ENQUEUED
    assert q_prio.enqueue(OutboundFrame("wb.viewport", {"zoom": 1}, FramePriority.SUPERSEDABLE_VIEWPORT, "wb.viewport")) == EnqueueOutcome.ENQUEUED
    assert q_prio.enqueue(OutboundFrame("code.grid_patch", {"student_id": 1}, FramePriority.SUPERSEDABLE_GRID, "code.grid_patch:1")) == EnqueueOutcome.ENQUEUED
    for idx in range(3):
        assert q_prio.enqueue(OutboundFrame("stage.updated", {"v": idx}, FramePriority.CRITICAL)) == EnqueueOutcome.SHED_VOLATILE
    assert q_prio.enqueue(OutboundFrame("stage.updated", {"v": 99}, FramePriority.CRITICAL)) == EnqueueOutcome.OVERFLOW


def test_ws_protocol_validators_and_rate_limiter() -> None:
    env = parse_client_envelope(json.dumps({"v": 1, "type": "grid.subscribe", "seq": 1, "payload": {"student_ids": [1, 2]}}))
    assert env.msg_type == "grid.subscribe"
    assert validate_grid_subscribe_ids(env.payload) == [1, 2]

    with pytest.raises(LiveDomainError) as exc_grid:
        validate_grid_subscribe_ids({"student_ids": list(range(1, 14))})
    assert exc_grid.value.code == "GRID_SUBSCRIBE_LIMIT_EXCEEDED"

    with pytest.raises(LiveDomainError) as exc_code:
        validate_code_bytes("a" * (MAX_CODE_SNAPSHOT_BYTES + 1))
    assert exc_code.value.code == "PAYLOAD_TOO_LARGE"

    mode, sid, anon = validate_stage_set_payload({"mode": "showcase_code", "student_id": 5, "anonymous": True})
    assert (mode, sid, anon) == (StageMode.SHOWCASE_CODE, 5, True)

    target_sid, ann = validate_annotation_payload(
        {"student_id": 5, "annotation": {"line": 3, "end_line": 5, "message": "Check overflow", "color": "red"}}
    )
    assert target_sid == 5 and ann["color"] == "red"

    with pytest.raises(LiveDomainError) as exc_wb:
        validate_wb_elements_delta_payload({"elements": []}, raw_bytes=70_000)
    assert exc_wb.value.code == "PAYLOAD_TOO_LARGE"

    rl = SlidingWindowRateLimiter()
    for _ in range(10):
        assert rl.allow("code", limit=10, window_seconds=1.0, now_monotonic=100.0) is True
    assert rl.allow("code", limit=10, window_seconds=1.0, now_monotonic=100.5) is False
    assert rl.allow("code", limit=10, window_seconds=1.0, now_monotonic=101.1) is True


def test_ws_4408_alert_rule_rolling_window_and_metrics(
    base_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx_ok = AlertEvalContext(
        mysql=MysqlHealthData(up=True, status="ok"),
        redis_cache=RedisCacheHealthData(up=True, status="ok"),
        redis_mq=RedisMqHealthData(up=True, status="ok"),
        judge_engine=JudgeEngineHealthData(up=True, ready=True, sandbox_ok=True, status="ok"),
        disk=DiskUsageHealthData(path="/data", status="ok", usage_pct=20.0),
        backup=BackupFreshnessData(exists=True, alert_enabled=False, max_age_hours=26.0, status="ok"),
        evicted_keys_delta=0,
        dlq_delta=0,
        normal_backlog_sustained_seconds=0.0,
        ws_4408_count=4,
        ws_4408_5m_delta=4,
        ws_4408_delta_threshold=5,
    )
    outcomes_ok = {o.rule: o for o in evaluate_alert_rules(ctx_ok)}
    assert outcomes_ok["ws_4408_slow_consumer"].firing is False
    assert outcomes_ok["ws_4408_slow_consumer"].value == "4"

    ctx_fire = AlertEvalContext(**{**ctx_ok.__dict__, "ws_4408_count": 5, "ws_4408_5m_delta": 5})
    outcomes_fire = {o.rule: o for o in evaluate_alert_rules(ctx_fire)}
    assert outcomes_fire["ws_4408_slow_consumer"].firing is True
    assert outcomes_fire["ws_4408_slow_consumer"].severity == "warn"

    settings = _make_settings(
        base_env,
        monkeypatch,
        BACKUPS_DIR=str(tmp_path / "backups"),
        DATA_DISK_PATH=str(tmp_path),
        ALERT_WEBHOOK_URL="https://hooks.example.test/alerts",
        ALERT_WS_4408_DELTA_THRESHOLD="5",
    )
    engine, _sf = _make_memory_db()
    try:
        t0 = dt.datetime(2026, 12, 6, 12, 0, 0, tzinfo=dt.timezone.utc)
        clock_epoch = [t0.timestamp()]
        fake_cache: Any = FakeRedis(now_fn=lambda: clock_epoch[0])
        fake_mq: Any = FakeRedis(now_fn=lambda: clock_epoch[0])

        for _ in range(5):
            record_ws_close_4408_metric(fake_cache, 1, now_epoch=clock_epoch[0])

        webhook_calls: list[dict[str, Any]] = []

        def _probe_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/readyz":
                return httpx.Response(200, json={"status": "ready", "dependencies": {"judge_sandbox": {"status": "ok"}}})
            return httpx.Response(200, json={"languages": []})

        def _webhook_handler(req: httpx.Request) -> httpx.Response:
            webhook_calls.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})

        res1 = evaluate_and_dispatch_alerts(
            settings=settings,
            db_engine=engine,
            redis_cache=fake_cache,
            redis_mq=fake_mq,
            redactor=Redactor(settings.secret_values()),
            now=t0,
            probe_transport=httpx.MockTransport(_probe_handler),
            webhook_transport=httpx.MockTransport(_webhook_handler),
        )
        res1.wait_for_dispatches(timeout=5.0)
        by_rule1 = {a.rule: a for a in res1.alerts}
        assert by_rule1["ws_4408_slow_consumer"].status == "firing"
        assert any(call.get("rule") == "ws_4408_slow_consumer" and call.get("event_type") == "firing" for call in webhook_calls)

        t_later = t0 + dt.timedelta(minutes=6)
        clock_epoch[0] = t_later.timestamp()
        res2 = evaluate_and_dispatch_alerts(
            settings=settings,
            db_engine=engine,
            redis_cache=fake_cache,
            redis_mq=fake_mq,
            redactor=Redactor(settings.secret_values()),
            now=t_later,
            probe_transport=httpx.MockTransport(_probe_handler),
            webhook_transport=httpx.MockTransport(_webhook_handler),
        )
        res2.wait_for_dispatches(timeout=5.0)
        by_rule2 = {a.rule: a for a in res2.alerts}
        assert by_rule2["ws_4408_slow_consumer"].status == "ok"
        assert any(call.get("rule") == "ws_4408_slow_consumer" and call.get("event_type") == "resolved" for call in webhook_calls)

        prom_text = render_prometheus_metrics(
            service_name="api",
            db_engine=engine,
            redis_cache=fake_cache,
            local_ws_connections=3,
        )
        assert "platform_ws_close_4408_total 5" in prom_text
        assert "platform_live_sessions_active 0" in prom_text
        assert "platform_ws_connections_active 3" in prom_text
    finally:
        engine.dispose()


def test_watchdog_gc_org_drain_and_polymorphic_asset_policy(
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    tasks = {t.name: t for t in build_default_worker_tasks(sample_settings)}
    assert "live_session_watchdog" in tasks
    assert tasks["live_session_watchdog"].interval_seconds == 30.0
    assert "whiteboard_snapshot_gc" in tasks
    assert tasks["whiteboard_snapshot_gc"].interval_seconds == 3600.0

    engine, session_factory = _make_memory_db()
    storage = AssetStorage(tmp_path / "assets")
    class _OrgDrainFakePipeline:
        def __init__(self, parent: Any) -> None:
            self._parent = parent
            self._ops: list[tuple[str, tuple[Any, ...]]] = []

        def delete(self, *keys: str) -> "_OrgDrainFakePipeline":
            self._ops.append(("delete", keys))
            return self

        def srem(self, key: str, *members: str) -> "_OrgDrainFakePipeline":
            self._ops.append(("srem", (key, *members)))
            return self

        def execute(self) -> list[Any]:
            results: list[Any] = []
            for op_name, args in self._ops:
                if op_name == "delete":
                    results.append(self._parent.delete(*args))
                else:
                    results.append(0)
            self._ops.clear()
            return results

    class _OrgDrainFakeRedis(FakeRedis):
        def smembers(self, _key: str) -> set[str]:
            return set()

        def publish(self, _channel: str, _message: str) -> int:
            return 1

        def scan_iter(self, match: str | None = None, count: int | None = None) -> list[str]:
            return []

        def pipeline(self, transaction: bool = True) -> _OrgDrainFakePipeline:
            return _OrgDrainFakePipeline(self)

    fake_redis: Any = _OrgDrainFakeRedis()

    now = dt.datetime(2026, 12, 6, 12, 0, 0)
    try:
        with session_factory() as db:
            org1 = Organization(name="Org One", slug="org-one", timezone="UTC", status="active")
            org2 = Organization(name="Org Two", slug="org-two", timezone="UTC", status="active")
            db.add_all([org1, org2])
            db.flush()

            teacher = User(
                org_id=org1.id, username="t1", display_name="T1", password_hash="x",
                role="teacher", status="active", must_change_password=False,
            )
            student_in = User(
                org_id=org1.id, username="s1", display_name="S1", password_hash="x",
                role="student", status="active", must_change_password=False,
            )
            student_out = User(
                org_id=org1.id, username="s2", display_name="S2", password_hash="x",
                role="student", status="active", must_change_password=False,
            )
            student_org2 = User(
                org_id=org2.id, username="s3", display_name="S3", password_hash="x",
                role="student", status="active", must_change_password=False,
            )
            db.add_all([teacher, student_in, student_out, student_org2])
            db.flush()

            cls1 = Classroom(org_id=org1.id, name="C1", status="active")
            cls2 = Classroom(org_id=org1.id, name="C2", status="active")
            cls3 = Classroom(org_id=org1.id, name="C3", status="active")
            db.add_all([cls1, cls2, cls3])
            db.flush()

            db.add(ClassTeacher(class_id=cls1.id, teacher_id=teacher.id, org_id=org1.id, is_lead=True))
            db.add(ClassStudent(class_id=cls1.id, student_id=student_in.id, org_id=org1.id))

            s_4h = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls1.id, started_by=teacher.id,
                status="active", started_at=now - dt.timedelta(hours=4, minutes=1),
                last_teacher_seen_at=now - dt.timedelta(minutes=5),
            )
            s_idle = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls2.id, started_by=teacher.id,
                status="active", started_at=now - dt.timedelta(hours=1),
                last_teacher_seen_at=now - dt.timedelta(minutes=31),
            )
            s_fresh = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls3.id, started_by=teacher.id,
                status="active", started_at=now - dt.timedelta(minutes=10),
                last_teacher_seen_at=now - dt.timedelta(minutes=2),
            )
            db.add_all([s_4h, s_idle, s_fresh])
            db.flush()

            fake_redis.set(
                f"live:{s_idle.public_id}:wb:pages",
                json.dumps({"active_page_id": "page-1", "pages": [{"id": "page-1", "title": "P1", "order": 0}]}),
            )
            fake_redis.set(
                f"live:{s_idle.public_id}:wb:page:page-1",
                json.dumps({"elements": {"e1": {"id": "e1", "version": 1}}, "files": {}}),
            )

            expired_snap = LiveWhiteboardSnapshot(
                org_id=org1.id, live_session_id=s_fresh.id, class_id=cls3.id, created_by=teacher.id,
                snapshot_type="manual", page_count=1, active_page_id="page-1",
                scene_json="{}", expires_at=now - dt.timedelta(seconds=1), created_at=now - dt.timedelta(days=31),
            )
            valid_snap = LiveWhiteboardSnapshot(
                org_id=org1.id, live_session_id=s_fresh.id, class_id=cls3.id, created_by=teacher.id,
                snapshot_type="manual", page_count=1, active_page_id="page-1",
                scene_json="{}", expires_at=now + dt.timedelta(days=10), created_at=now,
            )
            db.add_all([expired_snap, valid_snap])

            p3_asset_id = str(uuid.uuid4())
            orphan_id = str(uuid.uuid4())
            p3_rel = storage.build_rel_path(p3_asset_id, "png")
            orphan_rel = storage.build_rel_path(orphan_id, "png")
            storage.write_bytes(p3_rel, b"\x89PNG\r\n\x1a\n1234")
            storage.write_bytes(orphan_rel, b"\x89PNG\r\n\x1a\n5678")
            p3_asset = MediaAsset(
                public_id=p3_asset_id, org_id=org1.id, uploaded_by=teacher.id,
                mime_type="image/png", size_bytes=12, sha256="a" * 64,
                storage_rel_path=p3_rel, status="pending",
                created_at=now - dt.timedelta(hours=30),
            )
            orphan_asset = MediaAsset(
                public_id=orphan_id, org_id=org1.id, uploaded_by=teacher.id,
                mime_type="image/png", size_bytes=12, sha256="b" * 64,
                storage_rel_path=orphan_rel, status="pending",
                created_at=now - dt.timedelta(hours=30),
            )
            db.add_all([p3_asset, orphan_asset])
            db.flush()

            attach_assets_to_target(
                db,
                public_ids=[p3_asset_id],
                target_type="live_session",
                target_id=s_4h.id,
                org_id=org1.id,
                actor_user_id=teacher.id,
                actor_role=Role.TEACHER,
                now_utc=now,
            )
            db.commit()

            authorize_media_asset_read(db, _ctx_for(student_in), p3_asset, now_utc=now)
            with pytest.raises(ApiError) as exc_not_enrolled:
                authorize_media_asset_read(db, _ctx_for(student_out), p3_asset, now_utc=now)
            assert exc_not_enrolled.value.status_code == 404
            with pytest.raises(ApiError) as exc_cross_org:
                authorize_media_asset_read(db, _ctx_for(student_org2), p3_asset, now_utc=now)
            assert exc_cross_org.value.status_code == 404

            exam = Contest(
                org_id=org1.id, title="Midterm", created_by=teacher.id, scoring_mode="oi",
                enrollment_mode="classes", status="running",
                start_at=now - dt.timedelta(minutes=5), end_at=now + dt.timedelta(hours=1),
                is_exam_mode=True, lock_workspace_tree=True,
            )
            db.add(exam)
            db.flush()
            db.add(ContestTargetClass(contest_id=exam.id, class_id=cls1.id, org_id=org1.id))
            db.commit()

            with pytest.raises(ApiError) as exc_exam_up:
                enforce_asset_upload_allowed(db, _ctx_for(student_in), now_utc=now)
            assert exc_exam_up.value.status_code == 403
            with pytest.raises(ApiError) as exc_exam_read:
                authorize_media_asset_read(db, _ctx_for(student_in), p3_asset, now_utc=now)
            assert exc_exam_read.value.status_code == 403

            swept_orphans = sweep_orphan_pending_assets(db, storage, now=now, max_age_hours=24)
            assert swept_orphans == 1
            assert storage.exists(p3_rel) is True
            assert storage.exists(orphan_rel) is False

            ended_list = sweep_stale_live_sessions(db, fake_redis, now=now)
            ended_map = dict(ended_list)
            assert ended_map == {s_4h.public_id: "timeout_4h", s_idle.public_id: "teacher_idle_30m"}
            auto_snaps = db.execute(
                select(LiveWhiteboardSnapshot).where(
                    LiveWhiteboardSnapshot.live_session_id == s_idle.id,
                    LiveWhiteboardSnapshot.snapshot_type == "auto_end",
                )
            ).scalars().all()
            assert len(auto_snaps) == 1

            expired_snap_id = expired_snap.id
            valid_snap_id = valid_snap.id
            purged = purge_expired_whiteboard_snapshots(db, now=now)
            assert purged == 1
            assert db.get(LiveWhiteboardSnapshot, expired_snap_id) is None
            assert db.get(LiveWhiteboardSnapshot, valid_snap_id) is not None

            fake_redis.smembers = lambda _k: set()
            transition_res = transition_organization_status(
                db,
                fake_redis,
                org_id=org1.id,
                new_status=OrgStatus.SUSPENDED,
                reason="billing",
                actor_user_id=teacher.id,
                actor_username="admin",
                actor_role="super_admin",
                redis_realtime=fake_redis,
            )
            assert transition_res.ended_live_sessions == 1
            db.refresh(s_fresh)
            assert s_fresh.status == "ended"
            assert s_fresh.end_reason == "org_suspended"

            from app.modules.problems.assets_service import ASSET_TARGET_AUTHORIZERS

            called: list[str] = []
            register_asset_target_authorizer(
                "code_template",
                lambda _db, _ctx, _asset, _now: called.append("ok") or True,
            )
            try:
                tpl_asset = MediaAsset(
                    public_id=str(uuid.uuid4()), org_id=org2.id, uploaded_by=student_org2.id,
                    mime_type="image/png", size_bytes=12, sha256="c" * 64,
                    storage_rel_path="cc/x.png", status="attached",
                    attached_target_type="code_template", attached_target_id=1,
                )
                authorize_media_asset_read(db, _ctx_for(student_org2), tpl_asset, now_utc=now)
                assert called == ["ok"]
            finally:
                ASSET_TARGET_AUTHORIZERS.pop("code_template", None)
    finally:
        engine.dispose()


def test_async_4408_metric_and_hub_avoids_sync_redis(sample_settings: Settings) -> None:
    class _AsyncFakeRedis:
        def __init__(self) -> None:
            self.counters: dict[str, int] = {}
            self.zsets: dict[str, dict[str, float]] = {}
            self.expiries: dict[str, int] = {}

        async def incrby(self, key: str, amount: int) -> int:
            self.counters[key] = self.counters.get(key, 0) + amount
            return self.counters[key]

        async def zadd(self, key: str, mapping: dict[str, float]) -> int:
            z = self.zsets.setdefault(key, {})
            z.update(mapping)
            return len(mapping)

        async def zremrangebyscore(self, key: str, _min: Any, max_score: float) -> int:
            z = self.zsets.get(key, {})
            stale = [m for m, s in z.items() if s <= max_score]
            for m in stale:
                del z[m]
            return len(stale)

        async def expire(self, key: str, ttl: int) -> bool:
            self.expiries[key] = ttl
            return True

    class _BoomSyncRedis:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"sync Redis method {name!r} must not be called on asyncio loop")

    async def _run() -> None:
        async_cache: Any = _AsyncFakeRedis()
        boom_sync: Any = _BoomSyncRedis()
        fake_ws: Any = None
        await record_ws_close_4408_metric_async(async_cache, 2, now_epoch=1_700_000_000.0)
        assert async_cache.counters[OPS_METRICS_WS_4408_KEY] == 2
        assert len(async_cache.zsets[OPS_METRICS_WS_4408_EVENTS_KEY]) == 1

        engine, sf = _make_memory_db()
        try:
            hub = SessionHub(
                async_redis_realtime=async_cache,
                async_redis_cache=async_cache,
                sync_redis_cache=boom_sync,
                session_factory=sf,
                settings=sample_settings,
            )
            conn = WsConnection(
                conn_id="c1",
                public_id="pub-1",
                live_session_id=1,
                org_id=1,
                class_id=1,
                user_id=10,
                username="s1",
                display_name="Student One",
                actor_role=Role.STUDENT,
                role_in_session=RoleInSession.STUDENT,
                websocket=fake_ws,
            )
            hub._trigger_slow_consumer_close(conn, reason="queue_overflow")
            assert conn.pending_close == (4408, "SLOW_CONSUMER")
            await asyncio.gather(*list(hub._background_tasks))
            assert async_cache.counters[OPS_METRICS_WS_4408_KEY] == 3
        finally:
            engine.dispose()

    asyncio.run(_run())


def test_student_pii_sanitizer_and_stale_stage_version_drop(sample_settings: Settings) -> None:
    state_sync = sanitize_student_outbound_payload(
        "session.state_sync",
        {
            "stage": {
                "mode": StageMode.SHOWCASE_CODE.value,
                "student_id": 42,
                "student_username": "alice_secret",
                "student_display_name": "Alice Real",
                "email": "alice@example.com",
                "anonymous": True,
                "anonymous_label": "Student #7",
                "stage_version": 5,
                "annotations": [{"id": "a1", "line": 1, "message": "hi", "student_name": "Alice Real", "student_id": 42}],
                "custom_run": {"job_id": "cr_1", "student_id": 42, "username": "alice_secret", "email": "alice@example.com"},
            }
        },
    )
    assert state_sync["stage"]["student_id"] is None
    assert state_sync["stage"]["student_display_label"] == "Student #7"
    assert state_sync["stage"]["stage_version"] == 5
    dumped_sync = json.dumps(state_sync)
    for leaked in ("Alice Real", "alice_secret", "alice@example.com"):
        assert leaked not in dumped_sync

    custom_run_out = sanitize_student_outbound_payload(
        "stage.custom_run",
        {
            "job_id": "cr_2",
            "student_id": 42,
            "student_display_label": "Alice Real",
            "student_username": "alice_secret",
            "email": "alice@example.com",
        },
        stage_anonymous=True,
        anonymous_label="Student #7",
    )
    assert custom_run_out["student_id"] is None
    assert custom_run_out["student_display_label"] == "Student #7"
    for leaked in ("Alice Real", "alice_secret", "alice@example.com"):
        assert leaked not in json.dumps(custom_run_out)

    ann_out = sanitize_student_outbound_payload(
        "annotation.upserted",
        {
            "student_id": 42,
            "student_username": "alice_secret",
            "annotation": {"id": "a1", "line": 1, "message": "fix", "student_email": "alice@example.com"},
            "annotations": [{"id": "a1", "line": 1, "message": "fix", "display_name": "Alice Real"}],
        },
        stage_anonymous=True,
        anonymous_label="Student #7",
    )
    assert ann_out["student_id"] is None
    assert ann_out["student_display_label"] == "Student #7"
    for leaked in ("Alice Real", "alice_secret", "alice@example.com"):
        assert leaked not in json.dumps(ann_out)

    engine, sf = _make_memory_db()
    try:
        null_redis: Any = None
        fake_ws: Any = None
        hub = SessionHub(
            async_redis_realtime=null_redis,
            async_redis_cache=null_redis,
            sync_redis_cache=None,
            session_factory=sf,
            settings=sample_settings,
        )
        conn = WsConnection(
            conn_id="st-1",
            public_id="pub-anon",
            live_session_id=1,
            org_id=1,
            class_id=1,
            user_id=99,
            username="bob",
            display_name="Bob",
            actor_role=Role.STUDENT,
            role_in_session=RoleInSession.STUDENT,
            websocket=fake_ws,
        )
        hub._connections_by_id[conn.conn_id] = conn
        hub._connections_by_session["pub-anon"] = {conn.conn_id}

        hub._fanout_broadcast(
            "pub-anon",
            "stage.updated",
            {
                "mode": "showcase_code",
                "student_id": None,
                "anonymous": True,
                "student_display_label": "Student #2",
                "stage_version": 2,
            },
        )
        hub._fanout_broadcast(
            "pub-anon",
            "stage.updated",
            {
                "mode": "showcase_code",
                "student_id": 42,
                "anonymous": False,
                "student_display_label": "Alice RealName",
                "stage_version": 1,
            },
        )
        hub._fanout_broadcast(
            "pub-anon",
            "stage.code_update",
            {
                "student_id": 42,
                "anonymous": False,
                "student_display_label": "Alice RealName",
                "code": "stale",
                "stage_version": 1,
            },
        )
        assert len(conn.queue) == 1
        delivered = conn.queue.pop_left()
        assert delivered is not None
        assert delivered.payload["stage_version"] == 2
        assert delivered.payload["anonymous"] is True
        assert "Alice RealName" not in json.dumps(delivered.payload)
    finally:
        engine.dispose()


def test_auto_end_savepoint_rollback_and_create_live_session_org_share_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, sf = _make_memory_db()
    now = dt.datetime(2026, 12, 6, 12, 0, 0)
    try:
        with sf() as db:
            org = Organization(name="Org SP", slug="org-sp", timezone="UTC", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id, username="t_sp", display_name="Teacher SP", password_hash="x",
                role="teacher", status="active", must_change_password=False,
            )
            db.add(teacher)
            db.flush()
            cls = Classroom(org_id=org.id, name="Class SP", status="active")
            db.add(cls)
            db.flush()
            db.add(ClassTeacher(class_id=cls.id, teacher_id=teacher.id, org_id=org.id, is_lead=True))
            live_sess = LiveSession(
                public_id=str(uuid.uuid4()),
                org_id=org.id,
                class_id=cls.id,
                started_by=teacher.id,
                status="active",
                started_at=now,
                last_teacher_seen_at=now,
            )
            db.add(live_sess)
            db.commit()

            fake_redis: Any = FakeRedis()
            fake_redis.set(
                f"live:{live_sess.public_id}:wb:pages",
                json.dumps({"active_page_id": "page-1", "pages": [{"id": "page-1", "title": "P1", "order": 0}]}),
            )
            fake_redis.set(
                f"live:{live_sess.public_id}:wb:page:page-1",
                json.dumps({"elements": {"e1": {"id": "e1", "version": 1}}, "files": {}}),
            )
            fake_redis.publish = lambda _ch, _msg: 1
            fake_redis.scan_iter = lambda match=None, count=None: []

            orig_flush = db.flush
            failed_once = {"flag": False}

            def _failing_flush(*args: Any, **kwargs: Any) -> None:
                if not failed_once["flag"] and any(
                    isinstance(obj, LiveWhiteboardSnapshot) for obj in db.new
                ):
                    failed_once["flag"] = True
                    raise RuntimeError("simulated DB snapshot failure")
                orig_flush(*args, **kwargs)

            monkeypatch.setattr(db, "flush", _failing_flush)
            already_ended, auto_snap_id = end_live_session_internal(
                db,
                session=live_sess,
                end_reason="manual",
                ended_by_user_id=teacher.id,
                redis_realtime=fake_redis,
                now_utc=now,
                commit=True,
            )
            assert failed_once["flag"] is True
            assert already_ended is False
            assert auto_snap_id is None
            db.refresh(live_sess)
            assert live_sess.status == "ended"
            assert live_sess.end_reason == "manual"

            captured_lock_share: list[bool] = []
            from app.modules.live_sessions import service as live_svc

            orig_assert = live_svc.assert_org_active_for_execution

            def _spy_assert(session_db: Any, org_id: int | None, *, lock_share: bool = False) -> Any:
                captured_lock_share.append(lock_share)
                return orig_assert(session_db, org_id, lock_share=lock_share)

            monkeypatch.setattr(live_svc, "assert_org_active_for_execution", _spy_assert)
            class _NoopPipe:
                def set(self, *_a: Any, **_kw: Any) -> "_NoopPipe":
                    return self
                def execute(self) -> list[Any]:
                    return []
            fake_redis.pipeline = lambda transaction=True: _NoopPipe()
            fake_redis.smembers = lambda _k: set()
            scoped = OrgScopedAuthContext(
                auth=_ctx_for(teacher),
                org=ActingOrg(
                    id=org.id,
                    name=org.name,
                    slug=org.slug,
                    timezone=org.timezone,
                    status=OrgStatus.ACTIVE,
                ),
            )
            created = create_live_session(
                db,
                scoped=scoped,
                payload=CreateLiveSessionRequest(class_id=cls.id, title="Lock Share Check"),
                redis_cache=fake_redis,
                redis_realtime=fake_redis,
                now_utc=now,
            )
            assert created.status == "active"
            assert captured_lock_share == [True]

            stmt = select(Organization).where(Organization.id == org.id).with_for_update(read=True)
            compiled_sql = str(stmt.compile(dialect=mysql_dialect.dialect())).upper()
            assert "FOR SHARE" in compiled_sql or "LOCK IN SHARE MODE" in compiled_sql
    finally:
        engine.dispose()


def test_resumed_whiteboard_asset_attachment_policy() -> None:
    engine, sf = _make_memory_db()
    now = dt.datetime(2026, 12, 6, 12, 0, 0)
    try:
        with sf() as db:
            org1 = Organization(name="Org A", slug="org-a", timezone="UTC", status="active")
            org2 = Organization(name="Org B", slug="org-b", timezone="UTC", status="active")
            db.add_all([org1, org2])
            db.flush()
            teacher = User(
                org_id=org1.id, username="t_asset", display_name="T Asset", password_hash="x",
                role="teacher", status="active", must_change_password=False,
            )
            db.add(teacher)
            db.flush()
            cls1 = Classroom(org_id=org1.id, name="Cls 1", status="active")
            cls2 = Classroom(org_id=org1.id, name="Cls 2", status="active")
            db.add_all([cls1, cls2])
            db.flush()
            s1 = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls1.id, started_by=teacher.id,
                status="ended", started_at=now, last_teacher_seen_at=now,
            )
            s2 = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls1.id, started_by=teacher.id,
                status="active", started_at=now, last_teacher_seen_at=now,
            )
            s_other_cls = LiveSession(
                public_id=str(uuid.uuid4()), org_id=org1.id, class_id=cls2.id, started_by=teacher.id,
                status="active", started_at=now, last_teacher_seen_at=now,
            )
            db.add_all([s1, s2, s_other_cls])
            db.flush()
            snap1 = LiveWhiteboardSnapshot(
                org_id=org1.id, live_session_id=s1.id, class_id=cls1.id, created_by=teacher.id,
                snapshot_type="manual", page_count=1, active_page_id="page-1",
                scene_json="{}", expires_at=now + dt.timedelta(days=30), created_at=now,
            )
            snap2 = LiveWhiteboardSnapshot(
                org_id=org1.id, live_session_id=s2.id, class_id=cls1.id, created_by=teacher.id,
                snapshot_type="manual", page_count=1, active_page_id="page-1",
                scene_json="{}", expires_at=now + dt.timedelta(days=30), created_at=now,
            )
            prob = Problem(
                problem_code="P_AST_1", visibility="org_only", status="published", difficulty="easy",
                origin_org_id=org1.id, created_by=teacher.id,
            )
            db.add_all([snap1, snap2, prob])
            db.flush()

            def _mk_asset(**kw: Any) -> MediaAsset:
                a = MediaAsset(
                    public_id=str(uuid.uuid4()),
                    org_id=kw.pop("org_id", org1.id),
                    uploaded_by=teacher.id,
                    mime_type="image/png",
                    size_bytes=16,
                    sha256="a" * 64,
                    storage_rel_path="aa/test.png",
                    **kw,
                )
                db.add(a)
                db.flush()
                return a

            a_s1 = _mk_asset(status="attached", attached_target_type="live_session", attached_target_id=s1.id)
            a_snap1 = _mk_asset(status="attached", attached_target_type="live_whiteboard_snapshot", attached_target_id=snap1.id)
            a_other_cls = _mk_asset(status="attached", attached_target_type="live_session", attached_target_id=s_other_cls.id)
            a_prob = _mk_asset(status="attached", problem_id=prob.id, attached_target_type="problem", attached_target_id=prob.id)
            a_org2 = _mk_asset(org_id=org2.id, status="pending")
            db.commit()

            allow_fn = lambda _db, asset: is_asset_attached_to_class_live_resource(
                _db, asset, org_id=org1.id, class_id=cls1.id
            )
            resolved = attach_assets_to_target(
                db,
                public_ids=[a_s1.public_id, a_snap1.public_id],
                target_type="live_whiteboard_snapshot",
                target_id=snap2.id,
                org_id=org1.id,
                actor_user_id=teacher.id,
                actor_role=Role.TEACHER,
                allow_existing_asset=allow_fn,
                now_utc=now,
            )
            assert [a.public_id for a in resolved] == [a_s1.public_id, a_snap1.public_id]
            assert a_s1.attached_target_type == "live_session" and a_s1.attached_target_id == s1.id
            assert a_snap1.attached_target_type == "live_whiteboard_snapshot" and a_snap1.attached_target_id == snap1.id

            with pytest.raises(ApiError) as exc_cls:
                attach_assets_to_target(
                    db,
                    public_ids=[a_other_cls.public_id],
                    target_type="live_whiteboard_snapshot",
                    target_id=snap2.id,
                    org_id=org1.id,
                    actor_user_id=teacher.id,
                    actor_role=Role.TEACHER,
                    allow_existing_asset=allow_fn,
                    now_utc=now,
                )
            assert exc_cls.value.status_code == 409

            with pytest.raises(ApiError) as exc_prob:
                attach_assets_to_target(
                    db,
                    public_ids=[a_prob.public_id],
                    target_type="live_whiteboard_snapshot",
                    target_id=snap2.id,
                    org_id=org1.id,
                    actor_user_id=teacher.id,
                    actor_role=Role.TEACHER,
                    allow_existing_asset=allow_fn,
                    now_utc=now,
                )
            assert exc_prob.value.status_code == 409

            with pytest.raises(ApiError) as exc_org:
                attach_assets_to_target(
                    db,
                    public_ids=[a_org2.public_id],
                    target_type="live_whiteboard_snapshot",
                    target_id=snap2.id,
                    org_id=org1.id,
                    actor_user_id=teacher.id,
                    actor_role=Role.TEACHER,
                    allow_existing_asset=allow_fn,
                    now_utc=now,
                )
            assert exc_org.value.status_code == 404

            from app.modules.problems.assets_service import (
                authorize_media_asset_read,
                should_rebind_asset_to_whiteboard_snapshot,
            )

            snap2.expires_at = now + dt.timedelta(days=45)
            db.flush()
            attach_assets_to_target(
                db,
                public_ids=[a_s1.public_id, a_snap1.public_id],
                target_type="live_whiteboard_snapshot",
                target_id=snap2.id,
                org_id=org1.id,
                actor_user_id=teacher.id,
                actor_role=Role.TEACHER,
                allow_existing_asset=allow_fn,
                rebind_existing_asset=lambda _db, asset: should_rebind_asset_to_whiteboard_snapshot(
                    _db,
                    asset,
                    org_id=org1.id,
                    class_id=cls1.id,
                    new_expires_at=snap2.expires_at,
                ),
                now_utc=now,
            )
            assert a_s1.attached_target_type == "live_whiteboard_snapshot" and a_s1.attached_target_id == snap2.id
            assert a_snap1.attached_target_type == "live_whiteboard_snapshot" and a_snap1.attached_target_id == snap2.id

            # Purge expired original snapshot snap1; asset remains readable while snap2 is valid.
            db.delete(snap1)
            db.commit()
            db.refresh(a_snap1)
            admin_user = User(
                org_id=org1.id, username="adm_asset", display_name="Adm", password_hash="x",
                role="org_admin", status="active", must_change_password=False,
            )
            db.add(admin_user)
            db.commit()
            authorize_media_asset_read(
                db,
                ctx=_ctx_for(admin_user),
                asset=a_snap1,
                now_utc=now + dt.timedelta(days=31),
            )
    finally:
        engine.dispose()


def test_stage_sync_ordering_and_custom_run_does_not_suppress_stage_update(
    sample_settings: Settings,
) -> None:
    from app.modules.live_sessions.hub import SessionHub, WsConnection

    hub = SessionHub(
        session_factory=lambda: None,  # type: ignore[arg-type]
        async_redis_realtime=None,  # type: ignore[arg-type]
        async_redis_cache=None,  # type: ignore[arg-type]
        sync_redis_cache=None,  # type: ignore[arg-type]
        settings=sample_settings,
    )
    conn = WsConnection(
        conn_id="conn-stu-1",
        public_id="pub-order-1",
        live_session_id=1,
        org_id=1,
        class_id=1,
        user_id=42,
        username="stu42",
        display_name="Student 42",
        actor_role=Role.STUDENT,
        role_in_session=RoleInSession.STUDENT,
        websocket=None,  # type: ignore[arg-type]
    )

    def _drain_types(q: BoundedOutboundQueue) -> list[str]:
        out: list[str] = []
        while (item := q.pop_left()) is not None:
            out.append(item.msg_type)
        return out

    # Full stage v2 followed by stale state_sync v1 must drop stale state_sync.
    hub._enqueue_on_conn(
        conn,
        "stage.updated",
        {"mode": "whiteboard", "anonymous": False, "stage_version": 2},
    )
    hub._enqueue_on_conn(
        conn,
        "session.state_sync",
        {"stage": {"mode": "idle", "anonymous": False, "stage_version": 1}},
    )
    queued_types = _drain_types(conn.queue)
    assert queued_types == ["stage.updated"]
    assert conn.last_stage_version == 2

    # Custom run overlay with higher version must NOT suppress full stage.updated v3.
    hub._observe_stage_meta(
        "pub-order-1",
        {"mode": "whiteboard", "anonymous": False, "stage_version": 2},
        is_full_stage=True,
    )
    assert hub._observe_stage_meta(
        "pub-order-1",
        {"custom_run_id": 1, "stage_version": 4},
        is_full_stage=False,
    ) is True
    assert hub._observe_stage_meta(
        "pub-order-1",
        {"mode": "showcase_code", "anonymous": True, "stage_version": 3},
        is_full_stage=True,
    ) is True

    hub._enqueue_on_conn(
        conn,
        "stage.custom_run",
        {"custom_run_id": 1, "stage_version": 4, "anonymous": True},
    )
    hub._enqueue_on_conn(
        conn,
        "stage.updated",
        {"mode": "showcase_code", "anonymous": True, "stage_version": 3},
    )
    queued_types_2 = _drain_types(conn.queue)
    assert queued_types_2 == ["stage.custom_run", "stage.updated"]
    assert conn.last_stage_version == 3

    # Subscribe-buffer-snapshot-flush: v2 broadcast arriving during hydration MUST
    # be delivered right after session.state_sync(v1) without loss or inversion,
    # while a duplicate/stale v1 buffered frame is skipped.
    conn2 = WsConnection(
        conn_id="conn-stu-2",
        public_id="pub-order-2",
        live_session_id=1,
        org_id=1,
        class_id=1,
        user_id=43,
        username="stu43",
        display_name="Student 43",
        actor_role=Role.STUDENT,
        role_in_session=RoleInSession.STUDENT,
        websocket=None,  # type: ignore[arg-type]
    )
    conn2.hydrating = True
    hub._connections_by_id[conn2.conn_id] = conn2
    hub._connections_by_session.setdefault("pub-order-2", set()).add(conn2.conn_id)

    # Simulate v1 (already in state_sync) and v2 (published after state_sync read Redis)
    # arriving while _build_state_sync_payload is awaiting Redis.
    hub._fanout_broadcast(
        "pub-order-2",
        "stage.updated",
        {"mode": "idle", "anonymous": False, "stage_version": 1},
    )
    hub._fanout_broadcast(
        "pub-order-2",
        "stage.updated",
        {"mode": "whiteboard", "anonymous": False, "stage_version": 2},
    )
    assert len(conn2.queue) == 0
    assert len(conn2.pending_hydration_frames) == 2

    hub._finish_hydration(
        conn2,
        {"stage": {"mode": "idle", "anonymous": False, "stage_version": 1}},
    )

    flushed: list[tuple[str, int]] = []
    while (item := conn2.queue.pop_left()) is not None:
        ver = (
            item.payload["stage"]["stage_version"]
            if item.msg_type == "session.state_sync"
            else item.payload["stage_version"]
        )
        flushed.append((item.msg_type, ver))
    assert flushed == [("session.state_sync", 1), ("stage.updated", 2)]
    assert conn2.last_stage_version == 2


def test_redis_realtime_url_signed_positive_db_parity(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s1 = _make_settings(base_env, monkeypatch, REDIS_REALTIME_URL="redis://redis-cache:6379/+1")
    assert s1.effective_redis_realtime_url() == "redis://redis-cache:6379/+1"
    s2 = _make_settings(base_env, monkeypatch, REDIS_REALTIME_URL="redis://redis-cache:6379/%2B1")
    assert s2.effective_redis_realtime_url() == "redis://redis-cache:6379/%2B1"
    s3 = _make_settings(base_env, monkeypatch, REDIS_REALTIME_URL="redis://redis-cache:6379/+1?db=2")
    assert s3.effective_redis_realtime_url() == "redis://redis-cache:6379/+1?db=2"


def test_anonymous_showcase_strips_file_name_on_all_student_frames() -> None:
    secret_file = "alice_zhang_2026_dp.cpp"
    stage_payload = {
        "mode": StageMode.SHOWCASE_CODE.value,
        "student_id": 42,
        "student_username": "alice_zhang",
        "student_display_name": "Alice Zhang",
        "anonymous": True,
        "anonymous_label": "Student #5",
        "stage_version": 3,
        "code_snapshot": {
            "code": "int main() { return 0; }",
            "language": "cpp20",
            "file_name": secret_file,
            "problem_code": "P1001",
            "revision": 4,
        },
    }

    sync_out = sanitize_student_outbound_payload("session.state_sync", {"stage": stage_payload})
    assert sync_out["stage"]["code_snapshot"]["file_name"] is None
    assert secret_file not in json.dumps(sync_out)

    updated_out = sanitize_student_outbound_payload("stage.updated", stage_payload)
    assert updated_out["code_snapshot"]["file_name"] is None
    assert secret_file not in json.dumps(updated_out)

    code_update_out = sanitize_student_outbound_payload(
        "stage.code_update",
        {
            "student_id": 42,
            "code": "int main() { return 1; }",
            "language": "cpp20",
            "file_name": secret_file,
            "problem_code": "P1001",
            "revision": 5,
            "stage_version": 3,
        },
        stage_anonymous=True,
        anonymous_label="Student #5",
    )
    assert code_update_out["anonymous"] is True
    assert code_update_out["student_id"] is None
    assert code_update_out["file_name"] is None
    assert secret_file not in json.dumps(code_update_out)

    named_out = sanitize_stage_for_student(
        {**stage_payload, "anonymous": False},
        student_display_name="Alice Zhang",
    )
    assert named_out["code_snapshot"]["file_name"] == secret_file


def test_hub_takeover_reclaim_stop_sharing_and_throttled_typing_roster(
    sample_settings: Settings,
) -> None:
    from app.modules.live_sessions.ws_protocol import ParsedClientEnvelope

    class _FakeAsyncStore:
        def __init__(self) -> None:
            self.shares: dict[tuple[str, int], dict[str, Any]] = {}
            self.snapshots: dict[tuple[str, int], dict[str, Any]] = {}
            self.takeovers: dict[tuple[str, int], dict[str, Any]] = {}
            self.stage: dict[str, dict[str, Any]] = {}
            self.published_direct: list[tuple[str, int, str, dict[str, Any]]] = []
            self.published_teachers: list[tuple[str, str, dict[str, Any]]] = []
            self.published_broadcast: list[tuple[str, str, dict[str, Any]]] = []

        async def get_share(self, pub: str, sid: int) -> dict[str, Any] | None:
            raw = self.shares.get((pub, sid))
            return dict(raw) if raw is not None else None

        async def set_share(self, pub: str, sid: int, meta: dict[str, Any]) -> None:
            self.shares[(pub, sid)] = dict(meta)

        async def get_code_snapshot(self, pub: str, sid: int) -> dict[str, Any] | None:
            raw = self.snapshots.get((pub, sid))
            return dict(raw) if raw is not None else None

        async def set_code_snapshot(self, pub: str, sid: int, snap: dict[str, Any]) -> None:
            self.snapshots[(pub, sid)] = dict(snap)

        async def get_takeover(self, pub: str, sid: int) -> dict[str, Any] | None:
            raw = self.takeovers.get((pub, sid))
            return dict(raw) if raw is not None else None

        async def force_delete_takeover(self, pub: str, sid: int) -> dict[str, Any] | None:
            return self.takeovers.pop((pub, sid), None)

        async def delete_share_bundle(self, pub: str, sid: int) -> None:
            self.shares.pop((pub, sid), None)
            self.snapshots.pop((pub, sid), None)
            self.takeovers.pop((pub, sid), None)

        async def get_stage(self, pub: str) -> dict[str, Any]:
            return dict(self.stage.get(pub, {"mode": "idle", "stage_version": 0}))

        async def fallback_stage_if_student_atomic(
            self,
            pub: str,
            sid: int,
            *,
            updated_at: str,
        ) -> tuple[bool, dict[str, Any]]:
            return False, await self.get_stage(pub)

        async def publish_direct(
            self,
            pub: str,
            *,
            target_user_id: int,
            msg_type: str,
            payload: dict[str, Any],
            exclude_conn_id: str | None = None,
        ) -> None:
            self.published_direct.append((pub, target_user_id, msg_type, dict(payload), exclude_conn_id))

        async def publish_teachers(
            self,
            pub: str,
            msg_type: str,
            payload: dict[str, Any],
        ) -> None:
            self.published_teachers.append((pub, msg_type, dict(payload)))

        async def publish_broadcast(
            self,
            pub: str,
            msg_type: str,
            payload: dict[str, Any],
        ) -> None:
            self.published_broadcast.append((pub, msg_type, dict(payload)))

    now_box = [dt.datetime(2026, 12, 6, 12, 0, 0)]
    fake_store = _FakeAsyncStore()
    hub = SessionHub(
        session_factory=lambda: None,  # type: ignore[arg-type]
        async_redis_realtime=None,  # type: ignore[arg-type]
        async_redis_cache=None,  # type: ignore[arg-type]
        sync_redis_cache=None,  # type: ignore[arg-type]
        settings=sample_settings,
        clock=lambda: now_box[0],
    )
    hub._store = fake_store  # type: ignore[assignment]

    stu_conn = WsConnection(
        conn_id="stu-conn-1",
        public_id="pub-live-1",
        live_session_id=1,
        org_id=1,
        class_id=1,
        user_id=77,
        username="stu77",
        display_name="Student 77",
        actor_role=Role.STUDENT,
        role_in_session=RoleInSession.STUDENT,
        websocket=None,  # type: ignore[arg-type]
    )

    async def _run() -> None:
        fake_store.shares[("pub-live-1", 77)] = {
            "student_id": 77,
            "username": "stu77",
            "display_name": "Student 77",
            "status": "active",
            "hand_raised": False,
            "language": "cpp20",
            "file_name": "stu77_secret.cpp",
            "problem_code": "P1001",
            "revision": 1,
            "last_code_at": None,
        }
        fake_store.stage["pub-live-1"] = {
            "mode": StageMode.SHOWCASE_CODE.value,
            "student_id": 77,
            "anonymous": True,
            "anonymous_label": "Student #1",
            "stage_version": 2,
        }

        await hub._handle_share_code_update(
            stu_conn,
            ParsedClientEnvelope(
                version=1,
                msg_type="share.code_update",
                seq=1,
                ts=None,
                payload={"code": "int x = 1;", "language": "cpp20", "file_name": "stu77_secret.cpp"},
                raw_bytes=64,
            ),
        )
        first_last_code_at = fake_store.shares[("pub-live-1", 77)]["last_code_at"]
        assert first_last_code_at == "2026-12-06T12:00:00.000Z"
        roster_updates = [p for _, t, p in fake_store.published_teachers if t == "share.roster_updated"]
        assert len(roster_updates) == 1
        assert roster_updates[0]["last_code_at"] == first_last_code_at
        stage_updates = [p for _, t, p in fake_store.published_broadcast if t == "stage.code_update"]
        assert len(stage_updates) == 1
        assert stage_updates[0]["file_name"] is None
        assert "stu77_secret.cpp" not in json.dumps(stage_updates[0])

        # 0.5s later: Redis last_code_at advances, but share.roster_updated stays throttled.
        now_box[0] = dt.datetime(2026, 12, 6, 12, 0, 0, 500_000)
        await hub._handle_share_code_update(
            stu_conn,
            ParsedClientEnvelope(
                version=1,
                msg_type="share.code_update",
                seq=2,
                ts=None,
                payload={"code": "int x = 2;", "language": "cpp20", "file_name": "stu77_secret.cpp"},
                raw_bytes=64,
            ),
        )
        assert fake_store.shares[("pub-live-1", 77)]["last_code_at"] == "2026-12-06T12:00:00.500Z"
        roster_updates = [p for _, t, p in fake_store.published_teachers if t == "share.roster_updated"]
        assert len(roster_updates) == 1

        # 2.5s after first update: throttle window elapsed, share.roster_updated emits again.
        now_box[0] = dt.datetime(2026, 12, 6, 12, 0, 2, 500_000)
        await hub._handle_share_code_update(
            stu_conn,
            ParsedClientEnvelope(
                version=1,
                msg_type="share.code_update",
                seq=3,
                ts=None,
                payload={"code": "int x = 3;", "language": "cpp20", "file_name": "stu77_secret.cpp"},
                raw_bytes=64,
            ),
        )
        roster_updates = [p for _, t, p in fake_store.published_teachers if t == "share.roster_updated"]
        assert len(roster_updates) == 2
        assert roster_updates[1]["last_code_at"] == "2026-12-06T12:00:02.500Z"

        def _drain_conn_frames(conn_obj: WsConnection) -> list[tuple[str, dict[str, Any]]]:
            items: list[tuple[str, dict[str, Any]]] = []
            while (f := conn_obj.queue.pop_left()) is not None:
                items.append((f.msg_type, f.payload))
            return items

        # Reclaim without stop_sharing keeps share and sets stop_sharing=False.
        fake_store.takeovers[("pub-live-1", 77)] = {"teacher_id": 5, "teacher_name": "Coach"}
        _drain_conn_frames(stu_conn)
        await hub._handle_takeover_reclaim(
            stu_conn,
            ParsedClientEnvelope(
                version=1,
                msg_type="takeover.reclaim",
                seq=4,
                ts=None,
                payload={"stop_sharing": False},
                raw_bytes=32,
            ),
        )
        frames_keep = _drain_conn_frames(stu_conn)
        assert [t for t, _ in frames_keep] == ["takeover.reclaimed"]
        assert frames_keep[0][1]["stop_sharing"] is False
        assert ("pub-live-1", 77) in fake_store.shares

        # Reclaim with stop_sharing=True deletes share and enqueues takeover.reclaimed(stop_sharing=True)
        # + share.stopped directly in FIFO order before any subsequent share.start.
        fake_store.takeovers[("pub-live-1", 77)] = {"teacher_id": 5, "teacher_name": "Coach"}
        fake_store.published_teachers.clear()
        await hub._handle_takeover_reclaim(
            stu_conn,
            ParsedClientEnvelope(
                version=1,
                msg_type="takeover.reclaim",
                seq=5,
                ts=None,
                payload={"stop_sharing": True},
                raw_bytes=32,
            ),
        )
        frames_stop = _drain_conn_frames(stu_conn)
        assert [t for t, _ in frames_stop] == [
            "takeover.reclaimed",
            "share.stopped",
        ]
        assert frames_stop[0][1]["stop_sharing"] is True
        assert frames_stop[1][1]["student_id"] == 77
        assert [(t, exc) for _, _, t, _, exc in fake_store.published_direct[-2:]] == [
            ("takeover.reclaimed", stu_conn.conn_id),
            ("share.stopped", stu_conn.conn_id),
        ]
        stu_conn_tab2 = WsConnection(
            conn_id="conn-stu-77-tab2",
            public_id="pub-live-1",
            live_session_id=1,
            org_id=1,
            class_id=1,
            user_id=77,
            username="stu77",
            display_name="Student 77",
            actor_role=Role.STUDENT,
            role_in_session=RoleInSession.STUDENT,
            websocket=None,  # type: ignore[arg-type]
        )
        hub._connections_by_id[stu_conn.conn_id] = stu_conn
        hub._connections_by_id[stu_conn_tab2.conn_id] = stu_conn_tab2
        hub._connections_by_session["pub-live-1"] = {stu_conn.conn_id, stu_conn_tab2.conn_id}
        for _, uid, mtype, mpayload, exc_cid in fake_store.published_direct[-2:]:
            hub._fanout_direct("pub-live-1", uid, mtype, mpayload, exclude_conn_id=exc_cid)
        assert _drain_conn_frames(stu_conn) == []
        assert [t for t, _ in _drain_conn_frames(stu_conn_tab2)] == [
            "takeover.reclaimed",
            "share.stopped",
        ]
        assert ("pub-live-1", 77) not in fake_store.shares
        assert any(t == "share.roster_removed" for _, t, _ in fake_store.published_teachers)

    asyncio.run(_run())


