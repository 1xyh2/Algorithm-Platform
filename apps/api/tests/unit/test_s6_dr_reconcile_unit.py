from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import cast

import pytest
from redis import Redis
from redis.exceptions import ResponseError
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import build_parser, main as cli_main
from app.core.config import Settings, get_settings
from app.core.db import Base
from app.models import (
    OrgExport,
    Organization,
    Problem,
    Submission,
    SubmissionDetail,
    TestBundle,
    TestcaseGenJob,
    User,
    UserProblemStatus,
)
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.judge_transport import STREAM_JOBS_NORMAL
from app.modules.judge_transport.contract import STREAM_PAYLOAD_FIELD
from app.modules.ops.domain import (
    AlertEvalContext,
    DiskUsageHealthData,
    JudgeEngineHealthData,
    MysqlHealthData,
    RedisCacheHealthData,
    RedisMqHealthData,
    evaluate_alert_rules,
    parse_backup_status_payload,
)
from app.modules.ops.dr import (
    DR_JOB_INTERRUPTED_CODE,
    DR_JOB_INTERRUPTED_MESSAGE,
    DR_REQUEUE_DEDUP_KEY_PREFIX,
    DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR,
    DR_SUBMISSION_INTERRUPTED_ERROR,
    reconcile_after_restore,
)


class FakeRedisMq:
    def __init__(self, *, xadd_error: Exception | None = None) -> None:
        self.kv: dict[str, tuple[str, int | None]] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._seq = 0
        self.xadd_error = xadd_error

    def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = (str(value), ex)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.kv:
                self.kv.pop(key, None)
                removed += 1
        return removed

    def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = (maxlen, approximate)
        if self.xadd_error is not None:
            raise self.xadd_error
        self._seq += 1
        entry_id = f"1700000000000-{self._seq}"
        self.streams.setdefault(stream, []).append((entry_id, dict(fields)))
        return entry_id

    def close(self) -> None:
        return None


def _make_sqlite_engine() -> Engine:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _seed_base_problem_and_users(
    engine: Engine,
    *,
    testcases_dir: Path | None = None,
) -> dict[str, int]:
    pw_hash = hash_password("DrTestPass#2026")
    with Session(engine) as db:
        org = Organization(name="DR Test Org", slug="dr-test-org", status="active")
        db.add(org)
        db.flush()

        teacher = User(
            org_id=org.id,
            username="dr_teacher",
            display_name="DR Teacher",
            password_hash=pw_hash,
            role="teacher",
            status="active",
        )
        student_a = User(
            org_id=org.id,
            username="dr_student_a",
            display_name="DR Student A",
            password_hash=pw_hash,
            role="student",
            status="active",
        )
        student_b = User(
            org_id=org.id,
            username="dr_student_b",
            display_name="DR Student B",
            password_hash=pw_hash,
            role="student",
            status="active",
        )
        db.add_all([teacher, student_a, student_b])
        db.flush()

        problem = Problem(
            problem_code="DR-1001",
            visibility="org_only",
            status="published",
            origin_org_id=org.id,
            created_by=teacher.id,
            difficulty="easy",
            time_limit_ms=1000,
            memory_limit_kb=262144,
            submission_count=1,
            accepted_count=1,
        )
        db.add(problem)
        db.flush()

        bundle_id_pk = 0
        if testcases_dir is not None:
            spec = build_validated_bundle_from_files(
                [("1.in", b"2 3\n"), ("1.out", b"5\n")],
                checker_mode="standard",
            )
            bundle, _ = create_test_bundle_for_problem(
                db,
                problem=problem,
                uploaded_by=teacher.id,
                provenance="manual",
                spec=spec,
                testcases_dir=testcases_dir,
                commit=False,
            )
            bundle_id_pk = bundle.id

        db.commit()
        return {
            "org_id": org.id,
            "teacher_id": teacher.id,
            "student_a_id": student_a.id,
            "student_b_id": student_b.id,
            "problem_id": problem.id,
            "bundle_pk": bundle_id_pk,
        }


