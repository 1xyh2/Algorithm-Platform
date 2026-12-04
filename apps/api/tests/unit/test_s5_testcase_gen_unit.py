from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from redis import Redis
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.db import Base
from app.core.logging import REDACTED, configure_logging
from app.core.redis_clients import RedisClients
from app.models import Organization, Problem, ProblemStatement, TestBundle, TestcaseGenJob, User
from app.modules.auth.audit import AuditEvent
from app.modules.judge_transport import (
    BatchInputItemData,
    CaseResultData,
    CompileResultData,
    JobSummaryData,
    JudgeResultEvent,
    build_batch_run_job_envelope,
    parse_result_event,
)
from app.modules.llm import (
    LLM_HTTP_ERROR,
    LLM_INVALID_RESPONSE,
    LLM_NOT_CONFIGURED,
    LLM_TIMEOUT,
    LlmCompletionResult,
    LlmGatewayError,
    LlmMessage,
    OpenAICompatibleLlmClient,
    extract_code_block,
    extract_json_object,
)
from app.modules.testcase_gen.domain import (
    build_case_plan,
    compare_outputs_standard,
    compute_large_runtime_limit_ms,
    exceeds_large_runtime_margin,
    parse_code_response,
    parse_spj_analysis,
)
from app.modules.testcase_gen.executor import TestcaseGenExecutor
from app.modules.testcase_gen.staging_store import purge_expired_staging_dirs
from app.worker import build_default_result_dispatcher, build_default_worker_tasks


def test_settings_redacts_llm_api_key_in_json_logs(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_key = "sk-canary-llm-secret-unit-test-999888"
    for k, v in base_env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LLM_BASE_URL", "http://llm-mock:18080/v1")
    monkeypatch.setenv("LLM_API_KEY", secret_key)

    settings = Settings()
    assert settings.is_llm_configured() is True
    assert secret_key in settings.secret_values()

    stream = io.StringIO()
    configure_logging(
        service_name="api-worker",
        level="info",
        secrets=settings.secret_values(),
        stream=stream,
    )
    log = logging.getLogger("test.s5.llm.redaction")
    log.error(
        f"upstream failed with Bearer {secret_key}",
        extra={"api_key": secret_key, "note": f"raw={secret_key}"},
    )
    out = stream.getvalue()
    assert secret_key not in out
    parsed = json.loads(out.strip())
    assert parsed["api_key"] == REDACTED
    assert REDACTED in parsed["msg"]
    assert REDACTED in parsed["note"]


def test_build_batch_run_envelope_and_parse_case_results() -> None:
    created = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
    env = build_batch_run_job_envelope(
        job_id="br_unit123",
        language="cpp17",
        source_code="int main() { return 0; }\n",
        inputs=[
            BatchInputItemData(case_id="001", inline="small 1001\n"),
            BatchInputItemData(case_id="002", staging_path="job-1/in/002.in"),
        ],
        time_limit_ms=1000,
        memory_limit_kb=262144,
        output_dir="br_unit123/out",
        stop_on_first_failure=True,
        created_at=created,
    )
    assert env["job_id"] == "br_unit123"
    assert env["job_type"] == "batch_run"
    assert env["priority"] == "low"
    assert env["reply_to"] == "judge:results:algorithm-platform"
    assert env["payload"]["output_dir"] == "br_unit123/out"
    assert env["payload"]["stop_on_first_failure"] is True
    assert env["payload"]["inputs"] == [
        {"case_id": "001", "inline": "small 1001\n"},
        {"case_id": "002", "staging_path": "job-1/in/002.in"},
    ]

    with pytest.raises(ValueError, match="br_"):
        build_batch_run_job_envelope(
            job_id="sub_wrong",
            language="cpp17",
            source_code="int main(){}",
            inputs=[BatchInputItemData(case_id="001", inline="1\n")],
            time_limit_ms=1000,
            memory_limit_kb=65536,
        )

    with pytest.raises(ValueError, match="exactly one"):
        build_batch_run_job_envelope(
            job_id="br_bad",
            language="cpp17",
            source_code="int main(){}",
            inputs=[BatchInputItemData(case_id="001", inline="1\n", staging_path="x/1.in")],
            time_limit_ms=1000,
            memory_limit_kb=65536,
        )

    raw_event = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "br_unit123",
            "seq": 1,
            "event_type": "finished",
            "is_final": True,
            "verdict": "AC",
            "compile": {"ok": True, "message": "", "time_ms": 80},
            "summary": {"time_ms": 25, "memory_kb": 4096},
            "cases": [
                {
                    "case_id": "001",
                    "verdict": "AC",
                    "time_ms": 12,
                    "memory_kb": 3200,
                    "exit_code": 0,
                    "stdout": "42\n",
                    "stdout_truncated": False,
                    "output_path": "br_unit123/out/001.out",
                    "size_bytes": 3,
                    "sha256": "a" * 64,
                    "stderr": "",
                    "stderr_truncated": False,
                }
            ],
        }
    )
    ev = parse_result_event(raw_event)
    assert len(ev.cases) == 1
    case0 = ev.cases[0]
    assert case0.stdout == "42\n"
    assert case0.output_path == "br_unit123/out/001.out"
    assert case0.size_bytes == 3
    assert case0.sha256 == "a" * 64
    assert case0.stderr == ""


