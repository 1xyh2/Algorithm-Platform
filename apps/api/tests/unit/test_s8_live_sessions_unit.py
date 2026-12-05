from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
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
    User,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.types import ActorUser, AuthContext, OrgStatus, Role, UserStatus
from app.modules.live_sessions.domain import (
    MAX_CODE_SNAPSHOT_BYTES,
    WS_OUTBOUND_QUEUE_CAP,
    BoundedOutboundQueue,
    EnqueueOutcome,
    FramePriority,
    LiveDomainError,
    OutboundFrame,
    SlidingWindowRateLimiter,
    StageMode,
    classify_outbound_frame,
    compute_stage_fallback,
    extract_whiteboard_asset_uuids,
    is_valid_ws_origin,
    merge_whiteboard_elements,
    payload_contains_data_image,
    sanitize_stage_for_student,
    whiteboard_scene_has_elements,
)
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
            REDIS_MQ_HOST="10.0.0.50",
            REDIS_MQ_PORT="6380",
            REDIS_REALTIME_URL="redis://:pw@10.0.0.50:6380/2",
        )

    with pytest.raises(ValidationError):
        _make_settings(
            base_env,
            monkeypatch,
            REDIS_REALTIME_URL="http://redis-realtime:6379/0",
        )

    s_dedicated = _make_settings(
        base_env,
        monkeypatch,
        REDIS_REALTIME_URL="redis://:rt-secret-pw@redis-realtime:6381/1",
    )
    secrets = s_dedicated.secret_values()
    assert "rt-secret-pw" in secrets
    assert "redis://:rt-secret-pw@redis-realtime:6381/1" in secrets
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
    assert q2.pop_left().msg_type == "stage.updated"
    assert q2.pop_left().payload["rev"] == 2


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
