from __future__ import annotations

import io
import os
import secrets
import threading
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, cast

import httpx
import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    AuditLog,
    DataIssueReport,
    Organization,
    Problem,
    ProblemStatement,
    PromotionRequest,
    Submission,
    SubmissionDetail,
    TestBundle,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.governance import seams
from app.modules.governance.schemas import (
    DataIssueReportCreateRequest,
    DataIssueResolutionRequest,
    PracticeRejudgeRequest,
    ProblemDemoteRequest,
    PromotionRequestCreateRequest,
)
from app.modules.governance.service import (
    create_data_issue_report,
    create_promotion_request,
    demote_problem,
    rejudge_practice_submissions,
    triage_data_issue_report,
)
from app.modules.judge_transport import (
    CaseResultData,
    JobSummaryData,
    JudgeResultEvent,
    generate_job_id,
    generate_rejudge_job_id,
)
from app.modules.problems.schemas import ProblemUpdateRequest
from app.modules.problems.service import (
    archive_problem,
    create_or_update_problem,
    restore_problem,
)
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.submissions.result_handler import (
    apply_submission_result,
    recompute_problem_and_user_status,
)

pytestmark = pytest.mark.integration

CPP_APLUSB = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_bundle_zip(expected_output: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1.in", b"1 2\n")
        zf.writestr("1.out", f"{expected_output}\n".encode("utf-8"))
    return buf.getvalue()


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=30.0, follow_redirects=False)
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

    def request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        data: object | None = None,
        files: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(
            method,
            f"{_api_base_url()}{path}",
            json=json,
            data=data,
            files=files,
            headers=req_headers,
        )
        self._sync_cookie(response)
        return response

    def login(self, username: str, password: str) -> dict[str, Any]:
        resp = self.request("POST", "/api/v1/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
        return resp.json()


@dataclass(frozen=True)
class GovernanceFixtures:
    org_a_id: int
    org_b_id: int
    super_admin_id: int
    super_admin_user: str
    super_admin_pass: str
    org_admin_a_user: str
    teacher_a_id: int
    teacher_a_user: str
    student_a1_user: str
    student_a2_user: str
    student_a3_user: str
    org_admin_b_user: str
    teacher_b_user: str
    student_b1_user: str
    password: str


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings()


@pytest.fixture(scope="module")
def db_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(settings)
    run_seed(engine, settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def mysql_root_engine(settings: Settings) -> Iterator[Engine]:
    root_password = os.environ.get("MYSQL_ROOT_PASSWORD")
    assert root_password, "MYSQL_ROOT_PASSWORD is required for InnoDB lock-wait probes"
    url = URL.create(
        "mysql+pymysql",
        username="root",
        password=root_password,
        host=settings.mysql_host,
        port=settings.mysql_port,
        database=settings.mysql_database,
        query={"charset": "utf8mb4"},
    )
    engine = create_engine(url, pool_pre_ping=True, future=True)
    try:
        yield engine
    finally:
        engine.dispose()


def _wait_for_mysql_lock_waits(
    root_engine: Engine,
    min_waiting: int,
    *,
    timeout_seconds: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_trx_count = 0
    last_dlw_count = 0
    while time.monotonic() < deadline:
        with root_engine.connect() as conn:
            last_trx_count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.innodb_trx "
                        "WHERE trx_state = 'LOCK WAIT'"
                    )
                ).scalar_one()
            )
            last_dlw_count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(DISTINCT REQUESTING_ENGINE_TRANSACTION_ID) "
                        "FROM performance_schema.data_lock_waits"
                    )
                ).scalar_one()
            )
        if max(last_trx_count, last_dlw_count) >= min_waiting:
            return
        time.sleep(0.05)
    with root_engine.connect() as conn:
        trx_rows = conn.execute(
            text("SELECT trx_id, trx_state, trx_mysql_thread_id, trx_query FROM information_schema.innodb_trx")
        ).all()
        dlw_rows = conn.execute(
            text(
                "SELECT REQUESTING_ENGINE_TRANSACTION_ID, BLOCKING_ENGINE_TRANSACTION_ID "
                "FROM performance_schema.data_lock_waits"
            )
        ).all()
        proc_rows = conn.execute(text("SHOW FULL PROCESSLIST")).all()
    raise AssertionError(
        f"Expected at least {min_waiting} InnoDB LOCK WAIT transactions, "
        f"observed trx={last_trx_count} dlw={last_dlw_count}; "
        f"innodb_trx={trx_rows!r}; dlw_rows={dlw_rows!r}; processlist={proc_rows!r}"
    )


@pytest.fixture(scope="module")
def redis_clients(settings: Settings) -> Iterator[RedisClients]:
    clients = create_redis_clients(settings)
    try:
        yield clients
    finally:
        clients.close()


@pytest.fixture(scope="module")
def fixtures(settings: Settings, db_engine: Engine) -> GovernanceFixtures:
    suffix = secrets.token_hex(4)
    password = "GovTestPass#2026"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        super_admin = db.execute(
            select(User).where(User.username == settings.bootstrap_super_admin_username)
        ).scalar_one()

        org_a = Organization(
            name=f"Gov Alpha {suffix}",
            slug=f"gov-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Gov Beta {suffix}",
            slug=f"gov-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def _mk_user(org_id: int, prefix: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=f"{prefix}_{suffix}",
                display_name=f"{prefix} {suffix}",
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        oa_a = _mk_user(org_a.id, "gov_oa_a", "org_admin")
        t_a = _mk_user(org_a.id, "gov_t_a", "teacher")
        s_a1 = _mk_user(org_a.id, "gov_sa1", "student")
        s_a2 = _mk_user(org_a.id, "gov_sa2", "student")
        s_a3 = _mk_user(org_a.id, "gov_sa3", "student")
        oa_b = _mk_user(org_b.id, "gov_oa_b", "org_admin")
        t_b = _mk_user(org_b.id, "gov_t_b", "teacher")
        s_b1 = _mk_user(org_b.id, "gov_sb1", "student")
        db.commit()

        return GovernanceFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            super_admin_id=super_admin.id,
            super_admin_user=settings.bootstrap_super_admin_username,
            super_admin_pass=settings.bootstrap_super_admin_password.get_secret_value(),
            org_admin_a_user=oa_a.username,
            teacher_a_id=t_a.id,
            teacher_a_user=t_a.username,
            student_a1_user=s_a1.username,
            student_a2_user=s_a2.username,
            student_a3_user=s_a3.username,
            org_admin_b_user=oa_b.username,
            teacher_b_user=t_b.username,
            student_b1_user=s_b1.username,
            password=password,
        )


def _create_published_problem(
    client: _SessionClient,
    *,
    prefix: str,
    title: str,
    visibility: str,
    source_platform: str = "local",
    external_id: str | None = None,
    expected_output: str = "3",
) -> tuple[int, str, dict[str, Any]]:
    payload: dict[str, Any] = {
        "visibility": visibility,
        "difficulty": "easy",
        "source_platform": source_platform,
        "external_id": external_id,
        "time_limit_ms": 1000,
        "memory_limit_kb": 262144,
        "strict_limits": False,
        "tag_ids": [],
        "statements": [
            {
                "lang": "zh",
                "title": title,
                "description_md": "Given $a, b$, output $a + b$.",
                "input_format_md": "Two integers.",
                "output_format_md": "One integer.",
                "constraints_and_hints_md": "$0 \\le a, b \\le 10^9$",
                "samples": [{"input": "1 2\n", "output": "3\n"}],
                "is_original": True,
            }
        ],
    }
    create_resp = client.request("POST", f"/api/v1/{prefix}/problems", json=payload)
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    code = created["problem_code"]
    pid = int(created["id"])

    bundle_resp = client.request(
        "POST",
        f"/api/v1/{prefix}/problems/{code}/test-bundles",
        files={"file": ("bundle.zip", _make_bundle_zip(expected_output), "application/zip")},
        data={"checker_type": "standard"},
    )
    assert bundle_resp.status_code == 201, bundle_resp.text
    bundle_data = bundle_resp.json()

    pub_resp = client.request("POST", f"/api/v1/{prefix}/problems/{code}/publish")
    assert pub_resp.status_code == 200, pub_resp.text
    return pid, code, bundle_data


