from __future__ import annotations

import csv
import io
import os
import secrets
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.clock import TEST_CLOCK_REDIS_KEY
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Organization,
    Submission,
    User,
)
from app.modules.auth.passwords import hash_password

pytestmark = pytest.mark.integration

CPP_AC_SOURCE = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""

CPP_WA_SOURCE = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b + 1) << "\\n";
    }
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_aplusb_bundle_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1.in", b"1 2\n")
        zf.writestr("1.out", b"3\n")
        zf.writestr("2.in", b"10 25\n")
        zf.writestr("2.out", b"35\n")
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
        resp = self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
        return resp.json()


@dataclass(frozen=True)
class AssignmentFixtures:
    org_a_id: int
    org_b_id: int
    class_a1_id: int
    class_a2_id: int
    class_b1_id: int
    super_admin_user: str
    super_admin_pass: str
    org_admin_a_user: str
    teacher_a1_user: str
    teacher_a2_user: str
    student_a1_id: int
    student_a1_user: str
    student_a2_id: int
    student_a2_user: str
    student_formula_id: int
    student_formula_user: str
    teacher_b_user: str
    student_b_user: str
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
def redis_clients(settings: Settings) -> Iterator[RedisClients]:
    clients = create_redis_clients(settings)
    try:
        yield clients
    finally:
        clients.cache.delete(TEST_CLOCK_REDIS_KEY)
        clients.close()


@pytest.fixture(scope="module")
def fx(db_engine: Engine, settings: Settings) -> AssignmentFixtures:
    suffix = secrets.token_hex(3)
    password = "S7AssignPass#2026"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        org_a = Organization(
            name=f"S7 Alpha {suffix}",
            slug=f"s7-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"S7 Beta {suffix}",
            slug=f"s7-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def mk_user(org_id: int, username: str, display: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=username,
                display_name=display,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        org_admin_a = mk_user(org_a.id, f"s7_admin_a_{suffix}", "Org Admin A", "org_admin")
        teacher_a1 = mk_user(org_a.id, f"s7_teacher_a1_{suffix}", "Teacher A1", "teacher")
        teacher_a2 = mk_user(org_a.id, f"s7_teacher_a2_{suffix}", "Teacher A2", "teacher")
        student_a1 = mk_user(org_a.id, f"s7_stu_a1_{suffix}", "Student Alpha One", "student")
        student_a2 = mk_user(org_a.id, f"s7_stu_a2_{suffix}", "Student Alpha Two", "student")
        student_formula = mk_user(
            org_a.id,
            f"s7_stu_fx_{suffix}",
            "=CMD|' /C calc'!A0",
            "student",
        )
        teacher_b = mk_user(org_b.id, f"s7_teacher_b_{suffix}", "Teacher B", "teacher")
        student_b = mk_user(org_b.id, f"s7_stu_b_{suffix}", "Student Beta", "student")

        cls_a1 = Classroom(org_id=org_a.id, name=f"Alpha Class 1 {suffix}", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name=f"Alpha Class 2 {suffix}", status="active")
        cls_b1 = Classroom(org_id=org_b.id, name=f"Beta Class 1 {suffix}", status="active")
        db.add_all([cls_a1, cls_a2, cls_b1])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=teacher_a2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_b1.id, teacher_id=teacher_b.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=student_a1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_b1.id, student_id=student_b.id, org_id=org_b.id),
            ]
        )
        db.commit()

        admin_pass = (
            settings.bootstrap_super_admin_password.get_secret_value()
            if settings.bootstrap_super_admin_password is not None
            else ""
        )
        assert admin_pass, "BOOTSTRAP_SUPER_ADMIN_PASSWORD must be configured"

        return AssignmentFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            class_a1_id=cls_a1.id,
            class_a2_id=cls_a2.id,
            class_b1_id=cls_b1.id,
            super_admin_user=settings.bootstrap_super_admin_username,
            super_admin_pass=admin_pass,
            org_admin_a_user=org_admin_a.username,
            teacher_a1_user=teacher_a1.username,
            teacher_a2_user=teacher_a2.username,
            student_a1_id=student_a1.id,
            student_a1_user=student_a1.username,
            student_a2_id=student_a2.id,
            student_a2_user=student_a2.username,
            student_formula_id=student_formula.id,
            student_formula_user=student_formula.username,
            teacher_b_user=teacher_b.username,
            student_b_user=student_b.username,
            password=password,
        )


