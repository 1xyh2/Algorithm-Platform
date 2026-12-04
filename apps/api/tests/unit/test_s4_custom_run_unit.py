from __future__ import annotations

import asyncio
import json
from typing import Any, cast

import anyio
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.config import Settings
from app.main import create_app
from app.modules.auth.errors import ApiError
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.custom_runs.domain import (
    DEFAULT_UNBOUND_MEMORY_LIMIT_KB,
    DEFAULT_UNBOUND_TIME_LIMIT_MS,
    MAX_BOUND_MEMORY_LIMIT_KB,
    MAX_BOUND_TIME_LIMIT_MS,
    TERMINAL_STATUSES,
    CustomRunRecord,
    CustomRunValidationError,
    format_sse_event,
    is_valid_job_id,
    map_judge_verdict_to_custom_run_status,
    normalize_custom_run_language,
    resolve_custom_run_limits,
    validate_custom_run_payload_sizes,
)
from app.modules.custom_runs.result_handler import apply_custom_run_result
from app.modules.custom_runs.schemas import CustomRunCreateRequest
from app.modules.custom_runs.service import create_custom_run
from app.modules.custom_runs.store import (
    custom_run_events_channel,
    custom_run_inflight_key,
    custom_run_key,
    save_custom_run_record,
)
from app.modules.judge_transport import (
    MAX_CUSTOM_RUN_STDIN_BYTES,
    MAX_SOURCE_CODE_BYTES,
    CompileResultData,
    JobSummaryData,
    JudgeResultEvent,
)


def _student_ctx(user_id: int = 10, org_id: int = 1) -> AuthContext:
    return AuthContext(
        actor_user=ActorUser(
            id=user_id,
            org_id=org_id,
            org_name="Alpha",
            username=f"student_{user_id}",
            display_name=f"Student {user_id}",
            role=Role.STUDENT,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        ),
        effective_org_id=org_id,
        is_acting_org=False,
        session_id="sess-test",
        acting_org=None,
    )