def _submit_and_wait_terminal(
    client: _SessionClient,
    problem_code: str,
    *,
    source_code: str = CPP_APLUSB,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    resp = client.request(
        "POST",
        f"/api/v1/problems/{problem_code}/submissions",
        json={"language": "cpp20", "source_code": source_code},
    )
    assert resp.status_code == 202, resp.text
    sub_id = int(resp.json()["id"])
    return _wait_submission_terminal(client, sub_id, timeout_seconds=timeout_seconds)


def _wait_submission_terminal(
    client: _SessionClient,
    submission_id: int,
    *,
    expected_bundle_version: int | None = None,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        r = client.request("GET", f"/api/v1/submissions/{submission_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("is_terminal") and (
            expected_bundle_version is None or last.get("bundle_version") == expected_bundle_version
        ):
            return last
        time.sleep(0.3)
    raise AssertionError(f"Submission #{submission_id} did not settle in time; last={last}")


def test_promotion_workflow_stewardship_proposals_and_audit_logs(
    settings: Settings,
    db_engine: Engine,
    fixtures: GovernanceFixtures,
) -> None:
    ext_id = f"CF{secrets.token_hex(4)}"

    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as oa_a,
        _SessionClient(settings.session_cookie_name) as t_a,
        _SessionClient(settings.session_cookie_name) as s_a1,
        _SessionClient(settings.session_cookie_name) as oa_b,
        _SessionClient(settings.session_cookie_name) as t_b,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        oa_a.login(fixtures.org_admin_a_user, fixtures.password)
        t_a.login(fixtures.teacher_a_user, fixtures.password)
        s_a1.login(fixtures.student_a1_user, fixtures.password)
        oa_b.login(fixtures.org_admin_b_user, fixtures.password)
        t_b.login(fixtures.teacher_b_user, fixtures.password)

        with Session(db_engine) as db:
            storage_before = int(db.get(Organization, fixtures.org_a_id).storage_used_bytes)  # type: ignore[union-attr]

        pid_a, code_a, bundle_a = _create_published_problem(
            t_a,
            prefix="teach",
            title=f"Promotable {ext_id}",
            visibility="org_only",
            source_platform="codeforces",
            external_id=ext_id,
        )
        bundle_size = int(bundle_a["total_size_bytes"])

        with Session(db_engine) as db:
            storage_with_bundle = int(db.get(Organization, fixtures.org_a_id).storage_used_bytes)  # type: ignore[union-attr]
            assert storage_with_bundle == storage_before + bundle_size

        r_sub1 = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_a}/promotion-requests",
            json={"request_note": "Initial promotion request"},
        )
        assert r_sub1.status_code == 201, r_sub1.text
        req1_id = int(r_sub1.json()["id"])

        r_dup = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_a}/promotion-requests",
            json={"request_note": "Duplicate pending"},
        )
        assert r_dup.status_code == 409
        assert r_dup.json()["code"] == "PROMOTION_ALREADY_PENDING"

        assert oa_b.request("POST", f"/api/v1/org/promotion-requests/{req1_id}/withdraw").status_code == 404
        assert s_a1.request("GET", "/api/v1/org/promotion-requests").status_code == 403

        r_wd = oa_a.request(
            "POST",
            f"/api/v1/org/promotion-requests/{req1_id}/withdraw",
            json={"note": "Check sample first"},
        )
        assert r_wd.status_code == 200, r_wd.text
        assert r_wd.json()["status"] == "withdrawn"

        r_sub2 = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_a}/promotion-requests",
            json={"request_note": "Resubmitted cleanly"},
        )
        assert r_sub2.status_code == 201, r_sub2.text
        req2_id = int(r_sub2.json()["id"])

        r_approve = sa.request(
            "POST",
            f"/api/v1/admin/promotion-requests/{req2_id}/approve",
            json={"review_note": "Approved for Platform Public"},
        )
        assert r_approve.status_code == 200, r_approve.text
        assert r_approve.json()["status"] == "approved"

        with Session(db_engine) as db:
            prob_row = db.get(Problem, pid_a)
            assert prob_row is not None
            assert prob_row.visibility == "platform_public"
            assert prob_row.origin_org_id == fixtures.org_a_id
            assert prob_row.created_by == fixtures.teacher_a_id
            org_row = db.get(Organization, fixtures.org_a_id)
            assert org_row is not None
            assert int(org_row.storage_used_bytes) == storage_before
            assert reconcile_platform_counters(db).organizations_updated == 0

        _, code_b, _ = _create_published_problem(
            t_b,
            prefix="teach",
            title=f"Colliding {ext_id}",
            visibility="org_only",
            source_platform="codeforces",
            external_id=ext_id,
        )
        r_b = t_b.request(
            "POST",
            f"/api/v1/teach/problems/{code_b}/promotion-requests",
            json={"request_note": "Duplicate external id"},
        )
        assert r_b.status_code == 201
        req_b_id = int(r_b.json()["id"])
        r_collide = sa.request("POST", f"/api/v1/admin/promotion-requests/{req_b_id}/approve")
        assert r_collide.status_code == 409
        assert r_collide.json()["code"] == "PLATFORM_PUBLIC_DUPLICATE"
        r_reject = sa.request(
            "POST",
            f"/api/v1/admin/promotion-requests/{req_b_id}/reject",
            json={"review_note": "Duplicate external_id"},
        )
        assert r_reject.status_code == 200
        assert r_reject.json()["status"] == "rejected"

        assert (
            t_a.request("PATCH", f"/api/v1/teach/problems/{code_a}", json={"time_limit_ms": 2000}).status_code
            == 403
        )
        assert (
            t_a.request("PATCH", f"/api/v1/problems/{code_a}", json={"time_limit_ms": 2000}).status_code
            == 403
        )
        assert (
            t_b.request(
                "POST",
                f"/api/v1/teach/problems/{code_a}/edit-proposals",
                json={"proposal_type": "limits", "summary": "Cross org", "patch_json": {"time_limit_ms": 2000}},
            ).status_code
            == 404
        )
        assert (
            s_a1.request(
                "POST",
                f"/api/v1/teach/problems/{code_a}/edit-proposals",
                json={"proposal_type": "limits", "summary": "Student", "patch_json": {"time_limit_ms": 2000}},
            ).status_code
            == 403
        )

        r_prop = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_a}/edit-proposals",
            json={
                "proposal_type": "statement",
                "summary": "Clarify title",
                "patch_json": {"lang": "zh", "title": f"Stewarded {ext_id}"},
            },
        )
        assert r_prop.status_code == 201, r_prop.text
        prop_id = int(r_prop.json()["id"])

        r_apply = sa.request(
            "POST",
            f"/api/v1/admin/edit-proposals/{prop_id}/apply",
            json={"review_note": "Applied cleanly"},
        )
        assert r_apply.status_code == 200, r_apply.text
        assert r_apply.json()["status"] == "applied"

        r_detail = s_a1.request("GET", f"/api/v1/problems/{code_a}")
        assert r_detail.status_code == 200
        assert r_detail.json()["title"] == f"Stewarded {ext_id}"

        org_audits = oa_a.request("GET", "/api/v1/org/audit-logs?page_size=50")
        assert org_audits.status_code == 200
        actions = {row["action"] for row in org_audits.json()["items"]}
        assert {
            "promotion_request.created",
            "promotion_request.withdrawn",
            "promotion_request.approved",
            "problem_edit_proposal.created",
            "problem_edit_proposal.applied",
        }.issubset(actions)


