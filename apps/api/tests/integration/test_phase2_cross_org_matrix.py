from __future__ import annotations

import datetime as dt
import io
import json
import os
import secrets
import time
import zipfile
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.clock import normalize_utc_naive
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    TestBundle,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)

pytestmark = pytest.mark.integration

LOCKED_PHASE2_TABLES: frozenset[str] = frozenset(
    {
        "organizations",
        "users",
        "classes",
        "class_teachers",
        "class_students",
        "problems",
        "problem_statements",
        "topic_tags",
        "problem_topic_tags",
        "test_bundles",
        "media_assets",
        "workspace_nodes",
        "workspace_file_contents",
        "submissions",
        "submission_details",
        "user_problem_status",
        "user_daily_checkins",
        "attendance_sessions",
        "attendance_records",
        "attendance_audit_logs",
        "import_api_tokens",
        "testcase_gen_jobs",
        "audit_logs",
        "org_exports",
        "promotion_requests",
        "problem_edit_proposals",
        "data_issue_reports",
        "assignments",
        "assignment_problems",
        "assignment_targets",
        "contests",
        "contest_target_classes",
        "contest_problems",
        "contest_participants",
    }
)

CPP_TRIVIAL = "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<'\\n';return 0;}\n"


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._base_url = _api_base_url()
        self._client = httpx.Client(timeout=40.0, follow_redirects=False)
        self.session_id: str | None = None

    def __enter__(self) -> _SessionClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self._client.close()

    def _sync_cookie(self, response: httpx.Response) -> None:
        for header_val in response.headers.get_list("set-cookie"):
            parsed = SimpleCookie()
            parsed.load(header_val)
            morsel = parsed.get(self._cookie_name)
            if morsel is None:
                continue
            max_age = morsel["max-age"]
            if morsel.value == "" or (max_age and str(max_age).strip() == "0"):
                self.session_id = None
            else:
                self.session_id = morsel.value

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = dict(extra or {})
        if self.session_id:
            hdrs["Cookie"] = f"{self._cookie_name}={self.session_id}"
        return hdrs

    def request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        resp = self._client.request(
            method,
            f"{self._base_url}{path}",
            json=json,
            headers=self._headers(headers),
        )
        self._sync_cookie(resp)
        return resp

    def login(self, username: str, password: str) -> httpx.Response:
        return self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )


