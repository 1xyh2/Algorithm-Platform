from __future__ import annotations

import datetime as dt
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
    ContestParticipant,
    ContestProblem,
    Organization,
    Problem,
    TestBundle,
    User,
    UserProblemStatus,
)
from app.modules.auth.passwords import hash_password
from app.modules.governance import is_test_bundle_gc_exempt
from app.modules.submissions.domain import submission_rate_limit_key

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

CPP_PARTIAL_CASE1_SOURCE = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        if (a == 1 && b == 2) {
            std::cout << 3 << "\\n";
        } else {
            std::cout << 0 << "\\n";
        }
    }
    return 0;
}
"""

CPP_CE_SOURCE = """#include <iostream>
int main() {
    this_does_not_compile();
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


def _make_aplusb_bundle_zip() -> bytes:
    return _make_bundle_zip(
        [
            ("1", b"1 2\n", b"3\n"),
            ("2", b"10 25\n", b"35\n"),
        ]
    )


def _make_amulb_bundle_zip() -> bytes:
    return _make_bundle_zip(
        [
            ("1", b"2 3\n", b"6\n"),
            ("2", b"4 5\n", b"20\n"),
        ]
    )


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

    def stream_get(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        return self._client.stream("GET", f"{_api_base_url()}{path}", headers=req_headers)

    def login(self, username: str, password: str) -> dict[str, Any]:
        resp = self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
        return resp.json()


@dataclass(frozen=True)
class ContestFixtures:
    org_a_id: int
    org_b_id: int
    class_a1_id: int
    class_a2_id: int
    class_b1_id: int
    super_admin_user: str
    super_admin_pass: str
    org_admin_a_user: str
    teacher_a1_id: int
    teacher_a1_user: str
    teacher_a2_user: str
    student_a1_id: int
    student_a1_user: str
    student_a2_id: int
    student_a2_user: str
    student_a3_id: int
    student_a3_user: str
    teacher_b_user: str
    student_b_user: str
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
def fixtures(settings: Settings, db_engine: Engine) -> ContestFixtures:
    run_seed(db_engine, settings)
    suffix = secrets.token_hex(3)
    password = f"ContestPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        org_a = Organization(
            name=f"Contest Org A {suffix}",
            slug=f"cnt-org-a-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Contest Org B {suffix}",
            slug=f"cnt-org-b-{suffix}",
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

        org_admin_a = mk_user(org_a.id, f"cnt_oa_{suffix}", "Org Admin A", "org_admin")
        teacher_a1 = mk_user(org_a.id, f"cnt_ta1_{suffix}", "Teacher A1", "teacher")
        teacher_a2 = mk_user(org_a.id, f"cnt_ta2_{suffix}", "Teacher A2", "teacher")
        student_a1 = mk_user(org_a.id, f"cnt_sa1_{suffix}", "Student A1", "student")
        student_a2 = mk_user(org_a.id, f"cnt_sa2_{suffix}", "Student A2", "student")
        student_a3 = mk_user(org_a.id, f"cnt_sa3_{suffix}", "Student A3", "student")
        teacher_b = mk_user(org_b.id, f"cnt_tb_{suffix}", "Teacher B", "teacher")
        student_b = mk_user(org_b.id, f"cnt_sb_{suffix}", "Student B", "student")

        class_a1 = Classroom(org_id=org_a.id, name=f"OI-A1-{suffix}", status="active")
        class_a2 = Classroom(org_id=org_a.id, name=f"OI-A2-{suffix}", status="active")
        class_b1 = Classroom(org_id=org_b.id, name=f"OI-B1-{suffix}", status="active")
        db.add_all([class_a1, class_a2, class_b1])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=class_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=class_a2.id, teacher_id=teacher_a2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=class_b1.id, teacher_id=teacher_b.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=class_a1.id, student_id=student_a1.id, org_id=org_a.id),
                ClassStudent(class_id=class_a1.id, student_id=student_a2.id, org_id=org_a.id),
                ClassStudent(class_id=class_a2.id, student_id=student_a3.id, org_id=org_a.id),
                ClassStudent(class_id=class_b1.id, student_id=student_b.id, org_id=org_b.id),
            ]
        )
        db.commit()

        admin_pass = (
            settings.bootstrap_super_admin_password.get_secret_value()
            if settings.bootstrap_super_admin_password is not None
            else ""
        )
        assert admin_pass, "BOOTSTRAP_SUPER_ADMIN_PASSWORD must be configured"

        return ContestFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            class_a1_id=class_a1.id,
            class_a2_id=class_a2.id,
            class_b1_id=class_b1.id,
            super_admin_user=settings.bootstrap_super_admin_username,
            super_admin_pass=admin_pass,
            org_admin_a_user=org_admin_a.username,
            teacher_a1_id=teacher_a1.id,
            teacher_a1_user=teacher_a1.username,
            teacher_a2_user=teacher_a2.username,
            student_a1_id=student_a1.id,
            student_a1_user=student_a1.username,
            student_a2_id=student_a2.id,
            student_a2_user=student_a2.username,
            student_a3_id=student_a3.id,
            student_a3_user=student_a3.username,
            teacher_b_user=teacher_b.username,
            student_b_user=student_b.username,
            password=password,
        )


