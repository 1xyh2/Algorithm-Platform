from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Organization,
    Problem,
    ProblemStatement,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)

pytestmark = pytest.mark.integration

LOCKED_PHASE1A_TABLES: frozenset[str] = frozenset(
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
    }
)

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

CPP_AC = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) std::cout << (a + b) << "\\n";
    return 0;
}
"""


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
        files: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        resp = self._client.request(
            method,
            f"{self._base_url}{path}",
            json=json,
            files=files,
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


def test_phase1a_schema_20_locked_tables_and_cross_phase_seams() -> None:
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
            assert tables == LOCKED_PHASE1A_TABLES, (
                f"Expected exact 20 locked Phase 1A tables. "
                f"Missing={LOCKED_PHASE1A_TABLES - tables}, Extra={tables - LOCKED_PHASE1A_TABLES}"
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

            sub_cols = {
                row[0]: row[1]
                for row in conn.execute(
                    text(
                        """
                        SELECT column_name, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'submissions'
                        """
                    ),
                    {"schema": schema_name},
                ).all()
            }
            assert sub_cols["context_type"] == "NO"
            assert sub_cols["context_id"] == "YES"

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

            att_live_col = conn.execute(
                text(
                    """
                    SELECT is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = :schema
                      AND table_name = 'attendance_sessions'
                      AND column_name = 'live_session_id'
                    """
                ),
                {"schema": schema_name},
            ).scalar_one()
            assert att_live_col == "YES"

            att_live_fks = conn.execute(
                text(
                    """
                    SELECT constraint_name
                    FROM information_schema.key_column_usage
                    WHERE table_schema = :schema
                      AND table_name = 'attendance_sessions'
                      AND column_name = 'live_session_id'
                      AND referenced_table_name IS NOT NULL
                    """
                ),
                {"schema": schema_name},
            ).all()
            assert att_live_fks == [], f"attendance_sessions.live_session_id must have no FK in Phase 1A: {att_live_fks}"

            daily_pk = [
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT column_name
                        FROM information_schema.key_column_usage
                        WHERE table_schema = :schema
                          AND table_name = 'user_daily_checkins'
                          AND constraint_name = 'PRIMARY'
                        ORDER BY ordinal_position
                        """
                    ),
                    {"schema": schema_name},
                ).all()
            ]
            assert daily_pk == ["user_id", "checkin_date"]

            ws_gen_cols = {
                row[0]: row[1]
                for row in conn.execute(
                    text(
                        """
                        SELECT column_name, generation_expression
                        FROM information_schema.columns
                        WHERE table_schema = :schema
                          AND table_name = 'workspace_nodes'
                          AND column_name IN ('parent_key', 'active_flag')
                        """
                    ),
                    {"schema": schema_name},
                ).all()
            }
            assert ws_gen_cols.get("parent_key")
            assert ws_gen_cols.get("active_flag")

            dedup_gen = conn.execute(
                text(
                    """
                    SELECT generation_expression
                    FROM information_schema.columns
                    WHERE table_schema = :schema
                      AND table_name = 'problems'
                      AND column_name = 'dedup_scope_org_id'
                    """
                ),
                {"schema": schema_name},
            ).scalar_one()
            assert dedup_gen

            ft_indexes = conn.execute(
                text(
                    """
                    SELECT index_type
                    FROM information_schema.statistics
                    WHERE table_schema = :schema
                      AND table_name = 'problem_statements'
                      AND index_name = 'ft_problem_statements_title'
                    """
                ),
                {"schema": schema_name},
            ).scalars().all()
            assert "FULLTEXT" in ft_indexes
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def matrix_env() -> Iterator[dict[str, Any]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    run_seed(engine, settings)

    tag = secrets.token_hex(4)
    password = f"Matrix#{tag}"
    pw_hash = hash_password(password)

    with Session(engine) as db:
        org_a = Organization(name=f"DoD Org A {tag}", slug=f"dod-a-{tag}", timezone="Asia/Shanghai")
        org_b = Organization(name=f"DoD Org B {tag}", slug=f"dod-b-{tag}", timezone="Asia/Shanghai")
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

        sa = mk_user(None, f"dod_sa_{tag}", "super_admin")
        oa_a = mk_user(org_a.id, f"dod_oa_a_{tag}", "org_admin")
        t_a = mk_user(org_a.id, f"dod_t_a_{tag}", "teacher")
        s_a = mk_user(org_a.id, f"dod_s_a_{tag}", "student")

        oa_b = mk_user(org_b.id, f"dod_oa_b_{tag}", "org_admin")
        t_b = mk_user(org_b.id, f"dod_t_b_{tag}", "teacher")
        s_b = mk_user(org_b.id, f"dod_s_b_{tag}", "student")

        cls_a = Classroom(org_id=org_a.id, name=f"DoD Class A {tag}", status="active")
        cls_b = Classroom(org_id=org_b.id, name=f"DoD Class B {tag}", status="active")
        db.add_all([cls_a, cls_b])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a.id, teacher_id=t_a.id, org_id=org_a.id, is_lead=True),
                ClassStudent(class_id=cls_a.id, student_id=s_a.id, org_id=org_a.id),
                ClassTeacher(class_id=cls_b.id, teacher_id=t_b.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=cls_b.id, student_id=s_b.id, org_id=org_b.id),
            ]
        )

        def mk_org_problem(visibility: str, publish: bool) -> Problem:
            p = Problem(
                problem_code=f"__dod_{secrets.token_hex(4)}",
                visibility=visibility,
                status="draft",
                origin_org_id=org_a.id,
                created_by=t_a.id,
                source_platform="local",
                external_id=f"dod_{secrets.token_hex(5)}",
                difficulty="easy",
            )
            db.add(p)
            db.flush()
            p.problem_code = f"P{1000 + p.id}"
            db.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=f"Org A {visibility} {tag}",
                    description_md="Org A scoped problem.",
                    input_format_md="a b",
                    output_format_md="a+b",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "1 2\n", "output": "3\n"}],
                )
            )
            db.flush()
            spec = build_validated_bundle_from_files([("1.in", b"1 2\n"), ("1.out", b"3\n")])
            create_test_bundle_for_problem(
                db,
                problem=p,
                uploaded_by=t_a.id,
                provenance="manual",
                spec=spec,
                testcases_dir=settings.testcases_dir,
                commit=False,
            )
            if publish:
                p.status = "published"
            return p

        org_only_prob = mk_org_problem("org_only", publish=True)
        private_prob = mk_org_problem("private", publish=False)
        org_b_prob = Problem(
            problem_code=f"__dodb_{secrets.token_hex(4)}",
            visibility="org_only",
            status="draft",
            origin_org_id=org_b.id,
            created_by=t_b.id,
            source_platform="local",
            external_id=f"dodb_{secrets.token_hex(5)}",
            difficulty="easy",
        )
        db.add(org_b_prob)
        db.flush()
        org_b_prob.problem_code = f"P{1000 + org_b_prob.id}"
        db.add(
            ProblemStatement(
                problem_id=org_b_prob.id,
                lang="en",
                title=f"Org B Target {tag}",
                description_md="Org B problem.",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="",
                samples_json=[{"input": "1 2\n", "output": "3\n"}],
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
            "oa_a": (oa_a.id, oa_a.username),
            "t_a": (t_a.id, t_a.username),
            "s_a": (s_a.id, s_a.username),
            "oa_b": (oa_b.id, oa_b.username),
            "t_b": (t_b.id, t_b.username),
            "s_b": (s_b.id, s_b.username),
            "org_only_id": org_only_prob.id,
            "org_only_code": org_only_prob.problem_code,
            "private_id": private_prob.id,
            "private_code": private_prob.problem_code,
            "org_b_code": org_b_prob.problem_code,
        }

    try:
        yield data
    finally:
        redis_clients.close()
        engine.dispose()


def test_phase1a_complete_cross_organization_404_matrix(matrix_env: dict[str, Any]) -> None:
    cookie_name = matrix_env["settings"].session_cookie_name
    tag = matrix_env["tag"]
    pw = matrix_env["password"]
    org_b_hdr = {"X-Acting-Org-Id": str(matrix_env["org_b_id"])}
    cls_a = matrix_env["cls_a_id"]
    cls_b = matrix_env["cls_b_id"]
    s_a_id, s_a_uname = matrix_env["s_a"]
    t_a_id, t_a_uname = matrix_env["t_a"]
    _, oa_b_uname = matrix_env["oa_b"]
    t_b_id, t_b_uname = matrix_env["t_b"]
    s_b_id, s_b_uname = matrix_env["s_b"]
    sa_uname = matrix_env["sa"]
    org_only_id = matrix_env["org_only_id"]
    org_only_code = matrix_env["org_only_code"]
    private_id = matrix_env["private_id"]
    private_code = matrix_env["private_code"]
    org_b_code = matrix_env["org_b_code"]

    with (
        _SessionClient(cookie_name) as c_ta,
        _SessionClient(cookie_name) as c_sa_stu,
        _SessionClient(cookie_name) as c_oab,
        _SessionClient(cookie_name) as c_tb,
        _SessionClient(cookie_name) as c_sb,
        _SessionClient(cookie_name) as c_super,
    ):
        assert c_ta.login(t_a_uname, pw).status_code == 200
        assert c_sa_stu.login(s_a_uname, pw).status_code == 200
        assert c_oab.login(oa_b_uname, pw).status_code == 200
        assert c_tb.login(t_b_uname, pw).status_code == 200
        assert c_sb.login(s_b_uname, pw).status_code == 200
        assert c_super.login(sa_uname, pw).status_code == 200

        asset_resp = c_ta.request(
            "POST",
            "/api/v1/assets",
            files={"file": ("diagram.png", TINY_PNG, "image/png")},
        )
        assert asset_resp.status_code == 201, asset_resp.text
        asset_id = asset_resp.json()["public_id"]

        pending_asset_resp = c_ta.request(
            "POST",
            "/api/v1/assets",
            files={"file": ("pending.png", TINY_PNG, "image/png")},
        )
        assert pending_asset_resp.status_code == 201, pending_asset_resp.text
        pending_asset_id = pending_asset_resp.json()["public_id"]

        assert (
            c_ta.request(
                "PATCH",
                f"/api/v1/problems/{org_only_code}",
                json={
                    "statements": [
                        {
                            "lang": "en",
                            "title": "Org A Asset Problem",
                            "description_md": f"Diagram: ![img](/api/v1/assets/{asset_id})",
                            "input_format_md": "a b",
                            "output_format_md": "a+b",
                            "constraints_and_hints_md": "",
                            "samples": [{"input": "1 2\n", "output": "3\n"}],
                        }
                    ]
                },
            ).status_code
            == 200
        )

        att_resp = c_ta.request(
            "POST",
            f"/api/v1/teach/classes/{cls_a}/attendance-sessions",
            json={"title": "Org A Roll Call", "duration_minutes": 15, "late_grace_minutes": 5},
        )
        assert att_resp.status_code == 201, att_resp.text
        att_sess_id = att_resp.json()["id"]
        att_code = att_resp.json()["checkin_code"]

        att_b_resp = c_tb.request(
            "POST",
            f"/api/v1/teach/classes/{cls_b}/attendance-sessions",
            json={"title": "Org B Roll Call", "duration_minutes": 15, "late_grace_minutes": 5},
        )
        assert att_b_resp.status_code == 201, att_b_resp.text
        att_sess_b_id = att_b_resp.json()["id"]

        ws_resp = c_sa_stu.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "org_a_secret.cpp", "language": "cpp20", "content": CPP_AC},
        )
        assert ws_resp.status_code == 201, ws_resp.text
        ws_node_id = ws_resp.json()["node"]["id"]

        cr_resp = c_sa_stu.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "cpp20", "source_code": CPP_AC, "stdin": "1 2\n"},
        )
        assert cr_resp.status_code == 202, cr_resp.text
        run_id = cr_resp.json()["job_id"]

        sub_resp = c_sa_stu.request(
            "POST",
            f"/api/v1/problems/{org_only_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_AC},
        )
        assert sub_resp.status_code == 202, sub_resp.text
        sub_id = sub_resp.json()["id"]

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            chk = c_sa_stu.request("GET", f"/api/v1/submissions/{sub_id}")
            if chk.status_code == 200 and chk.json()["is_terminal"]:
                break
            time.sleep(0.15)

        bundle_upload_files = [
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
        ]
        bulk_csv_files = {
            "file": ("students.csv", f"username,display_name\nximp_{tag},Cross Org\n".encode(), "text/csv")
        }

        checks: list[
            tuple[str, _SessionClient, str, str, object | None, Any, dict[str, str] | None]
        ] = [
            # Auth org members
            ("members/org_get", c_oab, "GET", f"/api/v1/org/members/{s_a_id}", None, None, None),
            ("members/org_disable", c_oab, "POST", f"/api/v1/org/members/{s_a_id}/disable", None, None, None),
            ("members/org_reset_pw", c_oab, "POST", f"/api/v1/org/members/{s_a_id}/reset-password", {"new_password": "ValidPassword1!"}, None, None),
            # Org users
            ("users/org_get", c_oab, "GET", f"/api/v1/org/users/{s_a_id}", None, None, None),
            ("users/org_patch", c_oab, "PATCH", f"/api/v1/org/users/{s_a_id}", {"display_name": "X"}, None, None),
            ("users/org_reset_pw", c_oab, "POST", f"/api/v1/org/users/{s_a_id}/reset-password", None, None, None),
            ("users/org_disable", c_oab, "POST", f"/api/v1/org/users/{s_a_id}/disable", None, None, None),
            ("users/org_enable", c_oab, "POST", f"/api/v1/org/users/{s_a_id}/enable", None, None, None),
            ("users/org_create_student_xorg_class", c_oab, "POST", "/api/v1/org/students", {"username": f"xstu_{tag}", "display_name": "X", "class_ids": [cls_a]}, None, None),
            # Org classes & rosters
            ("classes/org_create_xorg_teacher", c_oab, "POST", "/api/v1/org/classes", {"name": f"XClassT {tag}", "lead_teacher_id": t_a_id}, None, None),
            ("classes/org_create_xorg_student", c_oab, "POST", "/api/v1/org/classes", {"name": f"XClassS {tag}", "student_ids": [s_a_id]}, None, None),
            ("classes/org_get", c_oab, "GET", f"/api/v1/org/classes/{cls_a}", None, None, None),
            ("classes/org_patch", c_oab, "PATCH", f"/api/v1/org/classes/{cls_a}", {"name": "X"}, None, None),
            ("classes/org_archive", c_oab, "POST", f"/api/v1/org/classes/{cls_a}/archive", None, None, None),
            ("classes/org_restore", c_oab, "POST", f"/api/v1/org/classes/{cls_a}/restore", None, None, None),
            ("classes/org_assign_teacher_xorg_class", c_oab, "POST", f"/api/v1/org/classes/{cls_a}/teachers", {"teacher_id": t_b_id, "is_lead": False}, None, None),
            ("classes/org_assign_teacher_xorg_user", c_oab, "POST", f"/api/v1/org/classes/{cls_b}/teachers", {"teacher_id": t_a_id, "is_lead": False}, None, None),
            ("classes/org_remove_teacher_xorg_class", c_oab, "DELETE", f"/api/v1/org/classes/{cls_a}/teachers/{t_a_id}", None, None, None),
            ("classes/org_remove_teacher_xorg_user", c_oab, "DELETE", f"/api/v1/org/classes/{cls_b}/teachers/{t_a_id}", None, None, None),
            ("classes/org_enroll_student_xorg_class", c_oab, "POST", f"/api/v1/org/classes/{cls_a}/students", {"student_id": s_b_id}, None, None),
            ("classes/org_enroll_student_xorg_user", c_oab, "POST", f"/api/v1/org/classes/{cls_b}/students", {"student_id": s_a_id}, None, None),
            ("classes/org_remove_student_xorg_class", c_oab, "DELETE", f"/api/v1/org/classes/{cls_a}/students/{s_a_id}", None, None, None),
            ("classes/org_remove_student_xorg_user", c_oab, "DELETE", f"/api/v1/org/classes/{cls_b}/students/{s_a_id}", None, None, None),
            # Teach classes, students, and homepages
            ("classes/teach_get", c_tb, "GET", f"/api/v1/teach/classes/{cls_a}", None, None, None),
            ("classes/teach_get_org_admin", c_oab, "GET", f"/api/v1/teach/classes/{cls_a}", None, None, None),
            ("classes/teach_enroll_xorg_class", c_tb, "POST", f"/api/v1/teach/classes/{cls_a}/students/enroll", {"student_id": s_b_id}, None, None),
            ("classes/teach_enroll_xorg_student", c_tb, "POST", f"/api/v1/teach/classes/{cls_b}/students/enroll", {"student_id": s_a_id}, None, None),
            ("classes/teach_bulk_import_xorg_class", c_tb, "POST", f"/api/v1/teach/classes/{cls_a}/students/bulk-import", None, bulk_csv_files, None),
            ("classes/teach_create_student_xorg_class", c_tb, "POST", f"/api/v1/teach/classes/{cls_a}/students", {"username": f"xtcs_{tag}", "display_name": "XTCS"}, None, None),
            ("classes/teach_remove_student_xorg_class", c_tb, "DELETE", f"/api/v1/teach/classes/{cls_a}/students/{s_a_id}", None, None, None),
            ("classes/teach_remove_student_xorg_student", c_tb, "DELETE", f"/api/v1/teach/classes/{cls_b}/students/{s_a_id}", None, None, None),
            ("classes/teach_reset_pw_xorg_class", c_tb, "POST", f"/api/v1/teach/classes/{cls_a}/students/{s_a_id}/reset-password", None, None, None),
            ("classes/teach_reset_pw_xorg_student", c_tb, "POST", f"/api/v1/teach/classes/{cls_b}/students/{s_a_id}/reset-password", None, None, None),
            ("home/teach_xorg_class_filter", c_tb, "GET", f"/api/v1/home/teach?class_id={cls_a}", None, None, None),
            # Attendance sessions, overrides, audit logs, summaries, CSV export, student check-in
            ("attendance/teach_create_xorg_class", c_tb, "POST", f"/api/v1/teach/classes/{cls_a}/attendance-sessions", {"title": "X", "duration_minutes": 15, "late_grace_minutes": 5}, None, None),
            ("attendance/teach_list_xorg_class", c_tb, "GET", f"/api/v1/teach/classes/{cls_a}/attendance-sessions", None, None, None),
            ("attendance/teach_summary_xorg_class", c_tb, "GET", f"/api/v1/teach/classes/{cls_a}/attendance/summary", None, None, None),
            ("attendance/teach_export_xorg_class", c_tb, "GET", f"/api/v1/teach/classes/{cls_a}/attendance/export", None, None, None),
            ("attendance_sessions/teach_get", c_tb, "GET", f"/api/v1/teach/attendance-sessions/{att_sess_id}", None, None, None),
            ("attendance_sessions/teach_close", c_tb, "POST", f"/api/v1/teach/attendance-sessions/{att_sess_id}/close", None, None, None),
            ("attendance_sessions/teach_extend", c_tb, "POST", f"/api/v1/teach/attendance-sessions/{att_sess_id}/extend", {"extend_minutes": 5}, None, None),
            ("attendance_sessions/teach_refresh_code", c_tb, "POST", f"/api/v1/teach/attendance-sessions/{att_sess_id}/refresh-code", None, None, None),
            ("attendance_records/override_xorg_session", c_tb, "PATCH", f"/api/v1/teach/attendance-sessions/{att_sess_id}/records/{s_a_id}", {"status": "excused"}, None, None),
            ("attendance_records/override_xorg_student", c_tb, "PATCH", f"/api/v1/teach/attendance-sessions/{att_sess_b_id}/records/{s_a_id}", {"status": "excused"}, None, None),
            ("attendance_sessions/audit_logs", c_tb, "GET", f"/api/v1/teach/attendance-sessions/{att_sess_id}/audit-logs", None, None, None),
            ("attendance_sessions/student_checkin", c_sb, "POST", f"/api/v1/attendance-sessions/{att_sess_id}/check-in", {"code": att_code}, None, None),
            # Problems (direct + teach management including archive/restore/publish)
            ("problems/org_only_get_student", c_sb, "GET", f"/api/v1/problems/{org_only_code}", None, None, None),
            ("problems/org_only_get_teacher", c_tb, "GET", f"/api/v1/problems/{org_only_code}", None, None, None),
            ("problems/org_only_get_org_admin", c_oab, "GET", f"/api/v1/problems/{org_only_code}", None, None, None),
            ("problems/org_only_get_super_acting_b", c_super, "GET", f"/api/v1/problems/{org_only_code}", None, None, org_b_hdr),
            ("problems/org_only_patch_direct", c_oab, "PATCH", f"/api/v1/problems/{org_only_code}", {"difficulty": "hard"}, None, None),
            ("problems/org_only_patch_direct_super_acting_b", c_super, "PATCH", f"/api/v1/problems/{org_only_code}", {"difficulty": "hard"}, None, org_b_hdr),
            ("problems/private_get_org_admin", c_oab, "GET", f"/api/v1/problems/{private_code}", None, None, None),
            ("problems/private_patch_direct", c_oab, "PATCH", f"/api/v1/problems/{private_code}", {"difficulty": "hard"}, None, None),
            ("problems/private_patch_direct_super_acting_b", c_super, "PATCH", f"/api/v1/problems/{private_code}", {"difficulty": "hard"}, None, org_b_hdr),
            ("problems/teach_get_org_only_teacher", c_tb, "GET", f"/api/v1/teach/problems/{org_only_code}", None, None, None),
            ("problems/teach_get_org_only_org_admin", c_oab, "GET", f"/api/v1/teach/problems/{org_only_code}", None, None, None),
            ("problems/teach_get_org_only_super_acting_b", c_super, "GET", f"/api/v1/teach/problems/{org_only_code}", None, None, org_b_hdr),
            ("problems/teach_patch_org_only", c_oab, "PATCH", f"/api/v1/teach/problems/{org_only_code}", {"difficulty": "hard"}, None, None),
            ("problems/teach_archive_org_only_teacher", c_tb, "POST", f"/api/v1/teach/problems/{org_only_code}/archive", None, None, None),
            ("problems/teach_archive_org_only_org_admin", c_oab, "POST", f"/api/v1/teach/problems/{org_only_code}/archive", None, None, None),
            ("problems/teach_archive_org_only_super_acting_b", c_super, "POST", f"/api/v1/teach/problems/{org_only_code}/archive", None, None, org_b_hdr),
            ("problems/teach_restore_org_only_teacher", c_tb, "POST", f"/api/v1/teach/problems/{org_only_code}/restore", None, None, None),
            ("problems/teach_restore_org_only_org_admin", c_oab, "POST", f"/api/v1/teach/problems/{org_only_code}/restore", None, None, None),
            ("problems/teach_restore_org_only_super_acting_b", c_super, "POST", f"/api/v1/teach/problems/{org_only_code}/restore", None, None, org_b_hdr),
            ("problems/teach_publish_private_org_admin", c_oab, "POST", f"/api/v1/teach/problems/{private_code}/publish", None, None, None),
            ("problems/teach_archive_private_org_admin", c_oab, "POST", f"/api/v1/teach/problems/{private_code}/archive", None, None, None),
            ("problems/teach_restore_private_org_admin", c_oab, "POST", f"/api/v1/teach/problems/{private_code}/restore", None, None, None),
            # Test bundles (real /api/v1/teach/problems/{code}/test-bundles routes)
            ("test_bundles/teach_get_org_only_teacher", c_tb, "GET", f"/api/v1/teach/problems/{org_only_code}/test-bundles", None, None, None),
            ("test_bundles/teach_get_org_only_org_admin", c_oab, "GET", f"/api/v1/teach/problems/{org_only_code}/test-bundles", None, None, None),
            ("test_bundles/teach_get_org_only_super_acting_b", c_super, "GET", f"/api/v1/teach/problems/{org_only_code}/test-bundles", None, None, org_b_hdr),
            ("test_bundles/teach_get_private_org_admin", c_oab, "GET", f"/api/v1/teach/problems/{private_code}/test-bundles", None, None, None),
            ("test_bundles/teach_upload_org_only", c_oab, "POST", f"/api/v1/teach/problems/{org_only_code}/test-bundles", None, bundle_upload_files, None),
            # Media assets (attached + pending + cross-org attachment attempt)
            ("media_assets/attached_get_student", c_sb, "GET", f"/api/v1/assets/{asset_id}", None, None, None),
            ("media_assets/attached_get_teacher", c_tb, "GET", f"/api/v1/assets/{asset_id}", None, None, None),
            ("media_assets/attached_get_org_admin", c_oab, "GET", f"/api/v1/assets/{asset_id}", None, None, None),
            ("media_assets/attached_get_super_acting_b", c_super, "GET", f"/api/v1/assets/{asset_id}", None, None, org_b_hdr),
            ("media_assets/pending_get_teacher", c_tb, "GET", f"/api/v1/assets/{pending_asset_id}", None, None, None),
            ("media_assets/pending_get_org_admin", c_oab, "GET", f"/api/v1/assets/{pending_asset_id}", None, None, None),
            ("media_assets/pending_get_super_acting_b", c_super, "GET", f"/api/v1/assets/{pending_asset_id}", None, None, org_b_hdr),
            (
                "media_assets/attach_xorg_pending_to_org_b_problem",
                c_tb,
                "PATCH",
                f"/api/v1/teach/problems/{org_b_code}",
                {
                    "statements": [
                        {
                            "lang": "en",
                            "title": "Org B Hijack Asset",
                            "description_md": f"Steal: ![img](/api/v1/assets/{pending_asset_id})",
                            "input_format_md": "a b",
                            "output_format_md": "a+b",
                            "constraints_and_hints_md": "",
                            "samples": [{"input": "1 2\n", "output": "3\n"}],
                        }
                    ]
                },
                None,
                None,
            ),
            # Workspace nodes & problem file linking
            ("workspace/ensure_file_xorg_org_only", c_sb, "POST", f"/api/v1/workspace/problems/{org_only_code}/ensure-file", {"language": "cpp20"}, None, None),
            ("workspace/ensure_file_xorg_private", c_oab, "POST", f"/api/v1/workspace/problems/{private_code}/ensure-file", {"language": "cpp20"}, None, None),
            ("workspace/create_file_xorg_problem_id", c_sb, "POST", "/api/v1/workspace/files", {"name": "xorg_link.cpp", "language": "cpp20", "content": CPP_AC, "problem_id": org_only_id}, None, None),
            ("workspace/create_file_xorg_private_problem_id", c_oab, "POST", "/api/v1/workspace/files", {"name": "xorg_priv_link.cpp", "language": "cpp20", "content": CPP_AC, "problem_id": private_id}, None, None),
            ("workspace_nodes/get_student", c_sb, "GET", f"/api/v1/workspace/files/{ws_node_id}", None, None, None),
            ("workspace_nodes/get_org_admin", c_oab, "GET", f"/api/v1/workspace/files/{ws_node_id}", None, None, None),
            ("workspace_nodes/save_student", c_sb, "PUT", f"/api/v1/workspace/files/{ws_node_id}", {"content": "// hijack\n", "expected_version": 1}, None, None),
            ("workspace_nodes/duplicate_file", c_sb, "POST", f"/api/v1/workspace/files/{ws_node_id}/duplicate", None, None, None),
            ("workspace_nodes/duplicate_node", c_sb, "POST", f"/api/v1/workspace/nodes/{ws_node_id}/duplicate", None, None, None),
            ("workspace_nodes/patch_node", c_sb, "PATCH", f"/api/v1/workspace/nodes/{ws_node_id}", {"name": "hijacked.cpp"}, None, None),
            ("workspace_nodes/delete", c_sb, "DELETE", f"/api/v1/workspace/nodes/{ws_node_id}", None, None, None),
            ("workspace_nodes/restore", c_sb, "POST", f"/api/v1/workspace/nodes/{ws_node_id}/restore", None, None, None),
            ("workspace_nodes/purge", c_sb, "DELETE", f"/api/v1/workspace/nodes/{ws_node_id}/purge", None, None, None),
            # Custom runs
            ("custom_runs/create_xorg_problem_id", c_sb, "POST", "/api/v1/custom-runs", {"language": "cpp20", "source_code": CPP_AC, "stdin": "1 2\n", "problem_id": org_only_id}, None, None),
            ("custom_runs/create_xorg_problem_code", c_sb, "POST", "/api/v1/custom-runs", {"language": "cpp20", "source_code": CPP_AC, "stdin": "1 2\n", "problem_code": private_code}, None, None),
            ("custom_runs/get_student", c_sb, "GET", f"/api/v1/custom-runs/{run_id}", None, None, None),
            ("custom_runs/get_org_admin", c_oab, "GET", f"/api/v1/custom-runs/{run_id}", None, None, None),
            ("custom_runs/get_super_acting_b", c_super, "GET", f"/api/v1/custom-runs/{run_id}", None, None, org_b_hdr),
            ("custom_runs/events_student", c_sb, "GET", f"/api/v1/custom-runs/{run_id}/events", None, None, None),
            ("custom_runs/events_org_admin", c_oab, "GET", f"/api/v1/custom-runs/{run_id}/events", None, None, None),
            # Submissions
            ("problems/submissions_list_org_admin", c_oab, "GET", f"/api/v1/problems/{org_only_code}/submissions", None, None, None),
            ("problems/submissions_list_student", c_sb, "GET", f"/api/v1/problems/{org_only_code}/submissions", None, None, None),
            ("problems/submissions_list_super_acting_b", c_super, "GET", f"/api/v1/problems/{org_only_code}/submissions", None, None, org_b_hdr),
            ("problems/submissions_post_student", c_sb, "POST", f"/api/v1/problems/{org_only_code}/submissions", {"language": "cpp20", "source_code": CPP_AC}, None, None),
            ("problems/submissions_post_org_admin", c_oab, "POST", f"/api/v1/problems/{private_code}/submissions", {"language": "cpp20", "source_code": CPP_AC}, None, None),
            ("submissions/get_student", c_sb, "GET", f"/api/v1/submissions/{sub_id}", None, None, None),
            ("submissions/get_teacher", c_tb, "GET", f"/api/v1/submissions/{sub_id}", None, None, None),
            ("submissions/get_org_admin", c_oab, "GET", f"/api/v1/submissions/{sub_id}", None, None, None),
            ("submissions/get_super_acting_b", c_super, "GET", f"/api/v1/submissions/{sub_id}", None, None, org_b_hdr),
            ("submissions/events_student", c_sb, "GET", f"/api/v1/submissions/{sub_id}/events", None, None, None),
            ("submissions/events_org_admin", c_oab, "GET", f"/api/v1/submissions/{sub_id}/events", None, None, None),
            ("submissions/events_super_acting_b", c_super, "GET", f"/api/v1/submissions/{sub_id}/events", None, None, org_b_hdr),
            # Profiles & single-student CSV export
            ("profiles/analytics_student", c_sb, "GET", f"/api/v1/profiles/{s_a_uname}/analytics", None, None, None),
            ("profiles/analytics_teacher", c_tb, "GET", f"/api/v1/profiles/{s_a_uname}/analytics", None, None, None),
            ("profiles/analytics_org_admin", c_oab, "GET", f"/api/v1/profiles/{s_a_uname}/analytics", None, None, None),
            ("profiles/analytics_super_acting_b", c_super, "GET", f"/api/v1/profiles/{s_a_uname}/analytics", None, None, org_b_hdr),
            ("profiles/report_csv_student", c_sb, "GET", f"/api/v1/profiles/{s_a_uname}/report.csv", None, None, None),
            ("profiles/report_csv_teacher", c_tb, "GET", f"/api/v1/profiles/{s_a_uname}/report.csv", None, None, None),
            ("profiles/report_csv_org_admin", c_oab, "GET", f"/api/v1/profiles/{s_a_uname}/report.csv", None, None, None),
            ("profiles/report_csv_super_acting_b", c_super, "GET", f"/api/v1/profiles/{s_a_uname}/report.csv", None, None, org_b_hdr),
            ("profiles/class_filter_cross_org_analytics", c_sb, "GET", f"/api/v1/profiles/{s_b_uname}/analytics?class_id={cls_a}", None, None, None),
            ("profiles/class_filter_cross_org_csv", c_oab, "GET", f"/api/v1/profiles/{s_b_uname}/report.csv?class_id={cls_a}", None, None, None),
        ]

        failures: list[str] = []
        for label, client, method, path, payload, files, hdrs in checks:
            resp = client.request(method, path, json=payload, files=files, headers=hdrs)
            if resp.status_code != 404:
                failures.append(f"{label} ({method} {path}): expected 404, got {resp.status_code} ({resp.text[:160]})")

        assert not failures, "Cross-organization 404 matrix failures:\n" + "\n".join(failures)
