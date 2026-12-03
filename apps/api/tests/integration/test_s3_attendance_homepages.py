from __future__ import annotations

import csv
import datetime as dt
import io
import os
import secrets
import threading
from collections.abc import Iterator
from http.cookies import SimpleCookie

import httpx
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Organization,
    Problem,
    ProblemStatement,
    TestBundle,
    User,
    UserDailyCheckin,
)
from app.modules.attendance.service import get_daily_checkin_status, perform_daily_checkin
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=15.0, follow_redirects=False)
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
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(
            method,
            f"{_api_base_url()}{path}",
            json=json,
            headers=req_headers,
        )
        self._sync_cookie(response)
        return response

    def get(self, path: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("GET", path, headers=headers)

    def post(
        self,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("POST", path, json=json, headers=headers)

    def patch(
        self,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        return self.request("PATCH", path, json=json, headers=headers)

    def delete(self, path: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request("DELETE", path, headers=headers)

    def login(self, username: str, password: str) -> httpx.Response:
        resp = self.post("/api/v1/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, f"login failed for {username}: {resp.text}"
        return resp


@pytest.fixture(scope="module")
def integration_settings() -> Settings:
    return Settings()


@pytest.fixture(scope="module")
def db_engine(integration_settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(integration_settings)
    run_seed(engine, integration_settings)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def redis_clients(integration_settings: Settings) -> Iterator[RedisClients]:
    clients = create_redis_clients(integration_settings)
    yield clients
    clients.close()


@pytest.fixture
def seeded_attendance_world(db_engine: Engine, integration_settings: Settings) -> dict[str, object]:
    suffix = secrets.token_hex(4)
    password = f"AttPass#{suffix}9"
    pw_hash = hash_password(password)

    with Session(db_engine) as session:
        org_a = Organization(
            name=f"Shanghai OI {suffix}",
            slug=f"shanghai-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"NewYork Algo {suffix}",
            slug=f"newyork-{suffix}",
            timezone="America/New_York",
            status="active",
        )
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(
            org_id: int,
            prefix: str,
            display_name: str,
            role: str,
            status: str = "active",
        ) -> User:
            u = User(
                org_id=org_id,
                username=f"{prefix}_{suffix}",
                display_name=display_name,
                password_hash=pw_hash,
                role=role,
                status=status,
                must_change_password=False,
            )
            session.add(u)
            session.flush()
            return u

        admin_a = mk_user(org_a.id, "att_org_admin_a", "OrgAdmin Alpha", "org_admin")
        teacher_a1 = mk_user(org_a.id, "att_teacher_a1", "Teacher Alpha One", "teacher")
        teacher_a2 = mk_user(org_a.id, "att_teacher_a2", "Teacher Alpha Two", "teacher")
        student_a1 = mk_user(org_a.id, "att_student_a1", "Alice Present", "student")
        student_a2 = mk_user(org_a.id, "att_student_a2", "=SUM(1,2) Bob Late", "student")
        student_a3 = mk_user(org_a.id, "att_student_a3", "Charlie Excused", "student")
        student_a_late_join = mk_user(org_a.id, "att_student_a_join", "Dana LateJoin", "student")
        student_a_disabled = mk_user(
            org_a.id,
            "att_student_a_dis",
            "Disabled Student",
            "student",
            status="disabled",
        )

        teacher_b = mk_user(org_b.id, "att_teacher_b", "Teacher Beta", "teacher")
        student_b = mk_user(org_b.id, "att_student_b", "Beta Student NY", "student")

        cls_a1 = Classroom(org_id=org_a.id, name=f"Alpha Core {suffix}", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name=f"Alpha Other {suffix}", status="active")
        cls_b1 = Classroom(org_id=org_b.id, name=f"Beta NY {suffix}", status="active")
        session.add_all([cls_a1, cls_a2, cls_b1])
        session.flush()

        session.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=teacher_a2.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_b1.id, teacher_id=teacher_b.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=student_a1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=student_a2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=student_a3.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=student_a_disabled.id, org_id=org_a.id),
                ClassStudent(class_id=cls_b1.id, student_id=student_b.id, org_id=org_b.id),
            ]
        )

        super_admin = session.execute(
            select(User).where(User.role == "super_admin")
        ).scalars().first()
        assert super_admin is not None

        draft_prob = Problem(
            problem_code=f"__att_draft_{suffix}",
            visibility="org_only",
            status="draft",
            origin_org_id=org_a.id,
            created_by=teacher_a1.id,
            difficulty="medium",
        )
        session.add(draft_prob)
        session.flush()
        draft_prob.problem_code = f"P{1000 + draft_prob.id}"
        session.add(
            ProblemStatement(
                problem_id=draft_prob.id,
                lang="zh",
                title=f"草稿题 {suffix}",
                description_md="Draft problem awaiting test data.",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )

        pub_prob = Problem(
            problem_code=f"__att_pub_{suffix}",
            visibility="platform_public",
            status="draft",
            origin_org_id=None,
            created_by=super_admin.id,
            difficulty="easy",
        )
        session.add(pub_prob)
        session.flush()
        pub_prob.problem_code = f"P{1000 + pub_prob.id}"
        session.add(
            ProblemStatement(
                problem_id=pub_prob.id,
                lang="en",
                title=f"Public Warmup {suffix}",
                description_md="Published warmup problem.",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )
        bundle = TestBundle(
            problem_id=pub_prob.id,
            bundle_id=f"att-pub-{suffix}",
            version=1,
            checker_type="standard",
            testcase_count=2,
            total_size_bytes=128,
            manifest_sha256="a" * 64,
            storage_path=f"att-pub-{suffix}/1",
            uploaded_by=super_admin.id,
        )
        session.add(bundle)
        session.flush()
        pub_prob.active_test_bundle_id = bundle.id
        pub_prob.status = "published"

        beta_secret = Problem(
            problem_code=f"__att_beta_{suffix}",
            visibility="org_only",
            status="draft",
            origin_org_id=org_b.id,
            created_by=teacher_b.id,
            difficulty="hard",
        )
        session.add(beta_secret)
        session.flush()
        beta_secret.problem_code = f"P{1000 + beta_secret.id}"
        session.add(
            ProblemStatement(
                problem_id=beta_secret.id,
                lang="en",
                title=f"Beta Private Problem {suffix}",
                description_md="Only org B.",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )
        beta_bundle = TestBundle(
            problem_id=beta_secret.id,
            bundle_id=f"att-beta-{suffix}",
            version=1,
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=64,
            manifest_sha256="b" * 64,
            storage_path=f"att-beta-{suffix}/1",
            uploaded_by=teacher_b.id,
        )
        session.add(beta_bundle)
        session.flush()
        beta_secret.active_test_bundle_id = beta_bundle.id
        beta_secret.status = "published"

        session.commit()

        return {
            "suffix": suffix,
            "password": password,
            "super_admin_username": integration_settings.bootstrap_super_admin_username,
            "super_admin_password": (
                integration_settings.bootstrap_super_admin_password.get_secret_value()
                if integration_settings.bootstrap_super_admin_password
                else ""
            ),
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "admin_a": admin_a.username,
            "teacher_a1": teacher_a1.username,
            "teacher_a2": teacher_a2.username,
            "student_a1": student_a1.username,
            "student_a1_id": student_a1.id,
            "student_a2": student_a2.username,
            "student_a2_id": student_a2.id,
            "student_a3": student_a3.username,
            "student_a3_id": student_a3.id,
            "student_a_join": student_a_late_join.username,
            "student_a_join_id": student_a_late_join.id,
            "student_a_dis_id": student_a_disabled.id,
            "teacher_b": teacher_b.username,
            "student_b": student_b.username,
            "student_b_id": student_b.id,
            "cls_a1_id": cls_a1.id,
            "cls_a2_id": cls_a2.id,
            "cls_b1_id": cls_b1.id,
            "draft_problem_code": draft_prob.problem_code,
            "pub_problem_code": pub_prob.problem_code,
            "beta_problem_code": beta_secret.problem_code,
        }


def test_daily_checkin_timezone_rollover_idempotency_streak_and_fortune(
    db_engine: Engine,
    integration_settings: Settings,
    seeded_attendance_world: dict[str, object],
) -> None:
    cookie_name = integration_settings.session_cookie_name
    password = str(seeded_attendance_world["password"])
    salt = integration_settings.fortune_secret_salt.get_secret_value()

    inspector = inspect(db_engine)
    daily_cols = {col["name"] for col in inspector.get_columns("user_daily_checkins")}
    assert daily_cols == {"user_id", "checkin_date", "created_at"}
    assert "id" not in daily_cols
    assert inspector.get_pk_constraint("user_daily_checkins")["constrained_columns"] == [
        "user_id",
        "checkin_date",
    ]

    with _SessionClient(cookie_name) as client:
        client.login(str(seeded_attendance_world["student_a1"]), password)
        before = client.get("/api/v1/daily-checkin/today")
        assert before.status_code == 200
        b_data = before.json()
        assert b_data["checked_in"] is False
        assert b_data["timezone"] == "Asia/Shanghai"
        assert b_data["streak"] == 0
        assert b_data["fortune"] is None

        first = client.post("/api/v1/daily-checkin")
        assert first.status_code == 200
        f1 = first.json()
        assert f1["checked_in"] is True
        assert f1["already_checked_in"] is False
        assert f1["streak"] == 1
        assert f1["total_checkins"] == 1
        assert f1["fortune"]["level"] in {"大吉", "中吉", "小吉", "平", "小凶", "大凶"}
        assert len(f1["fortune"]["good"]) == 2
        assert len(f1["fortune"]["bad"]) == 2

        second = client.post("/api/v1/daily-checkin")
        assert second.status_code == 200
        f2 = second.json()
        assert f2["already_checked_in"] is True
        assert f2["streak"] == 1
        assert f2["total_checkins"] == 1
        assert f2["fortune"] == f1["fortune"]

    rollover_utc = dt.datetime(2026, 12, 3, 16, 30, 0)
    with Session(db_engine) as db:
        stu_a = db.get(User, int(seeded_attendance_world["student_a3_id"]))
        stu_b = db.get(User, int(seeded_attendance_world["student_b_id"]))
        assert stu_a is not None and stu_b is not None

        def mk_ctx(u: User) -> AuthContext:
            return AuthContext(
                actor_user=ActorUser(
                    id=u.id,
                    org_id=u.org_id,
                    org_name=None,
                    username=u.username,
                    display_name=u.display_name,
                    role=Role(u.role),
                    status=UserStatus(u.status),
                    must_change_password=False,
                    avatar_url=None,
                    preferred_language=u.preferred_language,
                    bio=None,
                ),
                effective_org_id=u.org_id,
                is_acting_org=False,
                session_id="test-session",
            )

        ctx_a = mk_ctx(stu_a)
        ctx_b = mk_ctx(stu_b)

        db.add_all(
            [
                UserDailyCheckin(user_id=stu_a.id, checkin_date=dt.date(2026, 12, 2)),
                UserDailyCheckin(user_id=stu_a.id, checkin_date=dt.date(2026, 12, 3)),
                UserDailyCheckin(user_id=stu_b.id, checkin_date=dt.date(2026, 12, 1)),
            ]
        )
        db.commit()

        before_b = get_daily_checkin_status(
            db, ctx=ctx_b, fortune_secret_salt=salt, now_utc=rollover_utc
        )
        assert before_b.checkin_date == dt.date(2026, 12, 3)
        assert before_b.timezone == "America/New_York"
        assert before_b.streak == 0
        assert before_b.checked_in is False

        res_a = perform_daily_checkin(
            db, ctx=ctx_a, fortune_secret_salt=salt, now_utc=rollover_utc
        )
        res_b = perform_daily_checkin(
            db, ctx=ctx_b, fortune_secret_salt=salt, now_utc=rollover_utc
        )
        assert res_a.checkin_date == dt.date(2026, 12, 4)
        assert res_a.streak == 3
        assert res_b.checkin_date == dt.date(2026, 12, 3)
        assert res_b.streak == 1

        saved_dates_a = set(
            db.execute(
                select(UserDailyCheckin.checkin_date).where(UserDailyCheckin.user_id == stu_a.id)
            )
            .scalars()
            .all()
        )
        assert dt.date(2026, 12, 4) in saved_dates_a


def test_attendance_session_snapshot_checkin_overrides_audit_rate_csv_and_isolation(
    db_engine: Engine,
    redis_clients: RedisClients,
    integration_settings: Settings,
    seeded_attendance_world: dict[str, object],
) -> None:
    cookie_name = integration_settings.session_cookie_name
    password = str(seeded_attendance_world["password"])
    cls_a1_id = int(seeded_attendance_world["cls_a1_id"])
    cls_a2_id = int(seeded_attendance_world["cls_a2_id"])
    cls_b1_id = int(seeded_attendance_world["cls_b1_id"])
    stu_a1_id = int(seeded_attendance_world["student_a1_id"])
    stu_a2_id = int(seeded_attendance_world["student_a2_id"])
    stu_a3_id = int(seeded_attendance_world["student_a3_id"])
    stu_join_id = int(seeded_attendance_world["student_a_join_id"])
    stu_dis_id = int(seeded_attendance_world["student_a_dis_id"])
    org_a_id = int(seeded_attendance_world["org_a_id"])

    redis_clients.cache.set(f"profile:analytics:{stu_a1_id}", "cached-placeholder", ex=60)
    redis_clients.cache.set(f"profile:analytics:{stu_a3_id}", "cached-placeholder", ex=60)

    with (
        _SessionClient(cookie_name) as teacher_a1,
        _SessionClient(cookie_name) as teacher_a2,
        _SessionClient(cookie_name) as teacher_b,
        _SessionClient(cookie_name) as org_admin_a,
        _SessionClient(cookie_name) as super_admin,
        _SessionClient(cookie_name) as stu_a1,
        _SessionClient(cookie_name) as stu_a2,
        _SessionClient(cookie_name) as stu_join,
        _SessionClient(cookie_name) as stu_b,
    ):
        teacher_a1.login(str(seeded_attendance_world["teacher_a1"]), password)
        teacher_a2.login(str(seeded_attendance_world["teacher_a2"]), password)
        teacher_b.login(str(seeded_attendance_world["teacher_b"]), password)
        org_admin_a.login(str(seeded_attendance_world["admin_a"]), password)
        super_admin.login(
            str(seeded_attendance_world["super_admin_username"]),
            str(seeded_attendance_world["super_admin_password"]),
        )
        stu_a1.login(str(seeded_attendance_world["student_a1"]), password)
        stu_a2.login(str(seeded_attendance_world["student_a2"]), password)
        stu_join.login(str(seeded_attendance_world["student_a_join"]), password)
        stu_b.login(str(seeded_attendance_world["student_b"]), password)

        created = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
            json={"title": "Lecture 1", "duration_minutes": 10, "late_grace_minutes": 5},
        )
        assert created.status_code == 201, created.text
        sess1 = created.json()
        sess1_id = int(sess1["id"])
        code1 = str(sess1["checkin_code"])
        assert len(code1) == 6 and code1.isdigit()
        assert sess1["live_session_id"] is None
        snap_ids = {rec["student_id"] for rec in sess1["records"]}
        assert snap_ids == {stu_a1_id, stu_a2_id, stu_a3_id}
        assert stu_dis_id not in snap_ids
        assert all(rec["status"] == "absent" for rec in sess1["records"])

        enroll_resp = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/students/enroll",
            json={"student_id": stu_join_id},
        )
        assert enroll_resp.status_code == 200
        remove_resp = teacher_a1.delete(
            f"/api/v1/teach/classes/{cls_a1_id}/students/{stu_a3_id}"
        )
        assert remove_resp.status_code == 200

        detail_after_roster = teacher_a1.get(f"/api/v1/teach/attendance-sessions/{sess1_id}")
        assert detail_after_roster.status_code == 200
        assert {r["student_id"] for r in detail_after_roster.json()["records"]} == {
            stu_a1_id,
            stu_a2_id,
            stu_a3_id,
        }

        active_list = stu_a1.get("/api/v1/attendance-sessions/active")
        assert active_list.status_code == 200
        active_items = [x for x in active_list.json() if x["session_id"] == sess1_id]
        assert len(active_items) == 1
        assert "checkin_code" not in active_items[0]

        late_join_ci = stu_join.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code1},
        )
        assert late_join_ci.status_code == 403

        wrong_ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": "000000" if code1 != "000000" else "999999"},
        )
        assert wrong_ci.status_code == 400
        assert wrong_ci.json()["code"] == "INVALID_CHECKIN_CODE"

        for bad_unicode_code in ("１２３４５６", "١٢٣٤٥٦", "12ab56"):
            bad_ci = stu_a1.post(
                f"/api/v1/attendance-sessions/{sess1_id}/check-in",
                json={"code": bad_unicode_code},
            )
            assert bad_ci.status_code in (400, 422), (
                f"expected 400/422 for {bad_unicode_code!r}, got {bad_ci.status_code}: {bad_ci.text}"
            )

        refreshed = teacher_a1.post(f"/api/v1/teach/attendance-sessions/{sess1_id}/refresh-code")
        assert refreshed.status_code == 200
        code2 = str(refreshed.json()["checkin_code"])
        assert len(code2) == 6 and code2.isdigit() and code2 != code1

        old_code_ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code1},
        )
        assert old_code_ci.status_code == 400

        on_time_ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code2},
        )
        assert on_time_ci.status_code == 200
        assert on_time_ci.json()["status"] == "present"
        assert on_time_ci.json()["already_checked_in"] is False
        first_checked_in_at = on_time_ci.json()["checked_in_at"]
        assert redis_clients.cache.get(f"profile:analytics:{stu_a1_id}") is None

        with Session(db_engine) as db:
            db_sess = db.get(AttendanceSession, sess1_id)
            assert db_sess is not None
            now_naive = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            db_sess.closes_at = now_naive - dt.timedelta(minutes=2)
            db_sess.late_until = now_naive + dt.timedelta(minutes=5)
            db.commit()

        repeat_ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code2},
        )
        assert repeat_ci.status_code == 200
        assert repeat_ci.json()["status"] == "present"
        assert repeat_ci.json()["already_checked_in"] is True
        assert repeat_ci.json()["checked_in_at"] == first_checked_in_at

        late_ci = stu_a2.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code2},
        )
        assert late_ci.status_code == 200
        assert late_ci.json()["status"] == "late"

        with Session(db_engine) as db:
            db_sess = db.get(AttendanceSession, sess1_id)
            assert db_sess is not None
            now_naive = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            db_sess.closes_at = now_naive - dt.timedelta(minutes=10)
            db_sess.late_until = now_naive - dt.timedelta(minutes=2)
            db.commit()

        expired_ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess1_id}/check-in",
            json={"code": code2},
        )
        assert expired_ci.status_code == 409
        assert expired_ci.json()["code"] == "SESSION_EXPIRED"

        extended = teacher_a1.post(
            f"/api/v1/teach/attendance-sessions/{sess1_id}/extend",
            json={"extend_minutes": 10},
        )
        assert extended.status_code == 200
        assert extended.json()["is_active_window"] is True

        override_resp = teacher_a1.patch(
            f"/api/v1/teach/attendance-sessions/{sess1_id}/records/{stu_a3_id}",
            json={"status": "excused", "note": "Medical leave approved"},
        )
        assert override_resp.status_code == 200
        ov_data = override_resp.json()
        assert ov_data["record"]["status"] == "excused"
        assert ov_data["record"]["note"] == "Medical leave approved"
        assert ov_data["audit_log_id"] > 0
        assert redis_clients.cache.get(f"profile:analytics:{stu_a3_id}") is None

        logs_resp = teacher_a1.get(f"/api/v1/teach/attendance-sessions/{sess1_id}/audit-logs")
        assert logs_resp.status_code == 200
        logs = logs_resp.json()
        assert len(logs) == 1
        assert logs[0]["from_status"] == "absent"
        assert logs[0]["to_status"] == "excused"
        assert logs[0]["note"] == "Medical leave approved"
        assert logs[0]["actor_username"] == seeded_attendance_world["teacher_a1"]

        closed_resp = teacher_a1.post(f"/api/v1/teach/attendance-sessions/{sess1_id}/close")
        assert closed_resp.status_code == 200
        assert closed_resp.json()["status"] == "closed"
        assert closed_resp.json()["closed_at"] is not None

        assert (
            stu_a1.post(
                f"/api/v1/attendance-sessions/{sess1_id}/check-in",
                json={"code": code2},
            ).status_code
            == 409
        )
        assert (
            teacher_a1.post(
                f"/api/v1/teach/attendance-sessions/{sess1_id}/extend",
                json={"extend_minutes": 5},
            ).status_code
            == 409
        )
        assert (
            teacher_a1.post(
                f"/api/v1/teach/attendance-sessions/{sess1_id}/refresh-code"
            ).status_code
            == 409
        )

        sess2_resp = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
            json={"title": "Lecture 2", "duration_minutes": 10, "late_grace_minutes": 0},
        )
        assert sess2_resp.status_code == 201
        sess2 = sess2_resp.json()
        sess2_id = int(sess2["id"])
        assert {r["student_id"] for r in sess2["records"]} == {stu_a1_id, stu_a2_id, stu_join_id}
        assert (
            stu_a1.post(
                f"/api/v1/attendance-sessions/{sess2_id}/check-in",
                json={"code": sess2["checkin_code"]},
            ).status_code
            == 200
        )
        assert teacher_a1.post(f"/api/v1/teach/attendance-sessions/{sess2_id}/close").status_code == 200

        summary_resp = teacher_a1.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/summary")
        assert summary_resp.status_code == 200
        summary = summary_resp.json()
        assert summary["timezone"] == "Asia/Shanghai"
        by_sid = {item["student_id"]: item for item in summary["students"]}
        assert by_sid[stu_a1_id]["attendance_rate"] == pytest.approx(1.0)
        assert by_sid[stu_a2_id]["attendance_rate"] == pytest.approx(0.5)
        assert by_sid[stu_a3_id]["attendance_rate"] is None
        assert by_sid[stu_a3_id]["excused"] == 1
        assert by_sid[stu_a3_id]["is_currently_enrolled"] is False
        assert by_sid[stu_join_id]["attendance_rate"] == pytest.approx(0.0)

        csv_resp = teacher_a1.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/export")
        assert csv_resp.status_code == 200
        assert csv_resp.headers["content-type"].startswith("text/csv")
        assert "attachment" in csv_resp.headers["content-disposition"]
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        assert rows[0][:9] == [
            "student_id",
            "username",
            "display_name",
            "present",
            "late",
            "excused",
            "absent",
            "total_sessions",
            "attendance_rate",
        ]
        row_by_user = {row[1]: row for row in rows[1:]}
        assert row_by_user[str(seeded_attendance_world["student_a2"])][2] == "'=SUM(1,2) Bob Late"
        assert row_by_user[str(seeded_attendance_world["student_a3"])][8] == "—"
        assert row_by_user[str(seeded_attendance_world["student_a3"])][9:] == ["excused", "—"]
        assert row_by_user[str(seeded_attendance_world["student_a1"])][8] == "100.0%"

        assert teacher_b.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions").status_code == 404
        assert (
            teacher_b.post(
                f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
                json={"duration_minutes": 10},
            ).status_code
            == 404
        )
        assert teacher_b.get(f"/api/v1/teach/attendance-sessions/{sess1_id}").status_code == 404
        assert teacher_b.post(f"/api/v1/teach/attendance-sessions/{sess1_id}/close").status_code == 404
        assert (
            teacher_b.post(
                f"/api/v1/teach/attendance-sessions/{sess1_id}/extend",
                json={"extend_minutes": 5},
            ).status_code
            == 404
        )
        assert (
            teacher_b.post(f"/api/v1/teach/attendance-sessions/{sess1_id}/refresh-code").status_code
            == 404
        )
        assert (
            teacher_b.patch(
                f"/api/v1/teach/attendance-sessions/{sess1_id}/records/{stu_a1_id}",
                json={"status": "absent"},
            ).status_code
            == 404
        )
        assert (
            teacher_b.get(f"/api/v1/teach/attendance-sessions/{sess1_id}/audit-logs").status_code
            == 404
        )
        assert teacher_b.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/summary").status_code == 404
        assert teacher_b.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/export").status_code == 404
        assert (
            stu_b.post(
                f"/api/v1/attendance-sessions/{sess1_id}/check-in",
                json={"code": code2},
            ).status_code
            == 404
        )

        assert teacher_a2.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions").status_code == 403
        assert (
            teacher_a2.post(
                f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
                json={"duration_minutes": 10},
            ).status_code
            == 403
        )
        assert teacher_a2.get(f"/api/v1/teach/attendance-sessions/{sess1_id}").status_code == 403
        assert teacher_a2.post(f"/api/v1/teach/attendance-sessions/{sess1_id}/close").status_code == 403
        assert (
            teacher_a2.patch(
                f"/api/v1/teach/attendance-sessions/{sess1_id}/records/{stu_a1_id}",
                json={"status": "absent"},
            ).status_code
            == 403
        )
        assert (
            teacher_a2.get(f"/api/v1/teach/attendance-sessions/{sess1_id}/audit-logs").status_code
            == 403
        )
        assert (
            teacher_a2.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/summary").status_code
            == 403
        )
        assert (
            teacher_a2.get(f"/api/v1/teach/classes/{cls_a1_id}/attendance/export").status_code
            == 403
        )

        assert org_admin_a.get(f"/api/v1/teach/attendance-sessions/{sess1_id}").status_code == 200
        assert super_admin.get(f"/api/v1/teach/attendance-sessions/{sess1_id}").status_code == 400
        assert (
            super_admin.get(
                f"/api/v1/teach/attendance-sessions/{sess1_id}",
                headers={"X-Acting-Org-Id": str(org_a_id)},
            ).status_code
            == 200
        )

        dash = stu_a1.get("/api/v1/home/dashboard")
        assert dash.status_code == 200
        dash_data = dash.json()
        assert dash_data["daily_checkin"]["timezone"] == "Asia/Shanghai"
        recent_codes = {p["problem_code"] for p in dash_data["recent_problems"]}
        assert str(seeded_attendance_world["pub_problem_code"]) in recent_codes
        assert str(seeded_attendance_world["beta_problem_code"]) not in recent_codes

        teach_home = teacher_a1.get(f"/api/v1/home/teach?class_id={cls_a1_id}")
        assert teach_home.status_code == 200
        th = teach_home.json()
        assert th["selected_class_id"] == cls_a1_id
        assert th["today_attendance"]["sessions_today"] >= 2
        queue_codes = {p["problem_code"] for p in th["problem_queue"]["items"]}
        assert str(seeded_attendance_world["draft_problem_code"]) in queue_codes
        att_by_user = {s["username"]: s for s in th["students_needing_attention"]}
        assert str(seeded_attendance_world["student_a2"]) in att_by_user
        assert att_by_user[str(seeded_attendance_world["student_a2"])]["absent_latest_closed_session"] is True
        assert "absent_latest_closed_session" in att_by_user[str(seeded_attendance_world["student_a2"])]["reasons"]
        assert "no_recent_submissions_7d" in att_by_user[str(seeded_attendance_world["student_a2"])]["reasons"]
        assert att_by_user[str(seeded_attendance_world["student_a1"])]["absent_latest_closed_session"] is False

        assert teacher_a1.get(f"/api/v1/home/teach?class_id={cls_a2_id}").status_code == 403
        assert teacher_a1.get(f"/api/v1/home/teach?class_id={cls_b1_id}").status_code == 404

        org_home = org_admin_a.get("/api/v1/home/org")
        assert org_home.status_code == 200
        oh = org_home.json()
        assert oh["active_class_count"] >= 2
        assert oh["active_teacher_count"] >= 2
        assert oh["active_student_count"] >= 4
        assert oh["attendance_summary"]["total_sessions"] >= 2
        assert teacher_a1.get("/api/v1/home/org").status_code == 403
        assert stu_a1.get("/api/v1/home/org").status_code == 403

        admin_home = super_admin.get("/api/v1/home/admin")
        assert admin_home.status_code == 200
        ah = admin_home.json()
        assert ah["active_organization_count"] >= 2
        assert ah["platform_public_problem_count"] >= 1
        assert ah["total_problem_count"] >= 3
        judge = ah["judge_engine"]
        assert judge["ready"] is True, f"Judge Engine probe not ready: {judge}"
        assert judge["status"] == "ready"
        assert judge["readyz_http_status"] == 200
        assert judge["dependencies"].get("redis_mq") == "ok"
        assert judge["dependencies"].get("judge_sandbox") == "ok"
        assert judge["dependencies"].get("consumer") == "ok"
        lang_ids = {lang["id"] for lang in judge["languages"]}
        assert {"cpp17", "cpp20", "python3", "java21", "go"} <= lang_ids
        assert org_admin_a.get("/api/v1/home/admin").status_code == 403