def _set_clock(redis_clients: RedisClients, ts: dt.datetime) -> None:
    redis_clients.cache.set(TEST_CLOCK_REDIS_KEY, f"{ts.isoformat()}Z")


def _clear_clock(redis_clients: RedisClients) -> None:
    redis_clients.cache.delete(TEST_CLOCK_REDIS_KEY)


def _clear_rate_limit(redis_clients: RedisClients, user_id: int) -> None:
    redis_clients.cache.delete(submission_rate_limit_key(user_id))


def _create_problem_with_bundle(
    client: _SessionClient,
    *,
    title: str,
    visibility: str = "org_only",
    bundle_zip: bytes | None = None,
    endpoint_prefix: str = "/api/v1/teach/problems",
    publish: bool = True,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    create_resp = client.request(
        "POST",
        endpoint_prefix,
        json={
            "visibility": visibility,
            "difficulty": "easy",
            "time_limit_ms": 1000,
            "memory_limit_kb": 262144,
            "statements": [
                {
                    "lang": "zh",
                    "title": title,
                    "description_md": "Sum two integers.",
                    "input_format_md": "a b",
                    "output_format_md": "a + b",
                    "constraints_and_hints_md": "1 <= a, b <= 10^9",
                    "samples": [{"input": "1 2\n", "output": "3\n"}],
                }
            ],
        },
        headers=headers,
    )
    assert create_resp.status_code == 201, f"problem create failed: {create_resp.status_code} {create_resp.text}"
    prob = create_resp.json()
    code = prob["problem_code"]

    zip_bytes = bundle_zip if bundle_zip is not None else _make_aplusb_bundle_zip()
    up_resp = client.request(
        "POST",
        f"{endpoint_prefix}/{code}/test-bundles",
        files={"file": ("bundle.zip", zip_bytes, "application/zip")},
        headers=headers,
    )
    assert up_resp.status_code == 201, f"bundle upload failed: {up_resp.status_code} {up_resp.text}"

    if publish:
        pub_resp = client.request("POST", f"{endpoint_prefix}/{code}/publish", headers=headers)
        assert pub_resp.status_code == 200, f"problem publish failed: {pub_resp.status_code} {pub_resp.text}"
        return pub_resp.json()
    return prob


def _wait_submission_terminal(
    client: _SessionClient,
    submission_id: int,
    *,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/submissions/{submission_id}")
        assert resp.status_code == 200, f"poll submission failed: {resp.status_code} {resp.text}"
        body = resp.json()
        if body.get("is_terminal"):
            return body
        time.sleep(0.4)
    raise AssertionError(f"Submission {submission_id} did not finish within {timeout_s}s")


def test_contest_lifecycle_enrollment_private_unlock_warnings_extend_and_cross_org_404(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ContestFixtures,
) -> None:
    t_base = dt.datetime(2027, 1, 10, 10, 0, 0)
    t_end = t_base + dt.timedelta(hours=2)

    try:
        _set_clock(redis_clients, t_base - dt.timedelta(hours=1))
        with (
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as teacher_b,
            _SessionClient(settings.session_cookie_name) as stu_a1,
            _SessionClient(settings.session_cookie_name) as stu_a3,
            _SessionClient(settings.session_cookie_name) as stu_b,
        ):
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            teacher_b.login(fixtures.teacher_b_user, fixtures.password)
            stu_a1.login(fixtures.student_a1_user, fixtures.password)
            stu_a3.login(fixtures.student_a3_user, fixtures.password)
            stu_b.login(fixtures.student_b_user, fixtures.password)

            p_priv = _create_problem_with_bundle(
                teacher_a1, title="Secret Contest Problem", visibility="private"
            )
            p_org = _create_problem_with_bundle(
                teacher_a1, title="Shared Org Problem", visibility="org_only"
            )

            # Exam mode + org_open rejected
            bad_exam = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Bad Exam",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "org_open",
                    "is_exam_mode": True,
                    "start_at": f"{t_base.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                },
            )
            assert bad_exam.status_code == 422

            # Freeze >= duration rejected
            bad_freeze = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Bad Freeze",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "freeze_minutes_before_end": 120,
                    "start_at": f"{t_base.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                },
            )
            assert bad_freeze.status_code == 422

            # Create classes contest with Private + Org Only problems
            c_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Class ICPC Round",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "freeze_minutes_before_end": 30,
                    "start_at": f"{t_base.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [
                        {"problem_id": p_priv["id"], "label": "A", "max_score": 100, "wrong_penalty": 20},
                        {"problem_id": p_org["id"], "label": "B", "max_score": 100, "wrong_penalty": 20},
                    ],
                },
            )
            assert c_resp.status_code == 201, c_resp.text
            contest = c_resp.json()
            cid = contest["id"]
            # Non-blocking warning flags org_only problem, not private problem
            assert len(contest["warnings"]) == 1
            assert contest["warnings"][0]["code"] == "NON_PRIVATE_PROBLEM_IN_CONTEST"
            assert contest["warnings"][0]["problem_id"] == p_org["id"]

            pub = teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish")
            assert pub.status_code == 200, pub.text
            assert pub.json()["status"] == "scheduled"
            assert pub.json()["problems"][0]["pinned_bundle_id"] is None

            # Cross-org 404 checks
            assert teacher_b.request("GET", f"/api/v1/teach/contests/{cid}").status_code == 404
            assert stu_b.request("GET", f"/api/v1/contests/{cid}").status_code == 404
            # Non-targeted class student (stu_a3 in class_a2) gets 404
            assert stu_a3.request("GET", f"/api/v1/contests/{cid}").status_code == 404

            # Before start_at: private problem hidden everywhere, contest problem locked, submission 409
            assert stu_a1.request("GET", f"/api/v1/problems/{p_priv['problem_code']}").status_code == 404
            pre_detail = stu_a1.request("GET", f"/api/v1/contests/{cid}")
            assert pre_detail.status_code == 200
            assert pre_detail.json()["effective_status"] == "scheduled"
            assert pre_detail.json()["problems"] == []
            assert stu_a1.request("GET", f"/api/v1/contests/{cid}/problems/A").status_code == 403
            pre_sub = stu_a1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert pre_sub.status_code == 409

            # Advance to start_at + 10m -> Private problem unlocks ONLY on contest route
            _set_clock(redis_clients, t_base + dt.timedelta(minutes=10))
            assert stu_a1.request("GET", f"/api/v1/problems/{p_priv['problem_code']}").status_code == 404
            unlock = stu_a1.request("GET", f"/api/v1/contests/{cid}/problems/A")
            assert unlock.status_code == 200, unlock.text
            assert unlock.json()["problem"]["title"] == "Secret Contest Problem"
            assert unlock.json()["pinned_bundle_version"] == 1

            # Announcements & time extension with audit_logs
            ann = teacher_a1.request(
                "POST",
                f"/api/v1/teach/contests/{cid}/announcements",
                json={"content": "Clarification: use 64-bit integers."},
            )
            assert ann.status_code == 200
            assert len(ann.json()["announcements"]) == 1

            ext = teacher_a1.request(
                "POST",
                f"/api/v1/teach/contests/{cid}/extend",
                json={"add_minutes": 20, "reason": "Judge warmup"},
            )
            assert ext.status_code == 200
            with Session(db_engine) as db:
                audit = db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "contest.extended",
                        AuditLog.target_id == str(cid),
                    )
                ).scalar_one_or_none()
                assert audit is not None
                assert audit.summary_json["delta_minutes"] == 20.0

            # Advance past extended end_at -> submission 409 & Private problem STILL 404 on /api/v1/problems/*
            _set_clock(redis_clients, t_end + dt.timedelta(minutes=25))
            late_sub = stu_a1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert late_sub.status_code == 409
            assert stu_a1.request("GET", f"/api/v1/problems/{p_priv['problem_code']}").status_code == 404

            # org_open + access_code & whitelist enrollment verification
            _set_clock(redis_clients, t_base + dt.timedelta(minutes=5))
            open_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Org Open With Code",
                    "scoring_mode": "ioi",
                    "enrollment_mode": "org_open",
                    "access_code": "SECRET42",
                    "start_at": f"{t_base.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "problems": [{"problem_id": p_priv["id"], "label": "A"}],
                },
            )
            assert open_resp.status_code == 201
            open_cid = open_resp.json()["id"]
            assert teacher_a1.request("POST", f"/api/v1/teach/contests/{open_cid}/publish").status_code == 200

            assert stu_a3.request("GET", f"/api/v1/contests/{open_cid}/problems/A").status_code == 403
            assert (
                stu_a3.request(
                    "POST",
                    f"/api/v1/contests/{open_cid}/register",
                    json={"access_code": "WRONG"},
                ).status_code
                == 403
            )
            reg_ok = stu_a3.request(
                "POST",
                f"/api/v1/contests/{open_cid}/register",
                json={"access_code": "SECRET42"},
            )
            assert reg_ok.status_code == 200
            assert reg_ok.json()["is_enrolled"] is True
            assert stu_a3.request("GET", f"/api/v1/contests/{open_cid}/problems/A").status_code == 200

            wl_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Exam Whitelist Round",
                    "scoring_mode": "oi",
                    "enrollment_mode": "whitelist",
                    "is_exam_mode": True,
                    "hide_standings_from_students": True,
                    "start_at": f"{t_base.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "problems": [{"problem_id": p_priv["id"], "label": "A"}],
                    "whitelist_user_ids": [fixtures.student_a3_id],
                },
            )
            assert wl_resp.status_code == 201
            wl_cid = wl_resp.json()["id"]
            assert teacher_a1.request("POST", f"/api/v1/teach/contests/{wl_cid}/publish").status_code == 200
            assert stu_a1.request("GET", f"/api/v1/contests/{wl_cid}").status_code == 404
            assert stu_a3.request("GET", f"/api/v1/contests/{wl_cid}").status_code == 200
            # Self-register blocked when is_exam_mode=True
            assert stu_a3.request("POST", f"/api/v1/contests/{wl_cid}/register", json={}).status_code == 403
    finally:
        _clear_clock(redis_clients)


