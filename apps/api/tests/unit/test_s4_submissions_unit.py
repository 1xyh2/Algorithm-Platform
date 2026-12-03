from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.db import Base
from app.models import (
    MediaAsset,
    Organization,
    Problem,
    Submission,
    SubmissionDetail,
    User,
    UserProblemStatus,
)
from app.modules.judge_transport import (
    CALLER_ID_PLATFORM,
    CONTENT_TYPE_JSON,
    MAX_SOURCE_CODE_BYTES,
    SCHEMA_VERSION_V1,
    STREAM_RESULTS_DEFAULT,
    CaseResultData,
    CompileResultData,
    JobSummaryData,
    JudgeResultEvent,
    build_submission_job_envelope,
    generate_job_id,
    infer_job_type,
    parse_result_event,
)
from app.modules.profiles.cache import profile_analytics_cache_version_key
from app.modules.submissions.domain import (
    SubmissionValidationError,
    compute_next_user_problem_status,
    compute_score_pair,
    normalize_submission_language,
    normalize_submission_verdict,
    profile_analytics_cache_key,
    submission_events_channel,
    validate_submission_source_code,
)
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.submissions.result_handler import apply_submission_result
from app.modules.submissions.store import acquire_submission_rate_limit
from app.worker import build_default_result_dispatcher, build_default_worker_tasks


def test_submission_job_id_and_envelope_match_spec1_contract() -> None:
    job_id = generate_job_id("submission")
    assert len(job_id) == 36
    assert job_id.startswith("sub_")
    assert infer_job_type(job_id) == "submission"

    created = dt.datetime(2026, 12, 3, 14, 0, 0, tzinfo=dt.timezone.utc)
    env = build_submission_job_envelope(
        job_id=job_id,
        language="cpp20",
        source_code="int main() { return 0; }\n",
        time_limit_ms=1000,
        memory_limit_kb=262144,
        bundle_id="prob-1",
        bundle_version=2,
        created_at=created,
    )
    assert env == {
        "schema_version": SCHEMA_VERSION_V1,
        "content_type": CONTENT_TYPE_JSON,
        "job_id": job_id,
        "caller_id": CALLER_ID_PLATFORM,
        "job_type": "submission",
        "priority": "normal",
        "reply_to": STREAM_RESULTS_DEFAULT,
        "created_at": "2026-12-03T14:00:00Z",
        "payload": {
            "language": "cpp20",
            "source_code": "int main() { return 0; }\n",
            "time_limit_ms": 1000,
            "memory_limit_kb": 262144,
            "test_bundle": {
                "bundle_id": "prob-1",
                "version": "2",
            },
        },
    }


def test_parse_result_event_handles_submission_progress_and_cases() -> None:
    progress_raw = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "sub_1234",
            "seq": 2,
            "event_type": "testcase_progress",
            "is_final": False,
            "case": {
                "case_id": "1",
                "subtask_id": "st1",
                "verdict": "AC",
                "time_ms": 8,
                "memory_kb": 2048,
                "score_ratio": 1.0,
                "checker_message": "ok",
            },
        }
    )
    prog_ev = parse_result_event(progress_raw)
    assert prog_ev.event_type == "testcase_progress"
    assert prog_ev.is_final is False
    assert prog_ev.case == CaseResultData(
        case_id="1",
        subtask_id="st1",
        verdict="AC",
        time_ms=8,
        memory_kb=2048,
        score_ratio=1.0,
        checker_message="ok",
        exit_code=None,
    )

    finished_raw = json.dumps(
        {
            "schema_version": "1.0",
            "job_id": "sub_1234",
            "seq": 4,
            "event_type": "finished",
            "is_final": True,
            "verdict": "WA",
            "compile": {"ok": True, "message": "", "time_ms": 120},
            "summary": {"time_ms": 15, "memory_kb": 3200, "raw_score": 40.0, "max_score": 100.0},
            "cases": [
                {
                    "case_id": "1",
                    "subtask_id": "st1",
                    "verdict": "AC",
                    "time_ms": 8,
                    "memory_kb": 2048,
                    "score_ratio": 1.0,
                },
                {
                    "case_id": "2",
                    "subtask_id": "st2",
                    "verdict": "WA",
                    "time_ms": 15,
                    "memory_kb": 3200,
                    "score_ratio": 0.0,
                    "checker_message": "expected 10, got 9",
                },
            ],
        }
    )
    fin_ev = parse_result_event(finished_raw)
    assert fin_ev.is_final is True
    assert fin_ev.verdict == "WA"
    assert fin_ev.summary is not None
    assert fin_ev.summary.raw_score == 40.0
    assert fin_ev.summary.max_score == 100.0
    assert len(fin_ev.cases) == 2
    assert fin_ev.cases[1].checker_message == "expected 10, got 9"