def test_reconcile_mark_se_marks_stale_submissions_updates_counters_and_is_idempotent(
    sample_settings: Settings,
) -> None:
    engine = _make_sqlite_engine()
    try:
        ids = _seed_base_problem_and_users(engine)
        now = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        now_naive = now.replace(tzinfo=None)
        old_10m = now_naive - dt.timedelta(minutes=10)
        old_15m = now_naive - dt.timedelta(minutes=15)
        fresh_2m = now_naive - dt.timedelta(minutes=2)
        first_ac = now_naive - dt.timedelta(hours=1)

        with Session(engine) as db:
            db.add(
                UserProblemStatus(
                    user_id=ids["student_a_id"],
                    problem_id=ids["problem_id"],
                    org_id=ids["org_id"],
                    status="ac",
                    first_ac_at=first_ac,
                    attempt_count=1,
                    updated_at=first_ac,
                )
            )
            already_ac = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_already_ac",
                language="cpp17",
                bundle_id=f"prob-{ids['problem_id']}",
                bundle_version=1,
                status="finished",
                verdict="AC",
                is_terminal=True,
                created_at=first_ac,
                finished_at=first_ac,
            )
            stale_pending = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_stale_pending",
                language="cpp17",
                bundle_id=f"prob-{ids['problem_id']}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=old_10m,
            )
            stale_judging = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_b_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_stale_judging",
                language="python3",
                bundle_id=f"prob-{ids['problem_id']}",
                bundle_version=1,
                status="judging",
                is_terminal=False,
                created_at=old_15m,
            )
            fresh_pending = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_b_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_fresh_pending",
                language="cpp17",
                bundle_id=f"prob-{ids['problem_id']}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=fresh_2m,
            )
            db.add_all([already_ac, stale_pending, stale_judging, fresh_pending])
            db.flush()
            for sub in (already_ac, stale_pending, stale_judging, fresh_pending):
                db.add(SubmissionDetail(submission_id=sub.id, source_code="int main() {}"))
            db.commit()
            stale_pending_id = stale_pending.id
            stale_judging_id = stale_judging.id
            fresh_pending_id = fresh_pending.id
            already_ac_id = already_ac.id

        first = reconcile_after_restore(
            engine,
            sample_settings,
            stale_minutes=5,
            mode="mark_se",
            now=now,
        )
        assert first.mode == "mark_se"
        assert first.stale_minutes == 5
        assert first.submissions_scanned == 2
        assert first.submissions_marked_se == 2
        assert first.submissions_requeued == 0

        with Session(engine) as db:
            for sid in (stale_pending_id, stale_judging_id):
                sub = db.get(Submission, sid)
                detail = db.get(SubmissionDetail, sid)
                assert sub is not None and detail is not None
                assert sub.status == "finished"
                assert sub.verdict == "SE"
                assert sub.is_terminal is True
                assert sub.finished_at == now_naive
                assert detail.error_message == DR_SUBMISSION_INTERRUPTED_ERROR

            fresh_sub = db.get(Submission, fresh_pending_id)
            assert fresh_sub is not None
            assert fresh_sub.status == "pending"
            assert fresh_sub.verdict is None
            assert fresh_sub.is_terminal is False

            ac_sub = db.get(Submission, already_ac_id)
            assert ac_sub is not None
            assert ac_sub.verdict == "AC"

            problem = db.get(Problem, ids["problem_id"])
            assert problem is not None
            assert problem.submission_count == 3
            assert problem.accepted_count == 1

            ups_a = db.get(UserProblemStatus, (ids["student_a_id"], ids["problem_id"]))
            assert ups_a is not None
            assert ups_a.status == "ac"
            assert ups_a.first_ac_at == first_ac
            assert ups_a.attempt_count == 2

            ups_b = db.get(UserProblemStatus, (ids["student_b_id"], ids["problem_id"]))
            assert ups_b is not None
            assert ups_b.status == "attempted"
            assert ups_b.first_ac_at is None
            assert ups_b.attempt_count == 1

        second = reconcile_after_restore(
            engine,
            sample_settings,
            stale_minutes=5,
            mode="mark_se",
            now=now,
        )
        assert second.submissions_scanned == 0
        assert second.submissions_marked_se == 0

        with Session(engine) as db:
            problem = db.get(Problem, ids["problem_id"])
            assert problem is not None
            assert problem.submission_count == 3
            ups_a = db.get(UserProblemStatus, (ids["student_a_id"], ids["problem_id"]))
            assert ups_a is not None and ups_a.attempt_count == 2
    finally:
        engine.dispose()


