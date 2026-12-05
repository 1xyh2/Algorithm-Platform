from __future__ import annotations

import os
import secrets
import time
import uuid
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients
from app.models import (
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    TestBundle,
    TestcaseGenJob,
    User,
)
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)

pytestmark = pytest.mark.integration

LOCKED_PHASE1_TABLES: frozenset[str] = frozenset(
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
    }
)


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


def test_phase1b_schema_27_locked_tables_zero_triggers_and_alembic_head() -> None:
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
            assert LOCKED_PHASE1_TABLES <= tables, (
                f"Expected all 27 locked Phase 1 tables to remain present. "
                f"Missing={LOCKED_PHASE1_TABLES - tables}"
            )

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

            expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
            revisions = (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            )
            assert revisions == [expected_head], f"Unexpected alembic_version rows: {revisions}"

            pending_flag_extra = conn.execute(
                text(
                    """
                    SELECT extra
                    FROM information_schema.columns
                    WHERE table_schema = :schema
                      AND table_name = 'promotion_requests'
                      AND column_name = 'pending_flag'
                    """
                ),
                {"schema": schema_name},
            ).scalar_one()
            assert "STORED GENERATED" in str(pending_flag_extra).upper()
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def phase1b_matrix_env() -> Iterator[dict[str, Any]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    run_seed(engine, settings)

    tag = secrets.token_hex(4)
    password = f"P1bMatrix#{tag}"
    pw_hash = hash_password(password)

    with Session(engine) as db:
        org_a = Organization(
            name=f"P1B Matrix Org A {tag}",
            slug=f"p1b-a-{tag}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"P1B Matrix Org B {tag}",
            slug=f"p1b-b-{tag}",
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

        sa = mk_user(None, f"p1b_sa_{tag}", "super_admin")
        oa_a = mk_user(org_a.id, f"p1b_oa_a_{tag}", "org_admin")
        t_a = mk_user(org_a.id, f"p1b_t_a_{tag}", "teacher")
        s_a = mk_user(org_a.id, f"p1b_s_a_{tag}", "student")

        oa_b = mk_user(org_b.id, f"p1b_oa_b_{tag}", "org_admin")
        t_b = mk_user(org_b.id, f"p1b_t_b_{tag}", "teacher")
        s_b = mk_user(org_b.id, f"p1b_s_b_{tag}", "student")

        def mk_problem(
            *,
            org: Organization,
            creator: User,
            visibility: str,
            status: str,
            lang: str = "en",
            with_bundle: bool = True,
        ) -> tuple[Problem, TestBundle | None]:
            p = Problem(
                problem_code=f"__p1b_{secrets.token_hex(4)}",
                visibility=visibility,
                status="draft",
                origin_org_id=org.id,
                created_by=creator.id,
                source_platform="local",
                external_id=f"p1b_{secrets.token_hex(5)}",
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
                    lang=lang,
                    is_original=True,
                    title=f"P1B {org.slug} {visibility} {tag}",
                    description_md="Compute $a + b$.",
                    input_format_md="Two integers.",
                    output_format_md="One integer.",
                    constraints_and_hints_md="1 <= a, b <= 10^9",
                    samples_json=[{"input": "1 2\n", "output": "3\n"}],
                )
            )
            db.flush()
            bundle: TestBundle | None = None
            if with_bundle:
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

        org_a_pub, org_a_pub_bundle = mk_problem(
            org=org_a, creator=t_a, visibility="org_only", status="published"
        )
        org_a_priv, org_a_priv_bundle = mk_problem(
            org=org_a, creator=t_a, visibility="private", status="draft"
        )
        org_a_promoted, _ = mk_problem(
            org=org_a, creator=t_a, visibility="platform_public", status="published", lang="zh"
        )
        org_b_prob, _ = mk_problem(
            org=org_b, creator=t_b, visibility="org_only", status="published"
        )
        assert org_a_pub_bundle is not None and org_a_priv_bundle is not None

        gen_job = TestcaseGenJob(
            job_uuid=str(uuid.uuid4()),
            problem_id=org_a_pub.id,
            org_id=org_a.id,
            triggered_by=t_a.id,
            mode="ai_auto",
            status="succeeded",
            target_case_count=4,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(gen_job)

        now = utc_now()
        sub_a = Submission(
            org_id=org_a.id,
            user_id=s_a.id,
            problem_id=org_a_pub.id,
            judge_job_id=f"sub_p1b_a_{secrets.token_hex(8)}",
            context_type="practice",
            language="cpp20",
            bundle_id=org_a_pub_bundle.bundle_id,
            bundle_version=org_a_pub_bundle.version,
            status="finished",
            verdict="WA",
            passed_cases=0,
            total_cases=1,
            is_terminal=True,
            created_at=now,
            finished_at=now,
        )
        sub_b = Submission(
            org_id=org_b.id,
            user_id=s_b.id,
            problem_id=org_b_prob.id,
            judge_job_id=f"sub_p1b_b_{secrets.token_hex(8)}",
            context_type="practice",
            language="cpp20",
            bundle_id=f"prob-{org_b_prob.id}",
            bundle_version=1,
            status="finished",
            verdict="WA",
            passed_cases=0,
            total_cases=1,
            is_terminal=True,
            created_at=now,
            finished_at=now,
        )
        db.add_all([sub_a, sub_b])
        db.flush()
        db.add_all(
            [
                SubmissionDetail(submission_id=sub_a.id, source_code="int main() { return 0; }"),
                SubmissionDetail(submission_id=sub_b.id, source_code="int main() { return 0; }"),
            ]
        )
        db.commit()

        data = {
            "settings": settings,
            "tag": tag,
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "sa": sa.username,
            "oa_a": oa_a.username,
            "t_a": t_a.username,
            "s_a": s_a.username,
            "oa_b": oa_b.username,
            "t_b": t_b.username,
            "s_b": s_b.username,
            "org_a_pub_code": org_a_pub.problem_code,
            "org_a_pub_bundle_id": org_a_pub_bundle.id,
            "org_a_priv_code": org_a_priv.problem_code,
            "org_a_priv_bundle_id": org_a_priv_bundle.id,
            "org_a_promoted_code": org_a_promoted.problem_code,
            "org_b_code": org_b_prob.problem_code,
            "org_a_gen_job_uuid": gen_job.job_uuid,
            "sub_a_id": sub_a.id,
            "sub_b_id": sub_b.id,
        }

    try:
        yield data
    finally:
        redis_clients.close()
        engine.dispose()


def test_phase1b_complete_cross_organization_404_matrix(phase1b_matrix_env: dict[str, Any]) -> None:
    cookie_name = phase1b_matrix_env["settings"].session_cookie_name
    pw = phase1b_matrix_env["password"]
    org_a_id = phase1b_matrix_env["org_a_id"]
    org_b_id = phase1b_matrix_env["org_b_id"]
    org_b_hdr = {"X-Acting-Org-Id": str(org_b_id)}

    org_a_pub_code = phase1b_matrix_env["org_a_pub_code"]
    org_a_pub_bundle_id = phase1b_matrix_env["org_a_pub_bundle_id"]
    org_a_priv_code = phase1b_matrix_env["org_a_priv_code"]
    org_a_priv_bundle_id = phase1b_matrix_env["org_a_priv_bundle_id"]
    org_a_promoted_code = phase1b_matrix_env["org_a_promoted_code"]
    org_b_code = phase1b_matrix_env["org_b_code"]
    org_a_gen_job_uuid = phase1b_matrix_env["org_a_gen_job_uuid"]
    sub_a_id = phase1b_matrix_env["sub_a_id"]
    sub_b_id = phase1b_matrix_env["sub_b_id"]

    with (
        _SessionClient(cookie_name) as c_oaa,
        _SessionClient(cookie_name) as c_ta,
        _SessionClient(cookie_name) as c_sa,
        _SessionClient(cookie_name) as c_oab,
        _SessionClient(cookie_name) as c_tb,
        _SessionClient(cookie_name) as c_sb,
        _SessionClient(cookie_name) as c_super,
    ):
        assert c_oaa.login(phase1b_matrix_env["oa_a"], pw).status_code == 200
        assert c_ta.login(phase1b_matrix_env["t_a"], pw).status_code == 200
        assert c_sa.login(phase1b_matrix_env["s_a"], pw).status_code == 200
        assert c_oab.login(phase1b_matrix_env["oa_b"], pw).status_code == 200
        assert c_tb.login(phase1b_matrix_env["t_b"], pw).status_code == 200
        assert c_sb.login(phase1b_matrix_env["s_b"], pw).status_code == 200
        assert c_super.login(phase1b_matrix_env["sa"], pw).status_code == 200

        tok_resp = c_oaa.request(
            "POST",
            "/api/v1/org/import-tokens",
            json={"name": "Org A Secret Token", "default_visibility": "org_only"},
        )
        assert tok_resp.status_code == 201, tok_resp.text
        org_a_token_id = tok_resp.json()["id"]

        tok_b_resp = c_oab.request(
            "POST",
            "/api/v1/org/import-tokens",
            json={"name": "Org B Token", "default_visibility": "org_only"},
        )
        assert tok_b_resp.status_code == 201, tok_b_resp.text
        org_b_token_plain = tok_b_resp.json()["token"]

        exp_resp = c_oaa.request("POST", "/api/v1/org/exports")
        assert exp_resp.status_code == 201, exp_resp.text
        org_a_export_id = exp_resp.json()["public_id"]

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            chk = c_oaa.request("GET", f"/api/v1/org/exports/{org_a_export_id}")
            if chk.status_code == 200 and chk.json()["status"] == "ready":
                break
            time.sleep(0.25)

        promo_resp = c_ta.request(
            "POST",
            f"/api/v1/teach/problems/{org_a_pub_code}/promotion-requests",
            json={"request_note": "Org A promotion request"},
        )
        assert promo_resp.status_code == 201, promo_resp.text
        org_a_promo_id = promo_resp.json()["id"]

        prop_resp = c_ta.request(
            "POST",
            f"/api/v1/teach/problems/{org_a_promoted_code}/edit-proposals",
            json={
                "proposal_type": "statement",
                "summary": "Org A edit proposal",
                "patch_json": {"lang": "zh", "title": "Updated Org A Promoted Title"},
            },
        )
        assert prop_resp.status_code == 201, prop_resp.text
        org_a_proposal_id = prop_resp.json()["id"]

        rep_resp = c_sa.request(
            "POST",
            f"/api/v1/problems/{org_a_pub_code}/data-issue-reports",
            json={
                "submission_id": sub_a_id,
                "reason_category": "wrong_output",
                "description": "Org A data issue report",
            },
        )
        assert rep_resp.status_code == 201, rep_resp.text
        org_a_report_id = rep_resp.json()["id"]

        checks: list[
            tuple[str, _SessionClient, str, str, object | None, dict[str, str] | None]
        ] = [
            # S5 Import API Tokens
            ("import_tokens/org_revoke_oab", c_oab, "DELETE", f"/api/v1/org/import-tokens/{org_a_token_id}", None, None),
            ("import_tokens/org_revoke_super_b", c_super, "DELETE", f"/api/v1/org/import-tokens/{org_a_token_id}", None, org_b_hdr),
            # S5 Test Bundle Verification
            ("test_bundles/verify_pub_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/test-bundles/{org_a_pub_bundle_id}/verify", None, None),
            ("test_bundles/verify_pub_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/test-bundles/{org_a_pub_bundle_id}/verify", None, None),
            ("test_bundles/verify_pub_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/test-bundles/{org_a_pub_bundle_id}/verify", None, org_b_hdr),
            ("test_bundles/verify_priv_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_priv_code}/test-bundles/{org_a_priv_bundle_id}/verify", None, None),
            ("test_bundles/verify_xprob_bundle_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_b_code}/test-bundles/{org_a_pub_bundle_id}/verify", None, None),
            # S5 AI Test Case Generator
            ("testcase_gen/list_tb", c_tb, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", None, None),
            ("testcase_gen/list_oab", c_oab, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", None, None),
            ("testcase_gen/list_super_b", c_super, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", None, org_b_hdr),
            ("testcase_gen/trigger_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", {"mode": "ai_auto", "target_case_count": 4}, None),
            ("testcase_gen/trigger_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", {"mode": "ai_auto", "target_case_count": 4}, None),
            ("testcase_gen/trigger_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen", {"mode": "ai_auto", "target_case_count": 4}, org_b_hdr),
            ("testcase_gen/get_job_tb", c_tb, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}", None, None),
            ("testcase_gen/get_job_oab", c_oab, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}", None, None),
            ("testcase_gen/get_job_super_b", c_super, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}", None, org_b_hdr),
            ("testcase_gen/get_job_xprob_tb", c_tb, "GET", f"/api/v1/teach/problems/{org_b_code}/testcase-gen/{org_a_gen_job_uuid}", None, None),
            ("testcase_gen/cancel_job_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}/cancel", None, None),
            ("testcase_gen/cancel_job_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}/cancel", None, None),
            ("testcase_gen/cancel_job_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/testcase-gen/{org_a_gen_job_uuid}/cancel", None, org_b_hdr),
            ("testcase_gen/cancel_job_xprob_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_b_code}/testcase-gen/{org_a_gen_job_uuid}/cancel", None, None),
            # S5 Bilingual AI Translation
            ("translation/status_pub_tb", c_tb, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/translate/status", None, None),
            ("translation/status_pub_oab", c_oab, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/translate/status", None, None),
            ("translation/status_pub_super_b", c_super, "GET", f"/api/v1/teach/problems/{org_a_pub_code}/translate/status", None, org_b_hdr),
            ("translation/status_priv_oab", c_oab, "GET", f"/api/v1/teach/problems/{org_a_priv_code}/translate/status", None, None),
            ("translation/trigger_pub_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/translate", None, None),
            ("translation/trigger_pub_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/translate", None, None),
            ("translation/trigger_pub_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/translate", None, org_b_hdr),
            ("translation/trigger_priv_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_priv_code}/translate", None, None),
            # S6 Org Exports
            ("org_exports/get_oab", c_oab, "GET", f"/api/v1/org/exports/{org_a_export_id}", None, None),
            ("org_exports/get_super_b", c_super, "GET", f"/api/v1/org/exports/{org_a_export_id}", None, org_b_hdr),
            ("org_exports/download_oab", c_oab, "GET", f"/api/v1/org/exports/{org_a_export_id}/download", None, None),
            ("org_exports/download_super_b", c_super, "GET", f"/api/v1/org/exports/{org_a_export_id}/download", None, org_b_hdr),
            # S6 Promotion Requests
            ("governance/promo_submit_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/promotion-requests", {"request_note": "hijack"}, None),
            ("governance/promo_submit_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/promotion-requests", {"request_note": "hijack"}, None),
            ("governance/promo_submit_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_pub_code}/promotion-requests", {"request_note": "hijack"}, org_b_hdr),
            ("governance/promo_withdraw_oab", c_oab, "POST", f"/api/v1/org/promotion-requests/{org_a_promo_id}/withdraw", {"note": "hijack"}, None),
            ("governance/promo_withdraw_super_b", c_super, "POST", f"/api/v1/org/promotion-requests/{org_a_promo_id}/withdraw", {"note": "hijack"}, org_b_hdr),
            # S6 Edit Proposals
            ("governance/proposal_submit_tb", c_tb, "POST", f"/api/v1/teach/problems/{org_a_promoted_code}/edit-proposals", {"proposal_type": "statement", "summary": "hijack", "patch_json": {"lang": "zh", "title": "Hijack"}}, None),
            ("governance/proposal_submit_oab", c_oab, "POST", f"/api/v1/teach/problems/{org_a_promoted_code}/edit-proposals", {"proposal_type": "statement", "summary": "hijack", "patch_json": {"lang": "zh", "title": "Hijack"}}, None),
            ("governance/proposal_submit_super_b", c_super, "POST", f"/api/v1/teach/problems/{org_a_promoted_code}/edit-proposals", {"proposal_type": "statement", "summary": "hijack", "patch_json": {"lang": "zh", "title": "Hijack"}}, org_b_hdr),
            ("governance/proposal_withdraw_oab", c_oab, "POST", f"/api/v1/org/edit-proposals/{org_a_proposal_id}/withdraw", {"note": "hijack"}, None),
            ("governance/proposal_withdraw_super_b", c_super, "POST", f"/api/v1/org/edit-proposals/{org_a_proposal_id}/withdraw", {"note": "hijack"}, org_b_hdr),
            # S6 Data Issue Reports
            ("governance/report_create_sb", c_sb, "POST", f"/api/v1/problems/{org_a_pub_code}/data-issue-reports", {"submission_id": sub_b_id, "reason_category": "wrong_output", "description": "xorg"}, None),
            ("governance/report_create_tb", c_tb, "POST", f"/api/v1/problems/{org_a_pub_code}/data-issue-reports", {"submission_id": sub_b_id, "reason_category": "wrong_output", "description": "xorg"}, None),
            ("governance/report_create_oab", c_oab, "POST", f"/api/v1/problems/{org_a_pub_code}/data-issue-reports", {"submission_id": sub_b_id, "reason_category": "wrong_output", "description": "xorg"}, None),
            ("governance/report_create_super_b", c_super, "POST", f"/api/v1/problems/{org_a_pub_code}/data-issue-reports", {"submission_id": sub_b_id, "reason_category": "wrong_output", "description": "xorg"}, org_b_hdr),
            ("governance/report_org_downgrade_oab", c_oab, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/downgrade", {"resolution_note": "xorg"}, None),
            ("governance/report_org_downgrade_super_b", c_super, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/downgrade", {"resolution_note": "xorg"}, org_b_hdr),
            ("governance/report_org_resolve_oab", c_oab, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/resolve", {"resolution_note": "xorg"}, None),
            ("governance/report_org_resolve_super_b", c_super, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/resolve", {"resolution_note": "xorg"}, org_b_hdr),
            ("governance/report_org_dismiss_oab", c_oab, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/dismiss", {"resolution_note": "xorg"}, None),
            ("governance/report_org_dismiss_super_b", c_super, "POST", f"/api/v1/org/data-issue-reports/{org_a_report_id}/dismiss", {"resolution_note": "xorg"}, org_b_hdr),
            ("governance/report_teach_downgrade_tb", c_tb, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/downgrade", {"resolution_note": "xorg"}, None),
            ("governance/report_teach_downgrade_super_b", c_super, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/downgrade", {"resolution_note": "xorg"}, org_b_hdr),
            ("governance/report_teach_resolve_tb", c_tb, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/resolve", {"resolution_note": "xorg"}, None),
            ("governance/report_teach_resolve_super_b", c_super, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/resolve", {"resolution_note": "xorg"}, org_b_hdr),
            ("governance/report_teach_dismiss_tb", c_tb, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/dismiss", {"resolution_note": "xorg"}, None),
            ("governance/report_teach_dismiss_super_b", c_super, "POST", f"/api/v1/teach/data-issue-reports/{org_a_report_id}/dismiss", {"resolution_note": "xorg"}, org_b_hdr),
        ]

        failures: list[str] = []
        for label, client, method, path, payload, hdrs in checks:
            resp = client.request(method, path, json=payload, headers=hdrs)
            if resp.status_code != 404:
                failures.append(
                    f"{label} ({method} {path}): expected 404, got {resp.status_code} ({resp.text[:160]})"
                )

        assert not failures, "Phase 1B cross-organization 404 matrix failures:\n" + "\n".join(failures)

        audit_b = c_oab.request("GET", "/api/v1/org/audit-logs?page_size=100")
        assert audit_b.status_code == 200, audit_b.text
        for entry in audit_b.json()["items"]:
            assert entry["acting_org_id"] == org_b_id, f"Org B audit log leaked Org A row: {entry}"

        quotas_b = c_oab.request("GET", "/api/v1/org/quotas")
        assert quotas_b.status_code == 200, quotas_b.text
        assert quotas_b.json()["org_id"] == org_b_id

        promo_list_b = c_oab.request("GET", "/api/v1/org/promotion-requests?page_size=100")
        assert promo_list_b.status_code == 200
        assert all(item["id"] != org_a_promo_id for item in promo_list_b.json()["items"])

        prop_list_b = c_oab.request("GET", "/api/v1/org/edit-proposals?page_size=100")
        assert prop_list_b.status_code == 200
        assert all(item["id"] != org_a_proposal_id for item in prop_list_b.json()["items"])

        rep_list_b = c_oab.request("GET", "/api/v1/org/data-issue-reports?page_size=100")
        assert rep_list_b.status_code == 200
        assert all(item["id"] != org_a_report_id for item in rep_list_b.json()["items"])

        exports_list_b = c_oab.request("GET", "/api/v1/org/exports")
        assert exports_list_b.status_code == 200, exports_list_b.text
        for item in exports_list_b.json()["items"]:
            assert item["public_id"] != org_a_export_id, f"Org B exports leaked Org A export: {item}"
            assert item["org_id"] == org_b_id, f"Org B exports leaked foreign org_id: {item}"

        exports_list_super_b = c_super.request("GET", "/api/v1/org/exports", headers=org_b_hdr)
        assert exports_list_super_b.status_code == 200, exports_list_super_b.text
        for item in exports_list_super_b.json()["items"]:
            assert item["public_id"] != org_a_export_id
            assert item["org_id"] == org_b_id

        tokens_list_b = c_oab.request("GET", "/api/v1/org/import-tokens")
        assert tokens_list_b.status_code == 200, tokens_list_b.text
        assert all(item["id"] != org_a_token_id for item in tokens_list_b.json()["items"])

        teach_promo_list_b = c_tb.request("GET", "/api/v1/teach/promotion-requests?page_size=100")
        assert teach_promo_list_b.status_code == 200, teach_promo_list_b.text
        assert all(item["id"] != org_a_promo_id for item in teach_promo_list_b.json()["items"])

        teach_prop_list_b = c_tb.request("GET", "/api/v1/teach/edit-proposals?page_size=100")
        assert teach_prop_list_b.status_code == 200, teach_prop_list_b.text
        assert all(item["id"] != org_a_proposal_id for item in teach_prop_list_b.json()["items"])

        teach_rep_list_b = c_tb.request("GET", "/api/v1/teach/data-issue-reports?page_size=100")
        assert teach_rep_list_b.status_code == 200, teach_rep_list_b.text
        assert all(item["id"] != org_a_report_id for item in teach_rep_list_b.json()["items"])

        teach_promoted_b = c_tb.request("GET", "/api/v1/teach/promoted-problems?page_size=100")
        assert teach_promoted_b.status_code == 200, teach_promoted_b.text
        assert all(item["code"] != org_a_promoted_code for item in teach_promoted_b.json()["items"])

        esc_resp = httpx.post(
            f"{_api_base_url()}/api/v1/import/problems?visibility=platform_public",
            headers={"Authorization": f"Bearer {org_b_token_plain}"},
            json={
                "schema_version": "1.0",
                "problems": [
                    {
                        "source_platform": "codeforces",
                        "external_id": f"P1B_ESC_{phase1b_matrix_env['tag']}",
                        "title": "Should Fail Visibility Escalation",
                        "time_limit_ms": 1000,
                        "memory_limit_kb": 262144,
                        "statement": {
                            "description": "x",
                            "input_format": "x",
                            "output_format": "x",
                            "constraints_and_hints": "x",
                        },
                        "samples": [{"input": "1\n", "output": "1\n"}],
                    }
                ],
            },
            timeout=20.0,
        )
        assert esc_resp.status_code == 403, f"Org token platform_public escalation returned {esc_resp.status_code}: {esc_resp.text}"
        assert org_a_id != org_b_id