def test_submission_validation_verdict_mapping_and_score_rounding() -> None:
    assert normalize_submission_language("  CPP20 ") == "cpp20"
    with pytest.raises(SubmissionValidationError) as lang_exc:
        normalize_submission_language("ruby")
    assert lang_exc.value.status_code == 422

    validate_submission_source_code("a" * MAX_SOURCE_CODE_BYTES)
    with pytest.raises(SubmissionValidationError) as empty_exc:
        validate_submission_source_code("   \n\t ")
    assert empty_exc.value.status_code == 422
    assert empty_exc.value.code == "EMPTY_SOURCE_CODE"

    oversized = "测" * (MAX_SOURCE_CODE_BYTES // 3 + 1)
    with pytest.raises(SubmissionValidationError) as size_exc:
        validate_submission_source_code(oversized)
    assert size_exc.value.status_code == 413
    assert "测" not in size_exc.value.detail

    for v in ("AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "SE", "PA"):
        assert normalize_submission_verdict(v) == v
    assert normalize_submission_verdict("PE") == "WA"
    assert normalize_submission_verdict(None) == "SE"
    assert normalize_submission_verdict("BOGUS") == "SE"

    assert compute_score_pair(100.0, 100.0, verdict="AC") == (100, 100)
    assert compute_score_pair(40.0, 100.0, verdict="WA") == (40, 100)
    assert compute_score_pair(0.99, 1.0, verdict="WA") == (0, 1)
    assert compute_score_pair(None, None, verdict="SE") == (None, None)


def test_user_problem_status_non_downgrade_logic() -> None:
    t1 = dt.datetime(2026, 12, 3, 10, 0, 0)
    t2 = dt.datetime(2026, 12, 3, 10, 5, 0)
    t3 = dt.datetime(2026, 12, 3, 10, 10, 0)

    s1, ac1, cnt1 = compute_next_user_problem_status(
        existing_status=None,
        existing_first_ac_at=None,
        existing_attempt_count=0,
        verdict="WA",
        finished_at=t1,
    )
    assert (s1, ac1, cnt1) == ("attempted", None, 1)

    s2, ac2, cnt2 = compute_next_user_problem_status(
        existing_status=s1,
        existing_first_ac_at=ac1,
        existing_attempt_count=cnt1,
        verdict="AC",
        finished_at=t2,
    )
    assert (s2, ac2, cnt2) == ("ac", t2, 2)

    s3, ac3, cnt3 = compute_next_user_problem_status(
        existing_status=s2,
        existing_first_ac_at=ac2,
        existing_attempt_count=cnt2,
        verdict="WA",
        finished_at=t3,
    )
    assert (s3, ac3, cnt3) == ("ac", t2, 3)


def test_submission_rate_limit_helper_handles_cooldown_and_window() -> None:
    class _FakeRateRedis:
        def __init__(self) -> None:
            self.entries: list[tuple[int, str]] = []

        def eval(self, _script: str, _numkeys: int, *args: Any) -> Any:
            now_ms = int(args[1])
            window_ms = int(args[2])
            max_subs = int(args[3])
            cooldown_ms = int(args[4])
            member = str(args[5])
            self.entries = [(ts, m) for ts, m in self.entries if ts > now_ms - window_ms]
            if cooldown_ms > 0 and self.entries:
                elapsed = now_ms - self.entries[-1][0]
                if elapsed < cooldown_ms:
                    return [0, "cooldown", max(1, (cooldown_ms - elapsed + 999) // 1000)]
            if len(self.entries) >= max_subs:
                retry_ms = max(1000, (self.entries[0][0] + window_ms) - now_ms)
                return [0, "rate_limit", max(1, (retry_ms + 999) // 1000)]
            self.entries.append((now_ms, member))
            return [1, "ok", 0]

    fake = _FakeRateRedis()
    r1 = acquire_submission_rate_limit(
        fake,  # type: ignore[arg-type]
        user_id=7,
        job_id="sub_1",
        max_submissions=2,
        window_seconds=60,
        cooldown_seconds=2.0,
        now_ms=10_000,
    )
    assert r1.allowed is True

    r2 = acquire_submission_rate_limit(
        fake,  # type: ignore[arg-type]
        user_id=7,
        job_id="sub_2",
        max_submissions=2,
        window_seconds=60,
        cooldown_seconds=2.0,
        now_ms=10_500,
    )
    assert r2.allowed is False
    assert r2.reason == "cooldown"
    assert r2.retry_after_seconds == 2

    r3 = acquire_submission_rate_limit(
        fake,  # type: ignore[arg-type]
        user_id=7,
        job_id="sub_3",
        max_submissions=2,
        window_seconds=60,
        cooldown_seconds=2.0,
        now_ms=13_000,
    )
    assert r3.allowed is True

    r4 = acquire_submission_rate_limit(
        fake,  # type: ignore[arg-type]
        user_id=7,
        job_id="sub_4",
        max_submissions=2,
        window_seconds=60,
        cooldown_seconds=2.0,
        now_ms=16_000,
    )
    assert r4.allowed is False
    assert r4.reason == "rate_limit"
    assert r4.retry_after_seconds >= 1


class _FakeCacheRedis:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.deleted: list[str] = []
        self.versions: dict[str, int] = {}

    def publish(self, channel: str, payload: str) -> int:
        self.published.append((channel, json.loads(payload)))
        return 1

    def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        return len(keys)

    def eval(self, _script: str, numkeys: int, *args: Any) -> int:
        keys = list(args[:numkeys])
        deleted = 0
        for idx in range(0, len(keys), 2):
            ver_key = str(keys[idx])
            data_key = str(keys[idx + 1])
            self.versions[ver_key] = self.versions.get(ver_key, 0) + 1
            self.deleted.append(data_key)
            deleted += 1
        return deleted


def test_apply_submission_result_idempotency_projection_and_reconciliation() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    cache = _FakeCacheRedis()

    with session_factory() as db:
        org = Organization(name="Test Org", slug="test-org", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()
        user = User(
            org_id=org.id,
            username="alice",
            display_name="Alice",
            password_hash="hash",
            role="student",
            status="active",
        )
        db.add(user)
        db.flush()
        problem = Problem(
            problem_code="P1001",
            visibility="org_only",
            status="published",
            origin_org_id=org.id,
            created_by=user.id,
            difficulty="easy",
        )
        db.add(problem)
        db.flush()

        sub1 = Submission(
            org_id=org.id,
            user_id=user.id,
            problem_id=problem.id,
            judge_job_id="sub_" + "a" * 32,
            context_type="practice",
            language="cpp20",
            bundle_id="prob-1",
            bundle_version=1,
            status="pending",
            passed_cases=0,
            total_cases=2,
            is_terminal=False,
        )
        db.add(sub1)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub1.id, source_code="int main(){return 0;}"))

        sub2 = Submission(
            org_id=org.id,
            user_id=user.id,
            problem_id=problem.id,
            judge_job_id="sub_" + "b" * 32,
            context_type="practice",
            language="cpp20",
            bundle_id="prob-1",
            bundle_version=1,
            status="pending",
            passed_cases=0,
            total_cases=2,
            is_terminal=False,
        )
        db.add(sub2)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub2.id, source_code="int main(){return 1;}"))

        db.add(
            MediaAsset(
                public_id="00000000-0000-0000-0000-000000000001",
                org_id=org.id,
                uploaded_by=user.id,
                problem_id=problem.id,
                mime_type="image/png",
                size_bytes=4096,
                sha256="1" * 64,
                storage_rel_path="a/b.png",
                status="attached",
            )
        )
        db.commit()
        org_id, user_id, problem_id, sub1_id = org.id, user.id, problem.id, sub1.id

    def mk_event(**kwargs: Any) -> JudgeResultEvent:
        base: dict[str, Any] = {
            "schema_version": "1.0",
            "job_id": "sub_" + "a" * 32,
            "seq": 1,
            "event_type": "compiling",
            "is_final": False,
            "verdict": None,
            "error": None,
            "compile": None,
            "summary": None,
            "exit_code": None,
            "stdout": None,
            "stdout_truncated": False,
            "stderr": None,
            "stderr_truncated": False,
            "raw": {},
            "case": None,
            "cases": (),
        }
        base.update(kwargs)
        return JudgeResultEvent(**base)

    apply_submission_result(session_factory, cache, mk_event(event_type="compiling"))  # type: ignore[arg-type]
    case1 = CaseResultData(case_id="1", verdict="AC", time_ms=5, memory_kb=1024, score_ratio=1.0)
    apply_submission_result(session_factory, cache, mk_event(seq=2, event_type="testcase_progress", case=case1))  # type: ignore[arg-type]
    apply_submission_result(session_factory, cache, mk_event(seq=2, event_type="testcase_progress", case=case1))  # type: ignore[arg-type]

    with session_factory() as db:
        s1_mid = db.get(Submission, sub1_id)
        assert s1_mid is not None
        assert s1_mid.status == "judging"
        assert s1_mid.passed_cases == 1

    case2 = CaseResultData(case_id="2", verdict="AC", time_ms=9, memory_kb=1500, score_ratio=1.0)
    apply_submission_result(
        session_factory,
        cache,  # type: ignore[arg-type]
        mk_event(
            seq=4,
            event_type="finished",
            is_final=True,
            verdict="AC",
            compile=CompileResultData(ok=True, message="", time_ms=50),
            summary=JobSummaryData(time_ms=9, memory_kb=1500, raw_score=100.0, max_score=100.0),
            cases=(case1, case2),
        ),
    )

    apply_submission_result(
        session_factory,
        cache,  # type: ignore[arg-type]
        mk_event(
            seq=5,
            event_type="finished",
            is_final=True,
            verdict="WA",
            summary=JobSummaryData(time_ms=99, memory_kb=9999, raw_score=0.0, max_score=100.0),
            cases=(),
        ),
    )
    apply_submission_result(
        session_factory,
        cache,  # type: ignore[arg-type]
        mk_event(seq=6, event_type="testcase_progress", case=case1),
    )

    assert profile_analytics_cache_key(user_id) in cache.deleted
    assert cache.versions.get(profile_analytics_cache_version_key(user_id), 0) >= 1
    assert any(
        ch == submission_events_channel(sub1_id) and msg["event"] == "result"
        for ch, msg in cache.published
    )

    with session_factory() as db:
        s1_done = db.get(Submission, sub1_id)
        p_after = db.get(Problem, problem_id)
        ups = db.get(UserProblemStatus, (user_id, problem_id))
        assert s1_done is not None and s1_done.verdict == "AC" and s1_done.is_terminal is True
        assert p_after is not None and p_after.submission_count == 1 and p_after.accepted_count == 1
        assert ups is not None and ups.status == "ac" and ups.attempt_count == 1
        first_ac_at = ups.first_ac_at
        assert first_ac_at is not None

    apply_submission_result(
        session_factory,
        cache,  # type: ignore[arg-type]
        mk_event(
            job_id="sub_" + "b" * 32,
            seq=2,
            event_type="finished",
            is_final=True,
            verdict="WA",
            summary=JobSummaryData(time_ms=7, memory_kb=1200, raw_score=0.0, max_score=100.0),
            cases=(CaseResultData(case_id="1", verdict="WA", time_ms=7, memory_kb=1200),),
        ),
    )

    with session_factory() as db:
        ups2 = db.get(UserProblemStatus, (user_id, problem_id))
        p2 = db.get(Problem, problem_id)
        assert ups2 is not None
        assert ups2.status == "ac"
        assert ups2.first_ac_at == first_ac_at
        assert ups2.attempt_count == 2
        assert p2 is not None and p2.submission_count == 2 and p2.accepted_count == 1

        p2.submission_count = 999
        p2.accepted_count = 777
        org_row = db.get(Organization, org_id)
        assert org_row is not None
        org_row.storage_used_bytes = 123456
        db.commit()

        report = reconcile_platform_counters(db)
        assert report.problems_updated == 1
        assert report.organizations_updated == 1

        db.expire_all()
        p_fixed = db.get(Problem, problem_id)
        org_fixed = db.get(Organization, org_id)
        assert p_fixed is not None and p_fixed.submission_count == 2 and p_fixed.accepted_count == 1
        assert org_fixed is not None and org_fixed.storage_used_bytes == 4096

    engine.dispose()


def test_worker_registers_submission_handler_and_reconciliation_task(
    sample_settings: Settings,
) -> None:
    tasks = build_default_worker_tasks(sample_settings)
    assert "nightly_counter_reconciliation" in [t.name for t in tasks]

    class _DummyClients:
        cache = object()

    engine = create_engine("sqlite:///:memory:", future=True)
    sf = sessionmaker(bind=engine)
    dispatcher = build_default_result_dispatcher(
        _DummyClients(),  # type: ignore[arg-type]
        sample_settings,
        session_factory=sf,
    )
    assert "custom_run" in dispatcher._handlers
    assert "submission" in dispatcher._handlers
    engine.dispose()