def test_llm_gateway_retries_transient_errors_and_supports_async() -> None:
    unconfigured = OpenAICompatibleLlmClient(base_url=None, api_key=None)
    with pytest.raises(LlmGatewayError) as exc_info:
        unconfigured.chat_completion(
            model="deepseek-chat",
            messages=[LlmMessage(role="user", content="hi")],
        )
    assert exc_info.value.code == LLM_NOT_CONFIGURED

    attempts = {"count": 0}
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        seen_auth.append(request.headers.get("authorization", ""))
        assert str(request.url) == "http://mock-llm.local/v1/chat/completions"
        if attempts["count"] == 1:
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": '{"requires_spj": false, "reason": "ok"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    client = OpenAICompatibleLlmClient(
        base_url="http://mock-llm.local/v1",
        api_key="sk-secret-key-xyz",
        timeout_seconds=5.0,
        max_retries=2,
        sync_transport=httpx.MockTransport(handler),
        async_transport=httpx.MockTransport(handler),
    )
    res = client.chat_completion(
        model="deepseek-chat",
        messages=[LlmMessage(role="user", content="check")],
    )
    assert attempts["count"] == 2
    assert seen_auth == ["Bearer sk-secret-key-xyz", "Bearer sk-secret-key-xyz"]
    assert parse_spj_analysis(res.content).requires_spj is False

    async_res = asyncio.run(
        client.achat_completion(
            model="deepseek-chat",
            messages=[LlmMessage(role="user", content="check async")],
        )
    )
    assert async_res.model == "deepseek-chat"

    def bad_auth(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid key sk-secret-key-xyz")

    bad_client = OpenAICompatibleLlmClient(
        base_url="http://mock-llm.local/v1",
        api_key="sk-secret-key-xyz",
        max_retries=2,
        sync_transport=httpx.MockTransport(bad_auth),
    )
    with pytest.raises(LlmGatewayError) as err401:
        bad_client.chat_completion(
            model="deepseek-chat",
            messages=[LlmMessage(role="user", content="test")],
        )
    assert err401.value.code == LLM_HTTP_ERROR
    assert err401.value.status_code == 401
    assert "sk-secret-key-xyz" not in err401.value.message

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeout_client = OpenAICompatibleLlmClient(
        base_url="http://mock-llm.local/v1",
        api_key="sk-secret-key-xyz",
        max_retries=0,
        sync_transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(LlmGatewayError) as err_to:
        timeout_client.chat_completion(
            model="deepseek-chat",
            messages=[LlmMessage(role="user", content="test")],
        )
    assert err_to.value.code == LLM_TIMEOUT


def test_llm_parsing_and_domain_invariants() -> None:
    assert extract_json_object('Here is the JSON:\n```json\n{"requires_spj": true, "reason": "any order"}\n```') == {
        "requires_spj": True,
        "reason": "any order",
    }
    lang, code = extract_code_block("```cpp\nint main() { return 0; }\n```", preferred_langs=("cpp",))
    assert lang == "cpp"
    assert "return 0;" in code

    artifact = parse_code_response('{"language": "python3", "code": "print(1)"}')
    assert artifact.language == "python3"
    assert artifact.source_code == "print(1)\n"

    with pytest.raises(LlmGatewayError) as bad_json:
        extract_json_object("no json here")
    assert bad_json.value.code == LLM_INVALID_RESPONSE

    plan20 = build_case_plan(20)
    assert len(plan20) == 20
    assert sum(1 for c in plan20 if c.tier == "small") == 5
    assert sum(1 for c in plan20 if c.tier == "edge") == 5
    assert sum(1 for c in plan20 if c.tier == "large") == 10
    assert plan20[0].case_id == "001"
    assert plan20[0].generator_stdin == "small 1001\n"

    for n in range(1, 51):
        plan = build_case_plan(n)
        assert len(plan) == n
        assert sum(1 for c in plan if c.tier == "small") >= 1

    ok, _ = compare_outputs_standard("1 2  \r\n3\n\n", "1 2\n3\t\n")
    assert ok is True
    ok2, diff = compare_outputs_standard("1 2\n3\n", "1 2\n4\n")
    assert ok2 is False
    assert "line 2" in diff

    assert compute_large_runtime_limit_ms(1000) == 800
    assert exceeds_large_runtime_margin(800, 1000) is False
    assert exceeds_large_runtime_margin(801, 1000) is True


def test_staging_gc_purges_only_expired_entries(tmp_path: Path) -> None:
    old_dir = tmp_path / "old-job-uuid"
    (old_dir / "in").mkdir(parents=True)
    old_file = old_dir / "in" / "001.in"
    old_file.write_text("1 2\n", encoding="utf-8")

    fresh_dir = tmp_path / "fresh-job-uuid"
    (fresh_dir / "in").mkdir(parents=True)
    fresh_file = fresh_dir / "in" / "001.in"
    fresh_file.write_text("3 4\n", encoding="utf-8")

    now = time.time()
    old_ts = now - (25 * 3600)
    os.utime(old_file, (old_ts, old_ts))
    os.utime(old_dir / "in", (old_ts, old_ts))
    os.utime(old_dir, (old_ts, old_ts))

    report = purge_expired_staging_dirs(tmp_path, ttl_hours=24, now_ts=now)
    assert report.scanned_entries == 2
    assert report.removed_entries == 1
    assert not old_dir.exists()
    assert fresh_dir.exists()


def test_worker_registers_batch_run_handler_and_testcase_gen_tasks(
    sample_settings: Settings,
) -> None:
    tasks = build_default_worker_tasks(sample_settings)
    task_names = [t.name for t in tasks]
    assert "testcase_gen_dispatcher" in task_names
    assert "testcase_gen_staging_gc" in task_names

    redis_clients = RedisClients(
        cache=Redis(host="127.0.0.1", port=6379, decode_responses=True),
        mq=Redis(host="127.0.0.1", port=6379, decode_responses=True),
    )

    engine = create_engine("sqlite:///:memory:", future=True)
    sf = sessionmaker(bind=engine)
    dispatcher = build_default_result_dispatcher(
        redis_clients,
        sample_settings,
        session_factory=sf,
    )
    assert "batch_run" in dispatcher._handlers
    redis_clients.close()
    engine.dispose()


class _ScriptedLlmClient:
    def __init__(self, responder: Any) -> None:
        self._responder = responder
        self.prompts: list[str] = []

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[LlmMessage],
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: Any = None,
        stop_event: Any = None,
    ) -> LlmCompletionResult:
        _ = (temperature, max_tokens, response_format, stop_event)
        joined = "\n".join(m.content for m in messages)
        self.prompts.append(joined)
        return LlmCompletionResult(content=self._responder(joined), model=model)


class _FakeBatchClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def execute_batch_run(self, **kwargs: Any) -> tuple[str, JudgeResultEvent]:
        self.calls.append(kwargs)
        job_id = f"br_fake_{len(self.calls)}"
        if kwargs.get("on_enqueued"):
            kwargs["on_enqueued"](job_id)
        event = self._handler(job_id, kwargs)
        return job_id, event


class _RecordingAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def _setup_sqlite_problem(
    tmp_path: Path,
    sample_settings: Settings,
    *,
    difficulty: str = "easy",
    max_storage_bytes: int | None = None,
) -> tuple[Settings, sessionmaker[Session], int, int, int]:
    db_path = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)

    with sf() as db:
        org = Organization(
            name="Unit Org",
            slug="unit-org",
            status="active",
            max_storage_bytes=max_storage_bytes,
            storage_used_bytes=0,
        )
        db.add(org)
        db.flush()
        teacher = User(
            org_id=org.id,
            username="unit_teacher",
            display_name="Unit Teacher",
            password_hash="hash",
            role="teacher",
            status="active",
        )
        db.add(teacher)
        db.flush()
        prob = Problem(
            problem_code="P1001",
            visibility="org_only",
            status="draft",
            origin_org_id=org.id,
            created_by=teacher.id,
            difficulty=difficulty,
            time_limit_ms=1000,
            memory_limit_kb=262144,
        )
        db.add(prob)
        db.flush()
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                is_original=True,
                title="ORIGINAL_MARKER A+B",
                description_md="Add a and b.",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="1 <= a, b <= 10^9",
                samples_json=[{"input": "2 3\n", "output": "5\n"}],
            )
        )
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="zh",
                is_original=False,
                title="TRANSLATED_MARKER A+B",
                description_md="不应该被测试生成器读取",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="1 <= a, b <= 10^9",
                samples_json=[{"input": "2 3\n", "output": "5\n"}],
            )
        )
        db.commit()
        org_id, teacher_id, prob_id = org.id, teacher.id, prob.id

    tc_dir = tmp_path / "testcases"
    st_dir = tmp_path / "staging"
    tc_dir.mkdir()
    st_dir.mkdir()
    updated_settings = sample_settings.model_copy(
        update={
            "testcases_dir": str(tc_dir),
            "staging_dir": str(st_dir),
            "testgen_staging_dir": str(st_dir),
            "llm_base_url": "http://mock-llm:18080/v1",
            "llm_api_key": "sk-unit-test",
        }
    )
    return updated_settings, sf, org_id, teacher_id, prob_id


