from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.redis_clients import create_redis_clients
from app.models import (
    OrgExport,
    Organization,
    Problem,
    Submission,
    SubmissionDetail,
    TestcaseGenJob,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.ops.dr import (
    DR_JOB_INTERRUPTED_CODE,
    DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR,
    DR_SUBMISSION_INTERRUPTED_ERROR,
)

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")
SUPER_ADMIN_USERNAME = os.environ.get("BOOTSTRAP_SUPER_ADMIN_USERNAME", "admin")
SUPER_ADMIN_PASSWORD = os.environ.get("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "")
RESTIC_PASSWORD = os.environ.get("RESTIC_PASSWORD", "")

CPP_APLUSB_AC = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""


def _login(client: httpx.Client, username: str, password: str) -> None:
    resp = client.post(
        f"{API_URL}/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"


def _wait_until(predicate: Any, *, timeout_seconds: float = 45.0, interval: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout_seconds
    last_val = None
    while time.monotonic() < deadline:
        last_val = predicate()
        if last_val:
            return last_val
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout_seconds}s (last={last_val!r})")


def _run_reconcile_cli(*extra_args: str, settings: Settings) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli", "reconcile-after-restore", *extra_args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"reconcile-after-restore failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}"
    combined = proc.stdout + "\n" + proc.stderr
    for secret in settings.secret_values():
        assert secret not in combined, "secret leaked in reconcile-after-restore CLI output"
    if RESTIC_PASSWORD:
        assert RESTIC_PASSWORD not in combined, "RESTIC_PASSWORD leaked in CLI output"

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert lines, "reconcile-after-restore produced zero stdout lines"
    parsed_lines = [json.loads(line) for line in lines]
    summary = parsed_lines[-1]
    assert summary.get("service") == "api-cli"
    assert summary.get("msg") == "reconcile-after-restore completed"
    return summary


def test_backup_last_success_clears_backup_stale_alert_in_system_health() -> None:
    assert SUPER_ADMIN_PASSWORD, "BOOTSTRAP_SUPER_ADMIN_PASSWORD is required"
    status_path = Path("/backups/last_success.json")
    assert status_path.is_file(), "/backups/last_success.json missing after backup --once"
    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload.get("status") == "ok"
    assert isinstance(payload.get("timestamp_utc"), str) and payload["timestamp_utc"]
    assert isinstance(payload.get("completed_at"), str) and payload["completed_at"]
    assert isinstance(payload.get("snapshot_id"), str) and payload["snapshot_id"]
    assert isinstance(payload.get("mysql_dump_bytes"), int) and payload["mysql_dump_bytes"] > 0
    assert isinstance(payload.get("duration_seconds"), int) and payload["duration_seconds"] >= 0

    with httpx.Client(timeout=10.0) as client:
        _login(client, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)

        def _check_backup_ok() -> dict[str, Any] | None:
            resp = client.get(f"{API_URL}/api/v1/admin/system/health")
            assert resp.status_code == 200, resp.text
            if RESTIC_PASSWORD:
                assert RESTIC_PASSWORD not in resp.text
            data = resp.json()
            backup = data.get("backup", {})
            items = {i["rule"]: i for i in data.get("alerts", {}).get("items", [])}
            backup_alert = items.get("backup_stale")
            if (
                backup.get("exists") is True
                and backup.get("status") == "ok"
                and backup.get("snapshot_id") == payload["snapshot_id"]
                and backup_alert is not None
                and backup_alert.get("status") == "ok"
            ):
                return data
            return None

        health = _wait_until(_check_backup_ok, timeout_seconds=30.0)
        assert health["backup"]["age_hours"] is not None
        assert health["backup"]["age_hours"] < 1.0


def test_reconcile_after_restore_mark_se_and_jobs_idempotent_against_real_mysql() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:6]
    pw_hash = hash_password("DrIntPass#2026")
    now = utc_now()
    stale_time = now - dt.timedelta(minutes=7)
    fresh_time = now - dt.timedelta(minutes=1)
    earlier_ac = now - dt.timedelta(hours=1)

    try:
        with session_factory() as db:
            org = Organization(name=f"DR MarkSE Org {suffix}", slug=f"dr-markse-{suffix}", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username=f"dr_t_{suffix}",
                display_name="DR Teacher",
                password_hash=pw_hash,
                role="teacher",
                status="active",
            )
            student = User(
                org_id=org.id,
                username=f"dr_s_{suffix}",
                display_name="DR Student",
                password_hash=pw_hash,
                role="student",
                status="active",
            )
            db.add_all([teacher, student])
            db.flush()
            problem = Problem(
                problem_code=f"DRSE-{suffix.upper()}",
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

            db.add(
                UserProblemStatus(
                    user_id=student.id,
                    problem_id=problem.id,
                    org_id=org.id,
                    status="ac",
                    first_ac_at=earlier_ac,
                    attempt_count=1,
                    updated_at=earlier_ac,
                )
            )
            sub_stale_1 = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=problem.id,
                judge_job_id=f"sub_{uuid.uuid4().hex}",
                language="cpp17",
                bundle_id=f"prob-{problem.id}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=stale_time,
            )
            sub_stale_2 = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=problem.id,
                judge_job_id=f"sub_{uuid.uuid4().hex}",
                language="cpp17",
                bundle_id=f"prob-{problem.id}",
                bundle_version=1,
                status="judging",
                is_terminal=False,
                created_at=stale_time,
            )
            sub_fresh = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=problem.id,
                judge_job_id=f"sub_{uuid.uuid4().hex}",
                language="cpp17",
                bundle_id=f"prob-{problem.id}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=fresh_time,
            )
            db.add_all([sub_stale_1, sub_stale_2, sub_fresh])
            db.flush()
            for sub in (sub_stale_1, sub_stale_2, sub_fresh):
                db.add(SubmissionDetail(submission_id=sub.id, source_code=CPP_APLUSB_AC))

            stale_gen = TestcaseGenJob(
                job_uuid=str(uuid.uuid4()),
                problem_id=problem.id,
                org_id=org.id,
                triggered_by=teacher.id,
                mode="ai_auto",
                status="generating_outputs",
                started_at=stale_time,
                created_at=stale_time,
                updated_at=stale_time,
            )
            fresh_gen = TestcaseGenJob(
                job_uuid=str(uuid.uuid4()),
                problem_id=problem.id,
                org_id=org.id,
                triggered_by=teacher.id,
                mode="ai_auto",
                status="analyzing",
                started_at=fresh_time,
                created_at=fresh_time,
                updated_at=fresh_time,
            )
            stale_export = OrgExport(
                public_id=str(uuid.uuid4()),
                org_id=org.id,
                requested_by=teacher.id,
                status="running",
                started_at=stale_time,
                created_at=stale_time,
            )
            fresh_export = OrgExport(
                public_id=str(uuid.uuid4()),
                org_id=org.id,
                requested_by=teacher.id,
                status="running",
                started_at=fresh_time,
                created_at=fresh_time,
            )
            db.add_all([stale_gen, fresh_gen, stale_export, fresh_export])
            db.commit()

            sub_stale_1_id = sub_stale_1.id
            sub_stale_2_id = sub_stale_2.id
            sub_fresh_id = sub_fresh.id
            problem_id = problem.id
            student_id = student.id
            stale_gen_id = stale_gen.id
            fresh_gen_id = fresh_gen.id
            stale_export_id = stale_export.id
            fresh_export_id = fresh_export.id

        first = _run_reconcile_cli("--stale-minutes", "5", "--mode", "mark_se", settings=settings)
        assert first["mode"] == "mark_se"
        assert first["submissions_marked_se"] >= 2
        assert first["testcase_gen_jobs_failed"] >= 1
        assert first["org_exports_failed"] >= 1

        with session_factory() as db:
            for sid in (sub_stale_1_id, sub_stale_2_id):
                sub = db.get(Submission, sid)
                detail = db.get(SubmissionDetail, sid)
                assert sub is not None and detail is not None
                assert sub.status == "finished"
                assert sub.verdict == "SE"
                assert sub.is_terminal is True
                assert sub.finished_at is not None
                assert detail.error_message == DR_SUBMISSION_INTERRUPTED_ERROR

            fresh_sub = db.get(Submission, sub_fresh_id)
            assert fresh_sub is not None
            assert fresh_sub.is_terminal is False
            assert fresh_sub.status == "pending"

            prob = db.get(Problem, problem_id)
            assert prob is not None
            assert prob.submission_count == 3
            assert prob.accepted_count == 1

            ups = db.get(UserProblemStatus, (student_id, problem_id))
            assert ups is not None
            assert ups.status == "ac"
            assert ups.attempt_count == 3

            sg = db.get(TestcaseGenJob, stale_gen_id)
            fg = db.get(TestcaseGenJob, fresh_gen_id)
            se = db.get(OrgExport, stale_export_id)
            fe = db.get(OrgExport, fresh_export_id)
            assert sg is not None and sg.status == "failed" and sg.error_code == DR_JOB_INTERRUPTED_CODE
            assert fg is not None and fg.status == "analyzing"
            assert se is not None and se.status == "failed"
            assert fe is not None and fe.status == "running"

        second = _run_reconcile_cli("--stale-minutes", "5", "--mode", "mark_se", settings=settings)
        assert second["submissions_marked_se"] == 0
        assert second["testcase_gen_jobs_failed"] == 0
        assert second["org_exports_failed"] == 0

        with session_factory() as db:
            prob = db.get(Problem, problem_id)
            ups = db.get(UserProblemStatus, (student_id, problem_id))
            assert prob is not None and prob.submission_count == 3
            assert ups is not None and ups.attempt_count == 3
            fresh_sub = db.get(Submission, sub_fresh_id)
            if fresh_sub is not None:
                fresh_sub.status = "finished"
                fresh_sub.verdict = "SE"
                fresh_sub.is_terminal = True
                fresh_sub.finished_at = utc_now()
            fg = db.get(TestcaseGenJob, fresh_gen_id)
            if fg is not None:
                fg.status = "cancelled"
            fe = db.get(OrgExport, fresh_export_id)
            if fe is not None:
                fe.status = "expired"
            db.commit()
    finally:
        engine.dispose()