def test_demotion_guard_soft_archive_and_active_contest_seam(
    settings: Settings,
    db_engine: Engine,
    fixtures: GovernanceFixtures,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as t_a,
        _SessionClient(settings.session_cookie_name) as s_a1,
        _SessionClient(settings.session_cookie_name) as s_b1,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        t_a.login(fixtures.teacher_a_user, fixtures.password)
        s_a1.login(fixtures.student_a1_user, fixtures.password)
        s_b1.login(fixtures.student_b1_user, fixtures.password)

        pid_clean, code_clean, bundle_clean = _create_published_problem(
            t_a,
            prefix="teach",
            title="Demotable Clean Problem",
            visibility="org_only",
        )
        req = t_a.request("POST", f"/api/v1/teach/problems/{code_clean}/promotion-requests", json={})
        assert req.status_code == 201
        assert sa.request("POST", f"/api/v1/admin/promotion-requests/{req.json()['id']}/approve").status_code == 200

        _submit_and_wait_terminal(s_a1, code_clean)

        with Session(db_engine) as db:
            storage_before_demote = int(db.get(Organization, fixtures.org_a_id).storage_used_bytes)  # type: ignore[union-attr]

        r_demote = sa.request(
            "POST",
            f"/api/v1/admin/problems/{code_clean}/demote",
            json={"reason": "Zero cross-org references"},
        )
        assert r_demote.status_code == 200, r_demote.text
        assert r_demote.json()["visibility"] == "org_only"

        with Session(db_engine) as db:
            storage_after_demote = int(db.get(Organization, fixtures.org_a_id).storage_used_bytes)  # type: ignore[union-attr]
            assert storage_after_demote == storage_before_demote + int(bundle_clean["total_size_bytes"])
            assert reconcile_platform_counters(db).organizations_updated == 0

        pid_shared, code_shared, _ = _create_published_problem(
            t_a,
            prefix="teach",
            title="Cross-Org Referenced Public Problem",
            visibility="org_only",
        )
        req2 = t_a.request("POST", f"/api/v1/teach/problems/{code_shared}/promotion-requests", json={})
        assert req2.status_code == 201
        assert sa.request("POST", f"/api/v1/admin/promotion-requests/{req2.json()['id']}/approve").status_code == 200

        sub_b = _submit_and_wait_terminal(s_b1, code_shared)
        assert sub_b["verdict"] == "AC"

        r_block_demote = sa.request("POST", f"/api/v1/admin/problems/{code_shared}/demote", json={})
        assert r_block_demote.status_code == 409
        assert r_block_demote.json()["code"] == "CROSS_ORG_REFERENCES_EXIST"

        r_block_patch = sa.request(
            "PATCH",
            f"/api/v1/admin/problems/{code_shared}",
            json={"visibility": "org_only"},
        )
        assert r_block_patch.status_code == 409
        assert r_block_patch.json()["code"] == "CROSS_ORG_REFERENCES_EXIST"

        r_archive = sa.request("POST", f"/api/v1/admin/problems/{code_shared}/archive")
        assert r_archive.status_code == 200
        assert r_archive.json()["status"] == "archived"

    with Session(db_engine) as db:
        org_a = db.get(Organization, fixtures.org_a_id)
        teacher_a = db.get(User, fixtures.teacher_a_id)
        super_admin = db.get(User, fixtures.super_admin_id)
        prob_clean = db.get(Problem, pid_clean)
        assert org_a is not None and teacher_a is not None and super_admin is not None and prob_clean is not None

        t_actor = ActorUser(
            id=teacher_a.id,
            org_id=org_a.id,
            org_name=org_a.name,
            username=teacher_a.username,
            display_name=teacher_a.display_name,
            role=Role.TEACHER,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        )
        scoped_ta = OrgScopedAuthContext(
            auth=AuthContext(
                actor_user=t_actor,
                effective_org_id=org_a.id,
                is_acting_org=False,
                session_id="seam-test",
                acting_org=None,
            ),
            org=ActingOrg(
                id=org_a.id,
                name=org_a.name,
                slug=org_a.slug,
                timezone=org_a.timezone,
                status=OrgStatus.ACTIVE,
            ),
        )
        sa_ctx = AuthContext(
            actor_user=ActorUser(
                id=super_admin.id,
                org_id=None,
                org_name=None,
                username=super_admin.username,
                display_name=super_admin.display_name,
                role=Role.SUPER_ADMIN,
                status=UserStatus.ACTIVE,
                must_change_password=False,
                avatar_url=None,
                preferred_language="cpp20",
                bio=None,
            ),
            effective_org_id=None,
            is_acting_org=False,
            session_id="seam-sa",
            acting_org=None,
        )

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        with pytest.raises(ApiError) as exc_promo:
            create_promotion_request(
                db,
                scoped=scoped_ta,
                id_or_code=code_clean,
                payload=PromotionRequestCreateRequest(),
                testcases_dir=settings.testcases_dir,
            )
        assert exc_promo.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as exc_arch:
            archive_problem(db, prob_clean)
        assert exc_arch.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as exc_draft:
            create_or_update_problem(
                db,
                ctx=sa_ctx,
                problem=prob_clean,
                payload=ProblemUpdateRequest(status="draft"),
                testcases_dir=settings.testcases_dir,
            )
        assert exc_draft.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as exc_promote_vis:
            create_or_update_problem(
                db,
                ctx=sa_ctx,
                problem=prob_clean,
                payload=ProblemUpdateRequest(visibility="platform_public"),
                testcases_dir=settings.testcases_dir,
            )
        assert exc_promote_vis.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as exc_private_vis:
            create_or_update_problem(
                db,
                ctx=sa_ctx,
                problem=prob_clean,
                payload=ProblemUpdateRequest(visibility="private"),
                testcases_dir=settings.testcases_dir,
            )
        assert exc_private_vis.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as exc_restore:
            restore_problem(db, prob_clean)
        assert exc_restore.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        prob_shared = db.get(Problem, pid_shared)
        assert prob_shared is not None
        with pytest.raises(ApiError) as exc_demote:
            demote_problem(db, id_or_code=prob_shared.problem_code, payload=ProblemDemoteRequest())
        assert exc_demote.value.code == "PROBLEM_IN_ACTIVE_CONTEST"


def test_practice_rejudge_against_real_judge_engine_low_lane(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: GovernanceFixtures,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as s_a1,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        s_a1.login(fixtures.student_a1_user, fixtures.password)

        pid, code, _ = _create_published_problem(
            sa,
            prefix="admin",
            title="Rejudge Real Engine Problem",
            visibility="platform_public",
            expected_output="999",
        )

        sub_v1 = _submit_and_wait_terminal(s_a1, code, source_code=CPP_APLUSB)
        sub_id = int(sub_v1["id"])
        assert sub_v1["verdict"] == "WA"
        assert sub_v1["bundle_version"] == 1

        det1 = s_a1.request("GET", f"/api/v1/problems/{code}").json()
        assert det1["submission_count"] == 1
        assert det1["accepted_count"] == 0
        assert det1["user_status"] == "attempted"

        b2 = sa.request(
            "POST",
            f"/api/v1/admin/problems/{code}/test-bundles",
            files={"file": ("bundle_v2.zip", _make_bundle_zip("3"), "application/zip")},
            data={"checker_type": "standard"},
        )
        assert b2.status_code == 201, b2.text
        assert b2.json()["version"] == 2

        low_before = int(redis_clients.mq.xlen("judge:jobs:low"))
        rj_resp = sa.request("POST", f"/api/v1/admin/problems/{code}/rejudge-practice", json={})
        assert rj_resp.status_code == 202, rj_resp.text
        rj_body = rj_resp.json()
        assert rj_body["queued_count"] == 1
        assert rj_body["bundle_version"] == 2
        assert rj_body["submission_ids"] == [sub_id]
        assert int(redis_clients.mq.xlen("judge:jobs:low")) >= low_before + 1

        sub_v2 = _wait_submission_terminal(s_a1, sub_id, expected_bundle_version=2)
        assert sub_v2["verdict"] == "AC"

        det2 = s_a1.request("GET", f"/api/v1/problems/{code}").json()
        assert det2["submission_count"] == 1
        assert det2["accepted_count"] == 1
        assert det2["user_status"] == "ac"

        b3 = sa.request(
            "POST",
            f"/api/v1/admin/problems/{code}/test-bundles",
            files={"file": ("bundle_v3.zip", _make_bundle_zip("777"), "application/zip")},
            data={"checker_type": "standard"},
        )
        assert b3.status_code == 201
        assert b3.json()["version"] == 3

        rj_resp2 = sa.request("POST", f"/api/v1/admin/problems/{code}/rejudge-practice", json={})
        assert rj_resp2.status_code == 202
        sub_v3 = _wait_submission_terminal(s_a1, sub_id, expected_bundle_version=3)
        assert sub_v3["verdict"] == "WA"

        det3 = s_a1.request("GET", f"/api/v1/problems/{code}").json()
        assert det3["submission_count"] == 1
        assert det3["accepted_count"] == 0
        assert det3["user_status"] == "attempted"

        with Session(db_engine) as db:
            assert reconcile_platform_counters(db).problems_updated == 0
            ups = db.execute(
                select(UserProblemStatus).where(UserProblemStatus.problem_id == pid)
            ).scalar_one()
            assert ups.status == "attempted"
            assert ups.first_ac_at is None
            assert ups.attempt_count == 1
            rejudge_audit = db.execute(
                select(AuditLog).where(
                    AuditLog.action == "problem.rejudge_practice",
                    AuditLog.target_id == code,
                )
            ).scalars().all()
            assert len(rejudge_audit) >= 2


def test_data_issue_reports_anti_griefing_guards_and_maintainer_rbac(
    settings: Settings,
    db_engine: Engine,
    fixtures: GovernanceFixtures,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as oa_a,
        _SessionClient(settings.session_cookie_name) as t_a,
        _SessionClient(settings.session_cookie_name) as s_a1,
        _SessionClient(settings.session_cookie_name) as s_a2,
        _SessionClient(settings.session_cookie_name) as s_a3,
        _SessionClient(settings.session_cookie_name) as oa_b,
        _SessionClient(settings.session_cookie_name) as t_b,
    ):
        oa_a.login(fixtures.org_admin_a_user, fixtures.password)
        t_a.login(fixtures.teacher_a_user, fixtures.password)
        s_a1.login(fixtures.student_a1_user, fixtures.password)
        s_a2.login(fixtures.student_a2_user, fixtures.password)
        s_a3.login(fixtures.student_a3_user, fixtures.password)
        oa_b.login(fixtures.org_admin_b_user, fixtures.password)
        t_b.login(fixtures.teacher_b_user, fixtures.password)

        pid_ai, code_ai, bundle_ai = _create_published_problem(
            t_a,
            prefix="teach",
            title="Unverified AI Bundle Problem",
            visibility="org_only",
        )
        with Session(db_engine) as db:
            db.execute(
                update(TestBundle)
                .where(TestBundle.id == int(bundle_ai["id"]))
                .values(provenance="ai_generated", verified_by=None, verified_at=None)
            )
            db.commit()

        sub1 = _submit_and_wait_terminal(s_a1, code_ai)
        sub2 = _submit_and_wait_terminal(s_a2, code_ai)
        sub3 = _submit_and_wait_terminal(s_a3, code_ai)

        r_teacher_other_sub = t_a.request(
            "POST",
            f"/api/v1/problems/{code_ai}/data-issue-reports",
            json={
                "submission_id": int(sub1["id"]),
                "reason_category": "wrong_output",
                "description": "Teacher using student submission must be rejected",
            },
        )
        assert r_teacher_other_sub.status_code == 403, r_teacher_other_sub.text
        assert r_teacher_other_sub.json()["code"] == "SUBMISSION_OWNERSHIP_REQUIRED"

        r_cross_org_teacher = t_b.request(
            "POST",
            f"/api/v1/problems/{code_ai}/data-issue-reports",
            json={
                "submission_id": int(sub1["id"]),
                "reason_category": "wrong_output",
                "description": "Cross-org teacher stays 404",
            },
        )
        assert r_cross_org_teacher.status_code == 404

        for idx in range(3):
            r = s_a1.request(
                "POST",
                f"/api/v1/problems/{code_ai}/data-issue-reports",
                json={
                    "submission_id": int(sub1["id"]),
                    "reason_category": "wrong_output",
                    "description": f"Same student attempt #{idx + 1}",
                },
            )
            assert r.status_code == 201, r.text
            assert r.json()["auto_downgraded"] is False
            assert r.json()["problem_status"] == "published"

        r2 = s_a2.request(
            "POST",
            f"/api/v1/problems/{code_ai}/data-issue-reports",
            json={
                "submission_id": int(sub2["id"]),
                "reason_category": "wrong_output",
                "description": "Second student report",
            },
        )
        assert r2.status_code == 201
        assert r2.json()["auto_downgraded"] is False
        assert r2.json()["distinct_open_student_reporters"] == 2
        assert r2.json()["problem_status"] == "published"

        with Session(db_engine) as db:
            user_a3 = db.execute(select(User).where(User.username == fixtures.student_a3_user)).scalar_one()
            s3_ctx = AuthContext(
                actor_user=ActorUser(
                    id=user_a3.id,
                    org_id=fixtures.org_a_id,
                    org_name="Org A",
                    username=user_a3.username,
                    display_name=user_a3.display_name,
                    role=Role.STUDENT,
                    status=UserStatus.ACTIVE,
                    must_change_password=False,
                    avatar_url=None,
                    preferred_language="cpp20",
                    bio=None,
                ),
                effective_org_id=fixtures.org_a_id,
                is_acting_org=False,
                session_id="seam-s3",
                acting_org=None,
            )
            monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
            _, dg_in_contest, distinct_in_contest = create_data_issue_report(
                db,
                ctx=s3_ctx,
                id_or_code=code_ai,
                payload=DataIssueReportCreateRequest(
                    submission_id=int(sub3["id"]),
                    reason_category="wrong_output",
                    description="In active contest should not auto-downgrade",
                ),
            )
            assert dg_in_contest is False
            assert distinct_in_contest == 3
            prob_ai_row = db.get(Problem, pid_ai)
            assert prob_ai_row is not None
            assert prob_ai_row.status == "published"
            monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: False)

        r3 = s_a3.request(
            "POST",
            f"/api/v1/problems/{code_ai}/data-issue-reports",
            json={
                "submission_id": int(sub3["id"]),
                "reason_category": "wrong_output",
                "description": "Third distinct student triggers auto-downgrade",
            },
        )
        assert r3.status_code == 201, r3.text
        assert r3.json()["auto_downgraded"] is True
        assert r3.json()["problem_status"] == "draft"
        assert r3.json()["status"] == "downgraded"

        with Session(db_engine) as db:
            prob_ai_after = db.get(Problem, pid_ai)
            assert prob_ai_after is not None
            assert prob_ai_after.status == "draft"
            auto_audit = db.execute(
                select(AuditLog).where(
                    AuditLog.action == "problem.auto_downgraded_data_issue",
                    AuditLog.target_id == code_ai,
                )
            ).scalars().all()
            assert len(auto_audit) == 1

        pid_ver, code_ver, bundle_ver = _create_published_problem(
            t_a,
            prefix="teach",
            title="Verified AI Bundle Problem",
            visibility="org_only",
        )
        with Session(db_engine) as db:
            db.execute(
                update(TestBundle)
                .where(TestBundle.id == int(bundle_ver["id"]))
                .values(provenance="ai_generated")
            )
            db.commit()
        ver_resp = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_ver}/test-bundles/{bundle_ver['id']}/verify",
        )
        assert ver_resp.status_code == 200, ver_resp.text

        for stu in (s_a1, s_a2, s_a3):
            sub_v = _submit_and_wait_terminal(stu, code_ver)
            rr = stu.request(
                "POST",
                f"/api/v1/problems/{code_ver}/data-issue-reports",
                json={
                    "submission_id": int(sub_v["id"]),
                    "reason_category": "wrong_output",
                    "description": "Verified AI should never auto-downgrade",
                },
            )
            assert rr.status_code == 201
            assert rr.json()["auto_downgraded"] is False
            assert rr.json()["problem_status"] == "published"

        pid_manual, code_manual, _ = _create_published_problem(
            t_a,
            prefix="teach",
            title="Manual Bundle Problem",
            visibility="org_only",
        )
        last_manual_report_id = 0
        for stu in (s_a1, s_a2, s_a3):
            sub_m = _submit_and_wait_terminal(stu, code_manual)
            rm = stu.request(
                "POST",
                f"/api/v1/problems/{code_manual}/data-issue-reports",
                json={
                    "submission_id": int(sub_m["id"]),
                    "reason_category": "invalid_input",
                    "description": "Manual bundle should never auto-downgrade",
                },
            )
            assert rm.status_code == 201
            assert rm.json()["auto_downgraded"] is False
            assert rm.json()["problem_status"] == "published"
            last_manual_report_id = int(rm.json()["id"])

        assert s_a1.request("GET", "/api/v1/admin/data-issue-reports").status_code == 403
        assert s_a1.request("GET", "/api/v1/org/data-issue-reports").status_code == 403
        assert s_a1.request("GET", "/api/v1/teach/data-issue-reports").status_code == 403

        assert (
            oa_b.request("POST", f"/api/v1/org/data-issue-reports/{last_manual_report_id}/dismiss").status_code
            == 404
        )
        assert (
            t_b.request("POST", f"/api/v1/teach/data-issue-reports/{last_manual_report_id}/downgrade").status_code
            == 404
        )

        r_manual_dg = oa_a.request(
            "POST",
            f"/api/v1/org/data-issue-reports/{last_manual_report_id}/downgrade",
            json={"resolution_note": "Confirmed bad edge case"},
        )
        assert r_manual_dg.status_code == 200, r_manual_dg.text
        assert r_manual_dg.json()["status"] == "downgraded"
        assert r_manual_dg.json()["problem_status"] == "draft"

        with Session(db_engine) as db:
            prob_manual_after = db.get(Problem, pid_manual)
            prob_ver_after = db.get(Problem, pid_ver)
            assert prob_manual_after is not None and prob_manual_after.status == "draft"
            assert prob_ver_after is not None and prob_ver_after.status == "published"
            assert (
                db.execute(
                    select(DataIssueReport).where(DataIssueReport.id == last_manual_report_id)
                )
                .scalar_one()
                .status
                == "downgraded"
            )


