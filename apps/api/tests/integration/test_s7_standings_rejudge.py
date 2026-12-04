from __future__ import annotations

import datetime as dt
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
from sqlalchemy import select, update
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
    ContestProblem,
    Organization,
    Problem,
    Submission,
    User,
    UserProblemStatus,
)
from app.modules.auth.passwords import hash_password
from app.modules.contests.rejudge import (
    REJUDGE_PENDING_ORGS_KEY,
    contest_rejudge_pending_key,
)
from app.modules.contests.standings import (
    contest_standings_frozen_key,
    contest_standings_live_key,
    contest_standings_version_key,
)
from app.modules.profiles.cache import profile_analytics_cache_key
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

CPP_MUL_SOURCE = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a * b) << "\\n";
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


def _make_bundle_zip(cases: list[tuple[str, bytes, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for cid, inp, out in cases:
            zf.writestr(f"{cid}.in", inp)
            zf.writestr(f"{cid}.out", out)
    return buf.getvalue()


def _make_add_bundle_zip() -> bytes:
    return _make_bundle_zip([("1", b"2 3\n", b"5\n"), ("2", b"10 20\n", b"30\n")])


def _make_mul_bundle_zip() -> bytes:
    return _make_bundle_zip([("1", b"2 3\n", b"6\n"), ("2", b"10 20\n", b"200\n")])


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
class StandingsFixtures:
    org_a_id: int
    org_b_id: int
    org_c_id: int
    class_a1_id: int
    class_a2_id: int
    class_c1_id: int
    super_admin_user: str
    super_admin_pass: str
    teacher_a1_user: str
    teacher_a2_user: str
    teacher_c1_user: str
    student_a1_id: int
    student_a1_user: str
    student_a2_id: int
    student_a2_user: str
    student_a3_id: int
    student_a3_user: str
    student_b_user: str
    student_c1_id: int
    student_c1_user: str
    student_c2_id: int
    student_c2_user: str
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
def fixtures(settings: Settings, db_engine: Engine) -> StandingsFixtures:
    run_seed(db_engine, settings)
    suffix = secrets.token_hex(3)
    password = f"StandingsPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as db:
        org_a = Organization(
            name=f"Standings Org A {suffix}",
            slug=f"st-org-a-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Standings Org B {suffix}",
            slug=f"st-org-b-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_c = Organization(
            name=f"Standings Org C {suffix}",
            slug=f"st-org-c-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b, org_c])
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

        ta1 = mk_user(org_a.id, f"st_ta1_{suffix}", "Teacher A1", "teacher")
        ta2 = mk_user(org_a.id, f"st_ta2_{suffix}", "Teacher A2", "teacher")
        tc1 = mk_user(org_c.id, f"st_tc1_{suffix}", "Teacher C1", "teacher")
        sa1 = mk_user(org_a.id, f"st_sa1_{suffix}", "Student A1", "student")
        sa2 = mk_user(org_a.id, f"st_sa2_{suffix}", "Student A2", "student")
        sa3 = mk_user(org_a.id, f"st_sa3_{suffix}", "Student A3 Absent", "student")
        sb1 = mk_user(org_b.id, f"st_sb1_{suffix}", "Student B1", "student")
        sc1 = mk_user(org_c.id, f"st_sc1_{suffix}", "Student C1", "student")
        sc2 = mk_user(org_c.id, f"st_sc2_{suffix}", "Student C2", "student")

        cls_a1 = Classroom(org_id=org_a.id, name=f"ST-A1-{suffix}", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name=f"ST-A2-{suffix}", status="active")
        cls_c1 = Classroom(org_id=org_c.id, name=f"ST-C1-{suffix}", status="active")
        db.add_all([cls_a1, cls_a2, cls_c1])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=ta1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=ta2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_c1.id, teacher_id=tc1.id, org_id=org_c.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=sa1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=sa2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=sa3.id, org_id=org_a.id),
                ClassStudent(class_id=cls_c1.id, student_id=sc1.id, org_id=org_c.id),
                ClassStudent(class_id=cls_c1.id, student_id=sc2.id, org_id=org_c.id),
            ]
        )
        db.commit()

        admin_pass = (
            settings.bootstrap_super_admin_password.get_secret_value()
            if settings.bootstrap_super_admin_password is not None
            else ""
        )
        assert admin_pass
        return StandingsFixtures(
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            org_c_id=org_c.id,
            class_a1_id=cls_a1.id,
            class_a2_id=cls_a2.id,
            class_c1_id=cls_c1.id,
            super_admin_user=settings.bootstrap_super_admin_username,
            super_admin_pass=admin_pass,
            teacher_a1_user=ta1.username,
            teacher_a2_user=ta2.username,
            teacher_c1_user=tc1.username,
            student_a1_id=sa1.id,
            student_a1_user=sa1.username,
            student_a2_id=sa2.id,
            student_a2_user=sa2.username,
            student_a3_id=sa3.id,
            student_a3_user=sa3.username,
            student_b_user=sb1.username,
            student_c1_id=sc1.id,
            student_c1_user=sc1.username,
            student_c2_id=sc2.id,
            student_c2_user=sc2.username,
            password=password,
        )


def _set_clock(redis_clients: RedisClients, ts: dt.datetime) -> None:
    redis_clients.cache.set(TEST_CLOCK_REDIS_KEY, f"{ts.isoformat()}Z")


def _clear_rate_limit(redis_clients: RedisClients, user_id: int) -> None:
    redis_clients.cache.delete(submission_rate_limit_key(user_id))


def _create_problem(
    client: _SessionClient,
    *,
    title: str,
    visibility: str = "private",
    bundle_zip: bytes | None = None,
) -> dict[str, Any]:
    resp = client.request(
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
                    "description_md": "Solve the problem.",
                    "input_format_md": "a b",
                    "output_format_md": "result",
                    "constraints_and_hints_md": "",
                    "samples": [{"input": "2 3\n", "output": "5\n"}],
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    prob = resp.json()
    code = prob["problem_code"]
    up = client.request(
        "POST",
        f"/api/v1/teach/problems/{code}/test-bundles",
        files={"file": ("bundle.zip", bundle_zip or _make_add_bundle_zip(), "application/zip")},
    )
    assert up.status_code == 201, up.text
    pub = client.request("POST", f"/api/v1/teach/problems/{code}/publish")
    assert pub.status_code == 200, pub.text
    return pub.json()


def _wait_submission_terminal(
    client: _SessionClient,
    submission_id: int,
    *,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/submissions/{submission_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if body.get("is_terminal"):
            return body
        time.sleep(0.35)
    raise AssertionError(f"Submission {submission_id} did not finish within {timeout_s}s")


def _wait_contest_status(
    db_engine: Engine,
    contest_id: int,
    expected_statuses: set[str],
    *,
    timeout_s: float = 30.0,
) -> str:
    deadline = time.monotonic() + timeout_s
    last_status = ""
    while time.monotonic() < deadline:
        with Session(db_engine) as db:
            c = db.get(Contest, contest_id)
            assert c is not None
            last_status = str(c.status)
            if last_status in expected_statuses:
                return last_status
        time.sleep(0.4)
    raise AssertionError(
        f"Contest {contest_id} stayed in status '{last_status}' instead of {expected_statuses}"
    )


def _wait_rejudge_idle(
    teacher_client: _SessionClient,
    contest_id: int,
    *,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = teacher_client.request("GET", f"/api/v1/teach/contests/{contest_id}/rejudge/status")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if not last["in_progress"]:
            return last
        time.sleep(0.4)
    raise AssertionError(f"Contest {contest_id} rejudge did not settle: {last}")


def test_incremental_standings_dual_view_freeze_etag_rebuild_and_manual_unfreeze(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: StandingsFixtures,
) -> None:
    t_start = dt.datetime(2027, 2, 1, 10, 0, 0)
    t_freeze = t_start + dt.timedelta(minutes=90)
    t_end = t_start + dt.timedelta(hours=2)
    _set_clock(redis_clients, t_start - dt.timedelta(minutes=30))

    with (
        _SessionClient(settings.session_cookie_name) as teacher,
        _SessionClient(settings.session_cookie_name) as teacher_unassigned,
        _SessionClient(settings.session_cookie_name) as stu1,
        _SessionClient(settings.session_cookie_name) as stu2,
        _SessionClient(settings.session_cookie_name) as stu_b,
    ):
        teacher.login(fixtures.teacher_a1_user, fixtures.password)
        teacher_unassigned.login(fixtures.teacher_a2_user, fixtures.password)
        stu1.login(fixtures.student_a1_user, fixtures.password)
        stu2.login(fixtures.student_a2_user, fixtures.password)
        stu_b.login(fixtures.student_b_user, fixtures.password)

        prob_a = _create_problem(teacher, title="Freeze Prob A", visibility="private")
        prob_b = _create_problem(teacher, title="Freeze Prob B", visibility="org_only")

        c_resp = teacher.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": "S7 Freeze & ETag Round",
                "scoring_mode": "icpc",
                "enrollment_mode": "classes",
                "start_at": f"{t_start.isoformat()}Z",
                "end_at": f"{t_end.isoformat()}Z",
                "freeze_minutes_before_end": 30,
                "class_ids": [fixtures.class_a1_id],
                "problems": [
                    {"problem_id": prob_a["id"], "label": "A", "max_score": 100},
                    {"problem_id": prob_b["id"], "label": "B", "max_score": 100},
                ],
            },
        )
        assert c_resp.status_code == 201, c_resp.text
        contest_id = c_resp.json()["id"]
        assert teacher.request("POST", f"/api/v1/teach/contests/{contest_id}/publish").status_code == 200

        _set_clock(redis_clients, t_start + dt.timedelta(seconds=5))
        _wait_contest_status(db_engine, contest_id, {"running"})

        assert stu_b.request("GET", f"/api/v1/contests/{contest_id}/standings").status_code == 404
        assert teacher_unassigned.request("GET", f"/api/v1/contests/{contest_id}/standings").status_code == 403

        _set_clock(redis_clients, t_start + dt.timedelta(minutes=10))
        _clear_rate_limit(redis_clients, fixtures.student_a1_id)
        s1_a = stu1.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert s1_a.status_code == 202, s1_a.text
        assert _wait_submission_terminal(stu1, s1_a.json()["id"])["verdict"] == "AC"

        _set_clock(redis_clients, t_start + dt.timedelta(minutes=15))
        _clear_rate_limit(redis_clients, fixtures.student_a2_id)
        s2_wa = stu2.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_WA_SOURCE},
        )
        assert s2_wa.status_code == 202, s2_wa.text
        assert _wait_submission_terminal(stu2, s2_wa.json()["id"])["verdict"] == "WA"

        _set_clock(redis_clients, t_start + dt.timedelta(minutes=20))
        _clear_rate_limit(redis_clients, fixtures.student_a2_id)
        s2_ac = stu2.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert s2_ac.status_code == 202, s2_ac.text
        assert _wait_submission_terminal(stu2, s2_ac.json()["id"])["verdict"] == "AC"

        with Session(db_engine) as db:
            pa = db.get(Problem, prob_a["id"])
            assert pa is not None and pa.submission_count == 0 and pa.accepted_count == 0
            assert db.get(UserProblemStatus, (fixtures.student_a1_id, prob_a["id"])) is None

        assert redis_clients.cache.get(contest_standings_live_key(contest_id)) is not None
        assert redis_clients.cache.get(contest_standings_frozen_key(contest_id)) is not None
        assert redis_clients.cache.get(contest_standings_version_key(contest_id)) is not None

        st_pre = stu1.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert st_pre.status_code == 200, st_pre.text
        etag_pre = st_pre.headers["ETag"]
        assert "private" in st_pre.headers["Cache-Control"]
        assert st_pre.json()["view_scope"] == "live"
        st_304 = stu1.request(
            "GET",
            f"/api/v1/contests/{contest_id}/standings",
            headers={"If-None-Match": etag_pre},
        )
        assert st_304.status_code == 304

        _set_clock(redis_clients, t_freeze + dt.timedelta(minutes=5))
        _clear_rate_limit(redis_clients, fixtures.student_a2_id)
        s2_b = stu2.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/B/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert s2_b.status_code == 202, s2_b.text
        assert _wait_submission_terminal(stu2, s2_b.json()["id"])["verdict"] == "AC"

        st_frozen = stu1.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert st_frozen.status_code == 200
        frozen_body = st_frozen.json()
        assert frozen_body["view_scope"] == "frozen"
        assert frozen_body["is_frozen"] is True
        rows_f = {r["user_id"]: r for r in frozen_body["rows"]}
        assert rows_f[fixtures.student_a1_id]["rank"] == 1
        assert rows_f[fixtures.student_a2_id]["rank"] == 2
        assert rows_f[fixtures.student_a2_id]["solved_count"] == 1
        assert rows_f[fixtures.student_a2_id]["problems"]["B"]["pending_after_freeze"] == 1
        assert rows_f[fixtures.student_a2_id]["problems"]["B"]["solved"] is False

        st_live_t = teacher.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert st_live_t.status_code == 200
        rows_l = {r["user_id"]: r for r in st_live_t.json()["rows"]}
        assert rows_l[fixtures.student_a2_id]["rank"] == 1
        assert rows_l[fixtures.student_a2_id]["solved_count"] == 2

        st_preview_t = teacher.request("GET", f"/api/v1/contests/{contest_id}/standings?view=frozen")
        assert st_preview_t.status_code == 200
        assert st_preview_t.json()["view_scope"] == "frozen"

        redis_clients.cache.delete(
            contest_standings_live_key(contest_id),
            contest_standings_frozen_key(contest_id),
            contest_standings_version_key(contest_id),
        )
        st_rebuilt = teacher.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert st_rebuilt.status_code == 200
        assert st_rebuilt.json()["rows"][0]["user_id"] == fixtures.student_a2_id
        assert redis_clients.cache.get(contest_standings_live_key(contest_id)) is not None

        unf = teacher.request("POST", f"/api/v1/teach/contests/{contest_id}/unfreeze")
        assert unf.status_code == 200, unf.text
        assert unf.json()["unfrozen_at"] is not None

        st_after_unf = stu1.request(
            "GET",
            f"/api/v1/contests/{contest_id}/standings",
            headers={"If-None-Match": st_frozen.headers["ETag"]},
        )
        assert st_after_unf.status_code == 200
        assert st_after_unf.json()["view_scope"] == "live"
        assert st_after_unf.json()["rows"][0]["user_id"] == fixtures.student_a2_id

        with Session(db_engine) as db:
            aud = db.execute(
                select(AuditLog).where(
                    AuditLog.action == "contest.unfrozen",
                    AuditLog.target_id == str(contest_id),
                )
            ).scalar_one_or_none()
            assert aud is not None


def test_oi_blind_finalization_backfill_upsolving_and_paced_rejudge_with_org_suspend(
    settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: StandingsFixtures,
) -> None:
    t_start = dt.datetime(2027, 2, 2, 10, 0, 0)
    t_end = t_start + dt.timedelta(hours=2)
    _set_clock(redis_clients, t_start - dt.timedelta(minutes=20))

    with (
        _SessionClient(settings.session_cookie_name) as super_admin,
        _SessionClient(settings.session_cookie_name) as teacher,
        _SessionClient(settings.session_cookie_name) as stu1,
        _SessionClient(settings.session_cookie_name) as stu2,
        _SessionClient(settings.session_cookie_name) as stu3_absent,
        _SessionClient(settings.session_cookie_name) as teacher_c,
        _SessionClient(settings.session_cookie_name) as stu_c1,
        _SessionClient(settings.session_cookie_name) as stu_c2,
    ):
        super_admin.login(fixtures.super_admin_user, fixtures.super_admin_pass)
        teacher.login(fixtures.teacher_a1_user, fixtures.password)
        stu1.login(fixtures.student_a1_user, fixtures.password)
        stu2.login(fixtures.student_a2_user, fixtures.password)
        stu3_absent.login(fixtures.student_a3_user, fixtures.password)
        teacher_c.login(fixtures.teacher_c1_user, fixtures.password)
        stu_c1.login(fixtures.student_c1_user, fixtures.password)
        stu_c2.login(fixtures.student_c2_user, fixtures.password)

        prob = _create_problem(
            teacher,
            title="OI Finalize & Rejudge Private",
            visibility="private",
            bundle_zip=_make_add_bundle_zip(),
        )
        prob_id = prob["id"]
        prob_code = prob["problem_code"]

        c_resp = teacher.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": "S7 OI Finalize & Rejudge Round",
                "scoring_mode": "oi",
                "enrollment_mode": "classes",
                "start_at": f"{t_start.isoformat()}Z",
                "end_at": f"{t_end.isoformat()}Z",
                "freeze_minutes_before_end": 15,
                "class_ids": [fixtures.class_a1_id],
                "problems": [{"problem_id": prob_id, "label": "A", "max_score": 100}],
            },
        )
        assert c_resp.status_code == 201, c_resp.text
        contest_id = c_resp.json()["id"]
        assert teacher.request("POST", f"/api/v1/teach/contests/{contest_id}/publish").status_code == 200

        _set_clock(redis_clients, t_start + dt.timedelta(seconds=5))
        _wait_contest_status(db_engine, contest_id, {"running"})

        _set_clock(redis_clients, t_start + dt.timedelta(minutes=10))
        _clear_rate_limit(redis_clients, fixtures.student_a1_id)
        s1 = stu1.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert s1.status_code == 202, s1.text
        s1_done = _wait_submission_terminal(teacher, s1.json()["id"])
        assert s1_done["verdict"] == "AC"

        _set_clock(redis_clients, t_start + dt.timedelta(minutes=20))
        _clear_rate_limit(redis_clients, fixtures.student_a2_id)
        s2 = stu2.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_MUL_SOURCE},
        )
        assert s2.status_code == 202, s2.text
        s2_done = _wait_submission_terminal(teacher, s2.json()["id"])
        assert s2_done["verdict"] == "WA"

        oi_stu_st = stu1.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert oi_stu_st.status_code == 200
        assert oi_stu_st.json()["view_scope"] == "oi_blind"
        assert oi_stu_st.json()["blind_masked"] is True
        assert all(r["score"] is None for r in oi_stu_st.json()["rows"])

        oi_t_st = teacher.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert oi_t_st.status_code == 200
        assert oi_t_st.json()["view_scope"] == "live"
        assert oi_t_st.json()["rows"][0]["score"] == 100

        redis_clients.cache.set(profile_analytics_cache_key(fixtures.student_a1_id), '{"stale":1}')

        _set_clock(redis_clients, t_end + dt.timedelta(seconds=5))
        _wait_contest_status(db_engine, contest_id, {"finalized"})

        assert redis_clients.cache.get(profile_analytics_cache_key(fixtures.student_a1_id)) is None

        with Session(db_engine) as db:
            parts = {
                p.user_id: p
                for p in db.execute(
                    select(ContestParticipant).where(ContestParticipant.contest_id == contest_id)
                )
                .scalars()
                .all()
            }
            assert parts[fixtures.student_a1_id].final_rank == 1
            assert parts[fixtures.student_a1_id].total_participants == 2
            assert parts[fixtures.student_a1_id].final_score == 100
            assert parts[fixtures.student_a1_id].is_finalized is True
            assert parts[fixtures.student_a2_id].final_rank == 2
            assert parts[fixtures.student_a2_id].total_participants == 2
            assert parts[fixtures.student_a3_id].participation_status == "absent"
            assert parts[fixtures.student_a3_id].final_rank is None
            assert parts[fixtures.student_a3_id].total_participants == 2

            ups1 = db.get(UserProblemStatus, (fixtures.student_a1_id, prob_id))
            assert ups1 is not None and ups1.status == "ac" and ups1.first_ac_at is not None
            assert db.get(UserProblemStatus, (fixtures.student_a3_id, prob_id)) is None
            prob_after = db.get(Problem, prob_id)
            assert prob_after is not None
            assert prob_after.submission_count == 2
            assert prob_after.accepted_count == 1

        oi_revealed = stu1.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert oi_revealed.status_code == 200
        assert oi_revealed.json()["view_scope"] == "live"
        assert oi_revealed.json()["rows"][0]["score"] == 100

        assert (
            stu3_absent.request(
                "POST",
                f"/api/v1/contests/{contest_id}/problems/A/upsolve-submissions",
                json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
            ).status_code
            == 403
        )
        patch_ups = teacher.request(
            "PATCH",
            f"/api/v1/teach/contests/{contest_id}",
            json={"upsolving_enabled": True},
        )
        assert patch_ups.status_code == 200, patch_ups.text
        assert patch_ups.json()["upsolving_enabled"] is True

        assert stu3_absent.request("GET", f"/api/v1/problems/{prob_code}").status_code == 404
        cp_resp = stu3_absent.request("GET", f"/api/v1/contests/{contest_id}/problems/A")
        assert cp_resp.status_code == 200 and cp_resp.json()["upsolving_enabled"] is True

        _clear_rate_limit(redis_clients, fixtures.student_a3_id)
        ups_resp = stu3_absent.request(
            "POST",
            f"/api/v1/contests/{contest_id}/problems/A/upsolve-submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert ups_resp.status_code == 202, ups_resp.text
        assert ups_resp.json()["context_type"] == "upsolving"
        assert _wait_submission_terminal(stu3_absent, ups_resp.json()["id"])["verdict"] == "AC"

        with Session(db_engine) as db:
            ups3 = db.get(UserProblemStatus, (fixtures.student_a3_id, prob_id))
            assert ups3 is not None and ups3.status == "ac"
            p3 = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == fixtures.student_a3_id,
                )
            ).scalar_one()
            assert p3.participation_status == "absent"
            assert p3.final_rank is None
            assert p3.submission_count == 0
            assert p3.total_participants == 2

        up_v2 = teacher.request(
            "POST",
            f"/api/v1/teach/problems/{prob_code}/test-bundles",
            files={"file": ("bundle_v2.zip", _make_mul_bundle_zip(), "application/zip")},
        )
        assert up_v2.status_code == 201, up_v2.text

        detail_before_rj = teacher.request("GET", f"/api/v1/teach/contests/{contest_id}")
        assert detail_before_rj.status_code == 200
        prob_meta = detail_before_rj.json()["problems"][0]
        assert prob_meta["update_available"] is True
        assert prob_meta["pinned_bundle_version"] == 1
        assert prob_meta["latest_bundle_version"] == 2

        with Session(db_engine) as db:
            db.execute(
                update(Organization)
                .where(Organization.id == fixtures.org_a_id)
                .values(max_low_inflight=1)
            )
            db.commit()

        rj_resp = teacher.request(
            "POST",
            f"/api/v1/teach/contests/{contest_id}/rejudge",
            json={"upgrade_pinned_bundle": True},
        )
        assert rj_resp.status_code == 202, rj_resp.text
        assert rj_resp.json()["queued_count"] == 2
        assert rj_resp.json()["upgraded_problem_ids"] == [prob_id]

        _wait_rejudge_idle(teacher, contest_id)

        with Session(db_engine) as db:
            p1_after = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == fixtures.student_a1_id,
                )
            ).scalar_one()
            p2_after = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == fixtures.student_a2_id,
                )
            ).scalar_one()
            assert p2_after.final_rank == 1 and p2_after.final_score == 100
            assert p1_after.final_rank == 2 and p1_after.final_score == 0

            ups1_reverted = db.get(UserProblemStatus, (fixtures.student_a1_id, prob_id))
            assert ups1_reverted is not None
            assert ups1_reverted.status == "attempted"
            assert ups1_reverted.first_ac_at is None

            ups2_upgraded = db.get(UserProblemStatus, (fixtures.student_a2_id, prob_id))
            assert ups2_upgraded is not None and ups2_upgraded.status == "ac"

            cp_upgraded = db.execute(
                select(ContestProblem).where(ContestProblem.contest_id == contest_id)
            ).scalar_one()
            assert cp_upgraded.pinned_bundle_version == 2

        st_after_rj = stu1.request("GET", f"/api/v1/contests/{contest_id}/standings")
        assert st_after_rj.status_code == 200
        assert st_after_rj.json()["rows"][0]["user_id"] == fixtures.student_a2_id

        prob_c = _create_problem(teacher_c, title="Org C Suspend Rejudge", visibility="org_only")
        c_c = teacher_c.request(
            "POST",
            "/api/v1/teach/contests",
            json={
                "title": "Org C Rejudge Suspend Contest",
                "scoring_mode": "icpc",
                "enrollment_mode": "classes",
                "start_at": f"{t_start.isoformat()}Z",
                "end_at": f"{t_end.isoformat()}Z",
                "class_ids": [fixtures.class_c1_id],
                "problems": [{"problem_id": prob_c["id"], "label": "A", "max_score": 100}],
            },
        )
        assert c_c.status_code == 201, c_c.text
        c_c_id = c_c.json()["id"]
        _set_clock(redis_clients, t_start - dt.timedelta(minutes=5))
        assert teacher_c.request("POST", f"/api/v1/teach/contests/{c_c_id}/publish").status_code == 200
        _set_clock(redis_clients, t_start + dt.timedelta(minutes=5))
        _wait_contest_status(db_engine, c_c_id, {"running"})

        _clear_rate_limit(redis_clients, fixtures.student_c1_id)
        _clear_rate_limit(redis_clients, fixtures.student_c2_id)
        sc1_sub = stu_c1.request(
            "POST",
            f"/api/v1/contests/{c_c_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        sc2_sub = stu_c2.request(
            "POST",
            f"/api/v1/contests/{c_c_id}/problems/A/submissions",
            json={"language": "cpp17", "source_code": CPP_ADD_SOURCE},
        )
        assert sc1_sub.status_code == 202 and sc2_sub.status_code == 202
        sc1_id, sc2_id = sc1_sub.json()["id"], sc2_sub.json()["id"]
        assert _wait_submission_terminal(teacher_c, sc1_id)["verdict"] == "AC"
        assert _wait_submission_terminal(teacher_c, sc2_id)["verdict"] == "AC"

        with Session(db_engine) as db:
            db.execute(
                update(Organization)
                .where(Organization.id == fixtures.org_c_id)
                .values(max_low_inflight=0)
            )
            db.commit()

        rj_c = teacher_c.request("POST", f"/api/v1/teach/contests/{c_c_id}/rejudge", json={})
        assert rj_c.status_code == 202 and rj_c.json()["queued_count"] == 2
        assert redis_clients.cache.llen(contest_rejudge_pending_key(fixtures.org_c_id)) == 2

        susp = super_admin.request(
            "POST",
            f"/api/v1/admin/organizations/{fixtures.org_c_id}/status",
            json={"status": "suspended", "reason": "Rejudge backlog cancel test"},
        )
        assert susp.status_code == 200, susp.text
        assert susp.json()["cancelled_rejudge_jobs"] == 2
        assert redis_clients.cache.llen(contest_rejudge_pending_key(fixtures.org_c_id)) == 0
        assert (
            str(fixtures.org_c_id)
            not in {
                m.decode("utf-8") if isinstance(m, bytes) else str(m)
                for m in redis_clients.cache.smembers(REJUDGE_PENDING_ORGS_KEY)
            }
        )
        with Session(db_engine) as db:
            s_c1_db = db.get(Submission, sc1_id)
            s_c2_db = db.get(Submission, sc2_id)
            assert s_c1_db is not None and s_c1_db.is_terminal is True and s_c1_db.verdict == "AC"
            assert s_c2_db is not None and s_c2_db.is_terminal is True and s_c2_db.verdict == "AC"
