from __future__ import annotations

import datetime as dt
import hashlib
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
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.clock import TEST_CLOCK_REDIS_KEY
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    AuditLog,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    Organization,
    Problem,
    Submission,
    SubmissionDetail,
    User,
    UserProblemStatus,
)
from app.modules.auth.passwords import hash_password
from app.modules.ops.dr import reconcile_after_restore
from app.modules.profiles.cache import profile_analytics_cache_key
from app.modules.submissions.domain import submission_rate_limit_key
from app.modules.submissions.reconcile import reconcile_platform_counters

pytestmark = pytest.mark.integration

CPP_ADD_SOURCE = """#include <iostream>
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
        std::cout << (a + b + 42) << "\\n";
    }
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_bundle_zip(cases: list[tuple[str, bytes, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for cid, inp, out in cases:
            zf.writestr(f"{cid}.in", inp)
            zf.writestr(f"{cid}.out", out)
    return buf.getvalue()


def _make_add_bundle_zip() -> bytes:
    return _make_bundle_zip([("1", b"2 3\n", b"5\n"), ("2", b"10 20\n", b"30\n")])


class _SessionClient:
    def __init__(
        self,
        cookie_name: str,
        *,
        default_headers: dict[str, str] | None = None,
    ) -> None:
        self._cookie_name = cookie_name
        self._default_headers = dict(default_headers or {})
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
        files: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(self._default_headers)
        if headers:
            req_headers.update(headers)
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(
            method,
            f"{_api_base_url()}{path}",
            json=json,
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
class ExamFixtures:
    org_a_id: int
    org_b_id: int
    class_a1_id: int
    class_a2_id: int
    teacher_a1_user: str
    teacher_a2_user: str
    teacher_b1_user: str
    student_a1_id: int
    student_a1_user: str
    student_a2_id: int
    student_a2_user: str
    student_a3_id: int
    student_a3_user: str
    student_b1_user: str
    password: str


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings()


@pytest.fixture(scope="module")
def db_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(settings)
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
def fixtures(settings: Settings, db_engine: Engine) -> ExamFixtures:
    run_seed(db_engine, settings)
    suffix = secrets.token_hex(3)
    password = f"ExamModePass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        org_a = Organization(
            name=f"Exam Org A {suffix}",
            slug=f"exam-org-a-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Exam Org B {suffix}",
            slug=f"exam-org-b-{suffix}",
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

        ta1 = mk_user(org_a.id, f"ex_ta1_{suffix}", "Exam Teacher A1", "teacher")
        ta2 = mk_user(org_a.id, f"ex_ta2_{suffix}", "Exam Teacher A2", "teacher")
        tb1 = mk_user(org_b.id, f"ex_tb1_{suffix}", "Exam Teacher B1", "teacher")
        sa1 = mk_user(org_a.id, f"ex_sa1_{suffix}", "Exam Student A1", "student")
        sa2 = mk_user(org_a.id, f"ex_sa2_{suffix}", "Exam Student A2", "student")
        sa3 = mk_user(org_a.id, f"ex_sa3_{suffix}", "Exam Student A3", "student")
        sb1 = mk_user(org_b.id, f"ex_sb1_{suffix}", "Exam Student B1", "student")

        cls_a1 = Classroom(org_id=org_a.id, name=f"EX-A1-{suffix}", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name=f"EX-A2-{suffix}", status="active")
        db.add_all([cls_a1, cls_a2])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=ta1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=ta2.id, org_id=org_a.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=sa1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=sa2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a2.id, student_id=sa3.id, org_id=org_a.id),
            ]
        )
        db.commit()

        return ExamFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            class_a1_id=cls_a1.id,
            class_a2_id=cls_a2.id,
            teacher_a1_user=ta1.username,
            teacher_a2_user=ta2.username,
            teacher_b1_user=tb1.username,
            student_a1_id=sa1.id,
            student_a1_user=sa1.username,
            student_a2_id=sa2.id,
            student_a2_user=sa2.username,
            student_a3_id=sa3.id,
            student_a3_user=sa3.username,
            student_b1_user=sb1.username,
            password=password,
        )


def _set_clock(redis_clients: RedisClients, ts: dt.datetime) -> None:
    iso = ts.replace(tzinfo=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    redis_clients.cache.set(TEST_CLOCK_REDIS_KEY, iso)


def _clear_clock(redis_clients: RedisClients) -> None:
    redis_clients.cache.delete(TEST_CLOCK_REDIS_KEY)


def _clear_sub_rate_limit(redis_clients: RedisClients, *user_ids: int) -> None:
    for uid in user_ids:
        redis_clients.cache.delete(submission_rate_limit_key(uid))


def _create_problem_with_bundle(
    teacher_client: _SessionClient,
    *,
    title: str,
    visibility: str,
) -> dict[str, Any]:
    create_resp = teacher_client.request(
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
                    "is_original": True,
                    "title": title,
                    "description_md": "Given two integers a and b, output a + b.",
                    "input_format_md": "Two integers a and b.",
                    "output_format_md": "One integer a + b.",
                    "constraints_and_hints_md": "1 <= a, b <= 10^9",
                    "samples": [{"input": "2 3\n", "output": "5\n"}],
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    prob = create_resp.json()

    upload_resp = teacher_client.request(
        "POST",
        f"/api/v1/teach/problems/{prob['id']}/test-bundles",
        files={"file": ("bundle.zip", _make_add_bundle_zip(), "application/zip")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    pub_resp = teacher_client.request("POST", f"/api/v1/teach/problems/{prob['id']}/publish")
    assert pub_resp.status_code == 200, pub_resp.text
    return pub_resp.json()


def _wait_submission_terminal_in_db(db_engine: Engine, sub_id: int, timeout_s: float = 45.0) -> Submission:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with Session(db_engine) as db:
            row = db.get(Submission, sub_id)
            if row is not None and row.is_terminal:
                db.expunge(row)
                return row
        time.sleep(0.4)
    raise AssertionError(f"Submission {sub_id} did not reach terminal state within {timeout_s}s")


def _wait_contest_status(db_engine: Engine, contest_id: int, expected: str, timeout_s: float = 30.0) -> Contest:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with Session(db_engine) as db:
            row = db.get(Contest, contest_id)
            if row is not None and row.status == expected:
                db.expunge(row)
                return row
        time.sleep(0.5)
    raise AssertionError(f"Contest {contest_id} did not reach status '{expected}' within {timeout_s}s")


def _wait_custom_run_terminal(client: _SessionClient, job_id: str, timeout_s: float = 45.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/custom-runs/{job_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(0.4)
    raise AssertionError(f"Custom run {job_id} did not finish within {timeout_s}s")


def test_exam_mode_preset_standings_disclosure_audit_and_peer_isolation(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ExamFixtures,
) -> None:
    t0 = dt.datetime(2027, 3, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)
    _set_clock(redis_clients, t0 - dt.timedelta(hours=1))
    _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id, fixtures.student_a2_id)

    try:
        with (
            _SessionClient(settings.session_cookie_name) as teacher,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={
                    "X-Forwarded-For": "203.0.113.55",
                    "User-Agent": "ExamAuditBrowser/9.0",
                },
            ) as stu1,
            _SessionClient(settings.session_cookie_name) as stu2,
        ):
            teacher.login(fixtures.teacher_a1_user, fixtures.password)
            stu1.login(fixtures.student_a1_user, fixtures.password)
            stu2.login(fixtures.student_a2_user, fixtures.password)

            prob = _create_problem_with_bundle(teacher, title="Exam Preset Sum", visibility="private")

            bad_create = teacher.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Bad Open Exam",
                    "scoring_mode": "oi",
                    "enrollment_mode": "org_open",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                },
            )
            assert bad_create.status_code == 422, bad_create.text

            unlock_opt = teacher.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Open Notes Exam Draft",
                    "scoring_mode": "oi",
                    "enrollment_mode": "whitelist",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "hide_standings_from_students": False,
                    "lock_workspace_tree": False,
                },
            )
            assert unlock_opt.status_code == 201, unlock_opt.text
            assert unlock_opt.json()["hide_standings_from_students"] is True
            assert unlock_opt.json()["lock_workspace_tree"] is False

            create_resp = teacher.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Midterm OI Exam",
                    "scoring_mode": "oi",
                    "enrollment_mode": "classes",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "hide_standings_from_students": False,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob["id"], "label": "A", "max_score": 100}],
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            contest = create_resp.json()
            cid = contest["id"]
            assert contest["hide_standings_from_students"] is True
            assert contest["lock_workspace_tree"] is True

            bad_patch = teacher.request(
                "PATCH",
                f"/api/v1/teach/contests/{cid}",
                json={"enrollment_mode": "org_open"},
            )
            assert bad_patch.status_code == 422, bad_patch.text

            pub_resp = teacher.request("POST", f"/api/v1/teach/contests/{cid}/publish")
            assert pub_resp.status_code == 200, pub_resp.text

            _set_clock(redis_clients, t0 + dt.timedelta(minutes=20))
            _wait_contest_status(db_engine, cid, "running")

            sub1_resp = stu1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub1_resp.status_code == 202, sub1_resp.text
            sub1_id = sub1_resp.json()["id"]

            sub2_resp = stu2.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
            )
            assert sub2_resp.status_code == 202, sub2_resp.text
            sub2_id = sub2_resp.json()["id"]

            sub1_row = _wait_submission_terminal_in_db(db_engine, sub1_id)
            sub2_row = _wait_submission_terminal_in_db(db_engine, sub2_id)
            assert sub1_row.verdict == "AC"
            assert sub2_row.verdict == "WA"

            peer_probe = stu1.request("GET", f"/api/v1/submissions/{sub2_id}")
            assert peer_probe.status_code == 404, peer_probe.text

            st_during = stu1.request("GET", f"/api/v1/contests/{cid}/standings")
            assert st_during.status_code == 403, st_during.text
            assert st_during.json()["code"] == "EXAM_STANDINGS_HIDDEN"

            teacher_st = teacher.request("GET", f"/api/v1/contests/{cid}/standings")
            assert teacher_st.status_code == 200, teacher_st.text
            rows_by_uid = {r["user_id"]: r for r in teacher_st.json()["rows"]}
            assert rows_by_uid[fixtures.student_a1_id]["score"] == 100
            assert rows_by_uid[fixtures.student_a2_id]["score"] == 0

            expected_sha = hashlib.sha256(CPP_ADD_SOURCE.encode("utf-8")).hexdigest()
            with Session(db_engine) as db:
                audit_rows = db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "contest.submission_created",
                        AuditLog.target_id == str(sub1_id),
                    )
                ).scalars().all()
                assert len(audit_rows) == 1
                row = audit_rows[0]
                assert row.summary_json["submission_id"] == sub1_id
                assert row.summary_json["contest_id"] == cid
                assert row.summary_json["problem_id"] == prob["id"]
                assert row.summary_json["code_sha256"] == expected_sha
                assert row.ip_address == "203.0.113.55"
                assert row.user_agent == "ExamAuditBrowser/9.0"

            _set_clock(redis_clients, t_end + dt.timedelta(minutes=5))
            _wait_contest_status(db_engine, cid, "finalized")

            st_after_hidden = stu1.request("GET", f"/api/v1/contests/{cid}/standings")
            assert st_after_hidden.status_code == 403, st_after_hidden.text
            assert st_after_hidden.json()["code"] == "EXAM_STANDINGS_HIDDEN"

            disclose_resp = teacher.request(
                "PATCH",
                f"/api/v1/teach/contests/{cid}",
                json={"disclose_exam_rank_to_students": True},
            )
            assert disclose_resp.status_code == 200, disclose_resp.text

            st_after_disclosed = stu1.request("GET", f"/api/v1/contests/{cid}/standings")
            assert st_after_disclosed.status_code == 200, st_after_disclosed.text
            disclosed_rows = {r["user_id"]: r for r in st_after_disclosed.json()["rows"]}
            assert disclosed_rows[fixtures.student_a1_id]["rank"] == 1
            assert disclosed_rows[fixtures.student_a1_id]["score"] == 100
    finally:
        _clear_clock(redis_clients)


def test_workspace_lock_enforced_across_all_endpoints_while_in_contest_and_custom_run_work(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ExamFixtures,
) -> None:
    t0 = dt.datetime(2027, 4, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)
    _set_clock(redis_clients, t0 - dt.timedelta(hours=1))
    _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id)

    try:
        with (
            _SessionClient(settings.session_cookie_name) as teacher,
            _SessionClient(settings.session_cookie_name) as stu1,
            _SessionClient(settings.session_cookie_name) as stu3,
        ):
            teacher.login(fixtures.teacher_a1_user, fixtures.password)
            stu1.login(fixtures.student_a1_user, fixtures.password)
            stu3.login(fixtures.student_a3_user, fixtures.password)

            prob = _create_problem_with_bundle(teacher, title="Workspace Lock Prob", visibility="org_only")

            pre_folder = stu1.request("POST", "/api/v1/workspace/folders", json={"name": "ExamNotes"})
            assert pre_folder.status_code in (200, 201), pre_folder.text
            pre_file = stu1.request(
                "POST",
                "/api/v1/workspace/files",
                json={"name": "notes.cpp", "language": "cpp17", "content": "// pre-exam notes"},
            )
            assert pre_file.status_code == 201, pre_file.text
            file_id = pre_file.json()["node"]["id"]

            lock_before = stu1.request("GET", "/api/v1/contests/active-exam-lock")
            assert lock_before.status_code == 200, lock_before.text
            assert lock_before.json()["is_locked"] is False

            create_resp = teacher.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Workspace Locked Exam",
                    "scoring_mode": "ioi",
                    "enrollment_mode": "classes",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "lock_workspace_tree": True,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob["id"], "label": "A", "max_score": 100}],
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            cid = create_resp.json()["id"]
            assert teacher.request("POST", f"/api/v1/teach/contests/{cid}/publish").status_code == 200

            _set_clock(redis_clients, t0 + dt.timedelta(minutes=15))
            _wait_contest_status(db_engine, cid, "running")

            lock_during = stu1.request("GET", "/api/v1/contests/active-exam-lock")
            assert lock_during.status_code == 200, lock_during.text
            lock_data = lock_during.json()
            assert lock_data["is_locked"] is True
            assert lock_data["contest_id"] == cid
            assert lock_data["contest_title"] == "Workspace Locked Exam"

            locked_calls: list[tuple[str, str, dict[str, Any] | None]] = [
                ("GET", "/api/v1/workspace/tree", None),
                ("POST", "/api/v1/workspace/folders", {"name": "BlockedDir"}),
                ("POST", "/api/v1/workspace/files", {"name": "blocked.cpp", "language": "cpp17"}),
                ("GET", f"/api/v1/workspace/files/{file_id}", None),
                ("PUT", f"/api/v1/workspace/files/{file_id}", {"content": "// blocked", "version": 1}),
                ("PATCH", f"/api/v1/workspace/nodes/{file_id}", {"name": "renamed.cpp"}),
                ("POST", f"/api/v1/workspace/nodes/{file_id}/duplicate", {}),
                ("POST", f"/api/v1/workspace/files/{file_id}/duplicate", {}),
                ("DELETE", f"/api/v1/workspace/nodes/{file_id}", None),
                ("POST", f"/api/v1/workspace/nodes/{file_id}/restore", {}),
                ("DELETE", f"/api/v1/workspace/nodes/{file_id}/purge", None),
                ("POST", f"/api/v1/workspace/problems/{prob['problem_code']}/ensure-file", {}),
            ]
            for method, path, body in locked_calls:
                resp = stu1.request(method, path, json=body)
                assert resp.status_code == 403, f"Expected 403 on {method} {path}, got {resp.status_code} {resp.text}"
                err_json = resp.json()
                assert err_json["code"] == "EXAM_MODE_WORKSPACE_LOCKED", err_json
                assert err_json["contest_id"] == cid
                assert err_json["contest_title"] == "Workspace Locked Exam"

            assert stu3.request("GET", "/api/v1/workspace/tree").status_code == 200
            assert teacher.request("GET", "/api/v1/workspace/tree").status_code == 200

            prob_view = stu1.request("GET", f"/api/v1/contests/{cid}/problems/A")
            assert prob_view.status_code == 200, prob_view.text
            assert prob_view.json()["lock_workspace_tree"] is True

            cr_create = stu1.request(
                "POST",
                "/api/v1/custom-runs",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE, "stdin": "2 3\n"},
            )
            assert cr_create.status_code == 202, cr_create.text
            cr_done = _wait_custom_run_terminal(stu1, cr_create.json()["job_id"])
            assert cr_done["status"] == "OK", cr_done
            assert cr_done["stdout"].strip() == "5"

            sub_resp = stu1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_resp.status_code == 202, sub_resp.text
            sub_row = _wait_submission_terminal_in_db(db_engine, sub_resp.json()["id"])
            assert sub_row.verdict == "AC"

            _set_clock(redis_clients, t_end + dt.timedelta(minutes=5))
            _wait_contest_status(db_engine, cid, "finalized")

            lock_after = stu1.request("GET", "/api/v1/contests/active-exam-lock")
            assert lock_after.status_code == 200
            assert lock_after.json()["is_locked"] is False
            assert stu1.request("GET", "/api/v1/workspace/tree").status_code == 200
    finally:
        _clear_clock(redis_clients)


def test_single_device_redis_handover_proctor_panel_and_rbac(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ExamFixtures,
) -> None:
    t0 = dt.datetime(2027, 5, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)
    _set_clock(redis_clients, t0 - dt.timedelta(hours=1))
    _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id)

    try:
        with (
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as teacher_a2,
            _SessionClient(settings.session_cookie_name) as teacher_b1,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={"X-Forwarded-For": "198.51.100.5"},
            ) as stray_client,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={"X-Forwarded-For": "203.0.113.10", "User-Agent": "DeviceA/1.0"},
            ) as dev_a,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={"X-Forwarded-For": "198.51.100.25", "User-Agent": "DeviceB/2.0"},
            ) as dev_b,
        ):
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            teacher_a2.login(fixtures.teacher_a2_user, fixtures.password)
            teacher_b1.login(fixtures.teacher_b1_user, fixtures.password)

            prob = _create_problem_with_bundle(teacher_a1, title="Single Device Prob", visibility="private")
            create_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Single-Device OI Exam",
                    "scoring_mode": "oi",
                    "enrollment_mode": "classes",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "single_device_lock": True,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob["id"], "label": "A", "max_score": 100}],
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            cid = create_resp.json()["id"]
            assert teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish").status_code == 200

            _set_clock(redis_clients, t0 + dt.timedelta(minutes=10))
            _wait_contest_status(db_engine, cid, "running")

            stray_client.login(fixtures.student_a1_user, fixtures.password)
            dev_a.login(fixtures.student_a1_user, fixtures.password)

            enter_resp = dev_a.request("POST", f"/api/v1/contests/{cid}/enter")
            assert enter_resp.status_code == 200, enter_resp.text
            enter_body = enter_resp.json()
            assert enter_body["session_bound"] is True
            assert enter_body["handover_detected"] is False
            assert enter_body["revoked_other_sessions"] >= 1
            assert enter_body["active_exam_ip"] == "203.0.113.10"

            assert stray_client.request("GET", "/api/v1/auth/me").status_code == 401
            assert dev_a.request("GET", f"/api/v1/contests/{cid}").status_code == 200

            dev_b.login(fixtures.student_a1_user, fixtures.password)

            assert dev_a.request("GET", "/api/v1/auth/me").status_code == 401
            assert (
                dev_a.request(
                    "POST",
                    f"/api/v1/contests/{cid}/problems/A/submissions",
                    json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
                ).status_code
                == 401
            )

            assert dev_b.request("GET", "/api/v1/auth/me").status_code == 200
            sub_b = dev_b.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_b.status_code == 202, sub_b.text
            sub_b_row = _wait_submission_terminal_in_db(db_engine, sub_b.json()["id"])
            assert sub_b_row.verdict == "AC"

            with Session(db_engine) as db:
                part = db.execute(
                    select(ContestParticipant).where(
                        ContestParticipant.contest_id == cid,
                        ContestParticipant.user_id == fixtures.student_a1_id,
                    )
                ).scalar_one()
                assert len(part.proctor_alerts_json) == 1
                alert = part.proctor_alerts_json[0]
                assert alert["old_ip"] == "203.0.113.10"
                assert alert["new_ip"] == "198.51.100.25"
                assert alert["acknowledged_at"] is None

                handover_audits = db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "contest.exam_device_handover",
                        AuditLog.target_id == str(cid),
                    )
                ).scalars().all()
                assert len(handover_audits) == 1
                assert handover_audits[0].summary_json["old_ip"] == "203.0.113.10"
                assert handover_audits[0].summary_json["new_ip"] == "198.51.100.25"

            assert teacher_b1.request("GET", f"/api/v1/teach/contests/{cid}/proctor").status_code == 404
            assert (
                teacher_b1.request(
                    "POST",
                    f"/api/v1/teach/contests/{cid}/participants/{fixtures.student_a1_id}/acknowledge-alerts",
                ).status_code
                == 404
            )
            assert teacher_a2.request("GET", f"/api/v1/teach/contests/{cid}/proctor").status_code == 403
            assert (
                teacher_a2.request(
                    "POST",
                    f"/api/v1/teach/contests/{cid}/participants/{fixtures.student_a1_id}/acknowledge-alerts",
                ).status_code
                == 403
            )
            assert dev_b.request("GET", f"/api/v1/teach/contests/{cid}/proctor").status_code == 403

            proctor_resp = teacher_a1.request("GET", f"/api/v1/teach/contests/{cid}/proctor")
            assert proctor_resp.status_code == 200, proctor_resp.text
            proctor_data = proctor_resp.json()
            assert proctor_data["unacknowledged_alerts"] == 1
            stu1_proctor = next(
                p for p in proctor_data["participants"] if p["user_id"] == fixtures.student_a1_id
            )
            assert stu1_proctor["score"] == 100
            assert stu1_proctor["solved_count"] == 1
            assert stu1_proctor["active_exam_ip"] == "198.51.100.25"
            assert stu1_proctor["unacknowledged_alert_count"] == 1
            assert stu1_proctor["proctor_alerts"][0]["old_ip"] == "203.0.113.10"
            assert stu1_proctor["proctor_alerts"][0]["new_ip"] == "198.51.100.25"

            ack_resp = teacher_a1.request(
                "POST",
                f"/api/v1/teach/contests/{cid}/participants/{fixtures.student_a1_id}/acknowledge-alerts",
            )
            assert ack_resp.status_code == 200, ack_resp.text
            assert ack_resp.json()["acknowledged_count"] == 1
            assert ack_resp.json()["unacknowledged_alert_count"] == 0

            ack_again = teacher_a1.request(
                "POST",
                f"/api/v1/teach/contests/{cid}/participants/{fixtures.student_a1_id}/acknowledge-alerts",
            )
            assert ack_again.status_code == 200
            assert ack_again.json()["acknowledged_count"] == 0

            with Session(db_engine) as db:
                ack_audits = db.execute(
                    select(AuditLog)
                    .where(
                        AuditLog.action == "contest.exam_alerts_acknowledged",
                        AuditLog.target_id == f"{cid}:{fixtures.student_a1_id}",
                    )
                    .order_by(AuditLog.id.asc())
                ).scalars().all()
                assert len(ack_audits) == 1
                assert ack_audits[0].summary_json["contest_id"] == cid
                assert ack_audits[0].summary_json["acknowledged_count"] == 1

            _set_clock(redis_clients, t_end + dt.timedelta(minutes=5))
            _wait_contest_status(db_engine, cid, "finalized")
    finally:
        _clear_clock(redis_clients)


def test_anti_side_channel_isolation_across_problem_bank_profiles_dashboard_and_dr(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ExamFixtures,
) -> None:
    t0 = dt.datetime(2027, 6, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)
    _set_clock(redis_clients, t0 - dt.timedelta(hours=1))
    _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id, fixtures.student_a2_id)

    try:
        with (
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as teacher_a2,
            _SessionClient(settings.session_cookie_name) as stu1,
            _SessionClient(settings.session_cookie_name) as stu2,
        ):
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            teacher_a2.login(fixtures.teacher_a2_user, fixtures.password)
            stu1.login(fixtures.student_a1_user, fixtures.password)
            stu2.login(fixtures.student_a2_user, fixtures.password)

            org_prob = _create_problem_with_bundle(teacher_a1, title="Leak Probe Org Prob", visibility="org_only")
            priv_prob = _create_problem_with_bundle(teacher_a1, title="Secret Exam Only Prob", visibility="private")

            create_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Anti Side Channel OI Exam",
                    "scoring_mode": "oi",
                    "enrollment_mode": "classes",
                    "start_at": t0.isoformat() + "Z",
                    "end_at": t_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "lock_workspace_tree": True,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [
                        {"problem_id": org_prob["id"], "label": "A", "max_score": 100},
                        {"problem_id": priv_prob["id"], "label": "B", "max_score": 100},
                    ],
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            cid = create_resp.json()["id"]
            assert teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish").status_code == 200

            _set_clock(redis_clients, t0 + dt.timedelta(minutes=20))
            _wait_contest_status(db_engine, cid, "running")

            redis_clients.cache.delete(profile_analytics_cache_key(fixtures.student_a1_id))
            prof_before = stu1.request("GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics")
            assert prof_before.status_code == 200, prof_before.text
            before_prof_total = prof_before.json()["practice"]["total_submissions_365d"]
            exam_date_key = (t0 + dt.timedelta(hours=8)).strftime("%Y-%m-%d")
            assert prof_before.json()["practice"]["heatmap_365d"].get(exam_date_key, 0) == 0

            dash_before = stu1.request("GET", "/api/v1/home/dashboard")
            assert dash_before.status_code == 200, dash_before.text
            before_dash_total = dash_before.json()["practice_summary"]["total_submissions"]

            sub_a = stu1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_a.status_code == 202, sub_a.text
            _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id)

            sub_b = stu1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/B/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_b.status_code == 202, sub_b.text

            sub_a_id = sub_a.json()["id"]
            sub_b_id = sub_b.json()["id"]
            assert _wait_submission_terminal_in_db(db_engine, sub_a_id).verdict == "AC"
            assert _wait_submission_terminal_in_db(db_engine, sub_b_id).verdict == "AC"

            p_detail = stu1.request("GET", f"/api/v1/problems/{org_prob['problem_code']}")
            assert p_detail.status_code == 200, p_detail.text
            assert p_detail.json()["submission_count"] == 0
            assert p_detail.json()["accepted_count"] == 0

            stu1_prob_subs = stu1.request("GET", f"/api/v1/problems/{org_prob['problem_code']}/submissions")
            assert stu1_prob_subs.status_code == 200, stu1_prob_subs.text
            assert stu1_prob_subs.json()["total"] == 0

            t2_prob_subs = teacher_a2.request(
                "GET", f"/api/v1/problems/{org_prob['problem_code']}/submissions?scope=org"
            )
            assert t2_prob_subs.status_code == 200, t2_prob_subs.text
            assert t2_prob_subs.json()["total"] == 0

            with Session(db_engine) as db:
                reconcile_platform_counters(db)
                db.commit()
                p_row = db.get(Problem, org_prob["id"])
                assert p_row is not None
                assert p_row.submission_count == 0
                assert p_row.accepted_count == 0

            redis_clients.cache.delete(profile_analytics_cache_key(fixtures.student_a1_id))
            prof_self = stu1.request("GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics")
            assert prof_self.status_code == 200, prof_self.text
            prof_self_data = prof_self.json()
            assert prof_self_data["practice"]["total_submissions_365d"] == before_prof_total
            assert prof_self_data["practice"]["heatmap_365d"].get(exam_date_key, 0) == 0
            for item in prof_self_data["recent_submissions"]:
                if item["submission_id"] in (sub_a_id, sub_b_id):
                    assert item["verdict"] is None
                    assert item["raw_score"] is None
                if item["submission_id"] == sub_b_id:
                    assert "Secret Exam Only Prob" not in (item.get("problem_title") or "")

            prof_peer = stu2.request("GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics")
            assert prof_peer.status_code == 403, prof_peer.text

            prof_teacher = teacher_a1.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            )
            assert prof_teacher.status_code == 200, prof_teacher.text
            assert prof_teacher.json()["practice"]["total_submissions_365d"] == before_prof_total
            assert prof_teacher.json()["practice"]["heatmap_365d"].get(exam_date_key, 0) == 0

            dash_resp = stu1.request("GET", "/api/v1/home/dashboard")
            assert dash_resp.status_code == 200, dash_resp.text
            dash_data = dash_resp.json()
            assert dash_data["practice_summary"]["total_submissions"] == before_dash_total
            for item in dash_data["recent_submissions"]:
                if item["submission_id"] in (sub_a_id, sub_b_id):
                    assert item["verdict"] is None
                    assert item["raw_score"] is None

            stale_sub_id: int
            with Session(db_engine) as db:
                stale_sub = Submission(
                    org_id=fixtures.org_a_id,
                    user_id=fixtures.student_a2_id,
                    problem_id=org_prob["id"],
                    judge_job_id=f"sub_dr_exam_{secrets.token_hex(6)}",
                    context_type="contest",
                    context_id=cid,
                    language="cpp17",
                    bundle_id=org_prob["active_test_bundle"]["bundle_id"],
                    bundle_version=org_prob["active_test_bundle"]["version"],
                    status="judging",
                    verdict=None,
                    total_cases=2,
                    is_terminal=False,
                    created_at=t0 + dt.timedelta(minutes=21),
                )
                db.add(stale_sub)
                db.flush()
                db.add(SubmissionDetail(submission_id=stale_sub.id, source_code=CPP_WA_SOURCE))
                db.commit()
                stale_sub_id = stale_sub.id

            dr_report = reconcile_after_restore(
                db_engine,
                settings,
                redis_mq=redis_clients.mq,
                redis_cache=redis_clients.cache,
                mode="mark_se",
                now=t0 + dt.timedelta(minutes=35),
            )
            assert dr_report.submissions_marked_se >= 1

            with Session(db_engine) as db:
                stale_after = db.get(Submission, stale_sub_id)
                assert stale_after is not None
                assert stale_after.verdict == "SE"
                p_row_dr = db.get(Problem, org_prob["id"])
                assert p_row_dr is not None
                assert p_row_dr.submission_count == 0
                ups_dr = db.execute(
                    select(UserProblemStatus).where(
                        UserProblemStatus.user_id == fixtures.student_a2_id,
                        UserProblemStatus.problem_id == org_prob["id"],
                    )
                ).scalar_one_or_none()
                assert ups_dr is None

            _set_clock(redis_clients, t_end + dt.timedelta(minutes=5))
            _wait_contest_status(db_engine, cid, "finalized")

            p_detail_after = stu1.request("GET", f"/api/v1/problems/{org_prob['problem_code']}")
            assert p_detail_after.status_code == 200, p_detail_after.text
            assert p_detail_after.json()["submission_count"] >= 2
            assert p_detail_after.json()["accepted_count"] == 1

            redis_clients.cache.delete(profile_analytics_cache_key(fixtures.student_a1_id))
            prof_after = stu1.request("GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics")
            assert prof_after.status_code == 200, prof_after.text
            assert prof_after.json()["practice"]["total_submissions_365d"] == before_prof_total + 2
            assert prof_after.json()["practice"]["heatmap_365d"].get(exam_date_key, 0) == 2
    finally:
        _clear_clock(redis_clients)
