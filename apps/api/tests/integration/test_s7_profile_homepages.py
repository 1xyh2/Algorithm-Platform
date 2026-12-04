from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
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
    Contest,
    Organization,
    Submission,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.submissions.domain import submission_rate_limit_key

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
        std::cout << (a + b + 99) << "\\n";
    }
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_add_bundle_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1.in", b"2 3\n")
        zf.writestr("1.out", b"5\n")
        zf.writestr("2.in", b"10 20\n")
        zf.writestr("2.out", b"30\n")
    return buf.getvalue()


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
class S7AnalyticsFixtures:
    org_a_id: int
    org_b_id: int
    class_a1_id: int
    class_a2_id: int
    class_b1_id: int
    org_admin_a_user: str
    org_admin_b_user: str
    teacher_a1_user: str
    teacher_a2_user: str
    teacher_b1_user: str
    student_a1_id: int
    student_a1_user: str
    student_a2_id: int
    student_a2_user: str
    student_a3_id: int
    student_a3_user: str
    student_b1_id: int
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
def fixtures(settings: Settings, db_engine: Engine) -> S7AnalyticsFixtures:
    run_seed(db_engine, settings)
    suffix = secrets.token_hex(3)
    password = f"S7AnalyticsPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        org_a = Organization(
            name=f"S7 Profile Org A {suffix}",
            slug=f"s7-prof-a-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"S7 Profile Org B {suffix}",
            slug=f"s7-prof-b-{suffix}",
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

        oa_a = mk_user(org_a.id, f"s7_oaa_{suffix}", "Org Admin A", "org_admin")
        oa_b = mk_user(org_b.id, f"s7_oab_{suffix}", "Org Admin B", "org_admin")
        ta1 = mk_user(org_a.id, f"s7_ta1_{suffix}", "Teacher A1", "teacher")
        ta2 = mk_user(org_a.id, f"s7_ta2_{suffix}", "Teacher A2", "teacher")
        tb1 = mk_user(org_b.id, f"s7_tb1_{suffix}", "Teacher B1", "teacher")
        sa1 = mk_user(org_a.id, f"s7_sa1_{suffix}", "Student A1", "student")
        sa2 = mk_user(org_a.id, f"s7_sa2_{suffix}", "Student A2", "student")
        sa3 = mk_user(org_a.id, f"s7_sa3_{suffix}", "Student A3", "student")
        sb1 = mk_user(org_b.id, f"s7_sb1_{suffix}", "Student B1", "student")

        cls_a1 = Classroom(org_id=org_a.id, name=f"S7-A1-{suffix}", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name=f"S7-A2-{suffix}", status="active")
        cls_b1 = Classroom(org_id=org_b.id, name=f"S7-B1-{suffix}", status="active")
        db.add_all([cls_a1, cls_a2, cls_b1])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=ta1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=ta2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_b1.id, teacher_id=tb1.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=sa1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=sa2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=sa3.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a2.id, student_id=sa2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_b1.id, student_id=sb1.id, org_id=org_b.id),
            ]
        )
        db.commit()

        return S7AnalyticsFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            class_a1_id=cls_a1.id,
            class_a2_id=cls_a2.id,
            class_b1_id=cls_b1.id,
            org_admin_a_user=oa_a.username,
            org_admin_b_user=oa_b.username,
            teacher_a1_user=ta1.username,
            teacher_a2_user=ta2.username,
            teacher_b1_user=tb1.username,
            student_a1_id=sa1.id,
            student_a1_user=sa1.username,
            student_a2_id=sa2.id,
            student_a2_user=sa2.username,
            student_a3_id=sa3.id,
            student_a3_user=sa3.username,
            student_b1_id=sb1.id,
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
    visibility: str = "org_only",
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
                    "description_md": "Read a and b, output a + b.",
                    "input_format_md": "a b",
                    "output_format_md": "a+b",
                    "constraints_and_hints_md": "",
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


def _wait_submission_terminal(db_engine: Engine, sub_id: int, timeout_s: float = 45.0) -> Submission:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with Session(db_engine) as db:
            row = db.get(Submission, sub_id)
            if row is not None and row.is_terminal:
                db.expunge(row)
                return row
        time.sleep(0.35)
    raise AssertionError(f"Submission {sub_id} did not finish within {timeout_s}s")


