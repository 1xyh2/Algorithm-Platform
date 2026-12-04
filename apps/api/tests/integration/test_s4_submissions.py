from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    MediaAsset,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.judge_transport import (
    STREAM_RESULTS_DEFAULT,
    CaseResultData,
    CompileResultData,
    JobSummaryData,
    JudgeResultEvent,
    generate_job_id,
)
from app.modules.judge_transport.contract import STREAM_PAYLOAD_FIELD
from app.modules.submissions.domain import (
    profile_analytics_cache_key,
    submission_rate_limit_key,
)
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.submissions.result_handler import apply_submission_result
from app.modules.submissions.schemas import SubmissionCreateRequest
from app.modules.submissions.service import (
    _mark_enqueue_failure_terminal,
    create_submission,
)

pytestmark = pytest.mark.integration

SOURCE_LEAK_SENTINEL = "S4_SUBMISSION_NEVER_LOG_SOURCE_SENTINEL_9c4e1b7a"

CPP_APLUSB_AC = f"""// {SOURCE_LEAK_SENTINEL}
#include <iostream>
int main() {{
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {{
        std::cout << (a + b) << "\\n";
    }}
    return 0;
}}
"""

CPP_APLUSB_WA = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b + 1) << "\\n";
    }
    return 0;
}
"""

CPP_TLE = """#include <iostream>
int main() {
    volatile unsigned long long x = 0;
    while (true) { x++; }
    return 0;
}
"""

CPP_CE = """#include <iostream>
int main() {
    std::cout << undefined_symbol_xyz << "\\n";
    return 0;
}
"""

SPJ_SUM_CHECKER = """#include <fstream>
#include <iostream>

int main(int argc, char** argv) {
    if (argc < 4) {
        std::cerr << "usage: checker inf ouf ans\\n";
        return 3;
    }
    std::ifstream inf(argv[1]);
    std::ifstream ouf(argv[2]);
    long long n = 0;
    if (!(inf >> n)) {
        std::cerr << "bad input\\n";
        return 3;
    }
    long long x = 0, y = 0;
    if (!(ouf >> x >> y)) {
        std::cerr << "expected two integers\\n";
        return 1;
    }
    if (x <= 0 || y <= 0 || x + y != n) {
        std::cerr << "wrong sum: got " << x << " + " << y << " != " << n << "\\n";
        return 1;
    }
    std::cerr << "ok valid partition " << x << " + " << y << " = " << n << "\\n";
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _nginx_base_url() -> str | None:
    raw = os.environ.get("INTEGRATION_NGINX_URL", "").strip()
    return raw.rstrip("/") if raw else None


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
        response = self._client.request(
            method,
            f"{self._base_url}{path}",
            json=json,
            headers=self._headers(headers),
        )
        self._sync_cookie(response)
        return response

    def login(self, username: str, password: str) -> httpx.Response:
        return self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )

    def stream_sse(
        self,
        path: str,
        *,
        base_url: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], list[tuple[str, dict[str, Any]]]]:
        target = f"{(base_url or self._base_url).rstrip('/')}{path}"
        events: list[tuple[str, dict[str, Any]]] = []
        with self._client.stream("GET", target, headers=self._headers(headers)) as resp:
            headers_lower = {k.lower(): v for k, v in resp.headers.items()}
            if resp.status_code != 200:
                resp.read()
                return resp.status_code, headers_lower, events
            current_event = "message"
            data_lines: list[str] = []
            for raw_line in resp.iter_lines():
                line = raw_line.rstrip("\r\n")
                if not line:
                    if data_lines:
                        payload = json.loads("\n".join(data_lines))
                        events.append((current_event, payload))
                        if current_event == "result":
                            break
                        current_event = "message"
                        data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
            return resp.status_code, headers_lower, events


