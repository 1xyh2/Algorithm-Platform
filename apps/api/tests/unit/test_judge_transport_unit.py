from __future__ import annotations

import datetime as dt
import json
import threading
import time
from typing import Any

import pytest
from redis.exceptions import ResponseError

from app.core.config import Settings
from app.modules.judge_transport import (
    CALLER_ID_PLATFORM,
    CONTENT_TYPE_JSON,
    JOBS_STREAM_MAXLEN,
    SCHEMA_VERSION_V1,
    STREAM_JOBS_HIGH,
    STREAM_RESULTS_DEFAULT,
    ContractParseError,
    JudgeResultConsumer,
    JudgeResultEvent,
    ResultDispatcher,
    build_custom_run_job_envelope,
    enqueue_judge_job,
    generate_job_id,
    infer_job_type,
    parse_result_event,
)
from app.worker import WorkerRuntime


def test_job_id_prefix_generation_and_inference() -> None:
    cr_id = generate_job_id("custom_run")
    sub_id = generate_job_id("submission")
    br_id = generate_job_id("batch_run")

    assert cr_id.startswith("cr_")
    assert sub_id.startswith("sub_")
    assert br_id.startswith("br_")
    assert infer_job_type(cr_id) == "custom_run"
    assert infer_job_type(sub_id) == "submission"
    assert infer_job_type(br_id) == "batch_run"
    assert infer_job_type("unknown-job-123") is None


def test_build_custom_run_job_envelope_matches_spec1_contract() -> None:
    created = dt.datetime(2026, 12, 3, 12, 30, 0, tzinfo=dt.timezone.utc)
    env = build_custom_run_job_envelope(
        job_id="cr_abc123",
        language="cpp20",
        source_code="int main() { return 0; }\n",
        stdin="1 2\n",
        time_limit_ms=2000,
        memory_limit_kb=262144,
        created_at=created,
    )

    assert env == {
        "schema_version": SCHEMA_VERSION_V1,
        "content_type": CONTENT_TYPE_JSON,
        "job_id": "cr_abc123",
        "caller_id": CALLER_ID_PLATFORM,
        "job_type": "custom_run",
        "priority": "high",
        "reply_to": STREAM_RESULTS_DEFAULT,
        "created_at": "2026-12-03T12:30:00Z",
        "payload": {
            "language": "cpp20",
            "source_code": "int main() { return 0; }\n",
            "time_limit_ms": 2000,
            "memory_limit_kb": 262144,
            "stdin": "1 2\n",
        },
    }


def test_parse_result_event_parses_custom_run_and_system_error_shapes() -> None:
    ok_raw = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "cr_1",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
            "compile": {"ok": True, "message": "", "time_ms": 140},
            "summary": {"time_ms": 12, "memory_kb": 3400},
            "exit_code": 0,
            "stdout": "5\n",
            "stdout_truncated": False,
            "stderr": "",
            "stderr_truncated": False,
        }
    )
    ev = parse_result_event(ok_raw)
    assert ev.job_id == "cr_1"
    assert ev.is_final is True
    assert ev.verdict == "AC"
    assert ev.compile is not None and ev.compile.ok is True and ev.compile.time_ms == 140
    assert ev.summary is not None and ev.summary.time_ms == 12 and ev.summary.memory_kb == 3400
    assert ev.exit_code == 0
    assert ev.stdout == "5\n"
    assert ev.stdout_truncated is False
    assert ev.stderr == ""
    assert ev.stderr_truncated is False

    se_raw = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "cr_2",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "SE",
            "error": "sandbox internal error",
        }
    )
    se_ev = parse_result_event(se_raw)
    assert se_ev.verdict == "SE"
    assert se_ev.error == "sandbox internal error"
    assert se_ev.compile is None
    assert se_ev.summary is None
    assert se_ev.stdout is None
    assert se_ev.exit_code is None

    with pytest.raises(ContractParseError):
        parse_result_event("{not-json")
    with pytest.raises(ContractParseError):
        parse_result_event(json.dumps({"schema_version": "2.0", "job_id": "cr_1", "event_type": "finished"}))
    with pytest.raises(ContractParseError):
        parse_result_event(json.dumps({"schema_version": "1.0", "event_type": "finished"}))


class _FakeMqRedis:
    def __init__(self) -> None:
        self.xadd_calls: list[dict[str, Any]] = []
        self.xgroup_calls: list[dict[str, Any]] = []
        self.xack_calls: list[tuple[str, str, str]] = []
        self.busygroup_on_create = False
        self.read_batches: list[Any] = []
        self.autoclaim_batches: list[Any] = []
        self.autoclaim_start_ids: list[str] = []

    def xadd(
        self,
        name: str,
        fields: dict[str, Any],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        self.xadd_calls.append(
            {"name": name, "fields": fields, "maxlen": maxlen, "approximate": approximate}
        )
        return "1700000000000-0"

    def xgroup_create(
        self,
        name: str,
        groupname: str,
        id: str = "0",
        mkstream: bool = False,
    ) -> bool:
        self.xgroup_calls.append(
            {"name": name, "groupname": groupname, "id": id, "mkstream": mkstream}
        )
        if self.busygroup_on_create:
            raise ResponseError("BUSYGROUP Consumer Group name already exists")
        return True

    def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ) -> Any:
        _ = (groupname, consumername, streams, count, block)
        if self.read_batches:
            return self.read_batches.pop(0)
        return []

    def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str = "0-0",
        count: int | None = None,
    ) -> Any:
        _ = (name, groupname, consumername, min_idle_time, count)
        self.autoclaim_start_ids.append(start_id)
        if self.autoclaim_batches:
            return self.autoclaim_batches.pop(0)
        return ["0-0", [], []]

    def xack(self, name: str, groupname: str, *ids: str) -> int:
        for msg_id in ids:
            self.xack_calls.append((name, groupname, msg_id))
        return len(ids)