def test_start_at_bundle_pinning_immunity_and_gc_exemption(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ContestFixtures,
) -> None:
    t0 = dt.datetime(2027, 2, 1, 9, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)

    try:
        _set_clock(redis_clients, t0 - dt.timedelta(minutes=30))
        with (
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as stu_a1,
        ):
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            stu_a1.login(fixtures.student_a1_user, fixtures.password)

            prob = _create_problem_with_bundle(
                teacher_a1,
                title="Bundle Pinning Immunity Problem",
                visibility="private",
                bundle_zip=_make_aplusb_bundle_zip(),
            )
            code = prob["problem_code"]
            bundle_id = prob["active_test_bundle"]["bundle_id"]

            c_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Pinning Immunity Round",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "start_at": f"{t0.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [{"problem_id": prob["id"], "label": "A"}],
                },
            )
            assert c_resp.status_code == 201
            cid = c_resp.json()["id"]
            pub = teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish")
            assert pub.status_code == 200
            assert pub.json()["problems"][0]["pinned_bundle_id"] is None

            # At start_at + 5m: first submission pins bundle v1 (A+B)
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=5))
            _clear_rate_limit(redis_clients, fixtures.student_a1_id)
            sub1_resp = stu_a1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert sub1_resp.status_code == 202, sub1_resp.text
            sub1_done = _wait_submission_terminal(stu_a1, sub1_resp.json()["id"])
            assert sub1_done["verdict"] == "AC"
            assert sub1_done["bundle_version"] == 1

            # Mid-contest: upload v2 (A*B — incompatible with A+B!) and v3
            up_v2 = teacher_a1.request(
                "POST",
                f"/api/v1/teach/problems/{code}/test-bundles",
                files={"file": ("v2.zip", _make_amulb_bundle_zip(), "application/zip")},
            )
            assert up_v2.status_code == 201, up_v2.text
            assert up_v2.json()["version"] == 2

            up_v3 = teacher_a1.request(
                "POST",
                f"/api/v1/teach/problems/{code}/test-bundles",
                files={"file": ("v3.zip", _make_amulb_bundle_zip(), "application/zip")},
            )
            assert up_v3.status_code == 201, up_v3.text
            assert up_v3.json()["version"] == 3

            # Verify GC exemption: v1 (pinned) = True, v2 (neither active nor pinned) = False, v3 (active) = True
            with Session(db_engine) as db:
                cp = db.execute(
                    select(ContestProblem).where(
                        ContestProblem.contest_id == cid,
                        ContestProblem.label == "A",
                    )
                ).scalar_one()
                assert cp.pinned_bundle_id == bundle_id
                assert cp.pinned_bundle_version == 1
                assert cp.pinned_time_limit_ms == 1000
                assert cp.pinned_memory_limit_kb == 262144
                assert is_test_bundle_gc_exempt(db, bundle_id, 1) is True
                assert is_test_bundle_gc_exempt(db, bundle_id, 2) is False
                assert is_test_bundle_gc_exempt(db, bundle_id, 3) is True

            # Second mid-contest submission with A+B code MUST still be graded against pinned v1 -> AC!
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=20))
            _clear_rate_limit(redis_clients, fixtures.student_a1_id)
            sub2_resp = stu_a1.request(
                "POST",
                f"/api/v1/contests/{cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert sub2_resp.status_code == 202, sub2_resp.text
            sub2_done = _wait_submission_terminal(stu_a1, sub2_resp.json()["id"])
            assert sub2_done["bundle_version"] == 1
            assert sub2_done["verdict"] == "AC"

            # Verify active-contest isolation: Problem counters & UserProblemStatus untouched!
            with Session(db_engine) as db:
                prob_row = db.get(Problem, prob["id"])
                assert prob_row is not None
                assert prob_row.submission_count == 0
                assert prob_row.accepted_count == 0
                assert db.get(UserProblemStatus, (fixtures.student_a1_id, prob["id"])) is None
    finally:
        _clear_clock(redis_clients)


def test_all_four_scoring_modes_real_judge_and_oi_blind_masking(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ContestFixtures,
) -> None:
    t0 = dt.datetime(2027, 3, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)

    try:
        _set_clock(redis_clients, t0 - dt.timedelta(minutes=15))
        with (
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as stu_a1,
            _SessionClient(settings.session_cookie_name) as stu_a2,
        ):
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            stu_a1.login(fixtures.student_a1_user, fixtures.password)
            stu_a2.login(fixtures.student_a2_user, fixtures.password)

            prob_a = _create_problem_with_bundle(
                teacher_a1, title="Scoring Mode Problem A", visibility="private"
            )
            prob_b = _create_problem_with_bundle(
                teacher_a1, title="Scoring Mode Problem B", visibility="private"
            )

            def make_round(title: str, mode: str, problems_spec: list[dict[str, Any]]) -> int:
                _set_clock(redis_clients, t0 - dt.timedelta(minutes=10))
                resp = teacher_a1.request(
                    "POST",
                    "/api/v1/teach/contests",
                    json={
                        "title": title,
                        "scoring_mode": mode,
                        "enrollment_mode": "classes",
                        "start_at": f"{t0.isoformat()}Z",
                        "end_at": f"{t_end.isoformat()}Z",
                        "class_ids": [fixtures.class_a1_id],
                        "problems": problems_spec,
                    },
                )
                assert resp.status_code == 201, resp.text
                cid = resp.json()["id"]
                assert teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish").status_code == 200
                return cid

            # 1. CF mode: CE ignored, 1 WA (-50), AC at midpoint (60m -> 250 decay) => 1000-250-50 = 700, post-AC WA ignored
            cf_cid = make_round(
                "CF Real Judge Round",
                "cf",
                [{"problem_id": prob_a["id"], "label": "A", "max_score": 1000, "wrong_penalty": 50}],
            )
            for minute, code in [(10, CPP_CE_SOURCE), (20, CPP_WA_SOURCE), (60, CPP_AC_SOURCE), (75, CPP_WA_SOURCE)]:
                _set_clock(redis_clients, t0 + dt.timedelta(minutes=minute))
                _clear_rate_limit(redis_clients, fixtures.student_a1_id)
                r = stu_a1.request(
                    "POST",
                    f"/api/v1/contests/{cf_cid}/problems/A/submissions",
                    json={"language": "cpp17", "source_code": code},
                )
                assert r.status_code == 202, r.text
                _wait_submission_terminal(teacher_a1, r.json()["id"])

            with Session(db_engine) as db:
                cf_part = db.execute(
                    select(ContestParticipant).where(
                        ContestParticipant.contest_id == cf_cid,
                        ContestParticipant.user_id == fixtures.student_a1_id,
                    )
                ).scalar_one()
                assert cf_part.score == 700
                assert cf_part.solved_count == 1
                assert cf_part.problem_states_json["A"]["wrong_attempts"] == 1

            # 2. ICPC mode: A solved at 15m with 1 CE + 1 WA => penalty 15 + 20 = 35; unsolved B with WA => +0 penalty
            icpc_cid = make_round(
                "ICPC Real Judge Round",
                "icpc",
                [
                    {"problem_id": prob_a["id"], "label": "A", "max_score": 100, "wrong_penalty": 20},
                    {"problem_id": prob_b["id"], "label": "B", "max_score": 100, "wrong_penalty": 20},
                ],
            )
            for label, minute, code in [
                ("A", 5, CPP_CE_SOURCE),
                ("A", 8, CPP_WA_SOURCE),
                ("A", 15, CPP_AC_SOURCE),
                ("B", 25, CPP_WA_SOURCE),
            ]:
                _set_clock(redis_clients, t0 + dt.timedelta(minutes=minute))
                _clear_rate_limit(redis_clients, fixtures.student_a1_id)
                r = stu_a1.request(
                    "POST",
                    f"/api/v1/contests/{icpc_cid}/problems/{label}/submissions",
                    json={"language": "cpp17", "source_code": code},
                )
                assert r.status_code == 202, r.text
                _wait_submission_terminal(teacher_a1, r.json()["id"])

            with Session(db_engine) as db:
                icpc_part = db.execute(
                    select(ContestParticipant).where(
                        ContestParticipant.contest_id == icpc_cid,
                        ContestParticipant.user_id == fixtures.student_a1_id,
                    )
                ).scalar_one()
                assert icpc_part.solved_count == 1
                assert icpc_part.score == 1
                assert icpc_part.penalty == 35

            # 3. OI blind mode: immediate background judging, student masked on API + SSE, teacher live visible, LAST submission wins
            oi_cid = make_round(
                "OI Blind Real Judge Round",
                "oi",
                [{"problem_id": prob_a["id"], "label": "A", "max_score": 100, "wrong_penalty": 0}],
            )
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=10))
            _clear_rate_limit(redis_clients, fixtures.student_a1_id)
            oi_sub1 = stu_a1.request(
                "POST",
                f"/api/v1/contests/{oi_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert oi_sub1.status_code == 202, oi_sub1.text
            oi_sub1_id = oi_sub1.json()["id"]
            assert oi_sub1.json()["blind_masked"] is True

            # Teacher sees live AC immediately via /submissions/{id} AND /teach/contests/{id}/submissions
            teacher_live = _wait_submission_terminal(teacher_a1, oi_sub1_id)
            assert teacher_live["blind_masked"] is False
            assert teacher_live["verdict"] == "AC"
            assert teacher_live["raw_score"] == 2
            assert teacher_live["max_score"] == 2
            with Session(db_engine) as db:
                oi_part_mid = db.execute(
                    select(ContestParticipant).where(
                        ContestParticipant.contest_id == oi_cid,
                        ContestParticipant.user_id == fixtures.student_a1_id,
                    )
                ).scalar_one()
                assert oi_part_mid.score == 100
            teach_subs = teacher_a1.request("GET", f"/api/v1/teach/contests/{oi_cid}/submissions").json()
            assert teach_subs["blind_masked"] is False
            assert teach_subs["items"][0]["verdict"] == "AC"

            # Student sees blind-masked detail, list, and SSE before end_at
            stu_detail = stu_a1.request("GET", f"/api/v1/submissions/{oi_sub1_id}").json()
            assert stu_detail["blind_masked"] is True
            assert stu_detail["verdict"] is None
            assert stu_detail["raw_score"] is None
            assert stu_detail["max_score"] is None
            assert stu_detail["passed_cases"] is None
            assert stu_detail["time_ms"] is None
            assert stu_detail["memory_kb"] is None
            assert stu_detail["compile_output"] is None
            assert stu_detail["case_results"] is None

            stu_list = stu_a1.request("GET", f"/api/v1/contests/{oi_cid}/submissions").json()
            assert stu_list["blind_masked"] is True
            assert stu_list["items"][0]["verdict"] is None

            sse_events: list[tuple[str, dict[str, Any]]] = []
            with stu_a1.stream_get(f"/api/v1/submissions/{oi_sub1_id}/events") as sse_resp:
                assert sse_resp.status_code == 200
                cur_event = ""
                for line in sse_resp.iter_lines():
                    if line.startswith("event: "):
                        cur_event = line[7:].strip()
                    elif line.startswith("data: "):
                        sse_events.append((cur_event, json.loads(line[6:])))
                        break
            assert len(sse_events) == 1
            assert sse_events[0][0] == "result"
            assert sse_events[0][1]["blind_masked"] is True
            assert sse_events[0][1]["verdict"] is None

            # Second OI submission is WA -> overwrites earlier AC (last submission wins!)
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=25))
            _clear_rate_limit(redis_clients, fixtures.student_a1_id)
            oi_sub2 = stu_a1.request(
                "POST",
                f"/api/v1/contests/{oi_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
            )
            assert oi_sub2.status_code == 202
            oi_sub2_done = _wait_submission_terminal(teacher_a1, oi_sub2.json()["id"])
            assert oi_sub2_done["verdict"] == "WA"

            # After end_at: student unmasked immediately and sees last-submission score (0)
            _set_clock(redis_clients, t_end + dt.timedelta(minutes=1))
            unmasked = stu_a1.request("GET", f"/api/v1/submissions/{oi_sub1_id}").json()
            assert unmasked["blind_masked"] is False
            assert unmasked["verdict"] == "AC"
            assert len(unmasked["case_results"]) == 2

            oi_contest_after = stu_a1.request("GET", f"/api/v1/contests/{oi_cid}").json()
            assert oi_contest_after["my_participant"]["blind_masked"] is False
            assert oi_contest_after["my_participant"]["score"] == 0

            # 4. IOI mode: partial score 50 -> 100 -> 0 keeps BEST score 100 at earliest 100-pt timestamp
            ioi_cid = make_round(
                "IOI Real Judge Round",
                "ioi",
                [{"problem_id": prob_a["id"], "label": "A", "max_score": 100, "wrong_penalty": 0}],
            )
            for minute, code in [(10, CPP_PARTIAL_CASE1_SOURCE), (20, CPP_AC_SOURCE), (30, CPP_WA_SOURCE)]:
                _set_clock(redis_clients, t0 + dt.timedelta(minutes=minute))
                _clear_rate_limit(redis_clients, fixtures.student_a1_id)
                r = stu_a1.request(
                    "POST",
                    f"/api/v1/contests/{ioi_cid}/problems/A/submissions",
                    json={"language": "cpp17", "source_code": code},
                )
                assert r.status_code == 202
                _wait_submission_terminal(stu_a1, r.json()["id"])

            # Student 2 gets 100 later (at 25m) -> loses tiebreak to Student 1 (20m)
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=25))
            _clear_rate_limit(redis_clients, fixtures.student_a2_id)
            r2 = stu_a2.request(
                "POST",
                f"/api/v1/contests/{ioi_cid}/problems/A/submissions",
                json={"language": "cpp17", "source_code": CPP_AC_SOURCE},
            )
            assert r2.status_code == 202
            _wait_submission_terminal(stu_a2, r2.json()["id"])

            teach_ioi = teacher_a1.request("GET", f"/api/v1/teach/contests/{ioi_cid}").json()
            ordered_uids = [p["user_id"] for p in teach_ioi["participants"]]
            assert ordered_uids[:2] == [fixtures.student_a1_id, fixtures.student_a2_id]
            assert teach_ioi["participants"][0]["score"] == 100
            assert teach_ioi["participants"][1]["score"] == 100
    finally:
        _clear_clock(redis_clients)