def test_language_and_size_validation_enforces_exact_utf8_limits() -> None:
    for lang in ("cpp17", "cpp20", "go", "java21", "python3"):
        assert normalize_custom_run_language(lang) == lang
    assert normalize_custom_run_language("  CPP20 ") == "cpp20"

    with pytest.raises(CustomRunValidationError) as exc_lang:
        normalize_custom_run_language("rust")
    assert exc_lang.value.status_code == 422
    assert exc_lang.value.code == "UNSUPPORTED_LANGUAGE"

    validate_custom_run_payload_sizes("a" * MAX_SOURCE_CODE_BYTES, "b" * MAX_CUSTOM_RUN_STDIN_BYTES)

    oversized_utf8_source = "中" * (MAX_SOURCE_CODE_BYTES // 3 + 1)
    assert len(oversized_utf8_source) < MAX_SOURCE_CODE_BYTES
    with pytest.raises(CustomRunValidationError) as exc_src:
        validate_custom_run_payload_sizes(oversized_utf8_source, "")
    assert exc_src.value.status_code == 413
    assert exc_src.value.code == "SOURCE_CODE_TOO_LARGE"
    assert "中" not in exc_src.value.detail

    with pytest.raises(CustomRunValidationError) as exc_stdin:
        validate_custom_run_payload_sizes("print(1)", "x" * (MAX_CUSTOM_RUN_STDIN_BYTES + 1))
    assert exc_stdin.value.status_code == 413
    assert exc_stdin.value.code == "STDIN_TOO_LARGE"


def test_resolve_custom_run_limits_unbound_defaults_and_bound_caps() -> None:
    unbound = resolve_custom_run_limits(language="python3")
    assert unbound.time_limit_ms == DEFAULT_UNBOUND_TIME_LIMIT_MS
    assert unbound.memory_limit_kb == DEFAULT_UNBOUND_MEMORY_LIMIT_KB

    bound_py = resolve_custom_run_limits(
        language="python3",
        problem_time_limit_ms=1000,
        problem_memory_limit_kb=262_144,
    )
    assert bound_py.time_limit_ms == 3000
    assert bound_py.memory_limit_kb == 393_216

    capped = resolve_custom_run_limits(
        language="python3",
        problem_time_limit_ms=3000,
        problem_memory_limit_kb=524_288,
    )
    assert capped.time_limit_ms == MAX_BOUND_TIME_LIMIT_MS
    assert capped.memory_limit_kb == MAX_BOUND_MEMORY_LIMIT_KB

    strict = resolve_custom_run_limits(
        language="python3",
        problem_time_limit_ms=1000,
        problem_memory_limit_kb=131_072,
        strict_limits=True,
    )
    assert strict.time_limit_ms == 1000
    assert strict.memory_limit_kb == 131_072

    overridden = resolve_custom_run_limits(
        language="java21",
        problem_time_limit_ms=1000,
        problem_memory_limit_kb=262_144,
        language_limit_overrides={"java21": {"time_limit_ms": 8000, "memory_limit_kb": 1_000_000}},
    )
    assert overridden.time_limit_ms == MAX_BOUND_TIME_LIMIT_MS
    assert overridden.memory_limit_kb == MAX_BOUND_MEMORY_LIMIT_KB


def test_verdict_mapping_and_job_id_validation() -> None:
    assert map_judge_verdict_to_custom_run_status("AC") == "OK"
    assert map_judge_verdict_to_custom_run_status("CE") == "CE"
    assert map_judge_verdict_to_custom_run_status("TLE") == "TLE"
    assert map_judge_verdict_to_custom_run_status("MLE") == "MLE"
    assert map_judge_verdict_to_custom_run_status("RE") == "RE"
    assert map_judge_verdict_to_custom_run_status("OLE") == "OLE"
    assert map_judge_verdict_to_custom_run_status("SE") == "SE"
    assert map_judge_verdict_to_custom_run_status(None) == "SE"
    assert map_judge_verdict_to_custom_run_status("UNKNOWN") == "SE"

    assert is_valid_job_id("cr_0123456789abcdef") is True
    assert is_valid_job_id("../evil") is False
    assert is_valid_job_id("") is False


class _FakeOrgDb:
    def __init__(self, status: str = "active", max_concurrent_submissions: int | None = 30) -> None:
        from app.models.org_user import Organization

        self._org = Organization(
            id=1,
            name="Alpha",
            slug="alpha",
            timezone="Asia/Shanghai",
            status=status,
            max_concurrent_submissions=max_concurrent_submissions,
        )

    def get(self, model: Any, pk: Any) -> Any:
        from app.models.org_user import Organization

        if model is Organization and pk == self._org.id:
            return self._org
        return None


class _InMemoryCacheRedis:
    def __init__(self) -> None:
        self.kv: dict[str, tuple[str, int | None]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.published: list[tuple[str, str]] = []
        self.rollback_calls: int = 0

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = (value, ex)
        return True

    def get(self, key: str) -> str | None:
        item = self.kv.get(key)
        return item[0] if item is not None else None

    def delete(self, key: str) -> int:
        removed = 1 if self.kv.pop(key, None) is not None else 0
        if self.zsets.pop(key, None) is not None:
            removed = 1
        return removed

    def zcount(self, key: str, min_score: str | float, _max_score: str | float) -> int:
        members = self.zsets.get(key, {})
        exclusive = isinstance(min_score, str) and min_score.startswith("(")
        threshold = float(min_score[1:] if exclusive else min_score)
        if exclusive:
            return sum(1 for score in members.values() if score > threshold)
        return sum(1 for score in members.values() if score >= threshold)

    def publish(self, channel: str, payload: str) -> int:
        self.published.append((channel, payload))
        return 1

    def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        if "zset_key" in script and "ZADD" in script:
            zset_key, job_key = str(args[0]), str(args[1])
            limit, org_id = int(args[2]), str(args[3])
            now_ms, expire_at_ms = float(args[4]), float(args[5])
            key_ttl, job_id = int(args[6]), str(args[7])
            bucket = self.zsets.setdefault(zset_key, {})
            for mid in [k for k, score in bucket.items() if score <= now_ms]:
                del bucket[mid]
            if job_id in bucket:
                bucket[job_id] = expire_at_ms
                self.kv[job_key] = (org_id, key_ttl)
                return [1, len(bucket)]
            cur = len(bucket)
            if limit >= 0 and cur >= limit:
                if cur == 0:
                    self.zsets.pop(zset_key, None)
                return [0, cur]
            bucket[job_id] = expire_at_ms
            self.kv[job_key] = (org_id, key_ttl)
            return [1, cur + 1]
        if "zset_key" in script and "ZREM" in script:
            zset_key, job_key = str(args[0]), str(args[1])
            now_ms, job_id = float(args[2]), str(args[3])
            bucket = self.zsets.setdefault(zset_key, {})
            for mid in [k for k, score in bucket.items() if score <= now_ms]:
                del bucket[mid]
            removed = 1 if bucket.pop(job_id, None) is not None else 0
            self.kv.pop(job_key, None)
            if not bucket:
                self.zsets.pop(zset_key, None)
                return [removed, 0]
            return [removed, len(bucket)]
        if "ZREMRANGEBYSCORE" in script:
            inflight_key = str(args[0])
            job_id = str(args[2])
            if inflight_key in self.kv:
                return [0, "inflight", 45]
            self.kv[inflight_key] = (job_id, int(args[3]))
            return [1, "ok", 0]
        if "ZREM" in script:
            self.rollback_calls += 1
            inflight_key, _rate_key, record_key = str(args[0]), str(args[1]), str(args[2])
            job_id = str(args[3])
            if self.get(inflight_key) == job_id:
                self.kv.pop(inflight_key, None)
            self.kv.pop(record_key, None)
            return 1
        if "cjson.decode" in script:
            record_key = str(args[0])
            raw = self.get(record_key)
            if raw is None:
                return 0
            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                return 0
            if not isinstance(decoded, dict):
                return 0
            if "expected_status" in script:
                expected_status, payload, ttl = str(args[1]), str(args[2]), int(args[3])
                if decoded.get("status") != expected_status:
                    return 0
                self.kv[record_key] = (payload, ttl)
                return 1
            payload, ttl = str(args[1]), int(args[2])
            if decoded.get("status") in TERMINAL_STATUSES:
                return 0
            self.kv[record_key] = (payload, ttl)
            return 1
        inflight_key = str(args[0])
        job_id = str(args[1])
        if self.get(inflight_key) == job_id:
            self.kv.pop(inflight_key, None)
            return 1
        return 0


def test_apply_custom_run_result_preserves_owner_releases_matching_lock_only_and_is_idempotent() -> None:
    cache = _InMemoryCacheRedis()
    rec = CustomRunRecord(
        job_id="cr_job1",
        user_id=77,
        org_id=3,
        problem_id=12,
        language="cpp20",
        status="queued",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at="2026-12-03T12:00:00.000000Z",
    )
    save_custom_run_record(cache, rec, ttl_seconds=1800)  # type: ignore[arg-type]
    cache.set(custom_run_inflight_key(77), "cr_newer_job", ex=45)

    ev = JudgeResultEvent(
        schema_version="1.0",
        job_id="cr_job1",
        seq=1,
        event_type="finished",
        is_final=True,
        verdict="AC",
        error=None,
        compile=CompileResultData(ok=True, message="", time_ms=90),
        summary=JobSummaryData(time_ms=14, memory_kb=3200),
        exit_code=0,
        stdout="42\n",
        stdout_truncated=False,
        stderr="",
        stderr_truncated=False,
        raw={},
    )
    updated = apply_custom_run_result(cache, ev, result_ttl_seconds=1800)  # type: ignore[arg-type]
    assert updated is not None
    assert updated.status == "OK"
    assert updated.user_id == 77
    assert updated.org_id == 3
    assert updated.problem_id == 12
    assert updated.stdout == "42\n"
    assert updated.time_ms == 14
    assert updated.memory_kb == 3200
    assert cache.kv[custom_run_key("cr_job1")][1] == 1800
    assert cache.get(custom_run_inflight_key(77)) == "cr_newer_job"
    assert len(cache.published) == 1
    assert cache.published[0][0] == custom_run_events_channel("cr_job1")
    pub_payload = json.loads(cache.published[0][1])
    assert pub_payload["status"] == "OK"
    assert "user_id" not in pub_payload

    stale_ev = JudgeResultEvent(
        schema_version="1.0",
        job_id="cr_job1",
        seq=2,
        event_type="finished",
        is_final=True,
        verdict="SE",
        error="late retry error",
        compile=None,
        summary=None,
        exit_code=None,
        stdout=None,
        stdout_truncated=False,
        stderr=None,
        stderr_truncated=False,
        raw={},
    )
    again = apply_custom_run_result(cache, stale_ev, result_ttl_seconds=1800)  # type: ignore[arg-type]
    assert again is not None
    assert again.status == "OK"
    assert again.stdout == "42\n"
    assert len(cache.published) == 1

    late_running = JudgeResultEvent(
        schema_version="1.0",
        job_id="cr_job1",
        seq=0,
        event_type="running",
        is_final=False,
        verdict=None,
        error=None,
        compile=None,
        summary=None,
        exit_code=None,
        stdout=None,
        stdout_truncated=False,
        stderr=None,
        stderr_truncated=False,
        raw={},
    )
    still_ok = apply_custom_run_result(cache, late_running, result_ttl_seconds=1800)  # type: ignore[arg-type]
    assert still_ok is not None
    assert still_ok.status == "OK"
    assert len(cache.published) == 1


def test_create_custom_run_reads_problem_orm_limit_overrides_and_caps(
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.modules.custom_runs.service as cr_service
    from app.models.problem import Problem

    cache = _InMemoryCacheRedis()
    enqueued: list[dict[str, Any]] = []

    class _RecordingMq:
        def xadd(self, _stream: str, fields: dict[str, Any], **_kwargs: Any) -> str:
            enqueued.append(json.loads(fields["payload"]))
            return "1-0"

    problem = Problem(
        id=9,
        problem_code="P1009",
        visibility="platform_public",
        status="published",
        created_by=1,
        time_limit_ms=1000,
        memory_limit_kb=262_144,
        strict_limits=False,
        language_limit_overrides_json={"python3": {"time_limit_ms": 9000, "memory_limit_kb": 900_000}},
    )
    monkeypatch.setattr(cr_service, "get_visible_problem_or_404", lambda _db, _ctx, _ref: problem)

    resp = create_custom_run(
        cast(Any, _FakeOrgDb()),
        _student_ctx(user_id=55, org_id=1),
        CustomRunCreateRequest(
            language="python3",
            source_code="print(1)\n",
            stdin="42\n",
            problem_id=9,
        ),
        redis_cache=cache,  # type: ignore[arg-type]
        redis_mq=_RecordingMq(),  # type: ignore[arg-type]
        settings=sample_settings,
    )
    assert resp.time_limit_ms == MAX_BOUND_TIME_LIMIT_MS
    assert resp.memory_limit_kb == MAX_BOUND_MEMORY_LIMIT_KB
    assert len(enqueued) == 1
    assert enqueued[0]["payload"]["time_limit_ms"] == MAX_BOUND_TIME_LIMIT_MS
    assert enqueued[0]["payload"]["memory_limit_kb"] == MAX_BOUND_MEMORY_LIMIT_KB


def test_create_custom_run_rolls_back_lock_when_mq_xadd_fails(sample_settings: Settings) -> None:
    cache = _InMemoryCacheRedis()

    class _BrokenMq:
        def xadd(self, *_args: Any, **_kwargs: Any) -> str:
            raise ConnectionError("redis-mq unreachable")

    with pytest.raises(ConnectionError):
        create_custom_run(
            cast(Any, _FakeOrgDb()),
            _student_ctx(user_id=55, org_id=1),
            CustomRunCreateRequest(
                language="python3",
                source_code="print(1)\n",
                stdin="",
            ),
            redis_cache=cache,  # type: ignore[arg-type]
            redis_mq=_BrokenMq(),  # type: ignore[arg-type]
            settings=sample_settings,
        )

    assert cache.rollback_calls == 1
    assert cache.get(custom_run_inflight_key(55)) is None
    assert cache.get("org:judge:inflight:1") is None


def test_sse_cached_terminal_event_streams_immediately_with_unbuffered_headers(
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.modules.custom_runs.router as cr_router

    app = create_app(sample_settings)
    cache = _InMemoryCacheRedis()
    terminal = CustomRunRecord(
        job_id="cr_done123",
        user_id=10,
        org_id=1,
        problem_id=None,
        language="python3",
        status="OK",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at="2026-12-03T12:00:00.000000Z",
        finished_at="2026-12-03T12:00:01.000000Z",
        stdout="hello\n",
        time_ms=8,
        memory_kb=4096,
        exit_code=0,
    )
    save_custom_run_record(cache, terminal, ttl_seconds=1800)  # type: ignore[arg-type]
    app.state.redis_clients = type("Clients", (), {"cache": cache, "mq": object()})()
    app.state.session_factory = lambda: None

    monkeypatch.setattr(
        cr_router,
        "_resolve_sse_auth_and_owner",
        lambda _req, jid: (_student_ctx(10, 1), terminal) if jid == "cr_done123" else (_ for _ in ()).throw(ApiError(404, "CUSTOM_RUN_NOT_FOUND", "Custom run not found")),
    )

    client = TestClient(app)
    resp = client.get("/api/v1/custom-runs/cr_done123/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache, no-store"
    assert resp.headers["x-accel-buffering"] == "no"
    assert resp.text == format_sse_event("result", terminal.to_public_dict())


def test_sse_subscribes_before_rechecking_cache_and_handles_live_completion(
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.modules.custom_runs.router as cr_router

    app = create_app(sample_settings)
    queued = CustomRunRecord(
        job_id="cr_live1",
        user_id=10,
        org_id=1,
        problem_id=None,
        language="cpp20",
        status="queued",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at="2026-12-03T12:00:00.000000Z",
    )
    finished = CustomRunRecord(
        job_id="cr_live1",
        user_id=10,
        org_id=1,
        problem_id=None,
        language="cpp20",
        status="OK",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at="2026-12-03T12:00:00.000000Z",
        finished_at="2026-12-03T12:00:01.000000Z",
        stdout="9\n",
        time_ms=5,
        memory_kb=2048,
        exit_code=0,
    )

    events_order: list[str] = []
    pubsub_init_ignore_flags: list[bool] = []

    class _FakePubSub:
        def __init__(self) -> None:
            self._get_calls = 0

        async def subscribe(self, channel: str) -> None:
            events_order.append(f"subscribe:{channel}")

        async def get_message(
            self,
            ignore_subscribe_messages: bool = False,
            timeout: float = 0.0,
        ) -> dict[str, Any] | None:
            _ = timeout
            self._get_calls += 1
            events_order.append(f"get_message:ignore={ignore_subscribe_messages}")
            if self._get_calls == 1:
                assert ignore_subscribe_messages is False
                return None
            if self._get_calls == 2:
                assert ignore_subscribe_messages is False
                return {
                    "type": "subscribe",
                    "channel": custom_run_events_channel("cr_live1"),
                    "data": 1,
                }
            assert ignore_subscribe_messages is True
            return {
                "type": "message",
                "channel": custom_run_events_channel("cr_live1"),
                "data": json.dumps(finished.to_public_dict()),
            }

        async def unsubscribe(self, channel: str) -> None:
            events_order.append(f"unsubscribe:{channel}")

        async def aclose(self) -> None:
            events_order.append("aclose")

    class _FakeAsyncCache:
        def pubsub(self, ignore_subscribe_messages: bool = False) -> _FakePubSub:
            pubsub_init_ignore_flags.append(ignore_subscribe_messages)
            return _FakePubSub()

        async def get(self, key: str) -> str | None:
            events_order.append(f"get:{key}")
            return queued.to_json()

    app.state.async_redis_cache = _FakeAsyncCache()
    app.state.redis_clients = type("Clients", (), {"cache": _InMemoryCacheRedis(), "mq": object()})()
    app.state.session_factory = lambda: None

    monkeypatch.setattr(
        cr_router,
        "_resolve_sse_auth_and_owner",
        lambda _req, _jid: (_student_ctx(10, 1), queued),
    )

    client = TestClient(app)
    resp = client.get("/api/v1/custom-runs/cr_live1/events")
    assert resp.status_code == 200
    assert pubsub_init_ignore_flags == [False]
    assert events_order[:5] == [
        f"subscribe:{custom_run_events_channel('cr_live1')}",
        "get_message:ignore=False",
        "get_message:ignore=False",
        f"get:{custom_run_key('cr_live1')}",
        "get_message:ignore=True",
    ]
    assert f"unsubscribe:{custom_run_events_channel('cr_live1')}" in events_order
    assert "aclose" in events_order
    expected_body = format_sse_event("status", queued.to_public_dict()) + format_sse_event(
        "result", finished.to_public_dict()
    )
    assert resp.text == expected_body


def test_sse_shielded_cleanup_completes_under_anyio_cancel_scope(
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.modules.custom_runs.router as cr_router

    app = create_app(sample_settings)
    queued = CustomRunRecord(
        job_id="cr_cancel1",
        user_id=10,
        org_id=1,
        problem_id=None,
        language="python3",
        status="queued",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at="2026-12-03T12:00:00.000000Z",
    )
    cleanup_events: list[str] = []
    waiting_in_poll = asyncio.Event()

    class _BlockingPubSub:
        def __init__(self) -> None:
            self._acked = False

        async def subscribe(self, channel: str) -> None:
            _ = channel

        async def get_message(
            self,
            ignore_subscribe_messages: bool = False,
            timeout: float = 0.0,
        ) -> dict[str, Any] | None:
            _ = timeout
            if not self._acked:
                assert ignore_subscribe_messages is False
                self._acked = True
                return {
                    "type": "subscribe",
                    "channel": custom_run_events_channel("cr_cancel1"),
                    "data": 1,
                }
            waiting_in_poll.set()
            await asyncio.sleep(30.0)
            return None

        async def unsubscribe(self, channel: str) -> None:
            await asyncio.sleep(0.02)
            cleanup_events.append(f"unsubscribe:{channel}")

        async def aclose(self) -> None:
            await asyncio.sleep(0.02)
            cleanup_events.append("aclose")

    class _FakeAsyncCache:
        def pubsub(self, ignore_subscribe_messages: bool = False) -> _BlockingPubSub:
            assert ignore_subscribe_messages is False
            return _BlockingPubSub()

        async def get(self, _key: str) -> str | None:
            return queued.to_json()

    app.state.async_redis_cache = _FakeAsyncCache()
    app.state.redis_clients = type("Clients", (), {"cache": _InMemoryCacheRedis(), "mq": object()})()
    app.state.session_factory = lambda: None

    monkeypatch.setattr(
        cr_router,
        "_resolve_sse_auth_and_owner",
        lambda _req, _jid: (_student_ctx(10, 1), queued),
    )

    async def _run() -> None:
        disconnect_gate = asyncio.Event()

        async def receive() -> dict[str, Any]:
            await disconnect_gate.wait()
            return {"type": "http.disconnect"}

        sent_chunks: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            sent_chunks.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "path": "/api/v1/custom-runs/cr_cancel1/events",
            "raw_path": b"/api/v1/custom-runs/cr_cancel1/events",
            "query_string": b"",
            "headers": [],
            "app": app,
        }
        request = Request(scope, receive)
        response = await cr_router.stream_custom_run_events("cr_cancel1", request)

        async with anyio.create_task_group() as tg:
            async def _trigger_disconnect() -> None:
                await waiting_in_poll.wait()
                disconnect_gate.set()

            tg.start_soon(_trigger_disconnect)
            await response(scope, receive, send)

        assert any(
            msg.get("type") == "http.response.body" and b"event: status" in msg.get("body", b"")
            for msg in sent_chunks
        )

    asyncio.run(_run())
    assert cleanup_events == [
        f"unsubscribe:{custom_run_events_channel('cr_cancel1')}",
        "aclose",
    ]