def test_enqueue_judge_job_writes_payload_field_with_approx_maxlen() -> None:
    fake = _FakeMqRedis()
    env = build_custom_run_job_envelope(
        job_id="cr_1",
        language="python3",
        source_code="print(1)\n",
        stdin="",
        time_limit_ms=2000,
        memory_limit_kb=262144,
    )
    msg_id = enqueue_judge_job(fake, STREAM_JOBS_HIGH, env)  # type: ignore[arg-type]
    assert msg_id == "1700000000000-0"
    assert len(fake.xadd_calls) == 1
    call = fake.xadd_calls[0]
    assert call["name"] == STREAM_JOBS_HIGH
    assert call["maxlen"] == JOBS_STREAM_MAXLEN
    assert call["approximate"] is True
    assert json.loads(call["fields"]["payload"]) == env


def test_consumer_group_busygroup_idempotent_and_xack_only_after_handler_succeeds() -> None:
    fake = _FakeMqRedis()
    fake.busygroup_on_create = True

    received: list[JudgeResultEvent] = []
    fail_once = {"flag": True}

    def handle_custom_run(ev: JudgeResultEvent) -> None:
        if ev.job_id == "cr_fail" and fail_once["flag"]:
            fail_once["flag"] = False
            raise RuntimeError("transient redis-cache failure")
        received.append(ev)

    dispatcher = ResultDispatcher()
    dispatcher.register("custom_run", handle_custom_run)

    ev_ok = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "cr_ok",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
        }
    )
    ev_fail = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "cr_fail",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
        }
    )

    fake.autoclaim_batches = [
        ["0-0", [("1-0", {"payload": ev_ok})], []],
        ["0-0", [("2-0", {"payload": ev_fail})], []],
    ]
    fake.read_batches = [
        [(STREAM_RESULTS_DEFAULT, [("2-0", {"payload": ev_fail}), ("3-0", {"payload": "not-json"})])],
        [],
    ]

    consumer = JudgeResultConsumer(
        redis_mq=fake,  # type: ignore[arg-type]
        stream=STREAM_RESULTS_DEFAULT,
        group="api-worker",
        dispatcher=dispatcher,
        autoclaim_interval_seconds=0.0,
    )
    consumer.ensure_group()
    assert len(fake.xgroup_calls) == 1

    consumer.poll_once()
    assert [ev.job_id for ev in received] == ["cr_ok"]
    assert fake.xack_calls == [
        (STREAM_RESULTS_DEFAULT, "api-worker", "1-0"),
        (STREAM_RESULTS_DEFAULT, "api-worker", "3-0"),
    ]

    consumer.poll_once()
    assert [ev.job_id for ev in received] == ["cr_ok", "cr_fail"]
    assert (STREAM_RESULTS_DEFAULT, "api-worker", "2-0") in fake.xack_calls


def test_xautoclaim_advances_past_empty_pages_and_respects_max_pages_bound() -> None:
    fake = _FakeMqRedis()
    received: list[str] = []
    dispatcher = ResultDispatcher()
    dispatcher.register("custom_run", lambda ev: received.append(ev.job_id))

    ev_page3 = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "cr_page3",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
        }
    )
    fake.autoclaim_batches = [
        ["10-0", [], []],
        ["20-0", [], []],
        ["0-0", [("21-0", {"payload": ev_page3})], []],
    ]
    consumer = JudgeResultConsumer(
        redis_mq=fake,  # type: ignore[arg-type]
        stream=STREAM_RESULTS_DEFAULT,
        group="api-worker",
        dispatcher=dispatcher,
        autoclaim_interval_seconds=0.0,
        autoclaim_max_pages=10,
    )
    recovered = consumer.recover_idle_pending()
    assert recovered == 1
    assert received == ["cr_page3"]
    assert fake.autoclaim_start_ids == ["0-0", "10-0", "20-0"]
    assert fake.xack_calls == [(STREAM_RESULTS_DEFAULT, "api-worker", "21-0")]

    bounded_fake = _FakeMqRedis()
    bounded_fake.autoclaim_batches = [
        ["1-0", [], []],
        ["2-0", [], []],
        ["3-0", [], []],
    ]
    bounded_consumer = JudgeResultConsumer(
        redis_mq=bounded_fake,  # type: ignore[arg-type]
        stream=STREAM_RESULTS_DEFAULT,
        group="api-worker",
        dispatcher=dispatcher,
        autoclaim_max_pages=2,
    )
    assert bounded_consumer.recover_idle_pending() == 0
    assert bounded_fake.autoclaim_start_ids == ["0-0", "1-0"]


