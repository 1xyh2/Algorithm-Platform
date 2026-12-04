from __future__ import annotations

import csv
import datetime as dt
import io
import os
import secrets
import time
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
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
    ProblemTopicTag,
    Submission,
    SubmissionDetail,
    TopicTag,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.profiles.cache import (
    invalidate_profile_analytics_cache,
    profile_analytics_cache_key,
    profile_analytics_cache_version_key,
    read_profile_analytics_cache,
    write_profile_analytics_cache_if_version_matches,
)

pytestmark = pytest.mark.integration

CPP_APLUSB_AC = """#include <iostream>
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


class _SessionClient:
    def __init__(self, cookie_name: str, base_url: str | None = None) -> None:
        self._cookie_name = cookie_name
        self._base_url = (base_url or _api_base_url()).rstrip("/")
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


def _poll_submission_terminal(
    client: _SessionClient,
    submission_id: int,
    *,
    timeout_seconds: float = 35.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/submissions/{submission_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["is_terminal"] and last["status"] == "finished":
            return last
        time.sleep(0.15)
    raise AssertionError(f"Submission {submission_id} did not finish in time: {last}")


def _poll_custom_run_terminal(
    client: _SessionClient,
    job_id: str,
    *,
    timeout_seconds: float = 35.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/custom-runs/{job_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] not in ("queued", "running"):
            return last
        time.sleep(0.15)
    raise AssertionError(f"Custom run {job_id} did not finish in time: {last}")


@pytest.fixture(scope="module")
def profile_env() -> Iterator[dict[str, Any]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    run_seed(engine, settings)

    tag = secrets.token_hex(4)
    password = f"ProfPass#{tag}"
    pw_hash = hash_password(password)

    with Session(engine) as db:
        super_admin = db.execute(
            select(User).where(User.role == "super_admin").order_by(User.id.asc())
        ).scalars().first()
        assert super_admin is not None

        org_a = Organization(
            name=f"Profile Org A {tag}",
            slug=f"prof-a-{tag}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Profile Org B {tag}",
            slug=f"prof-b-{tag}",
            timezone="America/New_York",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def mk_user(org_id: int | None, uname: str, dname: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=uname,
                display_name=dname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
                preferred_language="cpp20",
            )
            db.add(u)
            db.flush()
            return u

        sa_user = mk_user(None, f"prof_sa_{tag}", "Super Profile Admin", "super_admin")
        org_admin_a = mk_user(org_a.id, f"prof_oa_{tag}", "Org Admin A", "org_admin")
        teacher_a1 = mk_user(org_a.id, f"prof_ta1_{tag}", "Teacher A1", "teacher")
        teacher_a2 = mk_user(org_a.id, f"prof_ta2_{tag}", "Teacher A2", "teacher")
        student_a1 = mk_user(org_a.id, f"prof_sa1_{tag}", "Student A1", "student")
        student_a2 = mk_user(org_a.id, f"prof_sa2_{tag}", "Student A2", "student")

        org_admin_b = mk_user(org_b.id, f"prof_ob_{tag}", "Org Admin B", "org_admin")
        teacher_b1 = mk_user(org_b.id, f"prof_tb1_{tag}", "Teacher B1", "teacher")
        student_b1 = mk_user(org_b.id, f"prof_sb1_{tag}", "Student B1", "student")

        class_a1 = Classroom(org_id=org_a.id, name=f"Alpha Class 1 {tag}", status="active")
        class_a2 = Classroom(org_id=org_a.id, name=f"Alpha Class 2 {tag}", status="active")
        class_b1 = Classroom(org_id=org_b.id, name=f"Beta Class 1 {tag}", status="active")
        db.add_all([class_a1, class_a2, class_b1])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=class_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=class_a2.id, teacher_id=teacher_a2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=class_b1.id, teacher_id=teacher_b1.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=class_a1.id, student_id=student_a1.id, org_id=org_a.id),
                ClassStudent(class_id=class_a2.id, student_id=student_a1.id, org_id=org_a.id),
                ClassStudent(class_id=class_a2.id, student_id=student_a2.id, org_id=org_a.id),
                ClassStudent(class_id=class_b1.id, student_id=student_b1.id, org_id=org_b.id),
            ]
        )

        child_tag = db.execute(
            select(TopicTag)
            .where(TopicTag.parent_id.is_not(None))
            .order_by(TopicTag.id.asc())
        ).scalars().first()
        assert child_tag is not None
        root_tag = db.get(TopicTag, child_tag.parent_id)
        assert root_tag is not None

        def mk_problem(
            *,
            visibility: str,
            origin_org_id: int | None,
            creator_id: int,
            title: str,
            difficulty: str,
            tag_ids: list[int] | None = None,
        ) -> Problem:
            p = Problem(
                problem_code=f"__prof_{secrets.token_hex(4)}",
                visibility=visibility,
                status="draft",
                origin_org_id=origin_org_id,
                created_by=creator_id,
                source_platform="local",
                external_id=f"prof_{secrets.token_hex(5)}",
                difficulty=difficulty,
            )
            db.add(p)
            db.flush()
            p.problem_code = f"P{1000 + p.id}"
            db.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=title,
                    description_md="Add two numbers $a + b$.",
                    input_format_md="Two integers.",
                    output_format_md="One integer.",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "2 3\n", "output": "5\n"}],
                )
            )
            for tid in tag_ids or []:
                db.add(ProblemTopicTag(problem_id=p.id, tag_id=tid))
            db.flush()
            spec = build_validated_bundle_from_files(
                [("1.in", b"2 3\n"), ("1.out", b"5\n"), ("2.in", b"10 20\n"), ("2.out", b"30\n")]
            )
            create_test_bundle_for_problem(
                db,
                problem=p,
                uploaded_by=creator_id,
                provenance="manual",
                spec=spec,
                testcases_dir=settings.testcases_dir,
                commit=False,
            )
            p.status = "published"
            return p

        pub_prob = mk_problem(
            visibility="platform_public",
            origin_org_id=None,
            creator_id=sa_user.id,
            title=f"Profile Public A+B {tag}",
            difficulty="easy",
            tag_ids=[child_tag.id],
        )
        arch_prob = mk_problem(
            visibility="org_only",
            origin_org_id=org_a.id,
            creator_id=org_admin_a.id,
            title=f"Profile Archived Target {tag}",
            difficulty="medium",
        )
        priv_prob = mk_problem(
            visibility="org_only",
            origin_org_id=org_a.id,
            creator_id=teacher_a2.id,
            title=f"Top Secret Statement Title {tag}",
            difficulty="hard",
        )
        db.commit()

        fixture_data = {
            "settings": settings,
            "engine": engine,
            "redis": redis_clients,
            "tag": tag,
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "class_a1_id": class_a1.id,
            "class_a2_id": class_a2.id,
            "class_b1_id": class_b1.id,
            "sa": (sa_user.id, sa_user.username),
            "org_admin_a": (org_admin_a.id, org_admin_a.username),
            "teacher_a1": (teacher_a1.id, teacher_a1.username),
            "teacher_a2": (teacher_a2.id, teacher_a2.username),
            "student_a1": (student_a1.id, student_a1.username),
            "student_a2": (student_a2.id, student_a2.username),
            "org_admin_b": (org_admin_b.id, org_admin_b.username),
            "teacher_b1": (teacher_b1.id, teacher_b1.username),
            "student_b1": (student_b1.id, student_b1.username),
            "pub_prob": (pub_prob.id, pub_prob.problem_code),
            "arch_prob": (arch_prob.id, arch_prob.problem_code),
            "priv_prob": (priv_prob.id, priv_prob.problem_code),
            "root_tag": (root_tag.id, root_tag.slug, root_tag.name),
        }

    try:
        yield fixture_data
    finally:
        redis_clients.close()
        engine.dispose()


def test_profile_analytics_rbac_and_tenant_matrix(profile_env: dict[str, Any]) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    pw = profile_env["password"]
    _, stu_a1 = profile_env["student_a1"]
    _, stu_a2 = profile_env["student_a2"]
    _, stu_b1 = profile_env["student_b1"]
    _, t_a1 = profile_env["teacher_a1"]
    _, t_a2 = profile_env["teacher_a2"]
    _, oa_a = profile_env["org_admin_a"]
    _, sa = profile_env["sa"]
    c_a1 = profile_env["class_a1_id"]
    c_a2 = profile_env["class_a2_id"]
    c_b1 = profile_env["class_b1_id"]

    with _SessionClient(cookie_name) as c_stu:
        assert c_stu.login(stu_a1, pw).status_code == 200
        self_resp = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert self_resp.status_code == 200
        body = self_resp.json()
        assert body["is_self"] is True
        assert body["can_manage"] is False
        assert {c["id"] for c in body["classes"]} == {c_a1, c_a2}

        assert c_stu.request("GET", f"/api/v1/profiles/{stu_a2}/analytics").status_code == 403
        assert c_stu.request("GET", f"/api/v1/profiles/{stu_b1}/analytics").status_code == 404
        assert (
            c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_b1}").status_code
            == 404
        )
        assert c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/report.csv").status_code == 403

    with _SessionClient(cookie_name) as c_t1:
        assert c_t1.login(t_a1, pw).status_code == 200
        assert c_t1.request("GET", f"/api/v1/profiles/{t_a1}/analytics").status_code == 200

        view_a1 = c_t1.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert view_a1.status_code == 200
        t1_body = view_a1.json()
        assert t1_body["can_manage"] is True
        assert [c["id"] for c in t1_body["classes"]] == [c_a1]

        assert c_t1.request("GET", f"/api/v1/profiles/{stu_a2}/analytics").status_code == 403
        assert c_t1.request("GET", f"/api/v1/profiles/{t_a2}/analytics").status_code == 403
        assert c_t1.request("GET", f"/api/v1/profiles/{oa_a}/analytics").status_code == 403
        assert c_t1.request("GET", f"/api/v1/profiles/{stu_b1}/analytics").status_code == 404
        assert (
            c_t1.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_a2}").status_code
            == 403
        )
        assert (
            c_t1.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_b1}").status_code
            == 404
        )

    with _SessionClient(cookie_name) as c_oa:
        assert c_oa.login(oa_a, pw).status_code == 200
        oa_view = c_oa.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert oa_view.status_code == 200
        assert oa_view.json()["can_manage"] is True
        assert {c["id"] for c in oa_view.json()["classes"]} == {c_a1, c_a2}
        assert c_oa.request("GET", f"/api/v1/profiles/{stu_a2}/analytics").status_code == 200
        assert c_oa.request("GET", f"/api/v1/profiles/{t_a1}/analytics").status_code == 200
        assert c_oa.request("GET", f"/api/v1/profiles/{stu_b1}/analytics").status_code == 404

    with _SessionClient(cookie_name) as c_sa:
        assert c_sa.login(sa, pw).status_code == 200
        assert c_sa.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").status_code == 200
        assert c_sa.request("GET", f"/api/v1/profiles/{stu_b1}/analytics").status_code == 200
        assert (
            c_sa.request(
                "GET",
                f"/api/v1/profiles/{stu_b1}/analytics",
                headers={"X-Acting-Org-Id": str(profile_env["org_a_id"])},
            ).status_code
            == 404
        )


def test_profile_redis_cache_invalidation_attendance_custom_run_and_ac_submission(
    profile_env: dict[str, Any],
) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    redis_cache = profile_env["redis"].cache
    pw = profile_env["password"]
    stu_a1_id, stu_a1 = profile_env["student_a1"]
    _, t_a1 = profile_env["teacher_a1"]
    c_a1 = profile_env["class_a1_id"]
    _, pub_code = profile_env["pub_prob"]
    root_tag_id, root_tag_slug, _ = profile_env["root_tag"]
    cache_key = profile_analytics_cache_key(stu_a1_id)

    redis_cache.delete(cache_key)

    with (
        _SessionClient(cookie_name) as c_stu,
        _SessionClient(cookie_name) as c_t1,
    ):
        assert c_stu.login(stu_a1, pw).status_code == 200
        assert c_t1.login(t_a1, pw).status_code == 200

        r1 = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert r1.status_code == 200
        assert r1.headers.get("x-profile-cache") == "MISS"
        ttl = redis_cache.ttl(cache_key)
        assert 0 < ttl <= 60

        r2 = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert r2.status_code == 200
        assert r2.headers.get("x-profile-cache") == "HIT"

        sess_resp = c_t1.request(
            "POST",
            f"/api/v1/teach/classes/{c_a1}/attendance-sessions",
            json={"title": "Profile Cache Session", "duration_minutes": 15, "late_grace_minutes": 5},
        )
        assert sess_resp.status_code == 201, sess_resp.text
        sess_data = sess_resp.json()
        assert redis_cache.exists(cache_key) == 0

        r3 = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_a1}")
        assert r3.status_code == 200
        assert r3.headers.get("x-profile-cache") == "MISS"
        assert r3.json()["attendance"]["summary"]["absent"] == 1
        assert r3.json()["attendance"]["summary"]["attendance_rate"] == pytest.approx(0.0)

        assert (
            c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").headers.get(
                "x-profile-cache"
            )
            == "HIT"
        )

        checkin_resp = c_stu.request(
            "POST",
            f"/api/v1/attendance-sessions/{sess_data['id']}/check-in",
            json={"code": sess_data["checkin_code"]},
        )
        assert checkin_resp.status_code == 200
        assert redis_cache.exists(cache_key) == 0

        r4 = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_a1}")
        assert r4.status_code == 200
        assert r4.json()["attendance"]["summary"]["present"] == 1
        assert r4.json()["attendance"]["summary"]["attendance_rate"] == pytest.approx(1.0)

        ovr_resp = c_t1.request(
            "PATCH",
            f"/api/v1/teach/attendance-sessions/{sess_data['id']}/records/{stu_a1_id}",
            json={"status": "excused", "note": "Medical excused"},
        )
        assert ovr_resp.status_code == 200
        assert redis_cache.exists(cache_key) == 0

        daily_resp = c_stu.request("POST", "/api/v1/daily-checkin")
        assert daily_resp.status_code == 200

        r5 = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics?class_id={c_a1}")
        assert r5.status_code == 200
        r5_body = r5.json()
        assert r5_body["attendance"]["summary"]["excused"] == 1
        assert r5_body["attendance"]["summary"]["attendance_rate"] is None
        assert r5_body["practice"]["daily_checkin_badge"]["total_days"] == 1
        assert r5_body["practice"]["daily_checkin_badge"]["current_streak"] == 1

        cr_resp = c_stu.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC, "stdin": "2 3\n"},
        )
        assert cr_resp.status_code == 202, cr_resp.text
        cr_final = _poll_custom_run_terminal(c_stu, cr_resp.json()["job_id"])
        assert cr_final["status"] == "OK"

        redis_cache.delete(cache_key)
        before_sub = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").json()
        assert before_sub["practice"]["total_submissions_365d"] == 0
        assert before_sub["practice"]["heatmap_365d"] == {}
        assert before_sub["recent_submissions"] == []

        sub_resp = c_stu.request(
            "POST",
            f"/api/v1/problems/{pub_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert sub_resp.status_code == 202, sub_resp.text
        sub_id = sub_resp.json()["id"]
        sub_final = _poll_submission_terminal(c_stu, sub_id)
        assert sub_final["verdict"] == "AC"
        assert redis_cache.exists(cache_key) == 0

        after_sub = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert after_sub.status_code == 200
        assert after_sub.headers.get("x-profile-cache") == "MISS"
        after_body = after_sub.json()
        assert after_body["practice"]["distinct_ac_count"] == 1
        assert after_body["practice"]["difficulty_breakdown"]["easy"] == 1
        assert after_body["practice"]["total_submissions_365d"] == 1
        assert sum(after_body["practice"]["heatmap_365d"].values()) == 1
        assert any(
            item["category_id"] == root_tag_id
            and item["slug"] == root_tag_slug
            and item["solved_count"] == 1
            for item in after_body["practice"]["topic_tag_mastery"]
        )
        assert after_body["recent_submissions"][0]["submission_id"] == sub_id
        assert after_body["recent_submissions"][0]["verdict"] == "AC"

        dash_resp = c_stu.request("GET", "/api/v1/home/dashboard")
        assert dash_resp.status_code == 200
        dash = dash_resp.json()
        assert dash["practice_summary"]["distinct_ac_count"] == 1
        assert dash["practice_summary"]["difficulty_breakdown"]["easy"] == 1
        assert dash["recent_submissions"][0]["submission_id"] == sub_id
        assert dash["recent_submissions"][0]["verdict"] == "AC"


def test_archived_counted_private_gated_and_timezone_heatmap(profile_env: dict[str, Any]) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    redis_cache = profile_env["redis"].cache
    engine: Engine = profile_env["engine"]
    pw = profile_env["password"]
    stu_a1_id, stu_a1 = profile_env["student_a1"]
    stu_b1_id, stu_b1 = profile_env["student_b1"]
    _, oa_a = profile_env["org_admin_a"]
    _, t_a1 = profile_env["teacher_a1"]
    _, arch_code = profile_env["arch_prob"]
    priv_id, priv_code = profile_env["priv_prob"]
    pub_id, _ = profile_env["pub_prob"]

    with (
        _SessionClient(cookie_name) as c_stu,
        _SessionClient(cookie_name) as c_oa,
        _SessionClient(cookie_name) as c_t1,
        _SessionClient(cookie_name) as c_stub,
    ):
        assert c_stu.login(stu_a1, pw).status_code == 200
        assert c_oa.login(oa_a, pw).status_code == 200
        assert c_t1.login(t_a1, pw).status_code == 200
        assert c_stub.login(stu_b1, pw).status_code == 200

        before_ac = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").json()[
            "practice"
        ]["distinct_ac_count"]

        time.sleep(2.1)
        s_arch = c_stu.request(
            "POST",
            f"/api/v1/problems/{arch_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert s_arch.status_code == 202, s_arch.text
        assert _poll_submission_terminal(c_stu, s_arch.json()["id"])["verdict"] == "AC"

        time.sleep(2.1)
        s_priv = c_stu.request(
            "POST",
            f"/api/v1/problems/{priv_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert s_priv.status_code == 202, s_priv.text
        priv_sub_id = s_priv.json()["id"]
        assert _poll_submission_terminal(c_stu, priv_sub_id)["verdict"] == "AC"

        assert (
            c_oa.request(
                "PATCH",
                f"/api/v1/problems/{arch_code}",
                json={"status": "archived"},
            ).status_code
            == 200
        )
        assert (
            c_oa.request(
                "PATCH",
                f"/api/v1/problems/{priv_code}",
                json={"visibility": "private"},
            ).status_code
            == 200
        )

        assert c_stu.request("GET", f"/api/v1/problems/{priv_code}").status_code == 404

        prof = c_stu.request("GET", f"/api/v1/profiles/{stu_a1}/analytics")
        assert prof.status_code == 200
        body = prof.json()
        assert body["practice"]["distinct_ac_count"] == before_ac + 2
        assert body["practice"]["difficulty_breakdown"]["medium"] == 1
        assert body["practice"]["difficulty_breakdown"]["hard"] == 1

        priv_row = next(r for r in body["recent_submissions"] if r["submission_id"] == priv_sub_id)
        assert priv_row["can_view_problem_statement"] is False
        assert priv_row["problem_title"] == "Private Problem"
        assert priv_row["can_view_submission_detail"] is True

        t1_prof = c_t1.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").json()
        t1_priv_row = next(
            r for r in t1_prof["recent_submissions"] if r["submission_id"] == priv_sub_id
        )
        assert t1_priv_row["can_view_problem_statement"] is False
        assert t1_priv_row["problem_title"] == "Private Problem"
        assert t1_priv_row["can_view_submission_detail"] is False

        boundary_ts = dt.datetime.now(dt.timezone.utc).replace(
            hour=2, minute=30, second=0, microsecond=0, tzinfo=None
        ) - dt.timedelta(days=2)
        with Session(engine) as db:
            sub_b = Submission(
                org_id=profile_env["org_b_id"],
                user_id=stu_b1_id,
                problem_id=pub_id,
                judge_job_id=f"tz-sub-{secrets.token_hex(8)}",
                context_type="practice",
                language="cpp20",
                bundle_id=f"prob-{pub_id}",
                bundle_version=1,
                status="finished",
                verdict="AC",
                passed_cases=2,
                total_cases=2,
                is_terminal=True,
                created_at=boundary_ts,
                finished_at=boundary_ts,
            )
            db.add(sub_b)
            db.flush()
            db.add(SubmissionDetail(submission_id=sub_b.id, source_code=CPP_APLUSB_AC))
            db.commit()

        redis_cache.delete(profile_analytics_cache_key(stu_b1_id))
        prof_b = c_stub.request("GET", f"/api/v1/profiles/{stu_b1}/analytics").json()
        assert prof_b["org_timezone"] == "America/New_York"
        expected_ny_date = (boundary_ts.date() - dt.timedelta(days=1)).isoformat()
        assert prof_b["practice"]["heatmap_365d"].get(expected_ny_date) == 1


def test_self_profile_edit_and_teacher_csv_report(profile_env: dict[str, Any]) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    redis_cache = profile_env["redis"].cache
    pw = profile_env["password"]
    stu_a1_id, stu_a1 = profile_env["student_a1"]
    _, stu_a2 = profile_env["student_a2"]
    _, t_a1 = profile_env["teacher_a1"]
    _, oa_a = profile_env["org_admin_a"]
    _, t_b1 = profile_env["teacher_b1"]
    cache_key = profile_analytics_cache_key(stu_a1_id)

    with (
        _SessionClient(cookie_name) as c_stu_1,
        _SessionClient(cookie_name) as c_stu_2,
        _SessionClient(cookie_name) as c_oa,
        _SessionClient(cookie_name) as c_t1,
        _SessionClient(cookie_name) as c_tb1,
    ):
        assert c_stu_1.login(stu_a1, pw).status_code == 200
        assert c_stu_2.login(stu_a1, pw).status_code == 200
        assert c_oa.login(oa_a, pw).status_code == 200
        assert c_t1.login(t_a1, pw).status_code == 200
        assert c_tb1.login(t_b1, pw).status_code == 200

        assert (
            c_stu_1.request(
                "PATCH",
                "/api/v1/users/me/profile",
                json={"username": "hijacked_name"},
            ).status_code
            == 422
        )
        assert (
            c_stu_1.request(
                "PATCH",
                "/api/v1/users/me/profile",
                json={"display_name": "Hacked", "bio": "Valid"},
            ).status_code
            == 422
        )
        assert (
            c_stu_1.request(
                "PATCH",
                "/api/v1/users/me/profile",
                json={"avatar_url": "javascript:alert(1)"},
            ).status_code
            == 400
        )
        assert (
            c_stu_1.request(
                "PATCH",
                "/api/v1/users/me/profile",
                json={"bio": "x" * 201},
            ).status_code
            == 400
        )

        assert c_stu_1.request("GET", f"/api/v1/profiles/{stu_a1}/analytics").status_code == 200
        assert redis_cache.exists(cache_key) == 1

        new_pw = f"RotatedProf#{profile_env['tag']}"
        upd = c_stu_1.request(
            "PATCH",
            "/api/v1/users/me/profile",
            json={
                "avatar_url": "https://cdn.example.com/a1.png",
                "preferred_language": "python3",
                "bio": "Preparing for NOIP 2026",
                "current_password": pw,
                "new_password": new_pw,
            },
        )
        assert upd.status_code == 200, upd.text
        upd_body = upd.json()
        assert upd_body["password_changed"] is True
        assert upd_body["revoked_sessions"] >= 2
        assert upd_body["user"]["username"] == stu_a1
        assert upd_body["user"]["display_name"] == "Student A1"
        assert upd_body["user"]["preferred_language"] == "python3"
        assert upd_body["user"]["bio"] == "Preparing for NOIP 2026"
        assert redis_cache.exists(cache_key) == 0

        assert c_stu_2.request("GET", "/api/v1/auth/me").status_code == 401
        assert c_stu_1.request("GET", "/api/v1/auth/me").status_code == 200

        assert (
            c_oa.request(
                "PATCH",
                f"/api/v1/org/users/{stu_a1_id}",
                json={"display_name": '=HYPERLINK("http://evil")'},
            ).status_code
            == 200
        )
        assert redis_cache.exists(cache_key) == 0

        csv_resp = c_t1.request("GET", f"/api/v1/profiles/{stu_a1}/report.csv")
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers.get("content-type", "")
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        cells = [cell for row in rows for cell in row]
        assert "'=HYPERLINK(\"http://evil\")" in cells
        assert stu_a1 in cells

        assert c_t1.request("GET", f"/api/v1/profiles/{stu_a2}/report.csv").status_code == 403
        assert c_tb1.request("GET", f"/api/v1/profiles/{stu_a1}/report.csv").status_code == 404
        assert c_stu_1.request("GET", f"/api/v1/profiles/{stu_a1}/report.csv").status_code == 403


def test_cross_org_public_to_org_only_redacts_title_across_profile_dashboard_csv_and_history(
    profile_env: dict[str, Any],
) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    settings = profile_env["settings"]
    engine: Engine = profile_env["engine"]
    redis_cache = profile_env["redis"].cache
    pw = profile_env["password"]
    tag = profile_env["tag"]
    org_a_id = profile_env["org_a_id"]
    sa_id, sa_uname = profile_env["sa"]
    _, oa_a = profile_env["org_admin_a"]
    _, oa_b = profile_env["org_admin_b"]
    _, t_b1 = profile_env["teacher_b1"]
    stu_b1_id, stu_b1 = profile_env["student_b1"]

    secret_title = f"CrossOrg Secret Olympiad Problem {tag}"

    with Session(engine) as db:
        prob = Problem(
            problem_code=f"__xorg_{secrets.token_hex(4)}",
            visibility="platform_public",
            status="draft",
            origin_org_id=None,
            created_by=sa_id,
            source_platform="local",
            external_id=f"xorg_{secrets.token_hex(5)}",
            difficulty="easy",
        )
        db.add(prob)
        db.flush()
        prob.problem_code = f"P{1000 + prob.id}"
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                title=secret_title,
                description_md="Public then restricted to Org A.",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="",
                samples_json=[{"input": "2 3\n", "output": "5\n"}],
            )
        )
        db.flush()
        spec = build_validated_bundle_from_files(
            [("1.in", b"2 3\n"), ("1.out", b"5\n")]
        )
        create_test_bundle_for_problem(
            db,
            problem=prob,
            uploaded_by=sa_id,
            provenance="manual",
            spec=spec,
            testcases_dir=settings.testcases_dir,
            commit=False,
        )
        prob.status = "published"
        db.commit()
        prob_code = prob.problem_code

    with (
        _SessionClient(cookie_name) as c_sa,
        _SessionClient(cookie_name) as c_oa_a,
        _SessionClient(cookie_name) as c_oa_b,
        _SessionClient(cookie_name) as c_tb1,
        _SessionClient(cookie_name) as c_sb1,
    ):
        assert c_sa.login(sa_uname, pw).status_code == 200
        assert c_oa_a.login(oa_a, pw).status_code == 200
        assert c_oa_b.login(oa_b, pw).status_code == 200
        assert c_tb1.login(t_b1, pw).status_code == 200
        assert c_sb1.login(stu_b1, pw).status_code == 200

        # Link a workspace file and submit an AC solution while the problem is platform_public.
        ws_ensure = c_sb1.request(
            "POST",
            f"/api/v1/workspace/problems/{prob_code}/ensure-file",
            json={"language": "cpp20"},
        )
        assert ws_ensure.status_code in (200, 201), ws_ensure.text

        sub_resp = c_sb1.request(
            "POST",
            f"/api/v1/problems/{prob_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert sub_resp.status_code == 202, sub_resp.text
        sub_id = sub_resp.json()["id"]
        assert _poll_submission_terminal(c_sb1, sub_id)["verdict"] == "AC"

        # Warm the profile analytics cache while the problem is still public.
        warm_prof = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1}/analytics")
        assert warm_prof.status_code == 200
        warm_row = next(
            r for r in warm_prof.json()["recent_submissions"] if r["submission_id"] == sub_id
        )
        assert warm_row["can_view_problem_statement"] is True
        assert warm_row["problem_title"] == secret_title
        assert redis_cache.exists(profile_analytics_cache_key(stu_b1_id)) == 1

        # Phase 1B governance blocks demoting a platform_public problem that holds cross-org
        # references; verify the 409 guard and then simulate an org_only transition in DB to
        # prove defense-in-depth title redaction even on a warm profile cache HIT.
        restrict_resp = c_sa.request(
            "PATCH",
            f"/api/v1/admin/problems/{prob_code}",
            headers={"X-Acting-Org-Id": str(org_a_id)},
            json={"visibility": "org_only"},
        )
        assert restrict_resp.status_code == 409, restrict_resp.text
        assert restrict_resp.json()["code"] == "CROSS_ORG_REFERENCES_EXIST"

        with Session(engine) as db:
            row_to_restrict = db.execute(
                select(Problem).where(Problem.problem_code == prob_code)
            ).scalar_one()
            row_to_restrict.visibility = "org_only"
            row_to_restrict.origin_org_id = org_a_id
            db.commit()

        # Org B student, teacher, and org_admin must see can_view_problem_statement=False and
        # masked title on Profile (even on a warm cache HIT!).
        for viewer_client in (c_sb1, c_tb1, c_oa_b):
            prof_resp = viewer_client.request("GET", f"/api/v1/profiles/{stu_b1}/analytics")
            assert prof_resp.status_code == 200, prof_resp.text
            assert secret_title not in prof_resp.text
            row = next(
                r for r in prof_resp.json()["recent_submissions"] if r["submission_id"] == sub_id
            )
            assert row["can_view_problem_statement"] is False
            assert row["problem_title"] == "Private Problem"

        # Dashboard recent submissions must also mask the title.
        dash_resp = c_sb1.request("GET", "/api/v1/home/dashboard")
        assert dash_resp.status_code == 200, dash_resp.text
        assert secret_title not in dash_resp.text
        dash_row = next(
            r for r in dash_resp.json()["recent_submissions"] if r["submission_id"] == sub_id
        )
        assert dash_row["can_view_problem_statement"] is False
        assert dash_row["problem_title"] == "Private Problem"

        # Single-student CSV export for Org B teacher & org_admin must not leak the real title.
        for manager_client in (c_tb1, c_oa_b):
            csv_resp = manager_client.request("GET", f"/api/v1/profiles/{stu_b1}/report.csv")
            assert csv_resp.status_code == 200, csv_resp.text
            assert secret_title not in csv_resp.text
            assert "Private Problem" in csv_resp.text

        # Problem statement & problem submission list must return 404 to all Org B roles.
        for viewer_client in (c_sb1, c_tb1, c_oa_b):
            p_resp = viewer_client.request("GET", f"/api/v1/problems/{prob_code}")
            assert p_resp.status_code == 404
            assert secret_title not in p_resp.text
            hist_resp = viewer_client.request("GET", f"/api/v1/problems/{prob_code}/submissions")
            assert hist_resp.status_code == 404
            assert secret_title not in hist_resp.text

        # Org B student's own submission detail & workspace tree must not leak the real title.
        detail_resp = c_sb1.request("GET", f"/api/v1/submissions/{sub_id}")
        assert detail_resp.status_code == 200
        assert secret_title not in detail_resp.text

        tree_resp = c_sb1.request("GET", "/api/v1/workspace/tree")
        assert tree_resp.status_code == 200
        assert secret_title not in tree_resp.text

        # Org A org_admin can still view the real title on Org A's org_only problem.
        oa_a_prob = c_oa_a.request("GET", f"/api/v1/problems/{prob_code}")
        assert oa_a_prob.status_code == 200
        assert secret_title in oa_a_prob.text


def test_profile_cache_race_and_superadmin_org_admin_invalidation(
    profile_env: dict[str, Any],
) -> None:
    cookie_name = profile_env["settings"].session_cookie_name
    redis_cache = profile_env["redis"].cache
    pw = profile_env["password"]
    tag = profile_env["tag"]
    org_b_id = profile_env["org_b_id"]
    _, sa_uname = profile_env["sa"]
    oa_b_id, oa_b_uname = profile_env["org_admin_b"]
    stu_b1_id, stu_b1_uname = profile_env["student_b1"]

    with (
        _SessionClient(cookie_name) as c_sa,
        _SessionClient(cookie_name) as c_oa_b,
        _SessionClient(cookie_name) as c_sb1,
    ):
        assert c_sa.login(sa_uname, pw).status_code == 200
        assert c_oa_b.login(oa_b_uname, pw).status_code == 200
        assert c_sb1.login(stu_b1_uname, pw).status_code == 200

        # 1. Real Redis + live API race test: slow cache-miss reader captures epoch BEFORE a
        #    concurrent mutation commits & invalidates, then tries to populate stale data.
        stu_cache_key = profile_analytics_cache_key(stu_b1_id)
        stu_ver_key = profile_analytics_cache_version_key(stu_b1_id)
        redis_cache.delete(stu_cache_key)

        ver_before, raw_before = read_profile_analytics_cache(redis_cache, stu_b1_id)
        assert ver_before is not None
        assert raw_before is None

        # Concurrent mutation commits and invalidates via live API (real Lua INCR + DEL).
        updated_stu_name = f"Fresh Student B1 {tag}"
        mut_resp = c_oa_b.request(
            "PATCH",
            f"/api/v1/org/users/{stu_b1_id}",
            json={"display_name": updated_stu_name},
        )
        assert mut_resp.status_code == 200, mut_resp.text
        ver_after = redis_cache.get(stu_ver_key)
        assert ver_after is not None and str(ver_after) != ver_before

        # Slow reader finishes and tries to write its stale pre-mutation snapshot.
        wrote_stale = write_profile_analytics_cache_if_version_matches(
            redis_cache,
            stu_b1_id,
            expected_version=ver_before,
            payload='{"schema_version":1,"user_id":' + str(stu_b1_id) + ',"display_name":"STALE"}',
        )
        assert wrote_stale is False
        assert redis_cache.get(stu_cache_key) is None

        # Immediately subsequent request misses and returns fresh DB data (not STALE!).
        fresh_resp = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1_uname}/analytics")
        assert fresh_resp.status_code == 200
        assert fresh_resp.headers.get("x-profile-cache") == "MISS"
        assert fresh_resp.json()["display_name"] == updated_stu_name

        hit_resp = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1_uname}/analytics")
        assert hit_resp.status_code == 200
        assert hit_resp.headers.get("x-profile-cache") == "HIT"
        assert hit_resp.json()["display_name"] == updated_stu_name

        # 2. Superadmin updating an org admin's profile immediately invalidates profile cache.
        redis_cache.delete(profile_analytics_cache_key(oa_b_id))
        oa_miss = c_sa.request("GET", f"/api/v1/profiles/{oa_b_uname}/analytics")
        assert oa_miss.status_code == 200
        assert oa_miss.headers.get("x-profile-cache") == "MISS"

        oa_hit = c_sa.request("GET", f"/api/v1/profiles/{oa_b_uname}/analytics")
        assert oa_hit.status_code == 200
        assert oa_hit.headers.get("x-profile-cache") == "HIT"

        new_oa_name = f"Super Updated OrgAdmin B {tag}"
        sa_patch = c_sa.request(
            "PATCH",
            f"/api/v1/admin/org-admins/{oa_b_id}",
            json={"display_name": new_oa_name, "preferred_language": "python3"},
        )
        assert sa_patch.status_code == 200, sa_patch.text

        oa_after = c_sa.request("GET", f"/api/v1/profiles/{oa_b_uname}/analytics")
        assert oa_after.status_code == 200
        assert oa_after.headers.get("x-profile-cache") == "MISS"
        assert oa_after.json()["display_name"] == new_oa_name
        assert oa_after.json()["preferred_language"] == "python3"

        # 3. Superadmin updating organization name immediately invalidates member caches.
        assert (
            c_sa.request("GET", f"/api/v1/profiles/{oa_b_uname}/analytics").headers.get(
                "x-profile-cache"
            )
            == "HIT"
        )
        new_org_name = f"Profile Org B Renamed {tag}"
        org_patch = c_sa.request(
            "PATCH",
            f"/api/v1/admin/organizations/{org_b_id}",
            json={"name": new_org_name},
        )
        assert org_patch.status_code == 200, org_patch.text

        oa_after_org = c_sa.request("GET", f"/api/v1/profiles/{oa_b_uname}/analytics")
        assert oa_after_org.status_code == 200
        assert oa_after_org.headers.get("x-profile-cache") == "MISS"
        assert oa_after_org.json()["org_name"] == new_org_name

        # 4. Real-Redis version key eviction and expiry+invalidation must reject stale writes.
        redis_cache.delete(stu_cache_key)
        ver_evict, _ = read_profile_analytics_cache(redis_cache, stu_b1_id)
        assert ver_evict is not None
        redis_cache.delete(stu_ver_key)
        assert (
            write_profile_analytics_cache_if_version_matches(
                redis_cache,
                stu_b1_id,
                expected_version=ver_evict,
                payload='{"stale":"evicted"}',
            )
            is False
        )
        assert redis_cache.get(stu_cache_key) is None

        ver_exp, _ = read_profile_analytics_cache(redis_cache, stu_b1_id)
        assert ver_exp is not None
        redis_cache.delete(stu_ver_key)
        invalidate_profile_analytics_cache(redis_cache, stu_b1_id)
        assert (
            write_profile_analytics_cache_if_version_matches(
                redis_cache,
                stu_b1_id,
                expected_version=ver_exp,
                payload='{"stale":"expired"}',
            )
            is False
        )
        assert redis_cache.get(stu_cache_key) is None

        # 5. Renaming a class must also invalidate profile cache for former students
        #    who still have historical attendance records in that class.
        _, t_b1_uname = profile_env["teacher_b1"]
        t_b1_id = profile_env["teacher_b1"][0]
        with _SessionClient(cookie_name) as c_tb1:
            assert c_tb1.login(t_b1_uname, pw).status_code == 200
            old_cls_name = f"Former Att Class {tag}"
            renamed_cls_name = f"Former Att Class Renamed {tag}"
            cls_resp = c_oa_b.request("POST", "/api/v1/org/classes", json={"name": old_cls_name})
            assert cls_resp.status_code == 201, cls_resp.text
            temp_cls_id = int(cls_resp.json()["id"])
            assert (
                c_oa_b.request(
                    "POST",
                    f"/api/v1/org/classes/{temp_cls_id}/teachers",
                    json={"teacher_id": t_b1_id, "is_lead": True},
                ).status_code
                == 200
            )
            assert (
                c_oa_b.request(
                    "POST",
                    f"/api/v1/org/classes/{temp_cls_id}/students",
                    json={"student_id": stu_b1_id},
                ).status_code
                == 200
            )
            sess_resp = c_tb1.request(
                "POST",
                f"/api/v1/teach/classes/{temp_cls_id}/attendance-sessions",
                json={"title": f"Former Checkin {tag}", "duration_minutes": 10},
            )
            assert sess_resp.status_code == 201, sess_resp.text
            sess_body = sess_resp.json()
            assert (
                c_sb1.request(
                    "POST",
                    f"/api/v1/attendance-sessions/{sess_body['id']}/check-in",
                    json={"code": sess_body["checkin_code"]},
                ).status_code
                == 200
            )
            # Remove student from the class; historical attendance record stays.
            assert (
                c_oa_b.request(
                    "DELETE",
                    f"/api/v1/org/classes/{temp_cls_id}/students/{stu_b1_id}",
                ).status_code
                == 200
            )

            # Warm student profile cache and verify HIT shows old class name.
            p_miss = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1_uname}/analytics")
            assert p_miss.status_code == 200
            assert p_miss.headers.get("x-profile-cache") == "MISS"
            p_hit = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1_uname}/analytics")
            assert p_hit.status_code == 200
            assert p_hit.headers.get("x-profile-cache") == "HIT"
            assert any(
                rec["class_name"] == old_cls_name
                for rec in p_hit.json()["attendance"]["calendar"]
            )
            assert any(
                rec["class_name"] == old_cls_name
                for rec in p_hit.json()["attendance"]["by_class"]
            )

            # Rename the class; former student's cache must be invalidated immediately.
            ren_resp = c_oa_b.request(
                "PATCH",
                f"/api/v1/org/classes/{temp_cls_id}",
                json={"name": renamed_cls_name},
            )
            assert ren_resp.status_code == 200, ren_resp.text
            p_after = c_sb1.request("GET", f"/api/v1/profiles/{stu_b1_uname}/analytics")
            assert p_after.status_code == 200
            assert p_after.headers.get("x-profile-cache") == "MISS"
            assert any(
                rec["class_name"] == renamed_cls_name
                for rec in p_after.json()["attendance"]["calendar"]
            )
            assert any(
                rec["class_name"] == renamed_cls_name
                for rec in p_after.json()["attendance"]["by_class"]
            )
            assert not any(
                rec["class_name"] == old_cls_name
                for rec in p_after.json()["attendance"]["calendar"]
            )