def test_executor_ai_auto_reads_original_statement_auto_publishes_and_charges_storage(
    tmp_path: Path,
    sample_settings: Settings,
) -> None:
    settings, sf, org_id, teacher_id, prob_id = _setup_sqlite_problem(tmp_path, sample_settings)

    with sf() as db:
        job = TestcaseGenJob(
            job_uuid="job-happy-1",
            problem_id=prob_id,
            org_id=org_id,
            triggered_by=teacher_id,
            mode="ai_auto",
            status="analyzing",
            target_case_count=4,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    def llm_responder(prompt: str) -> str:
        assert "ORIGINAL_MARKER" in prompt
        assert "TRANSLATED_MARKER" not in prompt
        if "[TASK:ANALYZE_SPJ]" in prompt:
            return '{"requires_spj": false, "reason": "Unique output"}'
        if "[TASK:GENERATE_SOLUTION]" in prompt:
            return '{"language": "cpp17", "code": "// sol"}'
        if "[TASK:GENERATE_INPUT_GENERATOR]" in prompt:
            return '{"language": "python3", "code": "# gen"}'
        raise AssertionError(f"unexpected prompt: {prompt[:80]}")

    def batch_handler(bjid: str, kwargs: dict[str, Any]) -> JudgeResultEvent:
        cases = []
        for item in kwargs["inputs"]:
            if item.inline is not None and item.inline.strip() == "2 3":
                out = "5\n"
            elif item.inline is not None:
                out = "10 20\n"
            else:
                out = "30\n"
            cases.append(
                CaseResultData(
                    case_id=item.case_id,
                    verdict="AC",
                    time_ms=10,
                    memory_kb=1024,
                    stdout=out,
                )
            )
        return JudgeResultEvent(
            schema_version="1.0",
            job_id=bjid,
            seq=1,
            event_type="finished",
            is_final=True,
            verdict="AC",
            error=None,
            compile=CompileResultData(ok=True, message="", time_ms=50),
            summary=JobSummaryData(time_ms=10, memory_kb=1024),
            exit_code=None,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
            cases=tuple(cases),
        )

    audit = _RecordingAudit()
    executor = TestcaseGenExecutor(
        settings=settings,
        session_factory=sf,
        batch_client=_FakeBatchClient(batch_handler),
        llm_client=_ScriptedLlmClient(llm_responder),
        audit_recorder=audit,
    )
    executor.execute_job(job_id)

    with sf() as db:
        refreshed_job = db.get(TestcaseGenJob, job_id)
        refreshed_prob = db.get(Problem, prob_id)
        refreshed_org = db.get(Organization, org_id)
        assert refreshed_job is not None
        assert refreshed_prob is not None
        assert refreshed_org is not None
        assert refreshed_job.status == "succeeded"
        assert refreshed_job.result_bundle_id is not None
        assert refreshed_prob.status == "published"
        assert refreshed_prob.active_test_bundle_id == refreshed_job.result_bundle_id
        bundle = db.get(TestBundle, refreshed_job.result_bundle_id)
        assert bundle is not None
        assert bundle.provenance == "ai_generated"
        assert bundle.verified_by is None
        assert bundle.testcase_count == 4
        assert refreshed_org.storage_used_bytes == bundle.total_size_bytes
    assert any(ev.event_type == "problem.auto_published" for ev in audit.events)


def test_executor_enforces_storage_quota_and_keeps_draft(
    tmp_path: Path,
    sample_settings: Settings,
) -> None:
    settings, sf, org_id, teacher_id, prob_id = _setup_sqlite_problem(
        tmp_path, sample_settings, max_storage_bytes=10
    )
    with sf() as db:
        job = TestcaseGenJob(
            job_uuid="job-quota-1",
            problem_id=prob_id,
            org_id=org_id,
            triggered_by=teacher_id,
            mode="ai_auto",
            status="analyzing",
            target_case_count=4,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    def llm_responder(prompt: str) -> str:
        if "[TASK:ANALYZE_SPJ]" in prompt:
            return '{"requires_spj": false, "reason": "ok"}'
        if "[TASK:GENERATE_SOLUTION]" in prompt:
            return '{"language": "cpp17", "code": "// sol"}'
        return '{"language": "python3", "code": "# gen"}'

    def batch_handler(bjid: str, kwargs: dict[str, Any]) -> JudgeResultEvent:
        cases = [
            CaseResultData(
                case_id=item.case_id,
                verdict="AC",
                time_ms=10,
                memory_kb=1024,
                stdout="5\n" if item.inline == "2 3\n" else "100 200\n",
            )
            for item in kwargs["inputs"]
        ]
        return JudgeResultEvent(
            schema_version="1.0",
            job_id=bjid,
            seq=1,
            event_type="finished",
            is_final=True,
            verdict="AC",
            error=None,
            compile=CompileResultData(ok=True, message="", time_ms=50),
            summary=JobSummaryData(time_ms=10, memory_kb=1024),
            exit_code=None,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
            cases=tuple(cases),
        )

    executor = TestcaseGenExecutor(
        settings=settings,
        session_factory=sf,
        batch_client=_FakeBatchClient(batch_handler),
        llm_client=_ScriptedLlmClient(llm_responder),
    )
    executor.execute_job(job_id)

    with sf() as db:
        refreshed_job = db.get(TestcaseGenJob, job_id)
        refreshed_prob = db.get(Problem, prob_id)
        assert refreshed_job is not None and refreshed_prob is not None
        assert refreshed_job.status == "failed"
        assert refreshed_job.error_code == "STORAGE_QUOTA_EXCEEDED"
        assert refreshed_job.result_bundle_id is None
        assert refreshed_prob.status == "draft"
        assert refreshed_prob.active_test_bundle_id is None
        assert db.execute(select(TestBundle)).scalars().all() == []


def test_case_plan_matches_half_up_rounding_across_all_counts() -> None:
    plan_10 = build_case_plan(10)
    assert sum(1 for c in plan_10 if c.tier == "small") == 3
    assert sum(1 for c in plan_10 if c.tier == "edge") == 3
    assert sum(1 for c in plan_10 if c.tier == "large") == 4

    plan_20 = build_case_plan(20)
    assert sum(1 for c in plan_20 if c.tier == "small") == 5
    assert sum(1 for c in plan_20 if c.tier == "edge") == 5
    assert sum(1 for c in plan_20 if c.tier == "large") == 10

    for n in range(1, 51):
        plan = build_case_plan(n)
        assert len(plan) == n
        if n >= 3:
            expected_small = max(1, (n + 2) // 4)
            expected_edge = expected_small
            if expected_small + expected_edge >= n:
                expected_edge = max(1, n - expected_small - 1)
            expected_large = n - expected_small - expected_edge
            assert sum(1 for c in plan if c.tier == "small") == expected_small
            assert sum(1 for c in plan if c.tier == "edge") == expected_edge
            assert sum(1 for c in plan if c.tier == "large") == expected_large


def test_worker_pool_recovers_orphaned_and_stale_running_jobs(
    tmp_path: Path,
    sample_settings: Settings,
) -> None:
    import datetime as dt
    import types

    from typing import cast

    from app.models.org_user import utc_now
    from app.modules.testcase_gen.worker_runner import TestcaseGenWorkerPool
    from app.worker import WorkerContext

    settings, sf, org_id, teacher_id, prob_id = _setup_sqlite_problem(tmp_path, sample_settings)
    with sf() as db:
        orphan1 = TestcaseGenJob(
            job_uuid="orphan-1",
            problem_id=prob_id,
            org_id=org_id,
            triggered_by=teacher_id,
            mode="ai_auto",
            status="generating_solution",
            target_case_count=4,
        )
        orphan2 = TestcaseGenJob(
            job_uuid="orphan-2",
            problem_id=prob_id,
            org_id=org_id,
            triggered_by=teacher_id,
            mode="ai_auto",
            status="materializing",
            target_case_count=4,
        )
        db.add_all([orphan1, orphan2])
        db.commit()

    pool = TestcaseGenWorkerPool(settings=settings, stale_timeout_seconds=60)
    try:
        fake_ctx = cast(
            WorkerContext,
            types.SimpleNamespace(
                settings=settings,
                session_factory=sf,
                redis_clients=None,
            ),
        )
        dispatched = pool.poll_and_dispatch_once(fake_ctx)
        assert dispatched == 0

        with sf() as db:
            jobs = {j.job_uuid: j for j in db.execute(select(TestcaseGenJob)).scalars().all()}
            assert jobs["orphan-1"].status == "failed"
            assert jobs["orphan-1"].error_code == "WORKER_INTERRUPTED"
            assert jobs["orphan-2"].status == "failed"
            assert jobs["orphan-2"].error_code == "WORKER_INTERRUPTED"

            stale_later = TestcaseGenJob(
                job_uuid="stale-later",
                problem_id=prob_id,
                org_id=org_id,
                triggered_by=teacher_id,
                mode="ai_auto",
                status="generating_outputs",
                target_case_count=4,
                updated_at=utc_now() - dt.timedelta(seconds=120),
            )
            fresh_running = TestcaseGenJob(
                job_uuid="fresh-running",
                problem_id=prob_id,
                org_id=org_id,
                triggered_by=teacher_id,
                mode="ai_auto",
                status="verifying_samples",
                target_case_count=4,
                updated_at=utc_now(),
            )
            db.add_all([stale_later, fresh_running])
            db.commit()

        pool.poll_and_dispatch_once(fake_ctx)
        with sf() as db:
            jobs = {j.job_uuid: j for j in db.execute(select(TestcaseGenJob)).scalars().all()}
            assert jobs["stale-later"].status == "failed"
            assert jobs["stale-later"].error_code == "WORKER_INTERRUPTED"
            assert jobs["fresh-running"].status == "verifying_samples"
    finally:
        pool.shutdown(wait=True)