def test_phase2_schema_34_locked_tables_zero_triggers_and_alembic_head() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        with engine.connect() as conn:
            schema_name = settings.mysql_database
            tables = set(
                conn.execute(
                    text(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = :schema
                          AND table_name <> 'alembic_version'
                        """
                    ),
                    {"schema": schema_name},
                )
                .scalars()
                .all()
            )
            assert tables == LOCKED_PHASE2_TABLES, (
                f"Expected exact 34 locked Phase 2 tables. "
                f"Missing={LOCKED_PHASE2_TABLES - tables}, Extra={tables - LOCKED_PHASE2_TABLES}"
            )
            assert len(tables) == 34

            trigger_count = int(
                conn.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM information_schema.triggers
                        WHERE trigger_schema = :schema
                        """
                    ),
                    {"schema": schema_name},
                ).scalar_one()
            )
            assert trigger_count == 0, f"Expected 0 SQL triggers, found {trigger_count}"

            revisions = (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            )
            assert revisions == ["20261205_0014"], f"Unexpected alembic_version rows: {revisions}"

            sub_indexes = set(
                conn.execute(
                    text(
                        """
                        SELECT DISTINCT index_name
                        FROM information_schema.statistics
                        WHERE table_schema = :schema AND table_name = 'submissions'
                        """
                    ),
                    {"schema": schema_name},
                )
                .scalars()
                .all()
            )
            for required_idx in (
                "ix_submissions_org_id_created_at",
                "ix_submissions_context_problem_user_created",
                "ix_submissions_user_id_problem_id_verdict_created_at",
                "ix_submissions_org_id_user_id_created_at",
            ):
                assert required_idx in sub_indexes, f"Missing submissions index {required_idx}"
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def phase2_matrix_env() -> Iterator[dict[str, Any]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    run_seed(engine, settings)

    tag = secrets.token_hex(4)
    password = f"P2Matrix#{tag}"
    pw_hash = hash_password(password)
    now = normalize_utc_naive(utc_now())

    with Session(engine) as db:
        org_a = Organization(
            name=f"P2 Matrix Org A {tag}",
            slug=f"p2-a-{tag}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"P2 Matrix Org B {tag}",
            slug=f"p2-b-{tag}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def mk_user(org_id: int | None, uname: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=uname,
                display_name=uname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        sa = mk_user(None, f"p2_sa_{tag}", "super_admin")
        oa_a = mk_user(org_a.id, f"p2_oa_a_{tag}", "org_admin")
        t_a = mk_user(org_a.id, f"p2_t_a_{tag}", "teacher")
        s_a1 = mk_user(org_a.id, f"p2_s_a1_{tag}", "student")
        s_a2 = mk_user(org_a.id, f"p2_s_a2_{tag}", "student")

        oa_b = mk_user(org_b.id, f"p2_oa_b_{tag}", "org_admin")
        t_b = mk_user(org_b.id, f"p2_t_b_{tag}", "teacher")
        s_b = mk_user(org_b.id, f"p2_s_b_{tag}", "student")

        cls_a = Classroom(org_id=org_a.id, name=f"P2 Class A {tag}", status="active")
        cls_b = Classroom(org_id=org_b.id, name=f"P2 Class B {tag}", status="active")
        db.add_all([cls_a, cls_b])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a.id, teacher_id=t_a.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a.id, student_id=s_a1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a.id, student_id=s_a2.id, org_id=org_a.id),
                ClassTeacher(class_id=cls_b.id, teacher_id=t_b.id, org_id=org_b.id),
                ClassStudent(class_id=cls_b.id, student_id=s_b.id, org_id=org_b.id),
            ]
        )

        def mk_problem(
            *,
            org: Organization,
            creator: User,
            visibility: str,
            status: str,
        ) -> tuple[Problem, TestBundle]:
            p = Problem(
                problem_code=f"__p2_{secrets.token_hex(4)}",
                visibility=visibility,
                status="draft",
                origin_org_id=org.id,
                created_by=creator.id,
                source_platform="local",
                external_id=f"p2_{secrets.token_hex(5)}",
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add(p)
            db.flush()
            p.problem_code = f"P{1000 + p.id}"
            db.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    is_original=True,
                    title=f"P2 {org.slug} {visibility} {tag}",
                    description_md="Compute $a + b$.",
                    input_format_md="Two integers.",
                    output_format_md="One integer.",
                    constraints_and_hints_md="1 <= a, b <= 10^9",
                    samples_json=[{"input": "1 2\n", "output": "3\n"}],
                )
            )
            db.flush()
            spec = build_validated_bundle_from_files([("1.in", b"1 2\n"), ("1.out", b"3\n")])
            bundle, _ = create_test_bundle_for_problem(
                db,
                problem=p,
                uploaded_by=creator.id,
                provenance="manual",
                spec=spec,
                testcases_dir=settings.testcases_dir,
                commit=False,
            )
            p.status = status
            db.flush()
            return p, bundle

        prob_a_org, bundle_a_org = mk_problem(
            org=org_a, creator=t_a, visibility="org_only", status="published"
        )
        prob_a_priv, bundle_a_priv = mk_problem(
            org=org_a, creator=t_a, visibility="private", status="published"
        )
        prob_b_org, _bundle_b_org = mk_problem(
            org=org_b, creator=t_b, visibility="org_only", status="published"
        )

        sub_a_practice = Submission(
            org_id=org_a.id,
            user_id=s_a1.id,
            problem_id=prob_a_org.id,
            judge_job_id=f"sub_p2_a_{secrets.token_hex(8)}",
            context_type="practice",
            language="cpp20",
            bundle_id=bundle_a_org.bundle_id,
            bundle_version=bundle_a_org.version,
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
            created_at=now,
            finished_at=now,
        )
        db.add(sub_a_practice)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub_a_practice.id, source_code=CPP_TRIVIAL))
        db.add(
            UserProblemStatus(
                org_id=org_a.id,
                user_id=s_a1.id,
                problem_id=prob_a_org.id,
                status="ac",
                first_ac_at=now,
                attempt_count=1,
            )
        )

        contest_a_finalized = Contest(
            org_id=org_a.id,
            title=f"Org A Finalized Contest {tag}",
            description="Finalized upsolving fixture",
            created_by=t_a.id,
            scoring_mode="cf",
            enrollment_mode="classes",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            freeze_minutes_before_end=0,
            upsolving_enabled=True,
            is_exam_mode=False,
            finalized_at=now - dt.timedelta(minutes=55),
            standings_version=1,
            created_at=now - dt.timedelta(hours=4),
            updated_at=now - dt.timedelta(minutes=55),
        )
        db.add(contest_a_finalized)
        db.flush()
        db.add(
            ContestTargetClass(
                contest_id=contest_a_finalized.id,
                org_id=org_a.id,
                class_id=cls_a.id,
                created_at=now,
            )
        )
        db.add(
            ContestProblem(
                contest_id=contest_a_finalized.id,
                problem_id=prob_a_priv.id,
                org_id=org_a.id,
                label="A",
                sort_order=0,
                max_score=500,
                wrong_penalty=50,
                pinned_bundle_id=bundle_a_priv.bundle_id,
                pinned_bundle_version=bundle_a_priv.version,
                pinned_time_limit_ms=prob_a_priv.time_limit_ms,
                pinned_memory_limit_kb=prob_a_priv.memory_limit_kb,
                pinned_at=now - dt.timedelta(hours=3),
                created_at=now - dt.timedelta(hours=4),
                updated_at=now - dt.timedelta(hours=3),
            )
        )
        db.add(
            ContestParticipant(
                contest_id=contest_a_finalized.id,
                user_id=s_a1.id,
                org_id=org_a.id,
                enrolled_via="class",
                participation_status="active",
                submission_count=1,
                score=500,
                solved_count=1,
                penalty=0,
                final_rank=1,
                total_participants=1,
                final_score=500,
                is_finalized=True,
                finalized_at=now - dt.timedelta(minutes=55),
                joined_at=now - dt.timedelta(hours=3),
                updated_at=now - dt.timedelta(minutes=55),
            )
        )
        db.commit()

        data = {
            "settings": settings,
            "tag": tag,
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "cls_a_id": cls_a.id,
            "cls_b_id": cls_b.id,
            "sa": sa.username,
            "oa_a": oa_a.username,
            "t_a": t_a.username,
            "s_a1": s_a1.username,
            "s_a1_id": s_a1.id,
            "s_a2": s_a2.username,
            "s_a2_id": s_a2.id,
            "oa_b": oa_b.username,
            "t_b": t_b.username,
            "s_b": s_b.username,
            "s_b_id": s_b.id,
            "prob_a_org_id": prob_a_org.id,
            "prob_a_org_code": prob_a_org.problem_code,
            "prob_a_priv_id": prob_a_priv.id,
            "prob_a_priv_code": prob_a_priv.problem_code,
            "prob_b_org_id": prob_b_org.id,
            "prob_b_org_code": prob_b_org.problem_code,
            "contest_a_finalized_id": contest_a_finalized.id,
        }

    try:
        yield data
    finally:
        redis_clients.close()
        engine.dispose()