def test_reconcile_after_restore_requeue_grades_ac_and_handles_missing_bundle() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    redis_clients = create_redis_clients(settings)
    suffix = uuid.uuid4().hex[:6]
    pw_hash = hash_password("DrRequeuePass#2026")
    stale_time = utc_now() - dt.timedelta(minutes=20)

    try:
        with session_factory() as db:
            org = Organization(name=f"DR Requeue Org {suffix}", slug=f"dr-requeue-{suffix}", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username=f"dr_rq_t_{suffix}",
                display_name="DR RQ Teacher",
                password_hash=pw_hash,
                role="teacher",
                status="active",
            )
            student = User(
                org_id=org.id,
                username=f"dr_rq_s_{suffix}",
                display_name="DR RQ Student",
                password_hash=pw_hash,
                role="student",
                status="active",
            )
            db.add_all([teacher, student])
            db.flush()

            prob_ok = Problem(
                problem_code=f"DRRQ-{suffix.upper()}",
                visibility="org_only",
                status="published",
                origin_org_id=org.id,
                created_by=teacher.id,
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            prob_missing = Problem(
                problem_code=f"DRNB-{suffix.upper()}",
                visibility="org_only",
                status="draft",
                origin_org_id=org.id,
                created_by=teacher.id,
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add_all([prob_ok, prob_missing])
            db.flush()

            spec = build_validated_bundle_from_files(
                [
                    ("1.in", b"2 3\n"),
                    ("1.out", b"5\n"),
                    ("2.in", b"100 250\n"),
                    ("2.out", b"350\n"),
                ],
                checker_mode="standard",
            )
            bundle, _ = create_test_bundle_for_problem(
                db,
                problem=prob_ok,
                uploaded_by=teacher.id,
                provenance="manual",
                spec=spec,
                testcases_dir=settings.testcases_dir,
                commit=False,
            )

            sub_requeue = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=prob_ok.id,
                judge_job_id=f"sub_{uuid.uuid4().hex}",
                language="cpp17",
                bundle_id=bundle.bundle_id,
                bundle_version=bundle.version,
                status="judging",
                passed_cases=1,
                total_cases=2,
                is_terminal=False,
                created_at=stale_time,
            )
            sub_missing = Submission(
                org_id=org.id,
                user_id=student.id,
                problem_id=prob_missing.id,
                judge_job_id=f"sub_{uuid.uuid4().hex}",
                language="cpp17",
                bundle_id=f"prob-{prob_missing.id}",
                bundle_version=1,
                status="pending",
                is_terminal=False,
                created_at=stale_time,
            )
            db.add_all([sub_requeue, sub_missing])
            db.flush()
            db.add(
                SubmissionDetail(
                    submission_id=sub_requeue.id,
                    source_code=CPP_APLUSB_AC,
                    case_results_json=[{"case_id": "1", "verdict": "WA"}],
                )
            )
            db.add(
                SubmissionDetail(
                    submission_id=sub_missing.id,
                    source_code=CPP_APLUSB_AC,
                )
            )
            db.commit()

            sub_requeue_id = sub_requeue.id
            sub_missing_id = sub_missing.id
            prob_ok_id = prob_ok.id
            student_id = student.id

        first = _run_reconcile_cli("--stale-minutes", "5", "--mode", "requeue", settings=settings)
        assert first["mode"] == "requeue"
        assert first["submissions_requeued"] == 1
        assert first["submissions_marked_se_missing_bundle"] == 1

        second = _run_reconcile_cli("--stale-minutes", "5", "--mode", "requeue", settings=settings)
        assert second["submissions_requeued"] == 0
        assert second["submissions_marked_se"] == 0

        def _poll_graded_ac() -> Submission | None:
            with session_factory() as db:
                sub = db.get(Submission, sub_requeue_id)
                if sub is not None and sub.is_terminal:
                    return sub
                return None

        graded = _wait_until(_poll_graded_ac, timeout_seconds=45.0)
        assert graded.status == "finished"
        assert graded.verdict == "AC"
        assert graded.passed_cases == 2
        assert graded.total_cases == 2

        with session_factory() as db:
            prob = db.get(Problem, prob_ok_id)
            ups = db.get(UserProblemStatus, (student_id, prob_ok_id))
            assert prob is not None
            assert prob.submission_count == 1
            assert prob.accepted_count == 1
            assert ups is not None
            assert ups.status == "ac"
            assert ups.attempt_count == 1

            missing_sub = db.get(Submission, sub_missing_id)
            missing_detail = db.get(SubmissionDetail, sub_missing_id)
            assert missing_sub is not None and missing_detail is not None
            assert missing_sub.status == "finished"
            assert missing_sub.verdict == "SE"
            assert missing_sub.is_terminal is True
            assert missing_detail.error_message == DR_SUBMISSION_BUNDLE_UNAVAILABLE_ERROR
    finally:
        redis_clients.close()
        engine.dispose()