def test_governance_seams_active_and_scheduled_contest_guards_and_cross_org_demotion(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: ContestFixtures,
) -> None:
    t0 = dt.datetime(2027, 4, 1, 10, 0, 0)
    t_end = t0 + dt.timedelta(hours=2)

    try:
        _set_clock(redis_clients, t0 - dt.timedelta(hours=2))
        with (
            _SessionClient(settings.session_cookie_name) as super_admin,
            _SessionClient(settings.session_cookie_name) as teacher_a1,
            _SessionClient(settings.session_cookie_name) as teacher_b,
            _SessionClient(settings.session_cookie_name) as stu_a1,
            _SessionClient(settings.session_cookie_name) as stu_a2,
            _SessionClient(settings.session_cookie_name) as stu_a3,
        ):
            super_admin.login(fixtures.super_admin_user, fixtures.super_admin_pass)
            teacher_a1.login(fixtures.teacher_a1_user, fixtures.password)
            teacher_b.login(fixtures.teacher_b_user, fixtures.password)
            stu_a1.login(fixtures.student_a1_user, fixtures.password)
            stu_a2.login(fixtures.student_a2_user, fixtures.password)
            stu_a3.login(fixtures.student_a3_user, fixtures.password)

            # Create org_only problem P_gov and mark its active TestBundle as unverified ai_generated
            p_gov = _create_problem_with_bundle(
                teacher_a1, title="Governance Guarded Problem", visibility="org_only"
            )
            gov_code = p_gov["problem_code"]
            with Session(db_engine) as db:
                prob_row = db.get(Problem, p_gov["id"])
                assert prob_row is not None and prob_row.active_test_bundle_id is not None
                bundle_row = db.get(TestBundle, prob_row.active_test_bundle_id)
                assert bundle_row is not None
                bundle_row.provenance = "ai_generated"
                bundle_row.verified_by = None
                bundle_row.verified_at = None
                db.commit()

            # Submit 3 practice submissions BEFORE contest so all 3 students can file Data Issue Reports
            sub_ids: list[int] = []
            for client, uid in [
                (stu_a1, fixtures.student_a1_id),
                (stu_a2, fixtures.student_a2_id),
                (stu_a3, fixtures.student_a3_id),
            ]:
                _clear_rate_limit(redis_clients, uid)
                sr = client.request(
                    "POST",
                    f"/api/v1/problems/{gov_code}/submissions",
                    json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
                )
                assert sr.status_code == 202, sr.text
                _wait_submission_terminal(client, sr.json()["id"])
                sub_ids.append(sr.json()["id"])

            # Create a second org_only problem with a pending Promotion Request BEFORE scheduling contest
            p_promo = _create_problem_with_bundle(
                teacher_a1, title="Pending Promo Contest Problem", visibility="org_only"
            )
            promo_req = teacher_a1.request(
                "POST",
                f"/api/v1/teach/problems/{p_promo['problem_code']}/promotion-requests",
                json={"request_note": "Ready for public bank"},
            )
            assert promo_req.status_code == 201, promo_req.text
            promo_req_id = promo_req.json()["id"]

            # Create & publish upcoming contest attaching both P_gov and P_promo
            c_resp = teacher_a1.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Governance Guard Round",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "start_at": f"{t0.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "class_ids": [fixtures.class_a1_id],
                    "problems": [
                        {"problem_id": p_gov["id"], "label": "A"},
                        {"problem_id": p_promo["id"], "label": "B"},
                    ],
                },
            )
            assert c_resp.status_code == 201
            cid = c_resp.json()["id"]
            assert teacher_a1.request("POST", f"/api/v1/teach/contests/{cid}/publish").status_code == 200

            # Upcoming scheduled contest blocks Promotion Request submission AND approval (include_scheduled=True)
            _set_clock(redis_clients, t0 - dt.timedelta(minutes=30))
            block_submit = teacher_a1.request(
                "POST",
                f"/api/v1/teach/problems/{gov_code}/promotion-requests",
                json={"request_note": "Should be blocked"},
            )
            assert block_submit.status_code == 409
            assert block_submit.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            block_approve = super_admin.request(
                "POST",
                f"/api/v1/admin/promotion-requests/{promo_req_id}/approve",
                json={"review_note": "Should be blocked by scheduled contest"},
            )
            assert block_approve.status_code == 409
            assert block_approve.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            # Running contest blocks archive, draft, visibility change, manual & 3-student auto Data Issue downgrade
            _set_clock(redis_clients, t0 + dt.timedelta(minutes=15))

            r_arch = teacher_a1.request("POST", f"/api/v1/teach/problems/{gov_code}/archive")
            assert r_arch.status_code == 409
            assert r_arch.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            r_draft = teacher_a1.request(
                "PATCH",
                f"/api/v1/teach/problems/{gov_code}",
                json={"status": "draft"},
            )
            assert r_draft.status_code == 409
            assert r_draft.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            r_vis = teacher_a1.request(
                "PATCH",
                f"/api/v1/teach/problems/{gov_code}",
                json={"visibility": "private"},
            )
            assert r_vis.status_code == 409
            assert r_vis.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            report_ids: list[int] = []
            for client, sub_id in zip([stu_a1, stu_a2, stu_a3], sub_ids, strict=True):
                rep = client.request(
                    "POST",
                    f"/api/v1/problems/{gov_code}/data-issue-reports",
                    json={
                        "submission_id": sub_id,
                        "reason_category": "wrong_output",
                        "description": "Suspected bad test data during active contest",
                    },
                )
                assert rep.status_code == 201, rep.text
                assert rep.json()["auto_downgraded"] is False
                report_ids.append(rep.json()["id"])

            with Session(db_engine) as db:
                refreshed = db.get(Problem, p_gov["id"])
                assert refreshed is not None
                assert refreshed.status == "published"

            r_man_down = teacher_a1.request(
                "POST",
                f"/api/v1/teach/data-issue-reports/{report_ids[0]}/downgrade",
                json={"resolution_note": "Should be blocked"},
            )
            assert r_man_down.status_code == 409
            assert r_man_down.json()["code"] == "PROBLEM_IN_ACTIVE_CONTEST"

            # Cross-org contest reference blocks Platform Public -> Org Only demotion with 409 CROSS_ORG_REFERENCES_EXIST
            p_pub = _create_problem_with_bundle(
                super_admin,
                title="Public Problem Referenced By Org B Contest",
                visibility="platform_public",
                endpoint_prefix="/api/v1/admin/problems",
            )
            # Assign origin_org_id = org_a so Super Admin attempts to demote back to org_a
            with Session(db_engine) as db:
                pub_row = db.get(Problem, p_pub["id"])
                assert pub_row is not None
                pub_row.origin_org_id = fixtures.org_a_id
                db.commit()

            org_b_contest = teacher_b.request(
                "POST",
                "/api/v1/teach/contests",
                json={
                    "title": "Org B Public Problem Round",
                    "scoring_mode": "icpc",
                    "enrollment_mode": "classes",
                    "start_at": f"{t0.isoformat()}Z",
                    "end_at": f"{t_end.isoformat()}Z",
                    "class_ids": [fixtures.class_b1_id],
                    "problems": [{"problem_id": p_pub["id"], "label": "A"}],
                },
            )
            assert org_b_contest.status_code == 201, org_b_contest.text

            demote = super_admin.request(
                "POST",
                f"/api/v1/admin/problems/{p_pub['problem_code']}/demote",
                json={"reason": "Attempt demotion with cross-org contest ref"},
            )
            assert demote.status_code == 409
            assert demote.json()["code"] == "CROSS_ORG_REFERENCES_EXIST"
    finally:
        _clear_clock(redis_clients)