def test_phase2_complete_cross_organization_404_matrix(phase2_matrix_env: dict[str, Any]) -> None:
    cookie_name = phase2_matrix_env["settings"].session_cookie_name
    pw = phase2_matrix_env["password"]
    tag = phase2_matrix_env["tag"]
    org_a_id = phase2_matrix_env["org_a_id"]
    org_b_id = phase2_matrix_env["org_b_id"]
    org_b_hdr = {"X-Acting-Org-Id": str(org_b_id)}

    cls_a_id = phase2_matrix_env["cls_a_id"]
    cls_b_id = phase2_matrix_env["cls_b_id"]
    s_a1_id = phase2_matrix_env["s_a1_id"]
    s_a1_user = phase2_matrix_env["s_a1"]
    s_a2_id = phase2_matrix_env["s_a2_id"]
    s_b_id = phase2_matrix_env["s_b_id"]
    prob_a_org_id = phase2_matrix_env["prob_a_org_id"]
    prob_a_org_code = phase2_matrix_env["prob_a_org_code"]
    prob_a_priv_id = phase2_matrix_env["prob_a_priv_id"]
    prob_a_priv_code = phase2_matrix_env["prob_a_priv_code"]
    prob_b_org_id = phase2_matrix_env["prob_b_org_id"]
    contest_a_finalized_id = phase2_matrix_env["contest_a_finalized_id"]

    now = normalize_utc_naive(utc_now())
    future_due = (now + dt.timedelta(hours=4)).isoformat() + "Z"
    running_start = (now - dt.timedelta(minutes=20)).isoformat() + "Z"
    running_end = (now + dt.timedelta(minutes=40)).isoformat() + "Z"
    future_start = (now + dt.timedelta(hours=2)).isoformat() + "Z"
    future_end = (now + dt.timedelta(hours=4)).isoformat() + "Z"
    open_access_code = f"ORGA_SECRET_{tag}"

    with (
        _SessionClient(cookie_name) as c_oaa,
        _SessionClient(cookie_name) as c_ta,
        _SessionClient(cookie_name) as c_sa1_dev1,
        _SessionClient(cookie_name) as c_sa1_dev2,
        _SessionClient(cookie_name) as c_oab,
        _SessionClient(cookie_name) as c_tb,
        _SessionClient(cookie_name) as c_sb,
        _SessionClient(cookie_name) as c_super,
    ):
        assert c_oaa.login(phase2_matrix_env["oa_a"], pw).status_code == 200
        assert c_ta.login(phase2_matrix_env["t_a"], pw).status_code == 200
        assert c_sa1_dev1.login(s_a1_user, pw).status_code == 200
        assert c_oab.login(phase2_matrix_env["oa_b"], pw).status_code == 200
        assert c_tb.login(phase2_matrix_env["t_b"], pw).status_code == 200
        assert c_sb.login(phase2_matrix_env["s_b"], pw).status_code == 200
        assert c_super.login(phase2_matrix_env["sa"], pw).status_code == 200

        asgn_a_draft_resp = c_ta.request(
            "POST",
            "/api/v1/teach/assignments",
            json={
                "title": f"Org A Draft Assignment {tag}",
                "due_at": future_due,
                "hard_deadline": False,
                "problem_ids": [prob_a_org_id],
                "class_ids": [cls_a_id],
            },
        )
        assert asgn_a_draft_resp.status_code == 201, asgn_a_draft_resp.text
        asgn_a_draft_id = asgn_a_draft_resp.json()["id"]

        asgn_a_pub_resp = c_ta.request(
            "POST",
            "/api/v1/teach/assignments",
            json={
                "title": f"Org A Published Assignment {tag}",
                "due_at": future_due,
                "hard_deadline": False,
                "problem_ids": [prob_a_org_id],
                "class_ids": [cls_a_id],
                "student_ids": [s_a2_id],
            },
        )
        assert asgn_a_pub_resp.status_code == 201, asgn_a_pub_resp.text
        asgn_a_pub_id = asgn_a_pub_resp.json()["id"]
        assert c_ta.request("POST", f"/api/v1/teach/assignments/{asgn_a_pub_id}/publish").status_code == 200

        asgn_b_pub_resp = c_tb.request(
            "POST",
            "/api/v1/teach/assignments",
            json={
                "title": f"Org B Published Assignment {tag}",
                "due_at": future_due,
                "hard_deadline": False,
                "problem_ids": [prob_b_org_id],
                "class_ids": [cls_b_id],
            },
        )
        assert asgn_b_pub_resp.status_code == 201, asgn_b_pub_resp.text
        asgn_b_pub_id = asgn_b_pub_resp.json()["id"]
        assert c_tb.request("POST", f"/api/v1/teach/assignments/{asgn_b_pub_id}/publish").status_code == 200

        contest_a_draft_resp = c_ta.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": f"Org A Draft Contest {tag}",
                "scoring_mode": "icpc",
                "enrollment_mode": "whitelist",
                "start_at": future_start,
                "end_at": future_end,
                "problems": [{"problem_id": prob_a_priv_id, "label": "A", "max_score": 100}],
                "whitelist_user_ids": [s_a1_id],
            },
        )
        assert contest_a_draft_resp.status_code == 201, contest_a_draft_resp.text
        contest_a_draft_id = contest_a_draft_resp.json()["id"]

        contest_a_open_resp = c_ta.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": f"Org A Running Open CF Contest {tag}",
                "scoring_mode": "cf",
                "enrollment_mode": "org_open",
                "access_code": open_access_code,
                "start_at": running_start,
                "end_at": running_end,
                "freeze_minutes_before_end": 50,
                "problems": [{"problem_id": prob_a_priv_id, "label": "A", "max_score": 500}],
            },
        )
        assert contest_a_open_resp.status_code == 201, contest_a_open_resp.text
        contest_a_open_id = contest_a_open_resp.json()["id"]
        assert c_ta.request("POST", f"/api/v1/teach/contests/{contest_a_open_id}/publish").status_code == 200

        contest_a_exam_resp = c_ta.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": f"Org A Running Exam Contest {tag}",
                "scoring_mode": "oi",
                "enrollment_mode": "classes",
                "start_at": running_start,
                "end_at": running_end,
                "is_exam_mode": True,
                "lock_workspace_tree": True,
                "single_device_lock": True,
                "class_ids": [cls_a_id],
                "problems": [{"problem_id": prob_a_priv_id, "label": "A", "max_score": 100}],
            },
        )
        assert contest_a_exam_resp.status_code == 201, contest_a_exam_resp.text
        contest_a_exam_id = contest_a_exam_resp.json()["id"]
        assert c_ta.request("POST", f"/api/v1/teach/contests/{contest_a_exam_id}/publish").status_code == 200

        enter_resp = c_sa1_dev1.request("POST", f"/api/v1/contests/{contest_a_exam_id}/enter")
        assert enter_resp.status_code == 200, enter_resp.text
        assert c_sa1_dev2.login(s_a1_user, pw).status_code == 200
        assert c_sa1_dev2.request("POST", f"/api/v1/contests/{contest_a_exam_id}/enter").status_code == 200

        contest_b_resp = c_tb.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": f"Org B Running Contest {tag}",
                "scoring_mode": "ioi",
                "enrollment_mode": "classes",
                "start_at": running_start,
                "end_at": running_end,
                "class_ids": [cls_b_id],
                "problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}],
            },
        )
        assert contest_b_resp.status_code == 201, contest_b_resp.text
        contest_b_id = contest_b_resp.json()["id"]
        assert c_tb.request("POST", f"/api/v1/teach/contests/{contest_b_id}/publish").status_code == 200

        exp_a_resp = c_oaa.request("POST", "/api/v1/org/exports")
        assert exp_a_resp.status_code == 201, exp_a_resp.text
        org_a_export_id = exp_a_resp.json()["public_id"]

        deadline = time.monotonic() + 35.0
        while time.monotonic() < deadline:
            chk = c_oaa.request("GET", f"/api/v1/org/exports/{org_a_export_id}")
            if chk.status_code == 200 and chk.json()["status"] == "ready":
                break
            time.sleep(0.25)

        checks: list[
            tuple[str, _SessionClient, str, str, object | None, dict[str, str] | None]
        ] = [
            (
                "assignments/create_xclass_tb",
                c_tb,
                "POST",
                "/api/v1/teach/assignments",
                {"title": "Hijack Class", "class_ids": [cls_a_id], "problem_ids": [prob_b_org_id]},
                None,
            ),
            (
                "assignments/create_xstudent_tb",
                c_tb,
                "POST",
                "/api/v1/teach/assignments",
                {"title": "Hijack Student", "student_ids": [s_a1_id], "problem_ids": [prob_b_org_id]},
                None,
            ),
            (
                "assignments/create_xprob_tb",
                c_tb,
                "POST",
                "/api/v1/teach/assignments",
                {"title": "Hijack Problem", "class_ids": [cls_b_id], "problem_ids": [prob_a_org_id]},
                None,
            ),
            (
                "assignments/list_xclass_tb",
                c_tb,
                "GET",
                f"/api/v1/teach/assignments?class_id={cls_a_id}",
                None,
                None,
            ),
            (
                "assignments/list_xclass_oab",
                c_oab,
                "GET",
                f"/api/v1/teach/assignments?class_id={cls_a_id}",
                None,
                None,
            ),
            (
                "assignments/list_xclass_super_b",
                c_super,
                "GET",
                f"/api/v1/teach/assignments?class_id={cls_a_id}",
                None,
                org_b_hdr,
            ),
            ("assignments/get_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}", None, None),
            ("assignments/get_oab", c_oab, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}", None, None),
            ("assignments/get_super_b", c_super, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}", None, org_b_hdr),
            ("assignments/patch_tb", c_tb, "PATCH", f"/api/v1/teach/assignments/{asgn_a_pub_id}", {"title": "Hijacked"}, None),
            ("assignments/patch_oab", c_oab, "PATCH", f"/api/v1/teach/assignments/{asgn_a_pub_id}", {"title": "Hijacked"}, None),
            ("assignments/patch_super_b", c_super, "PATCH", f"/api/v1/teach/assignments/{asgn_a_pub_id}", {"title": "Hijacked"}, org_b_hdr),
            ("assignments/publish_tb", c_tb, "POST", f"/api/v1/teach/assignments/{asgn_a_draft_id}/publish", None, None),
            ("assignments/publish_oab", c_oab, "POST", f"/api/v1/teach/assignments/{asgn_a_draft_id}/publish", None, None),
            ("assignments/publish_super_b", c_super, "POST", f"/api/v1/teach/assignments/{asgn_a_draft_id}/publish", None, org_b_hdr),
            ("assignments/archive_tb", c_tb, "POST", f"/api/v1/teach/assignments/{asgn_a_pub_id}/archive", None, None),
            ("assignments/archive_oab", c_oab, "POST", f"/api/v1/teach/assignments/{asgn_a_pub_id}/archive", None, None),
            ("assignments/archive_super_b", c_super, "POST", f"/api/v1/teach/assignments/{asgn_a_pub_id}/archive", None, org_b_hdr),
            ("assignments/put_problems_tb", c_tb, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/problems", {"problem_ids": [prob_b_org_id]}, None),
            ("assignments/put_problems_oab", c_oab, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/problems", {"problem_ids": [prob_b_org_id]}, None),
            ("assignments/put_problems_super_b", c_super, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/problems", {"problem_ids": [prob_b_org_id]}, org_b_hdr),
            ("assignments/put_targets_tb", c_tb, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/targets", {"class_ids": [cls_b_id], "student_ids": []}, None),
            ("assignments/put_targets_oab", c_oab, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/targets", {"class_ids": [cls_b_id], "student_ids": []}, None),
            ("assignments/put_targets_super_b", c_super, "PUT", f"/api/v1/teach/assignments/{asgn_a_draft_id}/targets", {"class_ids": [cls_b_id], "student_ids": []}, org_b_hdr),
            ("assignments/matrix_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix", None, None),
            ("assignments/matrix_oab", c_oab, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix", None, None),
            ("assignments/matrix_super_b", c_super, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix", None, org_b_hdr),
            ("assignments/matrix_xclass_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_b_pub_id}/matrix?class_id={cls_a_id}", None, None),
            ("assignments/csv_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix/export.csv", None, None),
            ("assignments/csv_oab", c_oab, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix/export.csv", None, None),
            ("assignments/csv_super_b", c_super, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/matrix/export.csv", None, org_b_hdr),
            ("assignments/csv_xclass_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_b_pub_id}/matrix/export.csv?class_id={cls_a_id}", None, None),
            ("assignments/cell_subs_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/students/{s_a1_id}/problems/{prob_a_org_id}/submissions", None, None),
            ("assignments/cell_subs_oab", c_oab, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/students/{s_a1_id}/problems/{prob_a_org_id}/submissions", None, None),
            ("assignments/cell_subs_super_b", c_super, "GET", f"/api/v1/teach/assignments/{asgn_a_pub_id}/students/{s_a1_id}/problems/{prob_a_org_id}/submissions", None, org_b_hdr),
            ("assignments/cell_subs_xstudent_tb", c_tb, "GET", f"/api/v1/teach/assignments/{asgn_b_pub_id}/students/{s_a1_id}/problems/{prob_b_org_id}/submissions", None, None),
            ("assignments/student_get_sb", c_sb, "GET", f"/api/v1/assignments/{asgn_a_pub_id}", None, None),
            ("assignments/student_get_tb", c_tb, "GET", f"/api/v1/assignments/{asgn_a_pub_id}", None, None),
            ("assignments/student_get_oab", c_oab, "GET", f"/api/v1/assignments/{asgn_a_pub_id}", None, None),
            (
                "contests/create_xclass_tb",
                c_tb,
                "POST",
                "/api/v1/teach/contests",
                {
                    "title": "Hijack Contest Class",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "start_at": future_start,
                    "end_at": future_end,
                    "class_ids": [cls_a_id],
                    "problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}],
                },
                None,
            ),
            (
                "contests/create_xwhitelist_tb",
                c_tb,
                "POST",
                "/api/v1/teach/contests",
                {
                    "title": "Hijack Contest Whitelist",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "whitelist",
                    "start_at": future_start,
                    "end_at": future_end,
                    "whitelist_user_ids": [s_a1_id],
                    "problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}],
                },
                None,
            ),
            (
                "contests/create_xprob_tb",
                c_tb,
                "POST",
                "/api/v1/teach/contests",
                {
                    "title": "Hijack Contest Private Problem",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "start_at": future_start,
                    "end_at": future_end,
                    "class_ids": [cls_b_id],
                    "problems": [{"problem_id": prob_a_priv_id, "label": "A", "max_score": 100}],
                },
                None,
            ),
            ("contests/list_xclass_tb", c_tb, "GET", f"/api/v1/teach/contests?class_id={cls_a_id}", None, None),
            ("contests/list_xclass_oab", c_oab, "GET", f"/api/v1/teach/contests?class_id={cls_a_id}", None, None),
            ("contests/list_xclass_super_b", c_super, "GET", f"/api/v1/teach/contests?class_id={cls_a_id}", None, org_b_hdr),
            ("contests/get_tb", c_tb, "GET", f"/api/v1/teach/contests/{contest_a_open_id}", None, None),
            ("contests/get_oab", c_oab, "GET", f"/api/v1/teach/contests/{contest_a_open_id}", None, None),
            ("contests/get_super_b", c_super, "GET", f"/api/v1/teach/contests/{contest_a_open_id}", None, org_b_hdr),
            ("contests/patch_tb", c_tb, "PATCH", f"/api/v1/teach/contests/{contest_a_draft_id}", {"title": "Hijacked"}, None),
            ("contests/patch_oab", c_oab, "PATCH", f"/api/v1/teach/contests/{contest_a_draft_id}", {"title": "Hijacked"}, None),
            ("contests/patch_super_b", c_super, "PATCH", f"/api/v1/teach/contests/{contest_a_draft_id}", {"title": "Hijacked"}, org_b_hdr),
            ("contests/put_problems_tb", c_tb, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/problems", {"problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}]}, None),
            ("contests/put_problems_oab", c_oab, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/problems", {"problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}]}, None),
            ("contests/put_problems_super_b", c_super, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/problems", {"problems": [{"problem_id": prob_b_org_id, "label": "A", "max_score": 100}]}, org_b_hdr),
            ("contests/put_target_classes_tb", c_tb, "PUT", f"/api/v1/teach/contests/{contest_a_exam_id}/target-classes", {"class_ids": [cls_b_id]}, None),
            ("contests/put_target_classes_oab", c_oab, "PUT", f"/api/v1/teach/contests/{contest_a_exam_id}/target-classes", {"class_ids": [cls_b_id]}, None),
            ("contests/put_target_classes_super_b", c_super, "PUT", f"/api/v1/teach/contests/{contest_a_exam_id}/target-classes", {"class_ids": [cls_b_id]}, org_b_hdr),
            ("contests/put_whitelist_tb", c_tb, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/whitelist", {"user_ids": [s_b_id]}, None),
            ("contests/put_whitelist_oab", c_oab, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/whitelist", {"user_ids": [s_b_id]}, None),
            ("contests/put_whitelist_super_b", c_super, "PUT", f"/api/v1/teach/contests/{contest_a_draft_id}/whitelist", {"user_ids": [s_b_id]}, org_b_hdr),
            ("contests/publish_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_draft_id}/publish", None, None),
            ("contests/publish_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_draft_id}/publish", None, None),
            ("contests/publish_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_draft_id}/publish", None, org_b_hdr),
            ("contests/extend_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/extend", {"add_minutes": 10}, None),
            ("contests/extend_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/extend", {"add_minutes": 10}, None),
            ("contests/extend_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/extend", {"add_minutes": 10}, org_b_hdr),
            ("contests/unfreeze_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/unfreeze", None, None),
            ("contests/unfreeze_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/unfreeze", None, None),
            ("contests/unfreeze_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/unfreeze", None, org_b_hdr),
            ("contests/rejudge_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge", {}, None),
            ("contests/rejudge_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge", {}, None),
            ("contests/rejudge_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge", {}, org_b_hdr),
            ("contests/rejudge_status_tb", c_tb, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge/status", None, None),
            ("contests/rejudge_status_oab", c_oab, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge/status", None, None),
            ("contests/rejudge_status_super_b", c_super, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/rejudge/status", None, org_b_hdr),
            ("contests/announce_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/announcements", {"content": "xorg"}, None),
            ("contests/announce_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/announcements", {"content": "xorg"}, None),
            ("contests/announce_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_open_id}/announcements", {"content": "xorg"}, org_b_hdr),
            ("contests/teach_subs_tb", c_tb, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/submissions", None, None),
            ("contests/teach_subs_oab", c_oab, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/submissions", None, None),
            ("contests/teach_subs_super_b", c_super, "GET", f"/api/v1/teach/contests/{contest_a_open_id}/submissions", None, org_b_hdr),
            ("contests/proctor_tb", c_tb, "GET", f"/api/v1/teach/contests/{contest_a_exam_id}/proctor", None, None),
            ("contests/proctor_oab", c_oab, "GET", f"/api/v1/teach/contests/{contest_a_exam_id}/proctor", None, None),
            ("contests/proctor_super_b", c_super, "GET", f"/api/v1/teach/contests/{contest_a_exam_id}/proctor", None, org_b_hdr),
            ("contests/ack_alerts_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_a_exam_id}/participants/{s_a1_id}/acknowledge-alerts", None, None),
            ("contests/ack_alerts_oab", c_oab, "POST", f"/api/v1/teach/contests/{contest_a_exam_id}/participants/{s_a1_id}/acknowledge-alerts", None, None),
            ("contests/ack_alerts_super_b", c_super, "POST", f"/api/v1/teach/contests/{contest_a_exam_id}/participants/{s_a1_id}/acknowledge-alerts", None, org_b_hdr),
            ("contests/ack_alerts_xuser_tb", c_tb, "POST", f"/api/v1/teach/contests/{contest_b_id}/participants/{s_a1_id}/acknowledge-alerts", None, None),
            ("contests/student_get_open_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_open_id}", None, None),
            ("contests/student_get_exam_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_exam_id}", None, None),
            ("contests/student_get_open_tb", c_tb, "GET", f"/api/v1/contests/{contest_a_open_id}", None, None),
            ("contests/student_get_open_oab", c_oab, "GET", f"/api/v1/contests/{contest_a_open_id}", None, None),
            ("contests/exam_enter_sb", c_sb, "POST", f"/api/v1/contests/{contest_a_exam_id}/enter", None, None),
            ("contests/exam_enter_tb", c_tb, "POST", f"/api/v1/contests/{contest_a_exam_id}/enter", None, None),
            ("contests/register_open_sb", c_sb, "POST", f"/api/v1/contests/{contest_a_open_id}/register", {"access_code": open_access_code}, None),
            ("contests/register_open_tb", c_tb, "POST", f"/api/v1/contests/{contest_a_open_id}/register", {"access_code": open_access_code}, None),
            ("contests/problem_get_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_open_id}/problems/A", None, None),
            ("contests/problem_get_tb", c_tb, "GET", f"/api/v1/contests/{contest_a_open_id}/problems/A", None, None),
            ("contests/problem_get_oab", c_oab, "GET", f"/api/v1/contests/{contest_a_open_id}/problems/A", None, None),
            ("contests/problem_submit_sb", c_sb, "POST", f"/api/v1/contests/{contest_a_open_id}/problems/A/submissions", {"language": "cpp20", "source_code": CPP_TRIVIAL}, None),
            ("contests/standings_open_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_open_id}/standings", None, None),
            ("contests/standings_exam_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_exam_id}/standings", None, None),
            ("contests/standings_open_tb", c_tb, "GET", f"/api/v1/contests/{contest_a_open_id}/standings", None, None),
            ("contests/standings_open_oab", c_oab, "GET", f"/api/v1/contests/{contest_a_open_id}/standings", None, None),
            ("contests/standings_open_super_b", c_super, "GET", f"/api/v1/contests/{contest_a_open_id}/standings", None, org_b_hdr),
            ("contests/upsolve_submit_sb", c_sb, "POST", f"/api/v1/contests/{contest_a_finalized_id}/problems/A/upsolve-submissions", {"language": "cpp20", "source_code": CPP_TRIVIAL}, None),
            ("contests/student_subs_sb", c_sb, "GET", f"/api/v1/contests/{contest_a_open_id}/submissions", None, None),
            ("contests/student_subs_tb", c_tb, "GET", f"/api/v1/contests/{contest_a_open_id}/submissions", None, None),
            ("contests/student_subs_oab", c_oab, "GET", f"/api/v1/contests/{contest_a_open_id}/submissions", None, None),
            ("problems/private_direct_sb", c_sb, "GET", f"/api/v1/problems/{prob_a_priv_code}", None, None),
            ("problems/org_only_direct_sb", c_sb, "GET", f"/api/v1/problems/{prob_a_org_code}", None, None),
            ("custom_runs/private_sb", c_sb, "POST", "/api/v1/custom-runs", {"language": "cpp20", "source_code": CPP_TRIVIAL, "stdin": "1 2\n", "problem_code": prob_a_priv_code}, None),
            ("profiles/analytics_sb", c_sb, "GET", f"/api/v1/profiles/{s_a1_user}/analytics", None, None),
            ("profiles/analytics_tb", c_tb, "GET", f"/api/v1/profiles/{s_a1_user}/analytics", None, None),
            ("profiles/analytics_oab", c_oab, "GET", f"/api/v1/profiles/{s_a1_user}/analytics", None, None),
            ("profiles/analytics_super_b", c_super, "GET", f"/api/v1/profiles/{s_a1_user}/analytics", None, org_b_hdr),
            ("profiles/report_csv_sb", c_sb, "GET", f"/api/v1/profiles/{s_a1_user}/report.csv", None, None),
            ("profiles/report_csv_tb", c_tb, "GET", f"/api/v1/profiles/{s_a1_user}/report.csv", None, None),
            ("profiles/report_csv_oab", c_oab, "GET", f"/api/v1/profiles/{s_a1_user}/report.csv", None, None),
            ("profiles/report_csv_super_b", c_super, "GET", f"/api/v1/profiles/{s_a1_user}/report.csv", None, org_b_hdr),
            ("profiles/analytics_xclass_sb", c_sb, "GET", f"/api/v1/profiles/{phase2_matrix_env['s_b']}/analytics?class_id={cls_a_id}", None, None),
            ("profiles/analytics_xclass_tb", c_tb, "GET", f"/api/v1/profiles/{phase2_matrix_env['s_b']}/analytics?class_id={cls_a_id}", None, None),
            ("homepages/teach_xclass_tb", c_tb, "GET", f"/api/v1/home/teach?class_id={cls_a_id}", None, None),
            ("homepages/teach_xclass_oab", c_oab, "GET", f"/api/v1/home/teach?class_id={cls_a_id}", None, None),
            ("homepages/teach_xclass_super_b", c_super, "GET", f"/api/v1/home/teach?class_id={cls_a_id}", None, org_b_hdr),
            ("org_exports/get_oab", c_oab, "GET", f"/api/v1/org/exports/{org_a_export_id}", None, None),
            ("org_exports/get_super_b", c_super, "GET", f"/api/v1/org/exports/{org_a_export_id}", None, org_b_hdr),
            ("org_exports/download_oab", c_oab, "GET", f"/api/v1/org/exports/{org_a_export_id}/download", None, None),
            ("org_exports/download_super_b", c_super, "GET", f"/api/v1/org/exports/{org_a_export_id}/download", None, org_b_hdr),
            ("org_exports/admin_xorg_get", c_super, "GET", f"/api/v1/admin/organizations/{org_b_id}/exports/{org_a_export_id}", None, None),
            ("org_exports/admin_xorg_download", c_super, "GET", f"/api/v1/admin/organizations/{org_b_id}/exports/{org_a_export_id}/download", None, None),
        ]

        failures: list[str] = []
        for label, client, method, path, payload, hdrs in checks:
            resp = client.request(method, path, json=payload, headers=hdrs)
            if resp.status_code != 404:
                failures.append(
                    f"{label} ({method} {path}): expected 404, got {resp.status_code} ({resp.text[:160]})"
                )

        assert not failures, "Phase 2 cross-organization 404 matrix failures:\n" + "\n".join(failures)

        org_a_asgn_ids = {asgn_a_draft_id, asgn_a_pub_id}
        org_a_contest_ids = {
            contest_a_draft_id,
            contest_a_open_id,
            contest_a_exam_id,
            contest_a_finalized_id,
        }

        for client, hdrs in ((c_tb, None), (c_oab, None), (c_super, org_b_hdr)):
            asgn_list = client.request("GET", "/api/v1/teach/assignments", headers=hdrs)
            assert asgn_list.status_code == 200, asgn_list.text
            for item in asgn_list.json()["items"]:
                assert item["id"] not in org_a_asgn_ids, f"Leaked Org A assignment: {item}"
                assert item["org_id"] == org_b_id

            contest_list = client.request("GET", "/api/v1/teach/contests", headers=hdrs)
            assert contest_list.status_code == 200, contest_list.text
            for item in contest_list.json()["items"]:
                assert item["id"] not in org_a_contest_ids, f"Leaked Org A contest: {item}"
                assert item["org_id"] == org_b_id

            teach_home = client.request("GET", "/api/v1/home/teach", headers=hdrs)
            assert teach_home.status_code == 200, teach_home.text
            th_body = teach_home.json()
            assert all(a["assignment_id"] not in org_a_asgn_ids for a in th_body["ongoing_assignments"])
            assert all(c["contest_id"] not in org_a_contest_ids for c in th_body["active_contests"])
            assert all(st["username"] != s_a1_user for st in th_body["students_needing_attention"])

        stu_asgn_list = c_sb.request("GET", "/api/v1/assignments")
        assert stu_asgn_list.status_code == 200, stu_asgn_list.text
        assert all(item["id"] not in org_a_asgn_ids for item in stu_asgn_list.json()["items"])

        stu_contest_list = c_sb.request("GET", "/api/v1/contests")
        assert stu_contest_list.status_code == 200, stu_contest_list.text
        assert all(item["id"] not in org_a_contest_ids for item in stu_contest_list.json()["items"])

        exam_lock_b = c_sb.request("GET", "/api/v1/contests/active-exam-lock")
        assert exam_lock_b.status_code == 200, exam_lock_b.text
        assert exam_lock_b.json()["is_locked"] is False
        assert exam_lock_b.json()["in_active_exam"] is False
        assert exam_lock_b.json()["contest_id"] is None

        dash_b = c_sb.request("GET", "/api/v1/home/dashboard")
        assert dash_b.status_code == 200, dash_b.text
        dash_body = dash_b.json()
        assert all(a["assignment_id"] not in org_a_asgn_ids for a in dash_body["upcoming_assignments"])
        assert all(c["contest_id"] not in org_a_contest_ids for c in dash_body["upcoming_contests"])

        for client, hdrs in ((c_oab, None), (c_super, org_b_hdr)):
            org_home = client.request("GET", "/api/v1/home/org", headers=hdrs)
            assert org_home.status_code == 200, org_home.text
            oh = org_home.json()
            assert oh["active_assignments_count"] == 1
            assert oh["running_contests_count"] == 1
            assert oh["finalized_contests_count"] == 0

            exports_b = client.request("GET", "/api/v1/org/exports", headers=hdrs)
            assert exports_b.status_code == 200, exports_b.text
            for item in exports_b.json()["items"]:
                assert item["public_id"] != org_a_export_id
                assert item["org_id"] == org_b_id

        exp_b_resp = c_oab.request("POST", "/api/v1/org/exports")
        assert exp_b_resp.status_code == 201, exp_b_resp.text
        org_b_export_id = exp_b_resp.json()["public_id"]

        exp_b_ready = False
        deadline_b = time.monotonic() + 35.0
        while time.monotonic() < deadline_b:
            chk_b = c_oab.request("GET", f"/api/v1/org/exports/{org_b_export_id}")
            if chk_b.status_code == 200 and chk_b.json()["status"] == "ready":
                exp_b_ready = True
                break
            time.sleep(0.25)
        assert exp_b_ready, "Org B export did not reach ready status"

        dl_b = c_oab.request("GET", f"/api/v1/org/exports/{org_b_export_id}/download")
        assert dl_b.status_code == 200, dl_b.text
        raw_zip_b = dl_b.content
        assert open_access_code.encode("utf-8") not in raw_zip_b
        assert b"password_hash" not in raw_zip_b
        assert b"active_exam_session_id" not in raw_zip_b
        with zipfile.ZipFile(io.BytesIO(raw_zip_b), "r") as zf:
            names = set(zf.namelist())
            assert {"assignments.json", "contests.json"}.issubset(names)
            exp_assignments = json.loads(zf.read("assignments.json").decode("utf-8"))
            exp_contests = json.loads(zf.read("contests.json").decode("utf-8"))
            assert len(exp_assignments) == 1
            assert len(exp_contests) == 1
            assert all(row["id"] not in org_a_asgn_ids for row in exp_assignments)
            assert all(row["org_id"] == org_b_id for row in exp_assignments)
            assert all(row["id"] not in org_a_contest_ids for row in exp_contests)
            assert all(row["org_id"] == org_b_id for row in exp_contests)
            for row in exp_contests:
                assert "access_code" not in row
                for part in row.get("participants", []):
                    assert "active_exam_session_id" not in part
                    assert part.get("username") != s_a1_user

        assert org_a_id != org_b_id