def test_bundle_upload_racing_promotion_approval_real_mysql_concurrency(
    settings: Settings,
    db_engine: Engine,
    mysql_root_engine: Engine,
    fixtures: GovernanceFixtures,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as t_a,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        t_a.login(fixtures.teacher_a_user, fixtures.password)

        with Session(db_engine) as db:
            org_before = db.get(Organization, fixtures.org_a_id)
            assert org_before is not None
            storage_before_create = int(org_before.storage_used_bytes)

        pid, code, bundle_v1 = _create_published_problem(
            t_a,
            prefix="teach",
            title="Bundle Upload Promotion Race Target",
            visibility="org_only",
        )
        bundle_v1_id = int(bundle_v1["id"])
        bundle_v1_size = int(bundle_v1["total_size_bytes"])

        req_resp = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code}/promotion-requests",
            json={"request_note": "Promote during bundle race"},
        )
        assert req_resp.status_code == 201, req_resp.text
        req_id = int(req_resp.json()["id"])

        upload_result: dict[str, Any] = {}

        def _teacher_upload_worker() -> None:
            with _SessionClient(settings.session_cookie_name) as worker_ta:
                worker_ta.login(fixtures.teacher_a_user, fixtures.password)
                resp = worker_ta.request(
                    "POST",
                    f"/api/v1/teach/problems/{code}/test-bundles",
                    files={"file": ("race_v2.zip", _make_bundle_zip("99"), "application/zip")},
                    data={"checker_type": "standard"},
                )
                upload_result["status_code"] = resp.status_code
                upload_result["body"] = resp.json()

        with Session(db_engine) as blocker_db:
            locked_req = blocker_db.execute(
                select(PromotionRequest)
                .where(PromotionRequest.id == req_id)
                .with_for_update()
            ).scalar_one()
            locked_prob = blocker_db.execute(
                select(Problem)
                .where(Problem.id == pid)
                .with_for_update()
            ).scalar_one()

            worker = threading.Thread(target=_teacher_upload_worker)
            worker.start()
            try:
                _wait_for_mysql_lock_waits(mysql_root_engine, 1)
                locked_prob.visibility = "platform_public"
                locked_req.status = "approved"
                locked_req.reviewed_by = fixtures.super_admin_id
                locked_req.reviewed_at = utc_now()
                blocker_db.execute(
                    update(Organization)
                    .where(Organization.id == fixtures.org_a_id)
                    .values(storage_used_bytes=Organization.storage_used_bytes - bundle_v1_size)
                )
                blocker_db.commit()
            except Exception:
                blocker_db.rollback()
                raise
            finally:
                worker.join(timeout=20.0)
                assert not worker.is_alive()

        assert upload_result["status_code"] == 403, upload_result
        assert upload_result["body"]["code"] == "PROBLEM_STEWARDSHIP_LOCKED"

        with Session(db_engine) as db:
            prob_after = db.get(Problem, pid)
            org_after = db.get(Organization, fixtures.org_a_id)
            bundles = db.execute(
                select(TestBundle).where(TestBundle.problem_id == pid)
            ).scalars().all()
            assert prob_after is not None and prob_after.visibility == "platform_public"
            assert prob_after.active_test_bundle_id == bundle_v1_id
            assert len(bundles) == 1
            assert org_after is not None and int(org_after.storage_used_bytes) == storage_before_create
            assert reconcile_platform_counters(db).organizations_updated == 0

        pid_sa, code_sa, bundle_sa_v1 = _create_published_problem(
            t_a,
            prefix="teach",
            title="Admin Bundle Upload Promotion Race Target",
            visibility="org_only",
        )
        bundle_sa_size = int(bundle_sa_v1["total_size_bytes"])
        req_sa_resp = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code_sa}/promotion-requests",
            json={"request_note": "Promote during admin bundle race"},
        )
        assert req_sa_resp.status_code == 201
        req_sa_id = int(req_sa_resp.json()["id"])

        admin_upload_result: dict[str, Any] = {}

        def _admin_upload_worker() -> None:
            with _SessionClient(settings.session_cookie_name) as worker_sa:
                worker_sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
                resp = worker_sa.request(
                    "POST",
                    f"/api/v1/admin/problems/{code_sa}/test-bundles",
                    files={"file": ("admin_v2.zip", _make_bundle_zip("7"), "application/zip")},
                    data={"checker_type": "standard"},
                )
                admin_upload_result["status_code"] = resp.status_code
                admin_upload_result["body"] = resp.json()

        with Session(db_engine) as blocker_db:
            locked_req_sa = blocker_db.execute(
                select(PromotionRequest)
                .where(PromotionRequest.id == req_sa_id)
                .with_for_update()
            ).scalar_one()
            locked_prob_sa = blocker_db.execute(
                select(Problem)
                .where(Problem.id == pid_sa)
                .with_for_update()
            ).scalar_one()

            worker_sa_thread = threading.Thread(target=_admin_upload_worker)
            worker_sa_thread.start()
            try:
                _wait_for_mysql_lock_waits(mysql_root_engine, 1)
                locked_prob_sa.visibility = "platform_public"
                locked_req_sa.status = "approved"
                locked_req_sa.reviewed_by = fixtures.super_admin_id
                locked_req_sa.reviewed_at = utc_now()
                blocker_db.execute(
                    update(Organization)
                    .where(Organization.id == fixtures.org_a_id)
                    .values(storage_used_bytes=Organization.storage_used_bytes - bundle_sa_size)
                )
                blocker_db.commit()
            except Exception:
                blocker_db.rollback()
                raise
            finally:
                worker_sa_thread.join(timeout=20.0)
                assert not worker_sa_thread.is_alive()

        assert admin_upload_result["status_code"] == 201, admin_upload_result
        assert admin_upload_result["body"]["version"] == 2
        with Session(db_engine) as db:
            org_final = db.get(Organization, fixtures.org_a_id)
            assert org_final is not None and int(org_final.storage_used_bytes) == storage_before_create
            assert reconcile_platform_counters(db).organizations_updated == 0