def _poll_submission_terminal(
    client: _SessionClient,
    submission_id: int,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 35.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/submissions/{submission_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["is_terminal"] and last["status"] == "finished":
            return last
        time.sleep(0.15)
    raise AssertionError(f"Timed out waiting for submission {submission_id}: {last}")


def _clear_rate_limit(redis_clients: RedisClients, user_id: int) -> None:
    redis_clients.cache.delete(submission_rate_limit_key(user_id))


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


@pytest.fixture(scope="module")
def world(db_engine: Engine, integration_settings: Settings) -> dict[str, Any]:
    suffix = secrets.token_hex(4)
    password = f"SubPass#{suffix}"
    pw_hash = hash_password(password)
    tc_dir = integration_settings.testcases_dir

    with Session(db_engine) as session:
        org_a = Organization(
            name=f"Sub Alpha {suffix}",
            slug=f"sub-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Sub Beta {suffix}",
            slug=f"sub-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(org_id: int | None, username: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=username,
                display_name=username,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            session.add(u)
            session.flush()
            return u

        student_a = mk_user(org_a.id, f"sub_st_a_{suffix}", "student")
        student_a2 = mk_user(org_a.id, f"sub_st_a2_{suffix}", "student")
        teacher_a = mk_user(org_a.id, f"sub_tc_a_{suffix}", "teacher")
        student_b = mk_user(org_b.id, f"sub_st_b_{suffix}", "student")
        teacher_b = mk_user(org_b.id, f"sub_tc_b_{suffix}", "teacher")
        super_admin = mk_user(None, f"sub_admin_{suffix}", "super_admin")

        cls_a = Classroom(org_id=org_a.id, name=f"Class A {suffix}", status="active")
        session.add(cls_a)
        session.flush()
        session.add(ClassTeacher(class_id=cls_a.id, teacher_id=teacher_a.id, org_id=org_a.id, is_lead=True))
        session.add(ClassStudent(class_id=cls_a.id, student_id=student_a.id, org_id=org_a.id))
        session.add(ClassStudent(class_id=cls_a.id, student_id=student_a2.id, org_id=org_a.id))

        def mk_problem(
            *,
            code: str,
            visibility: str,
            status: str,
            org_id: int | None,
            creator_id: int,
            time_limit_ms: int = 1000,
            memory_limit_kb: int = 262_144,
            strict_limits: bool = False,
            bundle_files: list[tuple[str, bytes]] | None = None,
            checker_mode: str = "standard",
            checker_eps: float | None = None,
            subtasks_raw: Any = None,
            spj_bytes: bytes | None = None,
        ) -> Problem:
            p = Problem(
                problem_code=code,
                visibility=visibility,
                status="draft",
                origin_org_id=org_id,
                created_by=creator_id,
                source_platform="local",
                external_id=code,
                difficulty="easy",
                time_limit_ms=time_limit_ms,
                memory_limit_kb=memory_limit_kb,
                strict_limits=strict_limits,
            )
            session.add(p)
            session.flush()
            session.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=f"Problem {code}",
                    description_md="Submission integration test problem.",
                    input_format_md="",
                    output_format_md="",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "2 3\n", "output": "5\n"}],
                )
            )
            session.flush()
            if bundle_files is not None:
                spec = build_validated_bundle_from_files(
                    bundle_files,
                    checker_mode=checker_mode,
                    checker_eps=checker_eps,
                    subtasks_raw=subtasks_raw,
                    spj_bytes=spj_bytes,
                )
                create_test_bundle_for_problem(
                    session,
                    problem=p,
                    uploaded_by=creator_id,
                    provenance="manual",
                    spec=spec,
                    testcases_dir=tc_dir,
                    commit=False,
                )
            if status == "published":
                p.status = "published"
            session.flush()
            return p

        prob_std = mk_problem(
            code=f"SUBSTD{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            time_limit_ms=500,
            bundle_files=[
                ("1.in", b"2 3\n"),
                ("1.out", b"5\n"),
                ("2.in", b"100 250\n"),
                ("2.out", b"350\n"),
            ],
        )

        prob_float = mk_problem(
            code=f"SUBFLT{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            checker_mode="float_tolerance",
            checker_eps=1e-4,
            bundle_files=[
                ("1.in", b"1 3\n"),
                ("1.out", b"0.333333333\n"),
            ],
        )

        prob_subtask = mk_problem(
            code=f"SUBOI{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            bundle_files=[
                ("1.in", b"2 3\n"),
                ("1.out", b"5\n"),
                ("2.in", b"4 5\n"),
                ("2.out", b"9\n"),
                ("3.in", b"100 200\n"),
                ("3.out", b"300\n"),
            ],
            subtasks_raw=[
                {"subtask_id": "st1", "max_score": 40, "cases": ["1", "2"]},
                {"subtask_id": "st2", "max_score": 60, "cases": ["3"]},
            ],
        )

        prob_spj = mk_problem(
            code=f"SUBSPJ{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            checker_mode="custom_spj",
            spj_bytes=SPJ_SUM_CHECKER.encode("utf-8"),
            bundle_files=[
                ("1.in", b"10\n"),
                ("1.out", b"5 5\n"),
                ("2.in", b"20\n"),
                ("2.out", b"10 10\n"),
            ],
        )

        prob_mult = mk_problem(
            code=f"SUBMLT{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            time_limit_ms=500,
            strict_limits=False,
            bundle_files=[
                ("1.in", b"7\n"),
                ("1.out", b"7\n"),
            ],
        )

        prob_strict = mk_problem(
            code=f"SUBSTR{suffix[:4].upper()}",
            visibility="platform_public",
            status="published",
            org_id=None,
            creator_id=super_admin.id,
            time_limit_ms=500,
            strict_limits=True,
            bundle_files=[
                ("1.in", b"7\n"),
                ("1.out", b"7\n"),
            ],
        )

        prob_org_a = mk_problem(
            code=f"SUBOA{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            org_id=org_a.id,
            creator_id=teacher_a.id,
            bundle_files=[
                ("1.in", b"3 4\n"),
                ("1.out", b"7\n"),
            ],
        )

        prob_draft_with_bundle = mk_problem(
            code=f"SUBDRB{suffix[:4].upper()}",
            visibility="org_only",
            status="draft",
            org_id=org_a.id,
            creator_id=teacher_a.id,
            bundle_files=[
                ("1.in", b"6 7\n"),
                ("1.out", b"13\n"),
            ],
        )

        prob_draft_no_bundle = mk_problem(
            code=f"SUBDRN{suffix[:4].upper()}",
            visibility="org_only",
            status="draft",
            org_id=org_a.id,
            creator_id=teacher_a.id,
            bundle_files=None,
        )

        asset_a = MediaAsset(
            public_id=f"11111111-1111-1111-1111-{suffix}0001",
            org_id=org_a.id,
            uploaded_by=teacher_a.id,
            problem_id=prob_org_a.id,
            mime_type="image/png",
            size_bytes=8192,
            sha256="a" * 64,
            storage_rel_path=f"test/{suffix}.png",
            status="attached",
        )
        session.add(asset_a)
        org_a.storage_used_bytes = int(org_a.storage_used_bytes) + 8192

        session.commit()
        return {
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "student_a_id": student_a.id,
            "student_a_username": student_a.username,
            "student_a2_id": student_a2.id,
            "student_a2_username": student_a2.username,
            "teacher_a_id": teacher_a.id,
            "teacher_a_username": teacher_a.username,
            "student_b_id": student_b.id,
            "student_b_username": student_b.username,
            "teacher_b_id": teacher_b.id,
            "teacher_b_username": teacher_b.username,
            "super_admin_username": super_admin.username,
            "prob_std_id": prob_std.id,
            "prob_std_code": prob_std.problem_code,
            "prob_float_code": prob_float.problem_code,
            "prob_subtask_code": prob_subtask.problem_code,
            "prob_spj_code": prob_spj.problem_code,
            "prob_mult_code": prob_mult.problem_code,
            "prob_strict_code": prob_strict.problem_code,
            "prob_org_a_id": prob_org_a.id,
            "prob_org_a_code": prob_org_a.problem_code,
            "prob_draft_with_bundle_code": prob_draft_with_bundle.problem_code,
            "prob_draft_no_bundle_code": prob_draft_no_bundle.problem_code,
        }