def test_attendance_close_vs_checkin_innodb_lock_ordering(
    db_engine: Engine,
    integration_settings: Settings,
    seeded_attendance_world: dict[str, object],
) -> None:
    cookie_name = integration_settings.session_cookie_name
    password = str(seeded_attendance_world["password"])
    cls_a1_id = int(seeded_attendance_world["cls_a1_id"])
    stu_a1_id = int(seeded_attendance_world["student_a1_id"])

    with (
        _SessionClient(cookie_name) as teacher_a1,
        _SessionClient(cookie_name) as stu_a1,
    ):
        teacher_a1.login(str(seeded_attendance_world["teacher_a1"]), password)
        stu_a1.login(str(seeded_attendance_world["student_a1"]), password)

        created = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
            json={"title": "Lock Race Test", "duration_minutes": 10, "late_grace_minutes": 5},
        )
        assert created.status_code == 201, created.text
        sess_data = created.json()
        sess_id = int(sess_data["id"])
        checkin_code = str(sess_data["checkin_code"])

        checkin_result: dict[str, object] = {}
        checkin_done = threading.Event()

        def run_student_checkin() -> None:
            try:
                checkin_result["response"] = stu_a1.post(
                    f"/api/v1/attendance-sessions/{sess_id}/check-in",
                    json={"code": checkin_code},
                )
            except Exception as exc:
                checkin_result["error"] = exc
            finally:
                checkin_done.set()

        with Session(db_engine) as close_txn:
            locked_session = close_txn.execute(
                select(AttendanceSession)
                .where(AttendanceSession.id == sess_id)
                .with_for_update()
            ).scalar_one()
            assert locked_session.status == "open"

            worker = threading.Thread(target=run_student_checkin, daemon=True)
            worker.start()

            assert not checkin_done.wait(timeout=0.35), (
                "student check-in bypassed the attendance_sessions FOR UPDATE row lock"
            )

            locked_session.status = "closed"
            locked_session.closed_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            close_txn.commit()

        assert checkin_done.wait(timeout=10.0), "student check-in did not finish after close commit"
        worker.join(timeout=2.0)
        assert "error" not in checkin_result, checkin_result.get("error")
        resp = checkin_result["response"]
        assert isinstance(resp, httpx.Response)
        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "SESSION_CLOSED"

        with Session(db_engine) as verify_db:
            rec = verify_db.execute(
                select(AttendanceRecord).where(
                    AttendanceRecord.session_id == sess_id,
                    AttendanceRecord.student_id == stu_a1_id,
                )
            ).scalar_one()
            assert rec.status == "absent"
            assert rec.checked_in_at is None

        created2 = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
            json={"title": "Close Lock Order Test", "duration_minutes": 10, "late_grace_minutes": 0},
        )
        assert created2.status_code == 201, created2.text
        sess2_id = int(created2.json()["id"])

        close_result: dict[str, object] = {}
        close_done = threading.Event()

        def run_teacher_close() -> None:
            try:
                close_result["response"] = teacher_a1.post(
                    f"/api/v1/teach/attendance-sessions/{sess2_id}/close"
                )
            except Exception as exc:
                close_result["error"] = exc
            finally:
                close_done.set()

        with Session(db_engine) as holder_txn:
            holder_txn.execute(
                select(AttendanceSession)
                .where(AttendanceSession.id == sess2_id)
                .with_for_update()
            ).scalar_one()

            close_worker = threading.Thread(target=run_teacher_close, daemon=True)
            close_worker.start()

            assert not close_done.wait(timeout=0.35), (
                "close_attendance_session did not lock attendance_sessions FOR UPDATE"
            )
            holder_txn.rollback()

        assert close_done.wait(timeout=10.0), "close_attendance_session did not finish after unlock"
        close_worker.join(timeout=2.0)
        assert "error" not in close_result, close_result.get("error")
        close_resp = close_result["response"]
        assert isinstance(close_resp, httpx.Response)
        assert close_resp.status_code == 200, close_resp.text
        assert close_resp.json()["status"] == "closed"