def _wait_contest_status(db_engine: Engine, contest_id: int, expected: str, timeout_s: float = 35.0) -> Contest:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with Session(db_engine) as db:
            row = db.get(Contest, contest_id)
            if row is not None and row.status == expected:
                db.expunge(row)
                return row
        time.sleep(0.4)
    raise AssertionError(f"Contest {contest_id} did not reach '{expected}' within {timeout_s}s")


def test_profile_contest_analytics_exam_desensitization_cache_homepages_and_org_export(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: S7AnalyticsFixtures,
) -> None:
    t_base = dt.datetime(2027, 4, 1, 9, 0, 0)
    _set_clock(redis_clients, t_base)
    _clear_sub_rate_limit(
        redis_clients,
        fixtures.student_a1_id,
        fixtures.student_a2_id,
        fixtures.student_a3_id,
        fixtures.student_b1_id,
    )

    try:
        with (
            _SessionClient(settings.session_cookie_name) as oa_a,
            _SessionClient(settings.session_cookie_name) as t_a1,
            _SessionClient(settings.session_cookie_name) as t_a2,
            _SessionClient(settings.session_cookie_name) as t_b1,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={"X-Forwarded-For": "198.51.100.11"},
            ) as s_a1_dev1,
            _SessionClient(
                settings.session_cookie_name,
                default_headers={"X-Forwarded-For": "198.51.100.22"},
            ) as s_a1_dev2,
            _SessionClient(settings.session_cookie_name) as s_a2,
            _SessionClient(settings.session_cookie_name) as s_a3,
            _SessionClient(settings.session_cookie_name) as s_b1,
        ):
            oa_a.login(fixtures.org_admin_a_user, fixtures.password)
            t_a1.login(fixtures.teacher_a1_user, fixtures.password)
            t_a2.login(fixtures.teacher_a2_user, fixtures.password)
            t_b1.login(fixtures.teacher_b1_user, fixtures.password)
            s_a1_dev1.login(fixtures.student_a1_user, fixtures.password)
            s_a2.login(fixtures.student_a2_user, fixtures.password)
            s_a3.login(fixtures.student_a3_user, fixtures.password)
            s_b1.login(fixtures.student_b1_user, fixtures.password)

            prob1 = _create_problem_with_bundle(t_a1, title="S7 Sum Problem 1", visibility="org_only")
            prob2 = _create_problem_with_bundle(t_a1, title="S7 Sum Problem 2", visibility="org_only")
            prob_exam = _create_problem_with_bundle(t_a1, title="S7 Exam Private Sum", visibility="private")
            prob_b = _create_problem_with_bundle(t_b1, title="Org B Problem", visibility="org_only")

            c1_start = t_base + dt.timedelta(minutes=5)
            c1_end = c1_start + dt.timedelta(hours=1)
            c1_resp = t_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Weekly CF Practice Round",
                    "scoring_mode": "cf",
                    "enrollment_mode": "classes",
                    "start_at": c1_start.isoformat() + "Z",
                    "end_at": c1_end.isoformat() + "Z",
                    "is_exam_mode": False,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob1["id"], "label": "A", "max_score": 1000}],
                },
            )
            assert c1_resp.status_code == 201, c1_resp.text
            normal_cid = c1_resp.json()["id"]
            assert t_a1.request("POST", f"/api/v1/teach/contests/{normal_cid}/publish").status_code == 200

            _set_clock(redis_clients, c1_start + dt.timedelta(minutes=10))
            _wait_contest_status(db_engine, normal_cid, "running")

            sub_a1_c1 = s_a1_dev1.request(
                "POST",
                f"/api/v1/contests/{normal_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_a1_c1.status_code == 202, sub_a1_c1.text
            sub_a2_c1 = s_a2.request(
                "POST",
                f"/api/v1/contests/{normal_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
            )
            assert sub_a2_c1.status_code == 202, sub_a2_c1.text

            r1 = _wait_submission_terminal(db_engine, sub_a1_c1.json()["id"])
            r2 = _wait_submission_terminal(db_engine, sub_a2_c1.json()["id"])
            assert r1.verdict == "AC"
            assert r2.verdict == "WA"

            _set_clock(redis_clients, c1_end + dt.timedelta(minutes=2))
            _wait_contest_status(db_engine, normal_cid, "finalized")

            c2_start = c1_end + dt.timedelta(minutes=10)
            c2_end = c2_start + dt.timedelta(hours=1)
            c2_resp = t_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Midterm OI Exam",
                    "scoring_mode": "oi",
                    "enrollment_mode": "classes",
                    "start_at": c2_start.isoformat() + "Z",
                    "end_at": c2_end.isoformat() + "Z",
                    "is_exam_mode": True,
                    "single_device_lock": True,
                    "lock_workspace_tree": True,
                    "disclose_exam_rank_to_students": False,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob_exam["id"], "label": "A", "max_score": 100}],
                },
            )
            assert c2_resp.status_code == 201, c2_resp.text
            exam_cid = c2_resp.json()["id"]
            assert t_a1.request("POST", f"/api/v1/teach/contests/{exam_cid}/publish").status_code == 200

            _set_clock(redis_clients, c2_start + dt.timedelta(minutes=5))
            _wait_contest_status(db_engine, exam_cid, "running")
            _clear_sub_rate_limit(redis_clients, fixtures.student_a1_id, fixtures.student_a2_id)

            enter_d1 = s_a1_dev1.request("POST", f"/api/v1/contests/{exam_cid}/enter")
            assert enter_d1.status_code == 200, enter_d1.text
            assert enter_d1.json()["session_bound"] is True

            sub_a1_exam = s_a1_dev1.request(
                "POST",
                f"/api/v1/contests/{exam_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            )
            assert sub_a1_exam.status_code == 202, sub_a1_exam.text
            sub_a2_exam = s_a2.request(
                "POST",
                f"/api/v1/contests/{exam_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
            )
            assert sub_a2_exam.status_code == 202, sub_a2_exam.text

            assert _wait_submission_terminal(db_engine, sub_a1_exam.json()["id"]).verdict == "AC"
            assert _wait_submission_terminal(db_engine, sub_a2_exam.json()["id"]).verdict == "WA"

            s_a1_dev2.login(fixtures.student_a1_user, fixtures.password)
            assert s_a1_dev1.request("GET", "/api/v1/auth/me").status_code == 401

            _set_clock(redis_clients, c2_end + dt.timedelta(minutes=2))
            _wait_contest_status(db_engine, exam_cid, "finalized")

            tea_prof_resp = t_a1.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            )
            assert tea_prof_resp.status_code == 200, tea_prof_resp.text
            assert tea_prof_resp.headers.get("X-Profile-Cache") == "MISS"
            tea_prof = tea_prof_resp.json()
            assert [c["contest_id"] for c in tea_prof["contest_history"]] == [exam_cid, normal_cid]
            exam_row_tea = tea_prof["contest_history"][0]
            assert exam_row_tea["is_exam_mode"] is True
            assert exam_row_tea["rank_hidden"] is False
            assert exam_row_tea["final_rank"] == 1
            assert exam_row_tea["total_participants"] == 2
            assert exam_row_tea["percentile"] == 50.0
            assert exam_row_tea["proctor_alert_count"] == 1
            assert [pt["contest_id"] for pt in tea_prof["percentile_trend"]] == [normal_cid, exam_cid]
            assert isinstance(tea_prof["exam_proctor_alerts"], list)
            assert len(tea_prof["exam_proctor_alerts"]) == 1
            assert tea_prof["exam_proctor_alerts"][0]["contest_id"] == exam_cid
            assert tea_prof["exam_proctor_alerts"][0]["acknowledged_at"] is None

            stu_prof_resp = s_a1_dev2.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            )
            assert stu_prof_resp.status_code == 200, stu_prof_resp.text
            assert stu_prof_resp.headers.get("X-Profile-Cache") == "HIT"
            stu_prof = stu_prof_resp.json()
            assert "exam_proctor_alerts" not in stu_prof
            assert [c["contest_id"] for c in stu_prof["contest_history"]] == [exam_cid, normal_cid]
            exam_row_stu = stu_prof["contest_history"][0]
            normal_row_stu = stu_prof["contest_history"][1]
            assert exam_row_stu["rank_hidden"] is True
            assert exam_row_stu["final_rank"] is None
            assert exam_row_stu["percentile"] is None
            assert exam_row_stu["final_score"] == 100
            assert exam_row_stu["solved_count"] == 1
            assert "proctor_alert_count" not in exam_row_stu
            assert normal_row_stu["rank_hidden"] is False
            assert normal_row_stu["final_rank"] == 1
            assert normal_row_stu["total_participants"] == 2
            assert normal_row_stu["percentile"] == 50.0
            assert "proctor_alert_count" not in normal_row_stu
            assert [pt["contest_id"] for pt in stu_prof["percentile_trend"]] == [normal_cid]

            s3_prof = s_a3.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a3_user}/analytics"
            ).json()
            assert s3_prof["contest_history"] == []
            assert s3_prof["percentile_trend"] == []

            toggle_resp = t_a1.request(
                "PATCH",
                f"/api/v1/teach/contests/{exam_cid}",
                json={"disclose_exam_rank_to_students": True},
            )
            assert toggle_resp.status_code == 200, toggle_resp.text

            stu_revealed_resp = s_a1_dev2.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            )
            assert stu_revealed_resp.status_code == 200
            assert stu_revealed_resp.headers.get("X-Profile-Cache") == "MISS"
            stu_revealed = stu_revealed_resp.json()
            assert "exam_proctor_alerts" not in stu_revealed
            revealed_exam_row = stu_revealed["contest_history"][0]
            assert revealed_exam_row["rank_hidden"] is False
            assert revealed_exam_row["final_rank"] == 1
            assert revealed_exam_row["percentile"] == 50.0
            assert "proctor_alert_count" not in revealed_exam_row
            assert [pt["contest_id"] for pt in stu_revealed["percentile_trend"]] == [
                normal_cid,
                exam_cid,
            ]

            ack_resp = t_a1.request(
                "POST",
                f"/api/v1/teach/contests/{exam_cid}/participants/{fixtures.student_a1_id}/acknowledge-alerts",
            )
            assert ack_resp.status_code == 200, ack_resp.text
            tea_after_ack = t_a1.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            )
            assert tea_after_ack.status_code == 200
            assert tea_after_ack.headers.get("X-Profile-Cache") == "MISS"
            assert tea_after_ack.json()["exam_proctor_alerts"][0]["acknowledged_at"] is not None

            assert (
                t_a1.request("GET", f"/api/v1/profiles/{fixtures.student_b1_user}/analytics").status_code
                == 404
            )

            now_home = c2_end + dt.timedelta(minutes=5)
            _set_clock(redis_clients, now_home)

            asgn_due = now_home + dt.timedelta(hours=2)
            asgn_a1_resp = t_a1.request(
                "POST",
                "/api/v1/teach/assignments",
                json={
                    "title": "Week 5 DP Assignment",
                    "due_at": asgn_due.isoformat() + "Z",
                    "hard_deadline": False,
                    "problem_ids": [prob1["id"], prob2["id"]],
                    "class_ids": [fixtures.class_a1_id],
                },
            )
            assert asgn_a1_resp.status_code == 201, asgn_a1_resp.text
            asgn_a1_id = asgn_a1_resp.json()["id"]
            assert t_a1.request("POST", f"/api/v1/teach/assignments/{asgn_a1_id}/publish").status_code == 200

            asgn_a2_resp = t_a2.request(
                "POST",
                "/api/v1/teach/assignments",
                json={
                    "title": "Class A2 Private HW",
                    "due_at": (now_home + dt.timedelta(hours=5)).isoformat() + "Z",
                    "hard_deadline": False,
                    "problem_ids": [prob2["id"]],
                    "class_ids": [fixtures.class_a2_id],
                },
            )
            assert asgn_a2_resp.status_code == 201, asgn_a2_resp.text
            asgn_a2_id = asgn_a2_resp.json()["id"]
            assert t_a2.request("POST", f"/api/v1/teach/assignments/{asgn_a2_id}/publish").status_code == 200

            asgn_b_resp = t_b1.request(
                "POST",
                "/api/v1/teach/assignments",
                json={
                    "title": "Org B Homework",
                    "due_at": (now_home + dt.timedelta(hours=3)).isoformat() + "Z",
                    "hard_deadline": False,
                    "problem_ids": [prob_b["id"]],
                    "class_ids": [fixtures.class_b1_id],
                },
            )
            assert asgn_b_resp.status_code == 201, asgn_b_resp.text
            asgn_b_id = asgn_b_resp.json()["id"]
            assert t_b1.request("POST", f"/api/v1/teach/assignments/{asgn_b_id}/publish").status_code == 200

            live_exam_resp = t_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Live Proctored Quiz",
                    "scoring_mode": "ioi",
                    "enrollment_mode": "classes",
                    "start_at": (now_home - dt.timedelta(minutes=5)).isoformat() + "Z",
                    "end_at": (now_home + dt.timedelta(hours=4)).isoformat() + "Z",
                    "is_exam_mode": True,
                    "lock_workspace_tree": False,
                    "single_device_lock": False,
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob2["id"], "label": "A", "max_score": 100}],
                },
            )
            assert live_exam_resp.status_code == 201, live_exam_resp.text
            live_exam_id = live_exam_resp.json()["id"]
            assert t_a1.request("POST", f"/api/v1/teach/contests/{live_exam_id}/publish").status_code == 200

            open_contest_resp = t_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Open Invitational Contest",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "org_open",
                    "access_code": "SECRET_ACCESS_XYZ_999",
                    "start_at": (now_home + dt.timedelta(hours=5)).isoformat() + "Z",
                    "end_at": (now_home + dt.timedelta(hours=7)).isoformat() + "Z",
                    "is_exam_mode": False,
                    "problems": [{"problem_id": prob1["id"], "label": "A", "max_score": 1}],
                },
            )
            assert open_contest_resp.status_code == 201, open_contest_resp.text
            open_contest_id = open_contest_resp.json()["id"]
            assert t_a1.request("POST", f"/api/v1/teach/contests/{open_contest_id}/publish").status_code == 200

            org_b_contest_resp = t_b1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Org B Secret Contest",
                    "scoring_mode": "cf",
                    "enrollment_mode": "org_open",
                    "start_at": (now_home + dt.timedelta(hours=5)).isoformat() + "Z",
                    "end_at": (now_home + dt.timedelta(hours=6)).isoformat() + "Z",
                    "is_exam_mode": False,
                    "problems": [{"problem_id": prob_b["id"], "label": "A", "max_score": 500}],
                },
            )
            assert org_b_contest_resp.status_code == 201, org_b_contest_resp.text
            org_b_cid = org_b_contest_resp.json()["id"]
            assert t_b1.request("POST", f"/api/v1/teach/contests/{org_b_cid}/publish").status_code == 200

            dash_resp = s_a1_dev2.request("GET", "/api/v1/home/dashboard")
            assert dash_resp.status_code == 200, dash_resp.text
            dash = dash_resp.json()
            assert [a["assignment_id"] for a in dash["upcoming_assignments"]] == [asgn_a1_id]
            asgn_dash = dash["upcoming_assignments"][0]
            assert asgn_dash["is_overdue"] is False
            assert asgn_dash["total_problems"] == 2
            assert asgn_dash["completed_on_time"] == 1
            assert asgn_dash["completion_rate"] == 0.5
            dash_cids = [c["contest_id"] for c in dash["upcoming_contests"]]
            assert dash_cids == [live_exam_id, open_contest_id]
            assert dash["upcoming_contests"][0]["effective_phase"] == "running"
            assert dash["upcoming_contests"][0]["is_exam_mode"] is True
            assert dash["upcoming_contests"][0]["is_enrolled"] is True
            assert dash["upcoming_contests"][1]["effective_phase"] == "scheduled"
            assert dash["upcoming_contests"][1]["is_enrolled"] is False

            teach_before_resp = t_a1.request(
                "GET", f"/api/v1/home/teach?class_id={fixtures.class_a1_id}"
            )
            assert teach_before_resp.status_code == 200, teach_before_resp.text
            teach_before = teach_before_resp.json()
            assert [a["assignment_id"] for a in teach_before["ongoing_assignments"]] == [asgn_a1_id]
            assert teach_before["ongoing_assignments"][0]["target_student_count"] == 3
            assert teach_before["ongoing_assignments"][0]["problem_count"] == 2
            assert [c["contest_id"] for c in teach_before["active_contests"]] == [live_exam_id]
            assert all(
                "overdue_incomplete_assignment" not in st["reasons"]
                for st in teach_before["students_needing_attention"]
            )
            assert (
                t_a1.request("GET", f"/api/v1/home/teach?class_id={fixtures.class_b1_id}").status_code
                == 404
            )
            assert (
                t_a1.request("GET", f"/api/v1/home/teach?class_id={fixtures.class_a2_id}").status_code
                == 403
            )

            _set_clock(redis_clients, asgn_due + dt.timedelta(minutes=10))
            teach_after_resp = t_a1.request(
                "GET", f"/api/v1/home/teach?class_id={fixtures.class_a1_id}"
            )
            assert teach_after_resp.status_code == 200, teach_after_resp.text
            teach_after = teach_after_resp.json()
            attn_map = {
                item["username"]: item for item in teach_after["students_needing_attention"]
            }
            assert fixtures.student_a1_user in attn_map
            assert "overdue_incomplete_assignment" in attn_map[fixtures.student_a1_user]["reasons"]
            assert attn_map[fixtures.student_a1_user]["overdue_assignment_count"] == 1
            assert attn_map[fixtures.student_a1_user]["recent_submissions_7d"] >= 1

            s1_prof_overdue = s_a1_dev2.request(
                "GET", f"/api/v1/profiles/{fixtures.student_a1_user}/analytics"
            ).json()
            assert len(s1_prof_overdue["assignment_progress"]) == 1
            assert s1_prof_overdue["assignment_progress"][0]["is_overdue"] is True

            _set_clock(redis_clients, now_home)
            org_home_resp = oa_a.request("GET", "/api/v1/home/org")
            assert org_home_resp.status_code == 200, org_home_resp.text
            org_home = org_home_resp.json()
            assert org_home["active_assignments_count"] == 2
            assert org_home["active_contests_count"] == 2
            assert org_home["running_contests_count"] == 1
            assert org_home["finalized_contests_count"] == 2

            _clear_clock(redis_clients)
            exp_create = oa_a.request("POST", "/api/v1/org/exports")
            assert exp_create.status_code == 201, exp_create.text
            exp_pub_id = exp_create.json()["public_id"]

            deadline = time.monotonic() + 35.0
            exp_detail: dict[str, Any] = {}
            while time.monotonic() < deadline:
                poll = oa_a.request("GET", f"/api/v1/org/exports/{exp_pub_id}")
                assert poll.status_code == 200, poll.text
                exp_detail = poll.json()
                if exp_detail["status"] == "ready":
                    break
                assert exp_detail["status"] != "failed", exp_detail
                time.sleep(0.4)
            assert exp_detail.get("status") == "ready", exp_detail

            dl = oa_a.request("GET", f"/api/v1/org/exports/{exp_pub_id}/download")
            assert dl.status_code == 200, dl.text
            raw_zip = dl.content
            assert hashlib.sha256(raw_zip).hexdigest() == exp_detail["sha256"]
            assert b"password_hash" not in raw_zip
            assert b"$argon2" not in raw_zip
            assert b"SECRET_ACCESS_XYZ_999" not in raw_zip
            assert b"active_exam_session_id" not in raw_zip
            assert b"Org B Homework" not in raw_zip
            assert b"Org B Secret Contest" not in raw_zip

            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                names = set(zf.namelist())
                assert {
                    "manifest.json",
                    "organization.json",
                    "classes.json",
                    "users.json",
                    "assignments.json",
                    "contests.json",
                    "submissions/submissions.json",
                }.issubset(names)

                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                assert manifest["assignments_count"] == 2
                assert manifest["contests_count"] == 4
                assert manifest["counts"]["assignments"] == 2
                assert manifest["counts"]["contests"] == 4
                manifest_files = {item["path"] for item in manifest["files"]}
                assert {"assignments.json", "contests.json"}.issubset(manifest_files)

                asgns_json = json.loads(zf.read("assignments.json").decode("utf-8"))
                assert {a["id"] for a in asgns_json} == {asgn_a1_id, asgn_a2_id}
                a1_arch = next(a for a in asgns_json if a["id"] == asgn_a1_id)
                assert [p["problem_id"] for p in a1_arch["problems"]] == [prob1["id"], prob2["id"]]
                assert a1_arch["targets"]["classes"][0]["class_id"] == fixtures.class_a1_id

                contests_json = json.loads(zf.read("contests.json").decode("utf-8"))
                assert {c["id"] for c in contests_json} == {
                    normal_cid,
                    exam_cid,
                    live_exam_id,
                    open_contest_id,
                }
                exam_arch = next(c for c in contests_json if c["id"] == exam_cid)
                assert exam_arch["problems"][0]["pinned_bundle_id"] is not None
                assert exam_arch["problems"][0]["pinned_bundle_version"] == 1
                assert exam_arch["problems"][0]["pinned_time_limit_ms"] == 1000
                assert exam_arch["problems"][0]["pinned_memory_limit_kb"] == 262144
                assert exam_arch["problems"][0]["pinned_at"] is not None
                assert len(exam_arch["participants"]) >= 2
                for p_arch in exam_arch["participants"]:
                    assert p_arch["is_finalized"] is True
                    assert "active_exam_session_id" not in p_arch
                    assert "active_exam_ip" not in p_arch

                open_arch = next(c for c in contests_json if c["id"] == open_contest_id)
                assert open_arch["has_access_code"] is True
                assert "access_code" not in open_arch
    finally:
        _clear_clock(redis_clients)