def test_reconcile_requeue_enqueues_valid_v1_envelope_and_is_idempotent(
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    testcases_dir = tmp_path / "testcases"
    testcases_dir.mkdir(parents=True, exist_ok=True)
    settings = sample_settings.model_copy(update={"testcases_dir": str(testcases_dir)})

    engine = _make_sqlite_engine()
    try:
        ids = _seed_base_problem_and_users(engine, testcases_dir=testcases_dir)
        now = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        now_naive = now.replace(tzinfo=None)
        old_12m = now_naive - dt.timedelta(minutes=12)
        fresh_1m = now_naive - dt.timedelta(minutes=1)

        with Session(engine) as db:
            bundle = db.get(TestBundle, ids["bundle_pk"])
            assert bundle is not None
            stale = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_dr_requeue_1",
                language="cpp17",
                bundle_id=bundle.bundle_id,
                bundle_version=bundle.version,
                status="judging",
                passed_cases=1,
                total_cases=1,
                is_terminal=False,
                created_at=old_12m,
            )
            fresh = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_dr_fresh_1",
                language="cpp17",
                bundle_id=bundle.bundle_id,
                bundle_version=bundle.version,
                status="pending",
                is_terminal=False,
                created_at=fresh_1m,
            )
            db.add_all([stale, fresh])
            db.flush()
            db.add(
                SubmissionDetail(
                    submission_id=stale.id,
                    source_code="#include <iostream>\nint main(){long long a,b;std::cin>>a>>b;std::cout<<a+b;}\n",
                    case_results_json=[{"case_id": "1", "verdict": "AC"}],
                    compile_output="old warning",
                )
            )
            db.add(SubmissionDetail(submission_id=fresh.id, source_code="int main(){}"))
            db.commit()
            stale_id = stale.id
            bundle_id_str = bundle.bundle_id
            bundle_ver = bundle.version

        fake_mq = FakeRedisMq()
        first = reconcile_after_restore(
            engine,
            settings,
            stale_minutes=5,
            mode="requeue",
            redis_mq=cast(Redis, fake_mq),
            now=now,
        )
        assert first.submissions_scanned == 1
        assert first.submissions_requeued == 1
        assert first.submissions_skipped_already_requeued == 0
        assert first.submissions_marked_se == 0

        entries = fake_mq.streams.get(STREAM_JOBS_NORMAL, [])
        assert len(entries) == 1
        envelope = json.loads(entries[0][1][STREAM_PAYLOAD_FIELD])
        assert envelope["schema_version"] == "1.0"
        assert envelope["job_type"] == "submission"
        assert envelope["job_id"] == "sub_dr_requeue_1"
        assert envelope["priority"] == "normal"
        assert envelope["reply_to"] == settings.judge_result_stream
        assert envelope["payload"]["language"] == "cpp17"
        assert envelope["payload"]["test_bundle"] == {
            "bundle_id": bundle_id_str,
            "version": str(bundle_ver),
        }

        with Session(engine) as db:
            sub = db.get(Submission, stale_id)
            detail = db.get(SubmissionDetail, stale_id)
            assert sub is not None and detail is not None
            assert sub.status == "pending"
            assert sub.passed_cases == 0
            assert sub.is_terminal is False
            assert detail.case_results_json is None
            assert detail.compile_output is None

        second = reconcile_after_restore(
            engine,
            settings,
            stale_minutes=5,
            mode="requeue",
            redis_mq=cast(Redis, fake_mq),
            now=now,
        )
        assert second.submissions_scanned == 1
        assert second.submissions_requeued == 0
        assert second.submissions_skipped_already_requeued == 1
        assert len(fake_mq.streams[STREAM_JOBS_NORMAL]) == 1
    finally:
        engine.dispose()


def test_reconcile_requeue_marks_se_when_bundle_missing(
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    settings = sample_settings.model_copy(update={"testcases_dir": str(tmp_path / "empty-tc")})
    engine = _make_sqlite_engine()
    try:
        ids = _seed_base_problem_and_users(engine, testcases_dir=None)
        now = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        old_10m = now.replace(tzinfo=None) - dt.timedelta(minutes=10)

        with Session(engine) as db:
            stale = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_missing_bundle",
                language="cpp17",
                bundle_id=f"prob-{ids['problem_id']}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=old_10m,
            )
            db.add(stale)
            db.flush()
            db.add(SubmissionDetail(submission_id=stale.id, source_code="int main(){}"))
            db.commit()
            stale_id = stale.id

        fake_mq = FakeRedisMq()
        report = reconcile_after_restore(
            engine,
            settings,
            stale_minutes=5,
            mode="requeue",
            redis_mq=cast(Redis, fake_mq),
            now=now,
        )
        assert report.submissions_requeued == 0
        assert report.submissions_marked_se == 1
        assert report.submissions_marked_se_missing_bundle == 1
        assert fake_mq.streams.get(STREAM_JOBS_NORMAL, []) == []

        with Session(engine) as db:
            sub = db.get(Submission, stale_id)
            detail = db.get(SubmissionDetail, stale_id)
            assert sub is not None and detail is not None
            assert sub.status == "finished"
            assert sub.verdict == "SE"
            assert sub.is_terminal is True
            assert detail.error_message == DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR
            problem = db.get(Problem, ids["problem_id"])
            assert problem is not None and problem.submission_count == 2
    finally:
        engine.dispose()