def test_unregistered_job_type_leaves_entry_pending_while_corrupt_entries_are_xacked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = _FakeMqRedis()
    dispatcher = ResultDispatcher()
    dispatcher.register("custom_run", lambda _ev: None)

    ev_submission = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "sub_future_42",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
        }
    )
    ev_unknown_prefix = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "future_prefix_7",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
        }
    )
    fake.read_batches = [
        [
            (
                STREAM_RESULTS_DEFAULT,
                [
                    ("10-0", {"payload": ev_submission}),
                    ("11-0", {"payload": ev_unknown_prefix}),
                    ("12-0", {"wrong_field": "x"}),
                    ("13-0", {"payload": "{corrupt"}),
                ],
            )
        ]
    ]

    consumer = JudgeResultConsumer(
        redis_mq=fake,  # type: ignore[arg-type]
        stream=STREAM_RESULTS_DEFAULT,
        group="api-worker",
        dispatcher=dispatcher,
        autoclaim_interval_seconds=9999.0,
    )
    consumer._last_autoclaim_at = time.monotonic()

    with caplog.at_level("WARNING"):
        processed = consumer.poll_once()

    assert processed == 2
    assert fake.xack_calls == [
        (STREAM_RESULTS_DEFAULT, "api-worker", "12-0"),
        (STREAM_RESULTS_DEFAULT, "api-worker", "13-0"),
    ]
    assert any("no judge result handler registered for job_type" in r.message for r in caplog.records)
    assert any("unrecognized judge result job_id prefix" in r.message for r in caplog.records)


def test_worker_runtime_readiness_turns_503_when_consumer_heartbeat_stale_or_dead(
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.worker as worker_mod

    monkeypatch.setattr(worker_mod, "check_mysql", lambda _e: None)
    monkeypatch.setattr(worker_mod, "check_redis", lambda _c: None)

    short_settings = sample_settings.model_copy(
        update={"api_worker_heartbeat_max_age_seconds": 1.0}
    )
    runtime = WorkerRuntime(settings=short_settings, tasks=[])
    try:
        runtime._record_heartbeat()
        code, body = runtime.evaluate_ready()
        assert code == 503
        assert body["dependencies"]["judge_result_consumer"]["status"] == "error"

        runtime._record_consumer_heartbeat()
        code, body = runtime.evaluate_ready()
        assert code == 200
        assert body["dependencies"]["judge_result_consumer"]["status"] == "ok"

        runtime._last_consumer_heartbeat = time.monotonic() - 5.0
        code, body = runtime.evaluate_ready()
        assert code == 503
        assert body["dependencies"]["judge_result_consumer"]["status"] == "error"
        assert "stale" in body["dependencies"]["judge_result_consumer"]["error"]

        runtime._record_consumer_heartbeat()
        dead_thread = threading.Thread(target=lambda: None)
        dead_thread.start()
        dead_thread.join()
        runtime._consumer_thread = dead_thread
        code, body = runtime.evaluate_ready()
        assert code == 503
        assert body["dependencies"]["judge_result_consumer"]["status"] == "error"
        assert "not alive" in body["dependencies"]["judge_result_consumer"]["error"]
    finally:
        runtime._shutdown()


def test_xautoclaim_persists_cursor_across_max_pages_ticks() -> None:
    from app.modules.judge_transport.consumer import JudgeResultConsumer, ResultDispatcher

    seen_cursors: list[str] = []
    handled_jobs: list[str] = []

    class _FakeRedis:
        def xautoclaim(self, *, start_id, **kwargs):
            seen_cursors.append(start_id)
            if start_id == "0-0":
                return ("1000-0", [])
            if start_id == "1000-0":
                return ("2000-0", [])
            return (
                "0-0",
                [
                    (
                        "2001-0",
                        {
                            "payload": json.dumps(
                                {
                                    "schema_version": "1.0",
                                    "job_id": "cr_late_tail",
                                    "event_type": "finished",
                                    "is_final": True,
                                    "status": "OK",
                                }
                            )
                        },
                    )
                ],
            )

        def xack(self, *args):
            return 1

    dispatcher = ResultDispatcher()
    dispatcher.register("custom_run", lambda ev: handled_jobs.append(ev.job_id))
    consumer = JudgeResultConsumer(
        redis_mq=_FakeRedis(),  # type: ignore[arg-type]
        stream="judge:results:algorithm-platform",
        group="api-worker",
        dispatcher=dispatcher,
        autoclaim_max_pages=2,
    )
    assert consumer.recover_idle_pending() == 0
    assert seen_cursors == ["0-0", "1000-0"]
    assert consumer.recover_idle_pending() == 1
    assert seen_cursors == ["0-0", "1000-0", "2000-0"]
    assert handled_jobs == ["cr_late_tail"]
    # Next tick starts fresh from 0-0
    assert consumer.recover_idle_pending() == 0
    assert seen_cursors[-1] == "1000-0"
