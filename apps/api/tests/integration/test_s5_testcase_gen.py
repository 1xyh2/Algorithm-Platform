from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import Organization, Problem, TestBundle, TestcaseGenJob, User
from app.modules.auth.passwords import hash_password
from app.modules.testcase_gen.staging_store import purge_expired_staging_dirs

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


@contextmanager
def _login(cookie_name: str, username: str, password: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=API_URL, timeout=30.0) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, resp.text
        assert cookie_name in client.cookies
        yield client


def _create_problem(
    client: httpx.Client,
    *,
    title: str,
    difficulty: str = "easy",
    time_limit_ms: int = 1000,
    samples: list[dict[str, str]] | None = None,
    extra_statements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    stmts: list[dict[str, Any]] = [
        {
            "lang": "en",
            "is_original": True,
            "title": title,
            "description_md": f"Solve {title}.",
            "input_format_md": "Input integers.",
            "output_format_md": "Output integer.",
            "constraints_and_hints_md": "$1 \\le n \\le 10^9$.",
            "samples": samples or [{"input": "2 3\n", "output": "5\n"}],
        }
    ]
    if extra_statements:
        stmts.extend(extra_statements)
    resp = client.post(
        "/api/v1/teach/problems",
        json={
            "visibility": "org_only",
            "difficulty": difficulty,
            "source_platform": "local",
            "time_limit_ms": time_limit_ms,
            "memory_limit_kb": 262144,
            "statements": stmts,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _wait_for_job_terminal(
    client: httpx.Client,
    problem_code: str,
    job_uuid: str,
    *,
    timeout_seconds: float = 90.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    terminal = {"succeeded", "halted_spj_required", "failed", "cancelled"}
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/teach/problems/{problem_code}/testcase-gen/{job_uuid}")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] in terminal:
            return last
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for job {job_uuid}; last={last}")


def _wait_for_submission_terminal(
    client: httpx.Client,
    submission_id: int,
    *,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/submissions/{submission_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] == "finished":
            return last
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for submission {submission_id}; last={last}")


@pytest.fixture(scope="module")
def s5_env() -> dict[str, Any]:
    settings = Settings()
    engine = create_db_engine(settings)
    suffix = uuid.uuid4().hex[:8]
    pw = "S5TestGen#2026"
    pw_hash = hash_password(pw)

    with Session(engine) as db:
        org_a = Organization(name=f"S5 Alpha {suffix}", slug=f"s5-alpha-{suffix}", status="active")
        org_b = Organization(name=f"S5 Beta {suffix}", slug=f"s5-beta-{suffix}", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        def mk_user(org_id: int, username: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=username,
                display_name=username,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        teacher_a = mk_user(org_a.id, f"s5_ta_{suffix}", "teacher")
        org_admin_a = mk_user(org_a.id, f"s5_oa_{suffix}", "org_admin")
        student_a = mk_user(org_a.id, f"s5_sa_{suffix}", "student")
        teacher_b = mk_user(org_b.id, f"s5_tb_{suffix}", "teacher")
        db.commit()

        data = {
            "settings": settings,
            "engine": engine,
            "suffix": suffix,
            "password": pw,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "teacher_a": teacher_a.username,
            "org_admin_a": org_admin_a.username,
            "student_a": student_a.username,
            "teacher_b": teacher_b.username,
        }

    yield data
    engine.dispose()


def test_ai_auto_happy_path_auto_publishes_and_grades_real_submission_ac(
    s5_env: dict[str, Any],
) -> None:
    settings: Settings = s5_env["settings"]
    engine = s5_env["engine"]
    pw = s5_env["password"]

    with (
        _login(settings.session_cookie_name, s5_env["teacher_a"], pw) as ta,
        _login(settings.session_cookie_name, s5_env["student_a"], pw) as sa,
        _login(settings.session_cookie_name, s5_env["teacher_b"], pw) as tb,
    ):
        with Session(engine) as db:
            org_before = db.get(Organization, s5_env["org_a_id"])
            assert org_before is not None
            storage_before = org_before.storage_used_bytes

        prob = _create_problem(
            ta,
            title="[SCENARIO:HAPPY_EASY] Add Two Integers",
            difficulty="easy",
            samples=[{"input": "2 3\n", "output": "5\n"}, {"input": "-4 9\n", "output": "5\n"}],
            extra_statements=[
                {
                    "lang": "zh",
                    "is_original": False,
                    "title": "[SCENARIO:SPJ_CONSTRUCTIVE] 翻译题面不应被读取",
                    "description_md": "此译文带有 SPJ 标签以验证仅读取原题面。",
                    "input_format_md": "输入",
                    "output_format_md": "输出",
                    "constraints_and_hints_md": "限制",
                    "samples": [{"input": "2 3\n", "output": "5\n"}],
                }
            ],
        )
        code = prob["problem_code"]
        assert prob["status"] == "draft"

        assert sa.post(f"/api/v1/teach/problems/{code}/testcase-gen", json={"mode": "ai_auto"}).status_code == 403
        assert tb.get(f"/api/v1/teach/problems/{code}/testcase-gen").status_code == 404
        assert tb.post(f"/api/v1/teach/problems/{code}/testcase-gen", json={"mode": "ai_auto"}).status_code == 404

        trig = ta.post(
            f"/api/v1/teach/problems/{code}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 20},
        )
        assert trig.status_code == 201, trig.text
        job = _wait_for_job_terminal(ta, code, trig.json()["job_uuid"])
        assert job["status"] == "succeeded", job
        assert job["result_bundle_id"] is not None
        assert job["repair_attempts"] == 0
        assert job["judge_batch_job_id"] and job["judge_batch_job_id"].startswith("br_")

        assert tb.get(f"/api/v1/teach/problems/{code}/testcase-gen/{job['job_uuid']}").status_code == 404

        detail = ta.get(f"/api/v1/teach/problems/{code}").json()
        assert detail["status"] == "published"
        assert detail["active_test_bundle"]["id"] == job["result_bundle_id"]
        assert detail["active_test_bundle"]["provenance"] == "ai_generated"
        assert detail["active_test_bundle"]["verified_by"] is None
        assert detail["active_test_bundle"]["testcase_count"] == 20

        with Session(engine) as db:
            bundle = db.get(TestBundle, job["result_bundle_id"])
            assert bundle is not None
            manifest_path = Path(settings.testcases_dir) / bundle.storage_path / "manifest.json"
            assert manifest_path.is_file()
            manifest = json.loads(manifest_path.read_text("utf-8"))
            assert len(manifest["cases"]) == 20
            org_after = db.get(Organization, s5_env["org_a_id"])
            assert org_after is not None
            assert org_after.storage_used_bytes >= storage_before + bundle.total_size_bytes

        sub_resp = sa.post(
            f"/api/v1/problems/{code}/submissions",
            json={
                "language": "cpp17",
                "source_code": "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<'\\n';return 0;}\n",
            },
        )
        assert sub_resp.status_code == 202, sub_resp.text
        sub_done = _wait_for_submission_terminal(sa, sub_resp.json()["id"])
        assert sub_done["verdict"] == "AC", sub_done
        assert len(sub_done["case_results"]) == 20


def test_ai_auto_spj_hard_crosscheck_repairs_and_runtime_margin_gates(
    s5_env: dict[str, Any],
) -> None:
    settings: Settings = s5_env["settings"]
    pw = s5_env["password"]

    with _login(settings.session_cookie_name, s5_env["teacher_a"], pw) as ta:
        spj_prob = _create_problem(ta, title="[SCENARIO:SPJ_CONSTRUCTIVE] Construct Any Permutation")
        r_spj = ta.post(
            f"/api/v1/teach/problems/{spj_prob['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 8},
        )
        assert r_spj.status_code == 201, r_spj.text
        j_spj = _wait_for_job_terminal(ta, spj_prob["problem_code"], r_spj.json()["job_uuid"])
        assert j_spj["status"] == "halted_spj_required", j_spj
        assert j_spj["error_code"] == "SPJ_REQUIRED"
        assert j_spj["result_bundle_id"] is None
        assert ta.get(f"/api/v1/teach/problems/{spj_prob['problem_code']}").json()["status"] == "draft"

        hard_ok = _create_problem(
            ta,
            title="[SCENARIO:HARD_BF_PASS] Sum 1 to N",
            difficulty="hard",
            samples=[{"input": "3\n", "output": "6\n"}, {"input": "5\n", "output": "15\n"}],
        )
        r_hok = ta.post(
            f"/api/v1/teach/problems/{hard_ok['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 10},
        )
        assert r_hok.status_code == 201, r_hok.text
        j_hok = _wait_for_job_terminal(ta, hard_ok["problem_code"], r_hok.json()["job_uuid"])
        assert j_hok["status"] == "succeeded", j_hok
        assert j_hok["brute_force_code"] is not None
        assert ta.get(f"/api/v1/teach/problems/{hard_ok['problem_code']}").json()["status"] == "published"

        hard_bad = _create_problem(
            ta,
            title="[SCENARIO:HARD_BF_MISMATCH] Buggy Sum 1 to N",
            difficulty="hard",
            samples=[{"input": "3\n", "output": "6\n"}, {"input": "5\n", "output": "15\n"}],
        )
        r_hbad = ta.post(
            f"/api/v1/teach/problems/{hard_bad['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 10},
        )
        assert r_hbad.status_code == 201, r_hbad.text
        j_hbad = _wait_for_job_terminal(ta, hard_bad["problem_code"], r_hbad.json()["job_uuid"])
        assert j_hbad["status"] == "failed", j_hbad
        assert j_hbad["error_code"] == "BRUTE_FORCE_MISMATCH"
        assert j_hbad["brute_force_code"] is not None
        assert j_hbad["solution_code"] is not None
        assert j_hbad["generator_code"] is not None
        assert ta.get(f"/api/v1/teach/problems/{hard_bad['problem_code']}").json()["status"] == "draft"

        rep_ok = _create_problem(ta, title="[SCENARIO:REPAIR_PASS_ON_2] Self Repair Success")
        r_rok = ta.post(
            f"/api/v1/teach/problems/{rep_ok['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 8},
        )
        assert r_rok.status_code == 201, r_rok.text
        j_rok = _wait_for_job_terminal(ta, rep_ok["problem_code"], r_rok.json()["job_uuid"])
        assert j_rok["status"] == "succeeded", j_rok
        assert j_rok["repair_attempts"] == 2
        assert ta.get(f"/api/v1/teach/problems/{rep_ok['problem_code']}").json()["status"] == "published"

        rep_fail = _create_problem(ta, title="[SCENARIO:REPAIR_FAIL_3] Self Repair Exhausted")
        r_rfail = ta.post(
            f"/api/v1/teach/problems/{rep_fail['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 8},
        )
        assert r_rfail.status_code == 201, r_rfail.text
        j_rfail = _wait_for_job_terminal(ta, rep_fail["problem_code"], r_rfail.json()["job_uuid"])
        assert j_rfail["status"] == "failed", j_rfail
        assert j_rfail["error_code"] == "SAMPLE_VERIFICATION_FAILED"
        assert j_rfail["repair_attempts"] == 2
        assert j_rfail["solution_code"] is not None
        assert j_rfail["diagnostic_log"] is not None
        assert ta.get(f"/api/v1/teach/problems/{rep_fail['problem_code']}").json()["status"] == "draft"

        slow_prob = _create_problem(
            ta,
            title="[SCENARIO:SLOW_LARGE_OVER_08X] Slow Reference Solution",
            time_limit_ms=1000,
        )
        r_slow = ta.post(
            f"/api/v1/teach/problems/{slow_prob['problem_code']}/testcase-gen",
            json={"mode": "ai_auto", "target_case_count": 6},
        )
        assert r_slow.status_code == 201, r_slow.text
        j_slow = _wait_for_job_terminal(ta, slow_prob["problem_code"], r_slow.json()["job_uuid"])
        assert j_slow["status"] == "failed", j_slow
        assert j_slow["error_code"] == "LARGE_RUNTIME_MARGIN_EXCEEDED"
        assert ta.get(f"/api/v1/teach/problems/{slow_prob['problem_code']}").json()["status"] == "draft"


def test_manual_generator_manual_inputs_importer_auto_queue_and_staging_gc(
    s5_env: dict[str, Any],
) -> None:
    settings: Settings = s5_env["settings"]
    engine = s5_env["engine"]
    pw = s5_env["password"]
    suffix = s5_env["suffix"]

    with (
        _login(settings.session_cookie_name, s5_env["teacher_a"], pw) as ta,
        _login(settings.session_cookie_name, s5_env["org_admin_a"], pw) as oa,
    ):
        mg_prob = _create_problem(ta, title="Manual Generator Sum")
        r_mg = ta.post(
            f"/api/v1/teach/problems/{mg_prob['problem_code']}/testcase-gen",
            json={
                "mode": "manual_generator",
                "target_case_count": 6,
                "generator_lang": "python3",
                "generator_code": "import sys\np=sys.stdin.read().split()\ns=int(p[1])\nprint(s, s+1)\n",
                "solution_lang": "cpp17",
                "solution_code": "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<'\\n';return 0;}\n",
            },
        )
        assert r_mg.status_code == 201, r_mg.text
        j_mg = _wait_for_job_terminal(ta, mg_prob["problem_code"], r_mg.json()["job_uuid"])
        assert j_mg["status"] == "succeeded", j_mg
        assert j_mg["result_bundle_id"] is not None
        mg_detail = ta.get(f"/api/v1/teach/problems/{mg_prob['problem_code']}").json()
        assert mg_detail["active_test_bundle"]["provenance"] == "manual"
        assert mg_detail["active_test_bundle"]["testcase_count"] == 6

        mi_prob = _create_problem(ta, title="Manual Inputs Sum")
        r_mi = ta.post(
            f"/api/v1/teach/problems/{mi_prob['problem_code']}/testcase-gen",
            json={
                "mode": "manual_inputs",
                "solution_lang": "cpp17",
                "solution_code": "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<'\\n';return 0;}\n",
                "manual_inputs": [
                    {"case_id": "001", "content": "10 20\n"},
                    {"case_id": "002", "content": "100 250\n"},
                ],
            },
        )
        assert r_mi.status_code == 201, r_mi.text
        j_mi = _wait_for_job_terminal(ta, mi_prob["problem_code"], r_mi.json()["job_uuid"])
        assert j_mi["status"] == "succeeded", j_mi
        mi_detail = ta.get(f"/api/v1/teach/problems/{mi_prob['problem_code']}").json()
        assert mi_detail["active_test_bundle"]["testcase_count"] == 2
        assert mi_detail["active_test_bundle"]["provenance"] == "manual"

        tok_resp = oa.post(
            "/api/v1/org/import-tokens",
            json={"name": f"TestGen Auto {suffix}", "default_visibility": "org_only"},
        )
        assert tok_resp.status_code == 201, tok_resp.text
        bearer = tok_resp.json()["token"]

        imp_resp = httpx.post(
            f"{API_URL}/api/v1/import/problems",
            headers={"Authorization": f"Bearer {bearer}"},
            json={
                "schema_version": "1.0",
                "auto_generate_tests": True,
                "problems": [
                    {
                        "source_platform": "codeforces",
                        "external_id": f"CF_AUTOGEN_{suffix}",
                        "statement_language": "en",
                        "title": "[SCENARIO:HAPPY_EASY] Imported AutoGen Problem",
                        "difficulty": "easy",
                        "time_limit_ms": 1000,
                        "memory_limit_kb": 262144,
                        "statement": {
                            "description": "Compute a + b.",
                            "input_format": "Two integers a and b.",
                            "output_format": "Single integer a + b.",
                            "constraints_and_hints": "$1 \\le a, b \\le 10^9$.",
                        },
                        "samples": [{"input": "7 8\n", "output": "15\n"}],
                    }
                ],
            },
            timeout=30.0,
        )
        assert imp_resp.status_code == 200, imp_resp.text
        imp_code = imp_resp.json()["items"][0]["problem_code"]

        jobs_list = ta.get(f"/api/v1/teach/problems/{imp_code}/testcase-gen").json()
        assert len(jobs_list["items"]) == 1
        auto_job = _wait_for_job_terminal(ta, imp_code, jobs_list["items"][0]["job_uuid"])
        assert auto_job["status"] == "succeeded", auto_job
        assert ta.get(f"/api/v1/teach/problems/{imp_code}").json()["status"] == "published"

        staging_root = Path(settings.effective_testgen_staging_dir())
        stale_dir = staging_root / f"gc-stale-{suffix}"
        fresh_dir = staging_root / f"gc-fresh-{suffix}"
        (stale_dir / "in").mkdir(parents=True, exist_ok=True)
        (fresh_dir / "in").mkdir(parents=True, exist_ok=True)
        stale_file = stale_dir / "in" / "001.in"
        fresh_file = fresh_dir / "in" / "001.in"
        stale_file.write_text("1 2\n", encoding="utf-8")
        fresh_file.write_text("3 4\n", encoding="utf-8")

        old_ts = time.time() - (26 * 3600)
        os.utime(stale_file, (old_ts, old_ts))
        os.utime(stale_dir / "in", (old_ts, old_ts))
        os.utime(stale_dir, (old_ts, old_ts))

        gc_report = purge_expired_staging_dirs(staging_root, ttl_hours=24)
        assert gc_report.removed_entries >= 1
        assert not stale_dir.exists()
        assert fresh_dir.exists()
        for child in (fresh_file, fresh_dir / "in", fresh_dir):
            if child.is_file():
                child.unlink()
            elif child.is_dir():
                child.rmdir()

        with Session(engine) as db:
            cnt = db.execute(select(TestcaseGenJob)).scalars().all()
            assert len(cnt) >= 9