def test_mysql_contains_all_20_phase1a_tables_and_all_submission_indexes(
    db_engine: Engine,
) -> None:
    expected_20 = {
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
        "user_daily_checkins",
        "attendance_sessions",
        "attendance_records",
        "attendance_audit_logs",
        "workspace_nodes",
        "workspace_file_contents",
        "submissions",
        "submission_details",
        "user_problem_status",
    }
    with db_engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = DATABASE() AND table_name <> 'alembic_version'"
                )
            ).all()
        }
        assert expected_20 <= tables

        sub_indexes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT DISTINCT index_name FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() AND table_name = 'submissions'"
                )
            ).all()
        }
        assert {
            "PRIMARY",
            "uq_submissions_judge_job_id",
            "ix_submissions_org_id_created_at",
            "ix_submissions_context_problem_user_created",
            "ix_submissions_user_id_problem_id_verdict_created_at",
            "ix_submissions_org_id_user_id_created_at",
        } <= sub_indexes

        ups_indexes = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT DISTINCT index_name FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() AND table_name = 'user_problem_status'"
                )
            ).all()
        }
        assert {"PRIMARY", "ix_user_problem_status_org_id_user_id_status"} <= ups_indexes


def test_end_to_end_real_grading_verdicts_sse_idempotency_and_projection(
    integration_settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    world: dict[str, Any],
) -> None:
    cookie = integration_settings.session_cookie_name
    student_id = world["student_a_id"]
    prob_std_code = world["prob_std_code"]
    prob_std_id = world["prob_std_id"]

    with _SessionClient(cookie) as st_client:
        assert st_client.login(world["student_a_username"], world["password"]).status_code == 200

        analytics_key = profile_analytics_cache_key(student_id)
        redis_clients.cache.set(analytics_key, '{"cached":true}', ex=60)
        assert redis_clients.cache.get(analytics_key) is not None

        _clear_rate_limit(redis_clients, student_id)
        create_ac = st_client.request(
            "POST",
            f"/api/v1/problems/{prob_std_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert create_ac.status_code == 202, create_ac.text
        created_body = create_ac.json()
        ac_sub_id = created_body["id"]
        ac_job_id = created_body["judge_job_id"]
        assert created_body["context_type"] == "practice"
        assert created_body["context_id"] is None
        assert len(ac_job_id) == 36 and ac_job_id.startswith("sub_")

        nginx_url = _nginx_base_url()
        sse_status, sse_headers, sse_events = st_client.stream_sse(
            f"/api/v1/submissions/{ac_sub_id}/events",
            base_url=nginx_url,
        )
        assert sse_status == 200
        assert sse_headers.get("x-accel-buffering") == "no"
        assert "text/event-stream" in sse_headers.get("content-type", "")
        assert any(name == "result" for name, _ in sse_events)
        result_payload = next(payload for name, payload in sse_events if name == "result")
        assert result_payload["verdict"] == "AC"
        assert result_payload["is_terminal"] is True
        assert result_payload["passed_cases"] == 2
        assert result_payload["total_cases"] == 2
        assert len(result_payload["case_results"]) == 2
        assert result_payload["source_code"] == CPP_APLUSB_AC

        assert redis_clients.cache.get(analytics_key) is None

        detail_resp = st_client.request("GET", f"/api/v1/problems/{prob_std_code}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["user_status"] == "ac"
        list_resp = st_client.request("GET", f"/api/v1/problems?q={prob_std_code}")
        assert list_resp.status_code == 200
        matched = [p for p in list_resp.json()["items"] if p["problem_code"] == prob_std_code]
        assert len(matched) == 1 and matched[0]["user_status"] == "ac"

        with Session(db_engine) as db:
            p_before = db.get(Problem, prob_std_id)
            ups_before = db.get(UserProblemStatus, (student_id, prob_std_id))
            assert p_before is not None and ups_before is not None
            sub_cnt_before = p_before.submission_count
            ac_cnt_before = p_before.accepted_count
            attempts_before = ups_before.attempt_count
            first_ac_at_before = ups_before.first_ac_at
            assert ups_before.status == "ac" and first_ac_at_before is not None

        dup_event = json.dumps(
            {
                "schema_version": "1.0",
                "job_id": ac_job_id,
                "seq": 99,
                "event_type": "finished",
                "is_final": True,
                "verdict": "WA",
                "summary": {"time_ms": 999, "memory_kb": 9999, "raw_score": 0.0, "max_score": 2.0},
                "cases": [],
            }
        )
        redis_clients.mq.xadd(STREAM_RESULTS_DEFAULT, {STREAM_PAYLOAD_FIELD: dup_event})
        time.sleep(1.5)

        with Session(db_engine) as db:
            s_after_dup = db.get(Submission, ac_sub_id)
            p_after_dup = db.get(Problem, prob_std_id)
            ups_after_dup = db.get(UserProblemStatus, (student_id, prob_std_id))
            assert s_after_dup is not None and s_after_dup.verdict == "AC"
            assert p_after_dup is not None
            assert p_after_dup.submission_count == sub_cnt_before
            assert p_after_dup.accepted_count == ac_cnt_before
            assert ups_after_dup is not None
            assert ups_after_dup.attempt_count == attempts_before
            assert ups_after_dup.status == "ac"

        _clear_rate_limit(redis_clients, student_id)
        create_wa = st_client.request(
            "POST",
            f"/api/v1/problems/{prob_std_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_WA},
        )
        assert create_wa.status_code == 202
        wa_res = _poll_submission_terminal(st_client, create_wa.json()["id"])
        assert wa_res["verdict"] == "WA"
        assert wa_res["passed_cases"] == 0

        with Session(db_engine) as db:
            ups_after_wa = db.get(UserProblemStatus, (student_id, prob_std_id))
            assert ups_after_wa is not None
            assert ups_after_wa.status == "ac"
            assert ups_after_wa.first_ac_at == first_ac_at_before
            assert ups_after_wa.attempt_count == attempts_before + 1

        _clear_rate_limit(redis_clients, student_id)
        create_tle = st_client.request(
            "POST",
            f"/api/v1/problems/{prob_std_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_TLE},
        )
        assert create_tle.status_code == 202
        tle_res = _poll_submission_terminal(st_client, create_tle.json()["id"])
        assert tle_res["verdict"] == "TLE"

        _clear_rate_limit(redis_clients, student_id)
        create_ce = st_client.request(
            "POST",
            f"/api/v1/problems/{prob_std_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_CE},
        )
        assert create_ce.status_code == 202
        ce_res = _poll_submission_terminal(st_client, create_ce.json()["id"])
        assert ce_res["verdict"] == "CE"
        assert ce_res["compile_output"] and "undefined_symbol_xyz" in ce_res["compile_output"]


def test_float_tolerance_subtasks_spj_and_language_multipliers(
    integration_settings: Settings,
    redis_clients: RedisClients,
    world: dict[str, Any],
) -> None:
    cookie = integration_settings.session_cookie_name
    student_id = world["student_a_id"]

    with _SessionClient(cookie) as st_client:
        assert st_client.login(world["student_a_username"], world["password"]).status_code == 200

        _clear_rate_limit(redis_clients, student_id)
        flt_ac = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_float_code']}/submissions",
            json={"language": "python3", "source_code": "print('0.33335')\n"},
        )
        assert flt_ac.status_code == 202
        assert _poll_submission_terminal(st_client, flt_ac.json()["id"])["verdict"] == "AC"

        _clear_rate_limit(redis_clients, student_id)
        flt_wa = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_float_code']}/submissions",
            json={"language": "python3", "source_code": "print('0.335')\n"},
        )
        assert flt_wa.status_code == 202
        assert _poll_submission_terminal(st_client, flt_wa.json()["id"])["verdict"] == "WA"

        partial_py = (
            "a, b = map(int, input().split())\n"
            "print(a + b if a <= 10 else -1)\n"
        )
        _clear_rate_limit(redis_clients, student_id)
        subtask_req = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_subtask_code']}/submissions",
            json={"language": "python3", "source_code": partial_py},
        )
        assert subtask_req.status_code == 202
        subtask_res = _poll_submission_terminal(st_client, subtask_req.json()["id"])
        assert subtask_res["verdict"] == "WA"
        assert subtask_res["raw_score"] == 40
        assert subtask_res["max_score"] == 100
        assert subtask_res["passed_cases"] == 2
        assert subtask_res["total_cases"] == 3
        subtask_ids = {c["subtask_id"] for c in subtask_res["case_results"]}
        assert subtask_ids == {"st1", "st2"}

        _clear_rate_limit(redis_clients, student_id)
        spj_ac = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_spj_code']}/submissions",
            json={"language": "python3", "source_code": "n = int(input())\nprint(1, n - 1)\n"},
        )
        assert spj_ac.status_code == 202
        spj_ac_res = _poll_submission_terminal(st_client, spj_ac.json()["id"])
        assert spj_ac_res["verdict"] == "AC"
        assert any("valid partition" in c["checker_message"] for c in spj_ac_res["case_results"])

        _clear_rate_limit(redis_clients, student_id)
        spj_wa = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_spj_code']}/submissions",
            json={"language": "python3", "source_code": "n = int(input())\nprint(1, 1)\n"},
        )
        assert spj_wa.status_code == 202
        spj_wa_res = _poll_submission_terminal(st_client, spj_wa.json()["id"])
        assert spj_wa_res["verdict"] == "WA"
        assert any("wrong sum" in c["checker_message"] for c in spj_wa_res["case_results"])

        py_burn_750ms = (
            "import time\n"
            "x = input().strip()\n"
            "t0 = time.process_time()\n"
            "while time.process_time() - t0 < 0.75:\n"
            "    pass\n"
            "print(x)\n"
        )
        cpp_burn_750ms = """#include <ctime>
#include <iostream>
#include <string>
int main() {
    std::string s;
    std::cin >> s;
    std::clock_t start = std::clock();
    while (double(std::clock() - start) / CLOCKS_PER_SEC < 0.75) {}
    std::cout << s << "\\n";
    return 0;
}
"""
        _clear_rate_limit(redis_clients, student_id)
        py_mult_req = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_mult_code']}/submissions",
            json={"language": "python3", "source_code": py_burn_750ms},
        )
        assert py_mult_req.status_code == 202
        assert _poll_submission_terminal(st_client, py_mult_req.json()["id"])["verdict"] == "AC"

        _clear_rate_limit(redis_clients, student_id)
        cpp_mult_req = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_mult_code']}/submissions",
            json={"language": "cpp20", "source_code": cpp_burn_750ms},
        )
        assert cpp_mult_req.status_code == 202
        assert _poll_submission_terminal(st_client, cpp_mult_req.json()["id"])["verdict"] == "TLE"

        _clear_rate_limit(redis_clients, student_id)
        py_strict_req = st_client.request(
            "POST",
            f"/api/v1/problems/{world['prob_strict_code']}/submissions",
            json={"language": "python3", "source_code": py_burn_750ms},
        )
        assert py_strict_req.status_code == 202
        assert _poll_submission_terminal(st_client, py_strict_req.json()["id"])["verdict"] == "TLE"