def test_teach_home_attention_includes_naturally_expired_sessions(
    db_engine: Engine,
    integration_settings: Settings,
    seeded_attendance_world: dict[str, object],
) -> None:
    cookie_name = integration_settings.session_cookie_name
    password = str(seeded_attendance_world["password"])
    cls_a1_id = int(seeded_attendance_world["cls_a1_id"])
    student_a1 = str(seeded_attendance_world["student_a1"])
    student_a2 = str(seeded_attendance_world["student_a2"])

    with (
        _SessionClient(cookie_name) as teacher_a1,
        _SessionClient(cookie_name) as stu_a1,
    ):
        teacher_a1.login(str(seeded_attendance_world["teacher_a1"]), password)
        stu_a1.login(student_a1, password)

        created = teacher_a1.post(
            f"/api/v1/teach/classes/{cls_a1_id}/attendance-sessions",
            json={"title": "Natural Expiry Test", "duration_minutes": 10, "late_grace_minutes": 5},
        )
        assert created.status_code == 201, created.text
        sess_data = created.json()
        sess_id = int(sess_data["id"])
        code = str(sess_data["checkin_code"])

        ci = stu_a1.post(
            f"/api/v1/attendance-sessions/{sess_id}/check-in",
            json={"code": code},
        )
        assert ci.status_code == 200, ci.text

        while_active = teacher_a1.get(f"/api/v1/home/teach?class_id={cls_a1_id}")
        assert while_active.status_code == 200
        active_by_user = {s["username"]: s for s in while_active.json()["students_needing_attention"]}
        assert active_by_user[student_a2]["absent_latest_closed_session"] is False

        with Session(db_engine) as db:
            db_sess = db.get(AttendanceSession, sess_id)
            assert db_sess is not None
            assert db_sess.status == "open"
            now_naive = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            db_sess.closes_at = now_naive - dt.timedelta(minutes=10)
            db_sess.late_until = now_naive - dt.timedelta(minutes=1)
            db.commit()

        after_expiry = teacher_a1.get(f"/api/v1/home/teach?class_id={cls_a1_id}")
        assert after_expiry.status_code == 200
        expired_by_user = {s["username"]: s for s in after_expiry.json()["students_needing_attention"]}
        assert expired_by_user[student_a2]["absent_latest_closed_session"] is True
        assert expired_by_user[student_a2]["latest_closed_session_id"] == sess_id
        assert "absent_latest_closed_session" in expired_by_user[student_a2]["reasons"]
        assert expired_by_user[student_a1]["absent_latest_closed_session"] is False