def test_reconcile_requeue_rolls_back_db_and_clears_dedup_on_xadd_failure(
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    testcases_dir = tmp_path / "testcases"
    testcases_dir.mkdir(parents=True, exist_ok=True)
    settings = sample_settings.model_copy(update={"testcases_dir": str(testcases_dir)})

    engine = _make_sqlite_engine()
    try:
        ids = _seed_base_problem_and_users(engine, testcases_dir=testcases_dir)
        now = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        old_12m = now.replace(tzinfo=None) - dt.timedelta(minutes=12)

        with Session(engine) as db:
            bundle = db.get(TestBundle, ids["bundle_pk"])
            assert bundle is not None
            stale = Submission(
                org_id=ids["org_id"],
                user_id=ids["student_a_id"],
                problem_id=ids["problem_id"],
                judge_job_id="sub_dr_xadd_wrongtype",
                language="cpp17",
                bundle_id=bundle.bundle_id,
                bundle_version=bundle.version,
                status="judging",
                passed_cases=1,
                total_cases=2,
                is_terminal=False,
                created_at=old_12m,
            )
            db.add(stale)
            db.flush()
            db.add(
                SubmissionDetail(
                    submission_id=stale.id,
                    source_code="#include <iostream>\nint main(){return 0;}\n",
                    compile_output="prior compile warning",
                    case_results_json=[{"case_id": "1", "verdict": "AC"}],
                    error_message="prior transient detail",
                )
            )
            db.commit()
            stale_id = stale.id

        fake_mq = FakeRedisMq(
            xadd_error=ResponseError(
                "WRONGTYPE Operation against a key holding the wrong kind of value"
            )
        )
        with pytest.raises(ResponseError, match="WRONGTYPE"):
            reconcile_after_restore(
                engine,
                settings,
                stale_minutes=5,
                mode="requeue",
                redis_mq=cast(Redis, fake_mq),
                now=now,
            )

        dedup_key = f"{DR_REQUEUE_DEDUP_KEY_PREFIX}{stale_id}"
        assert dedup_key not in fake_mq.kv
        assert fake_mq.streams.get(STREAM_JOBS_NORMAL, []) == []

        with Session(engine) as db:
            sub = db.get(Submission, stale_id)
            detail = db.get(SubmissionDetail, stale_id)
            assert sub is not None and detail is not None
            assert sub.status == "judging"
            assert sub.judge_job_id == "sub_dr_xadd_wrongtype"
            assert sub.passed_cases == 1
            assert sub.total_cases == 2
            assert sub.verdict is None
            assert sub.is_terminal is False
            assert sub.finished_at is None
            assert detail.compile_output == "prior compile warning"
            assert detail.case_results_json == [{"case_id": "1", "verdict": "AC"}]
            assert detail.error_message == "prior transient detail"

        fake_mq.xadd_error = None
        retry = reconcile_after_restore(
            engine,
            settings,
            stale_minutes=5,
            mode="requeue",
            redis_mq=cast(Redis, fake_mq),
            now=now,
        )
        assert retry.submissions_requeued == 1
        assert dedup_key in fake_mq.kv
        assert len(fake_mq.streams.get(STREAM_JOBS_NORMAL, [])) == 1

        with Session(engine) as db:
            sub = db.get(Submission, stale_id)
            detail = db.get(SubmissionDetail, stale_id)
            assert sub is not None and detail is not None
            assert sub.status == "pending"
            assert sub.passed_cases == 0
            assert detail.compile_output is None
            assert detail.case_results_json is None
            assert detail.error_message is None
    finally:
        engine.dispose()


def test_reconcile_fails_stale_running_testcase_gen_jobs_and_org_exports_idempotently(
    sample_settings: Settings,
) -> None:
    engine = _make_sqlite_engine()
    try:
        ids = _seed_base_problem_and_users(engine)
        now = dt.datetime(2026, 12, 4, 10, 0, 0, tzinfo=dt.timezone.utc)
        now_naive = now.replace(tzinfo=None)
        old_15m = now_naive - dt.timedelta(minutes=15)
        fresh_2m = now_naive - dt.timedelta(minutes=2)

        with Session(engine) as db:
            stale_gen = TestcaseGenJob(
                job_uuid="11111111-1111-1111-1111-111111111111",
                problem_id=ids["problem_id"],
                org_id=ids["org_id"],
                triggered_by=ids["teacher_id"],
                mode="ai_auto",
                status="generating_inputs",
                started_at=old_15m,
                created_at=old_15m,
                updated_at=old_15m,
            )
            fresh_gen = TestcaseGenJob(
                job_uuid="22222222-2222-2222-2222-222222222222",
                problem_id=ids["problem_id"],
                org_id=ids["org_id"],
                triggered_by=ids["teacher_id"],
                mode="ai_auto",
                status="analyzing",
                started_at=fresh_2m,
                created_at=fresh_2m,
                updated_at=fresh_2m,
            )
            queued_gen = TestcaseGenJob(
                job_uuid="33333333-3333-3333-3333-333333333333",
                problem_id=ids["problem_id"],
                org_id=ids["org_id"],
                triggered_by=ids["teacher_id"],
                mode="ai_auto",
                status="queued",
                created_at=old_15m,
                updated_at=old_15m,
            )
            stale_export = OrgExport(
                public_id="44444444-4444-4444-4444-444444444444",
                org_id=ids["org_id"],
                requested_by=ids["teacher_id"],
                status="running",
                started_at=old_15m,
                created_at=old_15m,
            )
            fresh_export = OrgExport(
                public_id="55555555-5555-5555-5555-555555555555",
                org_id=ids["org_id"],
                requested_by=ids["teacher_id"],
                status="running",
                started_at=fresh_2m,
                created_at=fresh_2m,
            )
            queued_export = OrgExport(
                public_id="66666666-6666-6666-6666-666666666666",
                org_id=ids["org_id"],
                requested_by=ids["teacher_id"],
                status="queued",
                created_at=old_15m,
            )
            db.add_all(
                [stale_gen, fresh_gen, queued_gen, stale_export, fresh_export, queued_export]
            )
            db.commit()
            stale_gen_id = stale_gen.id
            fresh_gen_id = fresh_gen.id
            queued_gen_id = queued_gen.id
            stale_export_id = stale_export.id
            fresh_export_id = fresh_export.id
            queued_export_id = queued_export.id

        first = reconcile_after_restore(
            engine,
            sample_settings,
            stale_minutes=5,
            mode="mark_se",
            now=now,
        )
        assert first.testcase_gen_jobs_failed == 1
        assert first.org_exports_failed == 1

        with Session(engine) as db:
            sg = db.get(TestcaseGenJob, stale_gen_id)
            assert sg is not None
            assert sg.status == "failed"
            assert sg.error_code == DR_JOB_INTERRUPTED_CODE
            assert sg.error_message == DR_JOB_INTERRUPTED_MESSAGE
            assert sg.finished_at == now_naive

            fg = db.get(TestcaseGenJob, fresh_gen_id)
            assert fg is not None and fg.status == "analyzing"
            qg = db.get(TestcaseGenJob, queued_gen_id)
            assert qg is not None and qg.status == "queued"

            se = db.get(OrgExport, stale_export_id)
            assert se is not None
            assert se.status == "failed"
            assert se.error_message == DR_JOB_INTERRUPTED_MESSAGE
            assert se.finished_at == now_naive

            fe = db.get(OrgExport, fresh_export_id)
            assert fe is not None and fe.status == "running"
            qe = db.get(OrgExport, queued_export_id)
            assert qe is not None and qe.status == "queued"

        second = reconcile_after_restore(
            engine,
            sample_settings,
            stale_minutes=5,
            mode="mark_se",
            now=now,
        )
        assert second.testcase_gen_jobs_failed == 0
        assert second.org_exports_failed == 0
    finally:
        engine.dispose()


def test_cli_reconcile_after_restore_parser_and_execution(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    defaults = parser.parse_args(["reconcile-after-restore"])
    assert defaults.command == "reconcile-after-restore"
    assert defaults.stale_minutes == 5
    assert defaults.mode == "mark_se"

    custom = parser.parse_args(
        ["reconcile-after-restore", "--stale-minutes", "12", "--mode", "requeue"]
    )
    assert custom.stale_minutes == 12
    assert custom.mode == "requeue"

    with pytest.raises(SystemExit):
        parser.parse_args(["reconcile-after-restore", "--stale-minutes", "-1"])

    get_settings.cache_clear()
    for key, val in base_env.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("RESTIC_PASSWORD", "restic_secret_canary_987654")

    engine = _make_sqlite_engine()
    monkeypatch.setattr("app.cli.create_db_engine", lambda _settings: engine)

    rc = cli_main(["reconcile-after-restore", "--stale-minutes", "5", "--mode", "mark_se"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "restic_secret_canary_987654" not in captured.out
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert lines
    summary = json.loads(lines[-1])
    assert summary["service"] == "api-cli"
    assert summary["msg"] == "reconcile-after-restore completed"
    assert summary["mode"] == "mark_se"
    assert summary["stale_minutes"] == 5
    assert summary["submissions_marked_se"] == 0
    get_settings.cache_clear()


def test_backup_last_success_timestamp_utc_and_restic_secret_redaction(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = dt.datetime(2026, 12, 4, 12, 0, 0, tzinfo=dt.timezone.utc)
    fresh_ts = (now - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_ts = (now - dt.timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    full_payload = {
        "timestamp_utc": fresh_ts,
        "completed_at": fresh_ts,
        "snapshot_id": "a1b2c3d4",
        "mysql_dump_bytes": 65536,
        "duration_seconds": 4,
        "status": "ok",
    }
    parsed_full = parse_backup_status_payload(
        full_payload,
        now=now,
        alert_enabled=True,
        max_age_hours=26.0,
    )
    assert parsed_full.status == "ok"
    assert parsed_full.snapshot_id == "a1b2c3d4"
    assert parsed_full.age_hours == 1.0

    timestamp_utc_only = {
        "timestamp_utc": stale_ts,
        "snapshot_id": "e5f60718",
        "mysql_dump_bytes": 1024,
        "duration_seconds": 2,
        "status": "ok",
    }
    parsed_stale = parse_backup_status_payload(
        timestamp_utc_only,
        now=now,
        alert_enabled=True,
        max_age_hours=26.0,
    )
    assert parsed_stale.status == "stale"
    assert parsed_stale.age_hours == 30.0

    ctx_ok = AlertEvalContext(
        mysql=MysqlHealthData(up=True, status="ok"),
        redis_cache=RedisCacheHealthData(up=True, status="ok"),
        redis_mq=RedisMqHealthData(up=True, status="ok"),
        judge_engine=JudgeEngineHealthData(up=True, ready=True, sandbox_ok=True, status="ok"),
        disk=DiskUsageHealthData(path="/data", status="ok", usage_pct=40.0),
        backup=parsed_full,
        evicted_keys_delta=0,
        dlq_delta=0,
        normal_backlog_sustained_seconds=0.0,
    )
    outcomes_ok = {o.rule: o for o in evaluate_alert_rules(ctx_ok)}
    assert outcomes_ok["backup_stale"].firing is False

    ctx_stale = AlertEvalContext(
        mysql=MysqlHealthData(up=True, status="ok"),
        redis_cache=RedisCacheHealthData(up=True, status="ok"),
        redis_mq=RedisMqHealthData(up=True, status="ok"),
        judge_engine=JudgeEngineHealthData(up=True, ready=True, sandbox_ok=True, status="ok"),
        disk=DiskUsageHealthData(path="/data", status="ok", usage_pct=40.0),
        backup=parsed_stale,
        evicted_keys_delta=0,
        dlq_delta=0,
        normal_backlog_sustained_seconds=0.0,
    )
    outcomes_stale = {o.rule: o for o in evaluate_alert_rules(ctx_stale)}
    assert outcomes_stale["backup_stale"].firing is True

    for key, val in base_env.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("RESTIC_PASSWORD", "restic-primary-secret-1234")
    monkeypatch.setenv("RESTIC_REMOTE_PASSWORD", "restic-remote-secret-5678")
    settings = Settings()
    secrets = settings.secret_values()
    assert "restic-primary-secret-1234" in secrets
    assert "restic-remote-secret-5678" in secrets