def test_data_issue_auto_downgrade_concurrency_and_verify_race_real_mysql(
    settings: Settings,
    db_engine: Engine,
    mysql_root_engine: Engine,
    fixtures: GovernanceFixtures,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as t_a,
        _SessionClient(settings.session_cookie_name) as s_a1,
        _SessionClient(settings.session_cookie_name) as s_a2,
        _SessionClient(settings.session_cookie_name) as s_a3,
    ):
        t_a.login(fixtures.teacher_a_user, fixtures.password)
        s_a1.login(fixtures.student_a1_user, fixtures.password)
        s_a2.login(fixtures.student_a2_user, fixtures.password)
        s_a3.login(fixtures.student_a3_user, fixtures.password)

        pid_race, code_race, bundle_race = _create_published_problem(
            t_a,
            prefix="teach",
            title="Concurrent 3-Student Auto-Downgrade Target",
            visibility="org_only",
        )
        with Session(db_engine) as db:
            db.execute(
                update(TestBundle)
                .where(TestBundle.id == int(bundle_race["id"]))
                .values(provenance="ai_generated", verified_by=None, verified_at=None)
            )
            db.commit()

        sub1 = _submit_and_wait_terminal(s_a1, code_race)
        sub2 = _submit_and_wait_terminal(s_a2, code_race)
        sub3 = _submit_and_wait_terminal(s_a3, code_race)

        race_results: list[dict[str, Any]] = []
        race_lock = threading.Lock()

        def _report_worker(username: str, sub_id: int) -> None:
            with _SessionClient(settings.session_cookie_name) as stu:
                stu.login(username, fixtures.password)
                resp = stu.request(
                    "POST",
                    f"/api/v1/problems/{code_race}/data-issue-reports",
                    json={
                        "submission_id": sub_id,
                        "reason_category": "wrong_output",
                        "description": f"Concurrent report by {username}",
                    },
                )
                with race_lock:
                    race_results.append({"status_code": resp.status_code, "body": resp.json()})

        with Session(db_engine) as blocker_db:
            blocker_db.execute(
                select(Problem.id).where(Problem.id == pid_race).with_for_update()
            ).scalar_one()
            threads = [
                threading.Thread(target=_report_worker, args=(fixtures.student_a1_user, int(sub1["id"]))),
                threading.Thread(target=_report_worker, args=(fixtures.student_a2_user, int(sub2["id"]))),
                threading.Thread(target=_report_worker, args=(fixtures.student_a3_user, int(sub3["id"]))),
            ]
            for thread in threads:
                thread.start()
            try:
                _wait_for_mysql_lock_waits(mysql_root_engine, 3)
            finally:
                blocker_db.rollback()
                for thread in threads:
                    thread.join(timeout=20.0)
                    assert not thread.is_alive()

        assert len(race_results) == 3
        assert all(item["status_code"] == 201 for item in race_results), race_results
        downgraded_responses = [item for item in race_results if item["body"]["auto_downgraded"] is True]
        assert len(downgraded_responses) == 1, race_results
        assert downgraded_responses[0]["body"]["distinct_open_student_reporters"] == 3

        with Session(db_engine) as db:
            prob_after = db.get(Problem, pid_race)
            assert prob_after is not None and prob_after.status == "draft"
            reports_after = db.execute(
                select(DataIssueReport).where(DataIssueReport.problem_id == pid_race)
            ).scalars().all()
            assert len(reports_after) == 3
            assert all(r.status == "downgraded" for r in reports_after)
            auto_audits = db.execute(
                select(AuditLog).where(
                    AuditLog.action == "problem.auto_downgraded_data_issue",
                    AuditLog.target_id == code_race,
                )
            ).scalars().all()
            assert len(auto_audits) == 1

        pid_ver, code_ver, bundle_ver = _create_published_problem(
            t_a,
            prefix="teach",
            title="Concurrent Verify vs 3rd Report Race Target",
            visibility="org_only",
        )
        bundle_ver_id = int(bundle_ver["id"])
        with Session(db_engine) as db:
            db.execute(
                update(TestBundle)
                .where(TestBundle.id == bundle_ver_id)
                .values(provenance="ai_generated", verified_by=None, verified_at=None)
            )
            db.commit()

        v_sub1 = _submit_and_wait_terminal(s_a1, code_ver)
        v_sub2 = _submit_and_wait_terminal(s_a2, code_ver)
        v_sub3 = _submit_and_wait_terminal(s_a3, code_ver)

        assert (
            s_a1.request(
                "POST",
                f"/api/v1/problems/{code_ver}/data-issue-reports",
                json={
                    "submission_id": int(v_sub1["id"]),
                    "reason_category": "wrong_output",
                    "description": "Pre-verify report 1",
                },
            ).status_code
            == 201
        )
        assert (
            s_a2.request(
                "POST",
                f"/api/v1/problems/{code_ver}/data-issue-reports",
                json={
                    "submission_id": int(v_sub2["id"]),
                    "reason_category": "wrong_output",
                    "description": "Pre-verify report 2",
                },
            ).status_code
            == 201
        )

        third_result: dict[str, Any] = {}

        def _third_student_worker() -> None:
            with _SessionClient(settings.session_cookie_name) as stu3:
                stu3.login(fixtures.student_a3_user, fixtures.password)
                resp = stu3.request(
                    "POST",
                    f"/api/v1/problems/{code_ver}/data-issue-reports",
                    json={
                        "submission_id": int(v_sub3["id"]),
                        "reason_category": "wrong_output",
                        "description": "3rd student racing teacher verification",
                    },
                )
                third_result["status_code"] = resp.status_code
                third_result["body"] = resp.json()

        with Session(db_engine) as blocker_db:
            blocker_db.execute(
                select(Problem.id).where(Problem.id == pid_ver).with_for_update()
            ).scalar_one()
            worker3 = threading.Thread(target=_third_student_worker)
            worker3.start()
            try:
                _wait_for_mysql_lock_waits(mysql_root_engine, 1)
                blocker_db.execute(
                    update(TestBundle)
                    .where(TestBundle.id == bundle_ver_id)
                    .values(verified_by=fixtures.teacher_a_id, verified_at=utc_now())
                )
                blocker_db.commit()
            except Exception:
                blocker_db.rollback()
                raise
            finally:
                worker3.join(timeout=20.0)
                assert not worker3.is_alive()

        assert third_result["status_code"] == 201, third_result
        assert third_result["body"]["auto_downgraded"] is False
        assert third_result["body"]["problem_status"] == "published"
        with Session(db_engine) as db:
            prob_ver_row = db.get(Problem, pid_ver)
            assert prob_ver_row is not None and prob_ver_row.status == "published"