def _create_published_problem(
    client: _SessionClient,
    *,
    title: str,
    visibility: str = "org_only",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    create_resp = client.request(
        "POST",
        "/api/v1/teach/problems",
        json={
            "visibility": visibility,
            "difficulty": "easy",
            "time_limit_ms": 1000,
            "memory_limit_kb": 262144,
            "statements": [
                {
                    "lang": "zh",
                    "title": title,
                    "description_md": "Read a and b and output a + b.",
                    "input_format_md": "Two integers a and b.",
                    "output_format_md": "Single integer a + b.",
                    "constraints_and_hints_md": "1 <= a, b <= 10^9",
                    "samples": [{"input": "1 2\n", "output": "3\n"}],
                }
            ],
        },
        headers=headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    prob = create_resp.json()

    upload_resp = client.request(
        "POST",
        f"/api/v1/teach/problems/{prob['id']}/test-bundles",
        data={"checker_type": "standard"},
        files={"file": ("bundle.zip", _make_aplusb_bundle_zip(), "application/zip")},
        headers=headers,
    )
    assert upload_resp.status_code == 201, upload_resp.text

    pub_resp = client.request(
        "POST",
        f"/api/v1/teach/problems/{prob['id']}/publish",
        headers=headers,
    )
    assert pub_resp.status_code == 200, pub_resp.text
    return pub_resp.json()


def _submit_and_wait_terminal(
    client: _SessionClient,
    problem_code: str,
    source_code: str,
    *,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    sub_resp: httpx.Response | None = None
    for _ in range(4):
        sub_resp = client.request(
            "POST",
            f"/api/v1/problems/{problem_code}/submissions",
            json={"language": "cpp20", "source_code": source_code},
        )
        if sub_resp.status_code != 429:
            break
        retry_after = float(sub_resp.headers.get("retry-after", "2"))
        time.sleep(min(5.0, retry_after + 0.2))
    assert sub_resp is not None and sub_resp.status_code == 202, (
        sub_resp.text if sub_resp is not None else "no response"
    )
    sub_id = sub_resp.json()["id"]

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        detail_resp = client.request("GET", f"/api/v1/submissions/{sub_id}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        if detail["is_terminal"]:
            return detail
        time.sleep(0.25)
    pytest.fail(f"Submission {sub_id} did not finish within {timeout_seconds}s")


def test_schema_has_30_tables_zero_triggers_and_stored_target_ref_id(db_engine: Engine) -> None:
    insp = inspect(db_engine)
    tables = set(insp.get_table_names()) - {"alembic_version"}
    assert len(tables) >= 30, f"expected at least 30 tables, got {len(tables)}: {sorted(tables)}"
    assert {"assignments", "assignment_problems", "assignment_targets"}.issubset(tables)

    expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    with db_engine.connect() as conn:
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert head == expected_head
        triggers = conn.execute(
            text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")
        ).scalar_one()
        assert triggers == 0
        gen_col = conn.execute(
            text(
                "SELECT EXTRA FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'assignment_targets' "
                "AND COLUMN_NAME = 'target_ref_id'"
            )
        ).scalar_one()
        assert "STORED GENERATED" in str(gen_col).upper()


def test_s7_assignment_end_to_end_clock_matrix_dynamic_roster_csv_and_governance_seam(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fx: AssignmentFixtures,
) -> None:
    cookie_name = settings.session_cookie_name
    redis_cache = redis_clients.cache

    try:
        with (
            _SessionClient(cookie_name) as teacher_a1,
            _SessionClient(cookie_name) as teacher_a2,
            _SessionClient(cookie_name) as teacher_b,
            _SessionClient(cookie_name) as student_a1,
            _SessionClient(cookie_name) as student_a2,
            _SessionClient(cookie_name) as student_b,
            _SessionClient(cookie_name) as super_admin,
        ):
            teacher_a1.login(fx.teacher_a1_user, fx.password)
            teacher_a2.login(fx.teacher_a2_user, fx.password)
            teacher_b.login(fx.teacher_b_user, fx.password)
            student_a1.login(fx.student_a1_user, fx.password)
            student_a2.login(fx.student_a2_user, fx.password)
            student_b.login(fx.student_b_user, fx.password)
            super_admin.login(fx.super_admin_user, fx.super_admin_pass)

            p1 = _create_published_problem(teacher_a1, title="S7 Pre-Assigned A+B")
            p2 = _create_published_problem(teacher_a1, title="S7 On-Time A+B")
            p3 = _create_published_problem(teacher_a1, title="S7 Attempted A+B")
            p4 = _create_published_problem(teacher_a1, title="S7 Late A+B")
            p5 = _create_published_problem(teacher_a1, title="S7 Not-Started A+B")

            draft_prob_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/problems",
                json={
                    "visibility": "org_only",
                    "difficulty": "easy",
                    "time_limit_ms": 1000,
                    "memory_limit_kb": 262144,
                    "statements": [
                        {
                            "lang": "zh",
                            "title": "S7 Draft Unpublishable",
                            "description_md": "draft",
                            "input_format_md": "in",
                            "output_format_md": "out",
                            "constraints_and_hints_md": "c",
                            "samples": [],
                        }
                    ],
                },
            )
            assert draft_prob_resp.status_code == 201
            p_draft = draft_prob_resp.json()

            redis_cache.set(TEST_CLOCK_REDIS_KEY, "2026-12-05T09:00:00Z")
            sub_p1 = _submit_and_wait_terminal(student_a1, p1["problem_code"], CPP_AC_SOURCE)
            assert sub_p1["verdict"] == "AC"

            redis_cache.set(TEST_CLOCK_REDIS_KEY, "2026-12-05T10:00:00Z")
            create_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/assignments",
                json={
                    "title": "S7 Integration Homework",
                    "description": "Verify all 5 derived matrix states",
                    "due_at": "2026-12-05T12:00:00Z",
                    "hard_deadline": False,
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            asgn_id = create_resp.json()["id"]

            assert student_a1.request("GET", "/api/v1/teach/assignments").status_code == 403
            assert student_a1.request("POST", "/api/v1/teach/assignments", json={"title": "x"}).status_code == 403
            assert teacher_b.request("GET", f"/api/v1/teach/assignments/{asgn_id}").status_code == 404
            assert teacher_b.request("GET", f"/api/v1/teach/assignments/{asgn_id}/matrix").status_code == 404
            assert teacher_b.request("GET", f"/api/v1/teach/assignments/{asgn_id}/matrix/export.csv").status_code == 404
            assert teacher_a2.request("GET", f"/api/v1/teach/assignments/{asgn_id}").status_code == 403
            assert super_admin.request("GET", f"/api/v1/teach/assignments/{asgn_id}").status_code == 400
            assert (
                super_admin.request(
                    "GET",
                    f"/api/v1/teach/assignments/{asgn_id}",
                    headers={"X-Acting-Org-Id": str(fx.org_b_id)},
                ).status_code
                == 404
            )
            assert (
                super_admin.request(
                    "GET",
                    f"/api/v1/teach/assignments/{asgn_id}",
                    headers={"X-Acting-Org-Id": str(fx.org_a_id)},
                ).status_code
                == 200
            )

            assert teacher_a1.request("POST", f"/api/v1/teach/assignments/{asgn_id}/publish").status_code == 422
            put_draft = teacher_a1.request(
                "PUT",
                f"/api/v1/teach/assignments/{asgn_id}/problems",
                json={"problem_ids": [p1["id"], p_draft["id"]]},
            )
            assert put_draft.status_code == 200
            pub_draft = teacher_a1.request("POST", f"/api/v1/teach/assignments/{asgn_id}/publish")
            assert pub_draft.status_code == 422
            assert pub_draft.json()["code"] == "PROBLEM_NOT_PUBLISHED"

            ordered_ids = [p1["id"], p2["id"], p3["id"], p4["id"], p5["id"]]
            put_probs = teacher_a1.request(
                "PUT",
                f"/api/v1/teach/assignments/{asgn_id}/problems",
                json={"problem_ids": ordered_ids},
            )
            assert put_probs.status_code == 200
            assert [p["problem_id"] for p in put_probs.json()["problems"]] == ordered_ids
            assert [p["sort_order"] for p in put_probs.json()["problems"]] == [0, 1, 2, 3, 4]

            assert (
                teacher_a1.request(
                    "PUT",
                    f"/api/v1/teach/assignments/{asgn_id}/targets",
                    json={"class_ids": [fx.class_a2_id], "student_ids": []},
                ).status_code
                == 403
            )
            assert (
                teacher_a1.request(
                    "PUT",
                    f"/api/v1/teach/assignments/{asgn_id}/targets",
                    json={"class_ids": [fx.class_b1_id], "student_ids": []},
                ).status_code
                == 404
            )

            put_targets = teacher_a1.request(
                "PUT",
                f"/api/v1/teach/assignments/{asgn_id}/targets",
                json={"class_ids": [fx.class_a1_id], "student_ids": [fx.student_formula_id]},
            )
            assert put_targets.status_code == 200, put_targets.text
            assert put_targets.json()["resolved_student_count"] == 2

            assert student_a1.request("GET", f"/api/v1/assignments/{asgn_id}").status_code == 404

            pub_ok = teacher_a1.request("POST", f"/api/v1/teach/assignments/{asgn_id}/publish")
            assert pub_ok.status_code == 200, pub_ok.text
            assert pub_ok.json()["status"] == "published"
            assert pub_ok.json()["published_at"].startswith("2026-12-05T10:00:00")

            assert student_b.request("GET", f"/api/v1/assignments/{asgn_id}").status_code == 404
            assert student_a2.request("GET", f"/api/v1/assignments/{asgn_id}").status_code == 404

            enroll_resp = teacher_a1.request(
                "POST",
                f"/api/v1/teach/classes/{fx.class_a1_id}/students/enroll",
                json={"student_id": fx.student_a2_id},
            )
            assert enroll_resp.status_code == 200, enroll_resp.text

            stu_a2_list = student_a2.request("GET", "/api/v1/assignments")
            assert stu_a2_list.status_code == 200
            assert any(item["id"] == asgn_id for item in stu_a2_list.json()["items"])

            redis_cache.set(TEST_CLOCK_REDIS_KEY, "2026-12-05T11:00:00Z")
            sub_p2 = _submit_and_wait_terminal(student_a1, p2["problem_code"], CPP_AC_SOURCE)
            assert sub_p2["verdict"] == "AC"
            time.sleep(2.1)
            sub_p3 = _submit_and_wait_terminal(student_a1, p3["problem_code"], CPP_WA_SOURCE)
            assert sub_p3["verdict"] == "WA"
            sub_a2 = _submit_and_wait_terminal(student_a2, p2["problem_code"], CPP_AC_SOURCE)
            assert sub_a2["verdict"] == "AC"

            remove_resp = teacher_a1.request(
                "DELETE",
                f"/api/v1/teach/classes/{fx.class_a1_id}/students/{fx.student_a2_id}",
            )
            assert remove_resp.status_code == 200, remove_resp.text
            assert student_a2.request("GET", f"/api/v1/assignments/{asgn_id}").status_code == 404
            with Session(db_engine) as db:
                kept = db.execute(
                    select(Submission.id).where(Submission.id == sub_a2["id"])
                ).scalar_one_or_none()
                assert kept == sub_a2["id"]

            redis_cache.set(TEST_CLOCK_REDIS_KEY, "2026-12-05T13:00:00Z")
            sub_p4 = _submit_and_wait_terminal(student_a1, p4["problem_code"], CPP_AC_SOURCE)
            assert sub_p4["verdict"] == "AC"

            matrix_resp = teacher_a1.request("GET", f"/api/v1/teach/assignments/{asgn_id}/matrix")
            assert matrix_resp.status_code == 200, matrix_resp.text
            matrix = matrix_resp.json()
            usernames = [r["username"] for r in matrix["rows"]]
            assert fx.student_a1_user in usernames
            assert fx.student_formula_user in usernames
            assert fx.student_a2_user not in usernames

            row_a1 = next(r for r in matrix["rows"] if r["username"] == fx.student_a1_user)
            statuses = [c["status"] for c in row_a1["cells"]]
            assert statuses == [
                "pre_assigned_ac",
                "on_time_ac",
                "attempted",
                "late_ac",
                "not_started",
            ]
            assert row_a1["completed_on_time"] == 2
            assert row_a1["completed_late"] == 1
            assert row_a1["completion_rate"] == pytest.approx(0.6)

            filtered_resp = teacher_a1.request(
                "GET",
                f"/api/v1/teach/assignments/{asgn_id}/matrix?class_id={fx.class_a1_id}",
            )
            assert filtered_resp.status_code == 200
            assert [r["username"] for r in filtered_resp.json()["rows"]] == [fx.student_a1_user]

            stu_detail_resp = student_a1.request("GET", f"/api/v1/assignments/{asgn_id}")
            assert stu_detail_resp.status_code == 200
            stu_detail = stu_detail_resp.json()
            assert stu_detail["is_overdue"] is True
            assert [p["cell_status"] for p in stu_detail["problems"]] == statuses
            assert stu_detail["progress"]["completed_on_time"] == 2
            assert stu_detail["progress"]["completed_late"] == 1

            csv_resp = teacher_a1.request("GET", f"/api/v1/teach/assignments/{asgn_id}/matrix/export.csv")
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers.get("content-type", "")
            assert csv_resp.content.startswith(b"\xef\xbb\xbf")
            csv_rows = list(csv.reader(io.StringIO(csv_resp.content.decode("utf-8-sig"))))
            assert csv_rows[0][:3] == ["username", "display_name", "class_names"]
            assert csv_rows[0][-3:] == ["completed_on_time", "completed_late", "completion_rate"]
            fx_row = next(r for r in csv_rows[1:] if r[0] == fx.student_formula_user)
            assert fx_row[1] == "'=CMD|' /C calc'!A0"
            a1_csv = next(r for r in csv_rows[1:] if r[0] == fx.student_a1_user)
            assert a1_csv[-3:] == ["2", "1", "60.0%"]

            drill_resp = teacher_a1.request(
                "GET",
                f"/api/v1/teach/assignments/{asgn_id}/students/{fx.student_a1_id}/problems/{p2['id']}/submissions",
            )
            assert drill_resp.status_code == 200, drill_resp.text
            drill = drill_resp.json()
            assert drill["cell_status"] == "on_time_ac"
            assert len(drill["items"]) >= 1
            assert drill["items"][0]["verdict"] == "AC"
            assert "std::cout << (a + b)" in drill["items"][0]["source_code"]

            patch_hard = teacher_a1.request(
                "PATCH",
                f"/api/v1/teach/assignments/{asgn_id}",
                json={"hard_deadline": True},
            )
            assert patch_hard.status_code == 200
            hard_matrix = teacher_a1.request("GET", f"/api/v1/teach/assignments/{asgn_id}/matrix").json()
            hard_a1 = next(r for r in hard_matrix["rows"] if r["username"] == fx.student_a1_user)
            assert [c["status"] for c in hard_a1["cells"]] == [
                "pre_assigned_ac",
                "on_time_ac",
                "attempted",
                "attempted",
                "not_started",
            ]
            assert hard_a1["completed_on_time"] == 2
            assert hard_a1["completed_late"] == 0
            assert hard_a1["completion_rate"] == pytest.approx(0.4)

            p_promo = _create_published_problem(teacher_a1, title="S7 Cross-Org Demotion Guard")
            promo_req = teacher_a1.request(
                "POST",
                f"/api/v1/teach/problems/{p_promo['problem_code']}/promotion-requests",
                json={"request_note": "Promote for cross-org seam check"},
            )
            assert promo_req.status_code == 201, promo_req.text
            promo_id = promo_req.json()["id"]
            approve_resp = super_admin.request(
                "POST",
                f"/api/v1/admin/promotion-requests/{promo_id}/approve",
                json={"review_note": "Approved"},
            )
            assert approve_resp.status_code == 200, approve_resp.text

            org_b_asgn = teacher_b.request(
                "POST",
                "/api/v1/teach/assignments",
                json={"title": "Org B Uses Public Problem", "problem_ids": [p_promo["id"]]},
            )
            assert org_b_asgn.status_code == 201, org_b_asgn.text
            org_b_asgn_id = org_b_asgn.json()["id"]

            demote_blocked = super_admin.request(
                "POST",
                f"/api/v1/admin/problems/{p_promo['problem_code']}/demote",
                json={"reason": "Attempt demotion while Org B assignment references problem"},
            )
            assert demote_blocked.status_code == 409, demote_blocked.text
            assert demote_blocked.json()["code"] == "CROSS_ORG_REFERENCES_EXIST"

            clear_b = teacher_b.request(
                "PUT",
                f"/api/v1/teach/assignments/{org_b_asgn_id}/problems",
                json={"problem_ids": []},
            )
            assert clear_b.status_code == 200
            org_a_own = teacher_a1.request(
                "POST",
                "/api/v1/teach/assignments",
                json={"title": "Org A Own Reference", "problem_ids": [p_promo["id"]]},
            )
            assert org_a_own.status_code == 201
            demote_ok = super_admin.request(
                "POST",
                f"/api/v1/admin/problems/{p_promo['problem_code']}/demote",
                json={"reason": "Cross-org reference cleared"},
            )
            assert demote_ok.status_code == 200, demote_ok.text
            assert demote_ok.json()["visibility"] == "org_only"
    finally:
        redis_cache.delete(TEST_CLOCK_REDIS_KEY)