def test_isolation_draft_gate_rate_limit_workspace_delete_reconcile_and_teach_attention(
    integration_settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    world: dict[str, Any],
) -> None:
    cookie = integration_settings.session_cookie_name
    prob_org_a_code = world["prob_org_a_code"]
    prob_org_a_id = world["prob_org_a_id"]

    with (
        _SessionClient(cookie) as st_a,
        _SessionClient(cookie) as st_a2,
        _SessionClient(cookie) as tc_a,
        _SessionClient(cookie) as st_b,
        _SessionClient(cookie) as tc_b,
        _SessionClient(cookie) as admin,
    ):
        assert st_a.login(world["student_a_username"], world["password"]).status_code == 200
        assert st_a2.login(world["student_a2_username"], world["password"]).status_code == 200
        assert tc_a.login(world["teacher_a_username"], world["password"]).status_code == 200
        assert st_b.login(world["student_b_username"], world["password"]).status_code == 200
        assert tc_b.login(world["teacher_b_username"], world["password"]).status_code == 200
        assert admin.login(world["super_admin_username"], world["password"]).status_code == 200

        ws_create = st_a.request(
            "POST",
            f"/api/v1/workspace/problems/{prob_org_a_code}/ensure-file",
            json={"language": "cpp20", "content": CPP_APLUSB_AC, "create_new": False},
        )
        assert ws_create.status_code in (200, 201), ws_create.text
        node_id = ws_create.json()["node"]["id"]

        _clear_rate_limit(redis_clients, world["student_a_id"])
        sub_create = st_a.request(
            "POST",
            f"/api/v1/problems/{prob_org_a_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert sub_create.status_code == 202
        sub_id = sub_create.json()["id"]
        sub_done = _poll_submission_terminal(st_a, sub_id)
        assert sub_done["verdict"] == "AC"

        assert st_a.request("DELETE", f"/api/v1/workspace/nodes/{node_id}").status_code == 200
        assert st_a.request("DELETE", f"/api/v1/workspace/nodes/{node_id}/purge").status_code == 200

        still_intact = st_a.request("GET", f"/api/v1/submissions/{sub_id}")
        assert still_intact.status_code == 200
        assert still_intact.json()["source_code"] == CPP_APLUSB_AC
        assert still_intact.json()["verdict"] == "AC"

        second_immediate = st_a.request(
            "POST",
            f"/api/v1/problems/{prob_org_a_code}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert second_immediate.status_code == 429
        retry_after = second_immediate.headers.get("retry-after")
        assert retry_after is not None and retry_after.isdigit() and int(retry_after) >= 1

        _clear_rate_limit(redis_clients, world["teacher_a_id"])
        tc_draft_ok = tc_a.request(
            "POST",
            f"/api/v1/problems/{world['prob_draft_with_bundle_code']}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert tc_draft_ok.status_code == 202
        assert _poll_submission_terminal(tc_a, tc_draft_ok.json()["id"])["verdict"] == "AC"

        _clear_rate_limit(redis_clients, world["teacher_a_id"])
        tc_draft_no_bundle = tc_a.request(
            "POST",
            f"/api/v1/problems/{world['prob_draft_no_bundle_code']}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert tc_draft_no_bundle.status_code == 422

        _clear_rate_limit(redis_clients, world["student_a_id"])
        st_draft = st_a.request(
            "POST",
            f"/api/v1/problems/{world['prob_draft_with_bundle_code']}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
        )
        assert st_draft.status_code == 404

        assert st_a2.request("GET", f"/api/v1/submissions/{sub_id}").status_code == 404
        st_a2_sse, _, _ = st_a2.stream_sse(f"/api/v1/submissions/{sub_id}/events")
        assert st_a2_sse == 404
        st_a2_hist = st_a2.request("GET", f"/api/v1/problems/{prob_org_a_code}/submissions?scope=org")
        assert st_a2_hist.status_code == 200
        assert all(item["user_id"] == world["student_a2_id"] for item in st_a2_hist.json()["items"])

        assert tc_a.request("GET", f"/api/v1/submissions/{sub_id}").status_code == 200
        tc_a_hist = tc_a.request("GET", f"/api/v1/problems/{prob_org_a_code}/submissions?scope=org")
        assert tc_a_hist.status_code == 200
        assert any(item["id"] == sub_id for item in tc_a_hist.json()["items"])

        for cross_client in (st_b, tc_b):
            assert cross_client.request("GET", f"/api/v1/submissions/{sub_id}").status_code == 404
            sse_code, _, _ = cross_client.stream_sse(f"/api/v1/submissions/{sub_id}/events")
            assert sse_code == 404
            assert (
                cross_client.request(
                    "POST",
                    f"/api/v1/problems/{prob_org_a_code}/submissions",
                    json={"language": "cpp20", "source_code": CPP_APLUSB_AC},
                ).status_code
                == 404
            )
            assert (
                cross_client.request(
                    "GET",
                    f"/api/v1/problems/{prob_org_a_code}/submissions",
                ).status_code
                == 404
            )

        hdr_org_b = {"X-Acting-Org-Id": str(world["org_b_id"])}
        hdr_org_a = {"X-Acting-Org-Id": str(world["org_a_id"])}
        assert admin.request("GET", f"/api/v1/submissions/{sub_id}", headers=hdr_org_b).status_code == 404
        admin_sse_b, _, _ = admin.stream_sse(f"/api/v1/submissions/{sub_id}/events", headers=hdr_org_b)
        assert admin_sse_b == 404
        assert admin.request("GET", f"/api/v1/submissions/{sub_id}", headers=hdr_org_a).status_code == 200

        teach_home = tc_a.request("GET", "/api/v1/home/teach")
        assert teach_home.status_code == 200, teach_home.text
        attention = {item["student_id"]: item for item in teach_home.json()["students_needing_attention"]}
        assert world["student_a_id"] not in attention
        assert world["student_a2_id"] in attention
        assert "no_recent_submissions_7d" in attention[world["student_a2_id"]]["reasons"]

    with Session(db_engine) as db:
        prob_row = db.get(Problem, prob_org_a_id)
        org_row = db.get(Organization, world["org_a_id"])
        assert prob_row is not None and org_row is not None
        expected_subs = prob_row.submission_count
        expected_acs = prob_row.accepted_count
        expected_bytes = org_row.storage_used_bytes
        assert expected_subs >= 1 and expected_acs >= 1 and expected_bytes >= 8192

        prob_row.submission_count = 4242
        prob_row.accepted_count = 1313
        org_row.storage_used_bytes = 999999
        db.commit()

        report = reconcile_platform_counters(db)
        assert report.problems_updated >= 1
        assert report.organizations_updated >= 1

        db.expire_all()
        prob_fixed = db.get(Problem, prob_org_a_id)
        org_fixed = db.get(Organization, world["org_a_id"])
        assert prob_fixed is not None
        assert prob_fixed.submission_count == expected_subs
        assert prob_fixed.accepted_count == expected_acs
        assert org_fixed is not None
        assert org_fixed.storage_used_bytes == expected_bytes


def test_xadd_error_fallback_does_not_overwrite_concurrently_finished_ac(
    integration_settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    world: dict[str, Any],
) -> None:
    suffix = secrets.token_hex(4)
    session_factory = create_session_factory(db_engine)
    student_id = world["student_a_id"]
    org_id = world["org_a_id"]

    with session_factory() as setup_db:
        prob = Problem(
            problem_code=f"XADD{suffix[:4].upper()}",
            visibility="org_only",
            status="draft",
            origin_org_id=org_id,
            created_by=world["teacher_a_id"],
            source_platform="local",
            external_id=f"xadd_{suffix}",
            difficulty="easy",
            time_limit_ms=1000,
            memory_limit_kb=262_144,
        )
        setup_db.add(prob)
        setup_db.flush()
        setup_db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                title=f"XADD Race {suffix}",
                description_md="A+B for XADD race test.",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[{"input": "2 3\n", "output": "5\n"}],
            )
        )
        setup_db.flush()
        spec = build_validated_bundle_from_files(
            [("1.in", b"2 3\n"), ("1.out", b"5\n")]
        )
        create_test_bundle_for_problem(
            setup_db,
            problem=prob,
            uploaded_by=world["teacher_a_id"],
            provenance="manual",
            spec=spec,
            testcases_dir=integration_settings.testcases_dir,
            commit=False,
        )
        prob.status = "published"
        setup_db.commit()
        prob_id = prob.id
        prob_code = prob.problem_code

    observed_job_id: dict[str, str] = {}

    class _FailAfterWorkerFinishesMQ:
        def xadd(self, stream: str, fields: dict[str, str], **kwargs: Any) -> Any:
            redis_clients.mq.xadd(stream, fields, **kwargs)
            envelope = json.loads(fields[STREAM_PAYLOAD_FIELD])
            job_id = envelope["job_id"]
            observed_job_id["job_id"] = job_id

            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                with Session(db_engine) as poll_db:
                    row = poll_db.execute(
                        select(Submission).where(Submission.judge_job_id == job_id)
                    ).scalar_one_or_none()
                    if row is not None and row.is_terminal:
                        assert row.verdict == "AC"
                        break
                time.sleep(0.1)
            else:
                raise AssertionError(f"api-worker did not finish job {job_id} in time")

            raise RuntimeError("simulated Redis read timeout after XADD accepted")

    ctx = AuthContext(
        actor_user=ActorUser(
            id=student_id,
            org_id=org_id,
            org_name="Sub Alpha",
            username=world["student_a_username"],
            display_name=world["student_a_username"],
            role=Role.STUDENT,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        ),
        effective_org_id=org_id,
        is_acting_org=False,
        session_id=f"test-xadd-{suffix}",
    )

    _clear_rate_limit(redis_clients, student_id)
    with session_factory() as api_db:
        with pytest.raises(ApiError) as exc_info:
            create_submission(
                api_db,
                ctx,
                prob_code,
                SubmissionCreateRequest(language="cpp20", source_code=CPP_APLUSB_AC),
                redis_cache=redis_clients.cache,
                redis_mq=_FailAfterWorkerFinishesMQ(),  # type: ignore[arg-type]
                settings=integration_settings,
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "JUDGE_QUEUE_UNAVAILABLE"

    with Session(db_engine) as verify_db:
        sub_row = verify_db.execute(
            select(Submission).where(Submission.judge_job_id == observed_job_id["job_id"])
        ).scalar_one()
        detail_row = verify_db.get(SubmissionDetail, sub_row.id)
        prob_row = verify_db.get(Problem, prob_id)
        ups_row = verify_db.get(UserProblemStatus, (student_id, prob_id))

        assert sub_row.status == "finished"
        assert sub_row.verdict == "AC"
        assert sub_row.is_terminal is True
        assert detail_row is not None and detail_row.error_message is None
        assert prob_row is not None
        assert prob_row.submission_count == 1
        assert prob_row.accepted_count == 1
        assert ups_row is not None
        assert ups_row.status == "ac"
        assert ups_row.attempt_count == 1
        assert ups_row.first_ac_at is not None

    with session_factory() as lock_setup_db:
        prob_lock = Problem(
            problem_code=f"XADL{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            origin_org_id=org_id,
            created_by=world["teacher_a_id"],
            source_platform="local",
            external_id=f"xadd_lock_{suffix}",
            difficulty="easy",
        )
        lock_setup_db.add(prob_lock)
        lock_setup_db.flush()
        sub_lock = Submission(
            org_id=org_id,
            user_id=student_id,
            problem_id=prob_lock.id,
            judge_job_id=generate_job_id("submission"),
            context_type="practice",
            language="cpp20",
            bundle_id=f"prob-{prob_lock.id}",
            bundle_version=1,
            status="pending",
            passed_cases=0,
            total_cases=1,
            is_terminal=False,
        )
        lock_setup_db.add(sub_lock)
        lock_setup_db.flush()
        lock_setup_db.add(SubmissionDetail(submission_id=sub_lock.id, source_code=CPP_APLUSB_AC))
        lock_setup_db.commit()
        lock_prob_id = prob_lock.id
        lock_sub_id = sub_lock.id

    worker_locked = threading.Event()
    errors: list[BaseException] = []
    fallback_elapsed: list[float] = []

    def _worker_in_flight() -> None:
        try:
            with session_factory() as wdb:
                wdb.execute(
                    select(Problem.id).where(Problem.id == lock_prob_id).with_for_update()
                ).scalar_one()
                locked = wdb.execute(
                    select(Submission).where(Submission.id == lock_sub_id).with_for_update()
                ).scalar_one()
                worker_locked.set()
                time.sleep(0.35)
                now = utc_now()
                locked.status = "finished"
                locked.verdict = "AC"
                locked.is_terminal = True
                locked.finished_at = now
                wdb.execute(
                    update(Problem)
                    .where(Problem.id == lock_prob_id)
                    .values(
                        submission_count=Problem.submission_count + 1,
                        accepted_count=Problem.accepted_count + 1,
                    )
                )
                wdb.add(
                    UserProblemStatus(
                        user_id=student_id,
                        problem_id=lock_prob_id,
                        org_id=org_id,
                        status="ac",
                        first_ac_at=now,
                        attempt_count=1,
                        updated_at=now,
                    )
                )
                wdb.commit()
        except BaseException as exc:
            worker_locked.set()
            errors.append(exc)

    def _fallback_runner() -> None:
        try:
            with session_factory() as fdb:
                preloaded = fdb.get(Submission, lock_sub_id)
                assert preloaded is not None and preloaded.is_terminal is False
                assert worker_locked.wait(timeout=10.0)
                t0 = time.monotonic()
                _mark_enqueue_failure_terminal(fdb, lock_sub_id, lock_prob_id)
                fallback_elapsed.append(time.monotonic() - t0)
        except BaseException as exc:
            errors.append(exc)

    tw = threading.Thread(target=_worker_in_flight)
    tf = threading.Thread(target=_fallback_runner)
    tw.start()
    tf.start()
    tw.join(timeout=15.0)
    tf.join(timeout=15.0)
    assert not errors, f"Concurrency thread error: {errors!r}"
    assert fallback_elapsed and fallback_elapsed[0] >= 0.25

    with Session(db_engine) as verify_db2:
        sub_row2 = verify_db2.get(Submission, lock_sub_id)
        detail_row2 = verify_db2.get(SubmissionDetail, lock_sub_id)
        prob_row2 = verify_db2.get(Problem, lock_prob_id)
        ups_row2 = verify_db2.get(UserProblemStatus, (student_id, lock_prob_id))
        assert sub_row2 is not None and sub_row2.verdict == "AC" and sub_row2.is_terminal is True
        assert detail_row2 is not None and detail_row2.error_message is None
        assert prob_row2 is not None
        assert prob_row2.submission_count == 1
        assert prob_row2.accepted_count == 1
        assert ups_row2 is not None and ups_row2.status == "ac"


def test_reconcile_platform_counters_preserves_concurrent_ac_without_deadlock(
    db_engine: Engine,
    redis_clients: RedisClients,
    world: dict[str, Any],
) -> None:
    suffix = secrets.token_hex(4)
    session_factory = create_session_factory(db_engine)
    student_id = world["student_a_id"]
    org_id = world["org_a_id"]

    with session_factory() as setup_db:
        p_race = Problem(
            problem_code=f"RCN1{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            origin_org_id=org_id,
            created_by=world["teacher_a_id"],
            source_platform="local",
            external_id=f"reconcile_race_1_{suffix}",
            difficulty="easy",
            submission_count=5,
            accepted_count=5,
        )
        setup_db.add(p_race)
        setup_db.flush()
        s_race = Submission(
            org_id=org_id,
            user_id=student_id,
            problem_id=p_race.id,
            judge_job_id=generate_job_id("submission"),
            context_type="practice",
            language="cpp20",
            bundle_id=f"prob-{p_race.id}",
            bundle_version=1,
            status="pending",
            passed_cases=0,
            total_cases=1,
            is_terminal=False,
        )
        setup_db.add(s_race)
        setup_db.flush()
        setup_db.add(SubmissionDetail(submission_id=s_race.id, source_code=CPP_APLUSB_AC))

        org_race = Organization(
            name=f"Reconcile Org {suffix}",
            slug=f"reconcile-org-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
            storage_used_bytes=9999,
        )
        setup_db.add(org_race)
        setup_db.flush()

        p_race2 = Problem(
            problem_code=f"RCN2{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            origin_org_id=org_race.id,
            created_by=world["teacher_a_id"],
            source_platform="local",
            external_id=f"reconcile_race_2_{suffix}",
            difficulty="easy",
            submission_count=7,
            accepted_count=0,
        )
        setup_db.add(p_race2)
        setup_db.flush()
        s_race2_job_id = generate_job_id("submission")
        s_race2 = Submission(
            org_id=org_race.id,
            user_id=student_id,
            problem_id=p_race2.id,
            judge_job_id=s_race2_job_id,
            context_type="practice",
            language="cpp20",
            bundle_id=f"prob-{p_race2.id}",
            bundle_version=1,
            status="pending",
            passed_cases=0,
            total_cases=1,
            is_terminal=False,
        )
        setup_db.add(s_race2)
        setup_db.flush()
        setup_db.add(SubmissionDetail(submission_id=s_race2.id, source_code=CPP_APLUSB_AC))

        asset_race = MediaAsset(
            public_id=f"22222222-2222-2222-2222-{suffix}0002",
            org_id=org_race.id,
            uploaded_by=world["teacher_a_id"],
            problem_id=None,
            mime_type="image/png",
            size_bytes=4096,
            sha256="b" * 64,
            storage_rel_path=f"test/reconcile_{suffix}.png",
            status="pending",
        )
        setup_db.add(asset_race)
        setup_db.commit()

        p_race_id = p_race.id
        s_race_id = s_race.id
        org_race_id = org_race.id
        p_race2_id = p_race2.id
        asset_race_id = asset_race.id

    worker_locked = threading.Event()
    errors_a: list[BaseException] = []

    def _worker_commit_ac() -> None:
        try:
            with session_factory() as wdb:
                locked_sub = wdb.execute(
                    select(Submission).where(Submission.id == s_race_id).with_for_update()
                ).scalar_one()
                now = utc_now()
                locked_sub.status = "finished"
                locked_sub.verdict = "AC"
                locked_sub.is_terminal = True
                locked_sub.finished_at = now
                wdb.execute(
                    update(Problem)
                    .where(Problem.id == p_race_id)
                    .values(
                        submission_count=Problem.submission_count + 1,
                        accepted_count=Problem.accepted_count + 1,
                    )
                )
                wdb.flush()
                worker_locked.set()
                time.sleep(0.35)
                wdb.commit()
        except BaseException as exc:
            worker_locked.set()
            errors_a.append(exc)

    def _reconcile_runner_a() -> None:
        try:
            assert worker_locked.wait(timeout=10.0)
            with session_factory() as rdb:
                reconcile_platform_counters(rdb)
        except BaseException as exc:
            errors_a.append(exc)

    tw_a = threading.Thread(target=_worker_commit_ac)
    tr_a = threading.Thread(target=_reconcile_runner_a)
    tw_a.start()
    tr_a.start()
    tw_a.join(timeout=20.0)
    tr_a.join(timeout=20.0)
    assert not errors_a, f"Reconcile/worker concurrency failed: {errors_a!r}"

    with Session(db_engine) as verify_a:
        p_after_a = verify_a.get(Problem, p_race_id)
        s_after_a = verify_a.get(Submission, s_race_id)
        assert s_after_a is not None and s_after_a.verdict == "AC" and s_after_a.is_terminal is True
        assert p_after_a is not None
        assert p_after_a.submission_count == 1
        assert p_after_a.accepted_count == 1

    asset_locked = threading.Event()
    errors_b: list[BaseException] = []

    ac_event = JudgeResultEvent(
        schema_version="1.0",
        job_id=s_race2_job_id,
        seq=2,
        event_type="finished",
        is_final=True,
        verdict="AC",
        error=None,
        compile=CompileResultData(ok=True, message="", time_ms=25),
        summary=JobSummaryData(time_ms=10, memory_kb=2048, raw_score=100.0, max_score=100.0),
        exit_code=0,
        stdout=None,
        stdout_truncated=False,
        stderr=None,
        stderr_truncated=False,
        raw={},
        case=None,
        cases=(CaseResultData(case_id="1", verdict="AC", time_ms=10, memory_kb=2048, score_ratio=1.0),),
    )

    def _attach_asset_in_flight() -> None:
        try:
            with session_factory() as adb:
                adb.execute(
                    update(MediaAsset)
                    .where(MediaAsset.id == asset_race_id, MediaAsset.status == "pending")
                    .values(status="attached", problem_id=p_race2_id, attached_at=utc_now())
                )
                adb.execute(
                    update(Organization)
                    .where(Organization.id == org_race_id)
                    .values(storage_used_bytes=Organization.storage_used_bytes + 4096)
                )
                adb.flush()
                asset_locked.set()
                time.sleep(0.35)
                adb.commit()
        except BaseException as exc:
            asset_locked.set()
            errors_b.append(exc)

    def _apply_ac_concurrent() -> None:
        try:
            assert asset_locked.wait(timeout=10.0)
            apply_submission_result(session_factory, redis_clients.cache, ac_event)
        except BaseException as exc:
            errors_b.append(exc)

    def _reconcile_runner_b() -> None:
        try:
            assert asset_locked.wait(timeout=10.0)
            with session_factory() as rdb:
                reconcile_platform_counters(rdb)
        except BaseException as exc:
            errors_b.append(exc)

    tm_b = threading.Thread(target=_attach_asset_in_flight)
    tw_b = threading.Thread(target=_apply_ac_concurrent)
    tr_b = threading.Thread(target=_reconcile_runner_b)
    tm_b.start()
    tw_b.start()
    tr_b.start()
    tm_b.join(timeout=20.0)
    tw_b.join(timeout=20.0)
    tr_b.join(timeout=20.0)
    assert not errors_b, f"Concurrent reconcile/apply/attach failed: {errors_b!r}"

    with Session(db_engine) as verify_b:
        p_after_b = verify_b.get(Problem, p_race2_id)
        org_after_b = verify_b.get(Organization, org_race_id)
        assert p_after_b is not None
        assert p_after_b.submission_count == 1
        assert p_after_b.accepted_count == 1
        assert org_after_b is not None
        assert org_after_b.storage_used_bytes == 4096