def test_practice_rejudge_concurrent_normal_submission_and_xadd_failure_real_mysql(
    settings: Settings,
    db_engine: Engine,
    mysql_root_engine: Engine,
    redis_clients: RedisClients,
    fixtures: GovernanceFixtures,
) -> None:
    mysql_sf = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as s_a1,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        s_a1.login(fixtures.student_a1_user, fixtures.password)

        pid, code, bundle_v1 = _create_published_problem(
            sa,
            prefix="admin",
            title="Rejudge vs Normal Submission Concurrency Target",
            visibility="platform_public",
            expected_output="3",
        )

        with Session(db_engine) as db:
            stu_row = db.execute(
                select(User).where(User.username == fixtures.student_a1_user)
            ).scalar_one()
            stu_id = stu_row.id

            rj_job_id = generate_rejudge_job_id()
            normal_job_id = generate_job_id("submission")
            now = utc_now()
            sub_rj = Submission(
                org_id=fixtures.org_a_id,
                user_id=stu_id,
                problem_id=pid,
                judge_job_id=rj_job_id,
                context_type="practice",
                language="cpp20",
                bundle_id=str(bundle_v1["bundle_id"]),
                bundle_version=1,
                status="pending",
                verdict=None,
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=now,
                finished_at=None,
            )
            sub_norm = Submission(
                org_id=fixtures.org_a_id,
                user_id=stu_id,
                problem_id=pid,
                judge_job_id=normal_job_id,
                context_type="practice",
                language="cpp20",
                bundle_id=str(bundle_v1["bundle_id"]),
                bundle_version=1,
                status="pending",
                verdict=None,
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=now,
                finished_at=None,
            )
            db.add_all([sub_rj, sub_norm])
            db.flush()
            db.add_all(
                [
                    SubmissionDetail(submission_id=sub_rj.id, source_code=CPP_APLUSB),
                    SubmissionDetail(submission_id=sub_norm.id, source_code=CPP_APLUSB),
                ]
            )
            db.commit()

        def _make_terminal_event(job_id: str, verdict: str) -> JudgeResultEvent:
            return JudgeResultEvent(
                schema_version="1.0",
                job_id=job_id,
                seq=2,
                event_type="finished",
                is_final=True,
                verdict=verdict,
                error=None,
                compile=None,
                summary=JobSummaryData(
                    time_ms=10,
                    memory_kb=1024,
                    raw_score=100 if verdict == "AC" else 0,
                    max_score=100,
                ),
                exit_code=0,
                stdout=None,
                stdout_truncated=False,
                stderr=None,
                stderr_truncated=False,
                raw={},
                cases=(CaseResultData(case_id="01", verdict=verdict, time_ms=10, memory_kb=1024),),
            )

        errors: list[BaseException] = []

        def _run_event(evt: JudgeResultEvent) -> None:
            try:
                apply_submission_result(mysql_sf, redis_clients.cache, evt)
            except BaseException as exc:
                errors.append(exc)

        with Session(db_engine) as blocker_db:
            blocker_db.execute(
                select(Problem.id).where(Problem.id == pid).with_for_update()
            ).scalar_one()
            t_norm = threading.Thread(target=_run_event, args=(_make_terminal_event(normal_job_id, "AC"),))
            t_rj = threading.Thread(target=_run_event, args=(_make_terminal_event(rj_job_id, "WA"),))
            t_norm.start()
            t_rj.start()
            try:
                _wait_for_mysql_lock_waits(mysql_root_engine, 2)
            finally:
                blocker_db.rollback()
                t_norm.join(timeout=20.0)
                t_rj.join(timeout=20.0)
                assert not t_norm.is_alive() and not t_rj.is_alive()

        assert not errors, errors
        with Session(db_engine) as db:
            prob_after = db.get(Problem, pid)
            ups_after = db.get(UserProblemStatus, (stu_id, pid))
            assert prob_after is not None
            assert prob_after.submission_count == 2
            assert prob_after.accepted_count == 1
            assert ups_after is not None
            assert ups_after.status == "ac"
            assert ups_after.attempt_count == 2
            assert reconcile_platform_counters(db).problems_updated == 0

        pid_snap, _, bundle_snap = _create_published_problem(
            sa,
            prefix="admin",
            title="Rejudge Stale Repeatable Read Snapshot Probe",
            visibility="platform_public",
            expected_output="3",
        )
        with Session(db_engine) as db:
            rj_snap_job = generate_rejudge_job_id()
            norm_snap_job = generate_job_id("submission")
            now = utc_now()
            s_rj_snap = Submission(
                org_id=fixtures.org_a_id,
                user_id=stu_id,
                problem_id=pid_snap,
                judge_job_id=rj_snap_job,
                context_type="practice",
                language="cpp20",
                bundle_id=str(bundle_snap["bundle_id"]),
                bundle_version=1,
                status="pending",
                verdict=None,
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=now,
                finished_at=None,
            )
            s_norm_snap = Submission(
                org_id=fixtures.org_a_id,
                user_id=stu_id,
                problem_id=pid_snap,
                judge_job_id=norm_snap_job,
                context_type="practice",
                language="cpp20",
                bundle_id=str(bundle_snap["bundle_id"]),
                bundle_version=1,
                status="pending",
                verdict=None,
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=now,
                finished_at=None,
            )
            db.add_all([s_rj_snap, s_norm_snap])
            db.flush()
            db.add_all(
                [
                    SubmissionDetail(submission_id=s_rj_snap.id, source_code=CPP_APLUSB),
                    SubmissionDetail(submission_id=s_norm_snap.id, source_code=CPP_APLUSB),
                ]
            )
            db.commit()
            s_rj_snap_id = s_rj_snap.id

        with Session(db_engine) as rejudge_db:
            rejudge_db.execute(select(Problem.id).where(Problem.id == pid_snap)).scalar_one()
            apply_submission_result(
                mysql_sf,
                redis_clients.cache,
                _make_terminal_event(norm_snap_job, "AC"),
            )
            rejudge_db.execute(
                select(Problem.id).where(Problem.id == pid_snap).with_for_update()
            ).scalar_one()
            rj_row = rejudge_db.execute(
                select(Submission)
                .where(Submission.id == s_rj_snap_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one()
            rj_row.status = "finished"
            rj_row.verdict = "WA"
            rj_row.is_terminal = True
            rj_row.finished_at = utc_now()
            rejudge_db.flush()
            recompute_problem_and_user_status(
                rejudge_db,
                problem_id=pid_snap,
                user_ids=[stu_id],
                fallback_org_by_user={stu_id: fixtures.org_a_id},
            )
            rejudge_db.commit()

        with Session(db_engine) as db:
            prob_snap_after = db.get(Problem, pid_snap)
            ups_snap_after = db.get(UserProblemStatus, (stu_id, pid_snap))
            assert prob_snap_after is not None
            assert prob_snap_after.submission_count == 2
            assert prob_snap_after.accepted_count == 1
            assert ups_snap_after is not None
            assert ups_snap_after.status == "ac"
            assert ups_snap_after.attempt_count == 2
            assert reconcile_platform_counters(db).problems_updated == 0

        pid_xadd, code_xadd, _ = _create_published_problem(
            sa,
            prefix="admin",
            title="Rejudge XADD Failure Preservation Target",
            visibility="platform_public",
            expected_output="3",
        )
        sub_ac = _submit_and_wait_terminal(s_a1, code_xadd, source_code=CPP_APLUSB)
        sub_ac_id = int(sub_ac["id"])
        assert sub_ac["verdict"] == "AC"
        assert sub_ac["bundle_version"] == 1
        assert len(sub_ac["case_results"]) == 1

        b2_resp = sa.request(
            "POST",
            f"/api/v1/admin/problems/{code_xadd}/test-bundles",
            files={"file": ("bundle_v2.zip", _make_bundle_zip("999"), "application/zip")},
            data={"checker_type": "standard"},
        )
        assert b2_resp.status_code == 201

        class _FailingMq:
            def xadd(self, *_args: Any, **_kwargs: Any) -> str:
                raise RuntimeError("simulated redis mq outage")

        with Session(db_engine) as db:
            fail_resp = rejudge_practice_submissions(
                db,
                id_or_code=code_xadd,
                payload=PracticeRejudgeRequest(only_outdated_bundle=True),
                redis_cache=redis_clients.cache,
                redis_mq=cast(Any, _FailingMq()),
                settings=settings,
            )
            assert fail_resp.queued_count == 0
            assert fail_resp.failed_count == 1

            restored_sub = db.get(Submission, sub_ac_id)
            restored_detail = db.get(SubmissionDetail, sub_ac_id)
            prob_xadd = db.get(Problem, pid_xadd)
            ups_xadd = db.get(UserProblemStatus, (stu_id, pid_xadd))
            assert restored_sub is not None
            assert restored_sub.verdict == "AC"
            assert restored_sub.status == "finished"
            assert restored_sub.is_terminal is True
            assert restored_sub.bundle_version == 1
            assert restored_detail is not None
            assert isinstance(restored_detail.case_results_json, list)
            assert len(restored_detail.case_results_json) == 1
            assert restored_detail.error_message is None
            assert prob_xadd is not None and prob_xadd.submission_count == 1 and prob_xadd.accepted_count == 1
            assert ups_xadd is not None and ups_xadd.status == "ac"

        retry_http = sa.request(
            "POST",
            f"/api/v1/admin/problems/{code_xadd}/rejudge-practice",
            json={"only_outdated_bundle": True},
        )
        assert retry_http.status_code == 202, retry_http.text
        retry_body = retry_http.json()
        assert retry_body["queued_count"] == 1
        assert retry_body["submission_ids"] == [sub_ac_id]
        settled_v2 = _wait_submission_terminal(s_a1, sub_ac_id, expected_bundle_version=2)
        assert settled_v2["verdict"] == "WA"


def test_en_only_edit_proposal_preserves_zh_stale_over_http(
    settings: Settings,
    db_engine: Engine,
    fixtures: GovernanceFixtures,
) -> None:
    with (
        _SessionClient(settings.session_cookie_name) as sa,
        _SessionClient(settings.session_cookie_name) as t_a,
    ):
        sa.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        t_a.login(fixtures.teacher_a_user, fixtures.password)

        create_resp = t_a.request(
            "POST",
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "source_platform": "codeforces",
                "external_id": f"STALE{secrets.token_hex(4)}",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "strict_limits": False,
                "tag_ids": [],
                "statements": [
                    {
                        "lang": "en",
                        "title": "Original EN Title",
                        "description_md": "Original EN body.",
                        "input_format_md": "a b",
                        "output_format_md": "a+b",
                        "constraints_and_hints_md": "1 <= a, b <= 10",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                        "is_original": True,
                    },
                    {
                        "lang": "zh",
                        "title": "原始中文题目标题",
                        "description_md": "原始中文题目正文。",
                        "input_format_md": "a b",
                        "output_format_md": "a+b",
                        "constraints_and_hints_md": "1 <= a, b <= 10",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                        "is_original": False,
                        "translation_source": "ai_deepseek",
                    },
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        code = created["problem_code"]
        pid = int(created["id"])

        b_resp = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code}/test-bundles",
            files={"file": ("b1.zip", _make_bundle_zip("3"), "application/zip")},
            data={"checker_type": "standard"},
        )
        assert b_resp.status_code == 201
        assert t_a.request("POST", f"/api/v1/teach/problems/{code}/publish").status_code == 200

        req_resp = t_a.request("POST", f"/api/v1/teach/problems/{code}/promotion-requests", json={})
        assert req_resp.status_code == 201
        assert (
            sa.request(
                "POST",
                f"/api/v1/admin/promotion-requests/{req_resp.json()['id']}/approve",
            ).status_code
            == 200
        )

        prop_resp = t_a.request(
            "POST",
            f"/api/v1/teach/problems/{code}/edit-proposals",
            json={
                "proposal_type": "statement",
                "summary": "Clarify English title only",
                "patch_json": {"lang": "en", "title": "Clarified EN Title"},
            },
        )
        assert prop_resp.status_code == 201, prop_resp.text
        prop_id = int(prop_resp.json()["id"])

        apply_resp = sa.request(
            "POST",
            f"/api/v1/admin/edit-proposals/{prop_id}/apply",
            json={"review_note": "Apply EN-only update"},
        )
        assert apply_resp.status_code == 200, apply_resp.text

        detail_resp = sa.request("GET", f"/api/v1/problems/{code}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["translation_stale"] is True
        by_lang = {stmt["lang"]: stmt for stmt in detail["statements"]}
        assert by_lang["en"]["title"] == "Clarified EN Title"
        assert by_lang["en"]["is_stale"] is False
        assert by_lang["zh"]["title"] == "原始中文题目标题"
        assert by_lang["zh"]["description_md"] == "原始中文题目正文。"
        assert by_lang["zh"]["is_stale"] is True

        with Session(db_engine) as db:
            zh_row = db.execute(
                select(ProblemStatement).where(
                    ProblemStatement.problem_id == pid,
                    ProblemStatement.lang == "zh",
                )
            ).scalar_one()
            assert zh_row.is_stale is True
            assert zh_row.title == "原始中文题目标题"
