from __future__ import annotations

import asyncio
import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import anyio
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.redis_clients import RedisClients, create_async_redis_cache, create_redis_clients
from app.main import create_app
from app.models import (
    Organization,
    Problem,
    ProblemStatement,
    TestBundle,
    User,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.custom_runs.domain import CustomRunRecord, utc_now_iso
from app.modules.custom_runs.result_handler import apply_custom_run_result
from app.modules.custom_runs.store import (
    custom_run_events_channel,
    custom_run_inflight_key,
    custom_run_key,
    custom_run_rate_limit_key,
    load_custom_run_record,
    save_custom_run_record,
    save_custom_run_terminal_if_not_terminal,
)
from app.modules.judge_transport import (
    JudgeResultConsumer,
    JudgeResultEvent,
    ResultDispatcher,
)

pytestmark = pytest.mark.integration

SOURCE_LEAK_SENTINEL = "S4_CUSTOM_RUN_NEVER_LOG_SOURCE_SENTINEL_7f9a3e2c"


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _worker_base_url() -> str:
    return os.environ.get("INTEGRATION_WORKER_URL", "http://api-worker:8001").rstrip("/")


def _nginx_base_url() -> str | None:
    raw = os.environ.get("INTEGRATION_NGINX_URL", "").strip()
    return raw.rstrip("/") if raw else None


class _SessionClient:
    def __init__(self, cookie_name: str, base_url: str | None = None) -> None:
        self._cookie_name = cookie_name
        self._base_url = (base_url or _api_base_url()).rstrip("/")
        self._client = httpx.Client(timeout=35.0, follow_redirects=False)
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
    ) -> tuple[int, dict[str, str], list[tuple[str, dict[str, Any]]]]:
        target = f"{(base_url or self._base_url).rstrip('/')}{path}"
        events: list[tuple[str, dict[str, Any]]] = []
        with self._client.stream("GET", target, headers=self._headers()) as resp:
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


def _poll_until_terminal(
    client: _SessionClient,
    job_id: str,
    *,
    timeout_seconds: float = 25.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.request("GET", f"/api/v1/custom-runs/{job_id}")
        assert resp.status_code == 200, resp.text
        last_body = resp.json()
        if last_body["status"] not in ("queued", "running"):
            return last_body
        time.sleep(0.15)
    raise AssertionError(f"Timed out waiting for custom run {job_id}: {last_body}")


def _clear_user_rate_state(redis_clients: RedisClients, user_id: int) -> None:
    redis_clients.cache.delete(
        custom_run_inflight_key(user_id),
        custom_run_rate_limit_key(user_id),
    )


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
def fixtures(db_engine: Engine) -> dict[str, Any]:
    suffix = secrets.token_hex(4)
    password = f"CrPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as session:
        org_alpha = Organization(
            name=f"CR Alpha {suffix}",
            slug=f"cr-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_beta = Organization(
            name=f"CR Beta {suffix}",
            slug=f"cr-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        session.add_all([org_alpha, org_beta])
        session.flush()

        def mk_user(org_id: int, username: str, role: str) -> User:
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

        student_a = mk_user(org_alpha.id, f"cr_st_a_{suffix}", "student")
        student_peer = mk_user(org_alpha.id, f"cr_st_peer_{suffix}", "student")
        teacher_a = mk_user(org_alpha.id, f"cr_tc_a_{suffix}", "teacher")
        student_b = mk_user(org_beta.id, f"cr_st_b_{suffix}", "student")
        teacher_b = mk_user(org_beta.id, f"cr_tc_b_{suffix}", "teacher")

        def mk_problem(
            *,
            code: str,
            visibility: str,
            status: str,
            org_id: int | None,
            creator_id: int,
            time_limit_ms: int,
            memory_limit_kb: int,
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
            )
            session.add(p)
            session.flush()
            session.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=f"Problem {code}",
                    description_md="Custom run integration problem.",
                    input_format_md="",
                    output_format_md="",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "2 3\n", "output": "5\n"}],
                )
            )
            if status == "published":
                bundle = TestBundle(
                    problem_id=p.id,
                    bundle_id=f"cr-bundle-{code}",
                    version=1,
                    checker_type="standard",
                    testcase_count=1,
                    total_size_bytes=64,
                    manifest_sha256="2" * 64,
                    storage_path=f"cr-bundle-{code}/1",
                    uploaded_by=creator_id,
                )
                session.add(bundle)
                session.flush()
                p.active_test_bundle_id = bundle.id
                p.status = "published"
            return p

        tight_problem = mk_problem(
            code=f"CRT{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            org_id=org_alpha.id,
            creator_id=teacher_a.id,
            time_limit_ms=500,
            memory_limit_kb=65_536,
        )
        high_limit_problem = mk_problem(
            code=f"CRH{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            org_id=org_alpha.id,
            creator_id=teacher_a.id,
            time_limit_ms=4000,
            memory_limit_kb=524_288,
        )
        draft_problem = mk_problem(
            code=f"CRD{suffix[:4].upper()}",
            visibility="org_only",
            status="draft",
            org_id=org_alpha.id,
            creator_id=teacher_a.id,
            time_limit_ms=1000,
            memory_limit_kb=131_072,
        )
        beta_problem = mk_problem(
            code=f"CRB{suffix[:4].upper()}",
            visibility="org_only",
            status="published",
            org_id=org_beta.id,
            creator_id=teacher_b.id,
            time_limit_ms=1000,
            memory_limit_kb=131_072,
        )

        session.commit()
        return {
            "password": password,
            "org_alpha_id": org_alpha.id,
            "org_beta_id": org_beta.id,
            "student_a": {"id": student_a.id, "username": student_a.username},
            "student_peer": {"id": student_peer.id, "username": student_peer.username},
            "teacher_a": {"id": teacher_a.id, "username": teacher_a.username},
            "student_b": {"id": student_b.id, "username": student_b.username},
            "tight_problem": {"id": tight_problem.id, "code": tight_problem.problem_code},
            "high_limit_problem": {
                "id": high_limit_problem.id,
                "code": high_limit_problem.problem_code,
            },
            "draft_problem": {"id": draft_problem.id, "code": draft_problem.problem_code},
            "beta_problem": {"id": beta_problem.id, "code": beta_problem.problem_code},
        }


def test_worker_readyz_reports_fresh_judge_result_consumer_heartbeat(
    integration_settings: Settings,
    redis_clients: RedisClients,
) -> None:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(f"{_worker_base_url()}/readyz")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "ready"
        consumer_dep = body["dependencies"]["judge_result_consumer"]
        assert consumer_dep["status"] == "ok"
        assert consumer_dep["age_ms"] <= consumer_dep["max_age_ms"]

    groups = redis_clients.mq.xinfo_groups(integration_settings.judge_result_stream)
    group_names = {g["name"] for g in groups}
    assert integration_settings.judge_result_consumer_group in group_names


def test_custom_run_end_to_end_verdicts_truncation_limits_and_zero_mysql_writes(
    integration_settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: dict[str, Any],
) -> None:
    student_id = fixtures["student_a"]["id"]
    with _SessionClient(integration_settings.session_cookie_name) as client:
        login_resp = client.login(fixtures["student_a"]["username"], fixtures["password"])
        assert login_resp.status_code == 200

        with db_engine.connect() as conn:
            tables_before = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = DATABASE()"
                    )
                ).all()
            }
            assert "submissions" in tables_before
            row_counts_before = {
                tbl: int(conn.execute(text(f"SELECT COUNT(*) FROM `{tbl}`")).scalar_one())
                for tbl in tables_before
            }

        _clear_user_rate_state(redis_clients, student_id)
        cpp_ok_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "cpp20",
                "source_code": (
                    f"// {SOURCE_LEAK_SENTINEL}\n"
                    "#include <iostream>\n"
                    "int main() { long long a, b; std::cin >> a >> b; std::cout << (a + b) << '\\n'; return 0; }\n"
                ),
                "stdin": "17 25\n",
            },
        )
        assert cpp_ok_resp.status_code == 202, cpp_ok_resp.text
        cpp_created = cpp_ok_resp.json()
        assert cpp_created["status"] == "queued"
        assert cpp_created["time_limit_ms"] == 2000
        assert cpp_created["memory_limit_kb"] == 262_144

        cpp_result = _poll_until_terminal(client, cpp_created["job_id"])
        assert cpp_result["status"] == "OK"
        assert cpp_result["stdout"] == "42\n"
        assert cpp_result["stderr"] == ""
        assert cpp_result["stdout_truncated"] is False
        assert cpp_result["stderr_truncated"] is False
        assert cpp_result["exit_code"] == 0
        assert cpp_result["time_ms"] is not None and cpp_result["time_ms"] >= 0
        assert cpp_result["memory_kb"] is not None and cpp_result["memory_kb"] > 0

        ttl = redis_clients.cache.ttl(custom_run_key(cpp_created["job_id"]))
        assert 0 < ttl <= integration_settings.custom_run_result_ttl_seconds
        assert redis_clients.cache.get(custom_run_inflight_key(student_id)) is None

        _clear_user_rate_state(redis_clients, student_id)
        py_ok_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "python3",
                "source_code": "a, b = map(int, input().split())\nprint(a * b)\n",
                "stdin": "6 7\n",
                "problem_id": fixtures["high_limit_problem"]["id"],
            },
        )
        assert py_ok_resp.status_code == 202, py_ok_resp.text
        py_created = py_ok_resp.json()
        assert py_created["time_limit_ms"] == 5000
        assert py_created["memory_limit_kb"] == 524_288
        py_result = _poll_until_terminal(client, py_created["job_id"])
        assert py_result["status"] == "OK"
        assert py_result["stdout"] == "42\n"
        assert py_result["problem_id"] == fixtures["high_limit_problem"]["id"]

        _clear_user_rate_state(redis_clients, student_id)
        ce_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "cpp20",
                "source_code": "int main() { undeclared_symbol(); return 0; }\n",
                "stdin": "",
            },
        )
        assert ce_resp.status_code == 202
        ce_result = _poll_until_terminal(client, ce_resp.json()["job_id"])
        assert ce_result["status"] == "CE"
        assert "undeclared_symbol" in ce_result["compile_output"]

        _clear_user_rate_state(redis_clients, student_id)
        tle_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "cpp20",
                "source_code": "int main() { volatile unsigned long long x = 0; while (true) { x++; } }\n",
                "stdin": "",
                "problem_id": fixtures["tight_problem"]["id"],
            },
        )
        assert tle_resp.status_code == 202
        assert tle_resp.json()["time_limit_ms"] == 500
        tle_result = _poll_until_terminal(client, tle_resp.json()["job_id"])
        assert tle_result["status"] == "TLE"

        _clear_user_rate_state(redis_clients, student_id)
        mle_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "cpp20",
                "source_code": (
                    "#include <cstddef>\n"
                    "#include <cstdint>\n"
                    "#include <iostream>\n"
                    "#include <vector>\n"
                    "int main() {\n"
                    "  const std::size_t n = 128ULL * 1024 * 1024;\n"
                    "  std::vector<std::uint8_t> buf(n, 1);\n"
                    "  std::uint8_t sink = 0;\n"
                    "  for (std::size_t i = 0; i < n; i += 4096) sink ^= buf[i];\n"
                    "  std::cout << static_cast<int>(sink) << '\\n';\n"
                    "  return 0;\n"
                    "}\n"
                ),
                "stdin": "",
                "problem_id": fixtures["tight_problem"]["id"],
            },
        )
        assert mle_resp.status_code == 202
        assert mle_resp.json()["memory_limit_kb"] == 65_536
        mle_result = _poll_until_terminal(client, mle_resp.json()["job_id"])
        assert mle_result["status"] == "MLE", mle_result

        _clear_user_rate_state(redis_clients, student_id)
        re_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "python3",
                "source_code": "raise RuntimeError('boom-re')\n",
                "stdin": "",
            },
        )
        assert re_resp.status_code == 202
        re_result = _poll_until_terminal(client, re_resp.json()["job_id"])
        assert re_result["status"] == "RE"
        assert re_result["exit_code"] != 0
        assert "boom-re" in re_result["stderr"]

        _clear_user_rate_state(redis_clients, student_id)
        trunc_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "python3",
                "source_code": "print('A' * 120000)\n",
                "stdin": "",
            },
        )
        assert trunc_resp.status_code == 202
        trunc_result = _poll_until_terminal(client, trunc_resp.json()["job_id"])
        assert trunc_result["status"] == "OK"
        assert trunc_result["stdout_truncated"] is True
        assert len(trunc_result["stdout"].encode("utf-8")) <= 64 * 1024

        _clear_user_rate_state(redis_clients, student_id)
        stderr_trunc_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "python3",
                "source_code": "import sys\nsys.stderr.write('E' * 30000)\n",
                "stdin": "",
            },
        )
        assert stderr_trunc_resp.status_code == 202
        stderr_trunc_result = _poll_until_terminal(client, stderr_trunc_resp.json()["job_id"])
        assert stderr_trunc_result["status"] == "OK"
        assert stderr_trunc_result["stderr_truncated"] is True
        assert stderr_trunc_result["stdout_truncated"] is False
        assert 0 < len(stderr_trunc_result["stderr"].encode("utf-8")) <= 16_384

        with db_engine.connect() as conn:
            row_counts_after = {
                tbl: int(conn.execute(text(f"SELECT COUNT(*) FROM `{tbl}`")).scalar_one())
                for tbl in tables_before
            }
            assert row_counts_after == row_counts_before

        groups = redis_clients.mq.xinfo_groups(integration_settings.judge_result_stream)
        worker_group = next(
            (g for g in groups if g["name"] == integration_settings.judge_result_consumer_group),
            None,
        )
        assert worker_group is not None
        assert int(worker_group["pending"]) == 0


def test_custom_run_sse_live_cached_polling_and_owner_only_isolation(
    integration_settings: Settings,
    redis_clients: RedisClients,
    fixtures: dict[str, Any],
) -> None:
    student_id = fixtures["student_a"]["id"]
    sse_base = _nginx_base_url() or _api_base_url()

    with (
        _SessionClient(integration_settings.session_cookie_name) as owner,
        _SessionClient(integration_settings.session_cookie_name) as peer,
        _SessionClient(integration_settings.session_cookie_name) as teacher,
        _SessionClient(integration_settings.session_cookie_name) as beta_student,
    ):
        assert owner.login(fixtures["student_a"]["username"], fixtures["password"]).status_code == 200
        assert peer.login(fixtures["student_peer"]["username"], fixtures["password"]).status_code == 200
        assert teacher.login(fixtures["teacher_a"]["username"], fixtures["password"]).status_code == 200
        assert beta_student.login(fixtures["student_b"]["username"], fixtures["password"]).status_code == 200

        assert (
            owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={
                    "language": "python3",
                    "source_code": "print(1)\n",
                    "stdin": "",
                    "problem_id": fixtures["draft_problem"]["id"],
                },
            ).status_code
            == 404
        )
        assert (
            owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={
                    "language": "python3",
                    "source_code": "print(1)\n",
                    "stdin": "",
                    "problem_id": fixtures["beta_problem"]["id"],
                },
            ).status_code
            == 404
        )

        assert (
            owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={"language": "ruby", "source_code": "puts 1", "stdin": ""},
            ).status_code
            == 422
        )
        assert (
            owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={"language": "python3", "source_code": "a" * (128 * 1024 + 1), "stdin": ""},
            ).status_code
            == 413
        )
        assert (
            owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={"language": "python3", "source_code": "print(1)", "stdin": "x" * (1024 * 1024 + 1)},
            ).status_code
            == 413
        )

        _clear_user_rate_state(redis_clients, student_id)
        with _SessionClient(integration_settings.session_cookie_name, base_url=sse_base) as nginx_owner:
            assert (
                nginx_owner.login(fixtures["student_a"]["username"], fixtures["password"]).status_code
                == 200
            )
            submit = nginx_owner.request(
                "POST",
                "/api/v1/custom-runs",
                json={
                    "language": "python3",
                    "source_code": "import time\ntime.sleep(0.3)\nprint('live-sse-ok')\n",
                    "stdin": "",
                },
            )
            assert submit.status_code == 202, submit.text
            job_id = submit.json()["job_id"]

            status_code, headers, events = nginx_owner.stream_sse(
                f"/api/v1/custom-runs/{job_id}/events",
                base_url=sse_base,
            )
            assert status_code == 200
            assert headers["content-type"].startswith("text/event-stream")
            assert headers.get("x-accel-buffering") == "no"
            assert "no-cache" in headers.get("cache-control", "")
            result_events = [payload for ev_name, payload in events if ev_name == "result"]
            assert len(result_events) == 1
            assert result_events[0]["status"] == "OK"
            assert result_events[0]["stdout"] == "live-sse-ok\n"

            cached_code, _cached_headers, cached_events = nginx_owner.stream_sse(
                f"/api/v1/custom-runs/{job_id}/events",
                base_url=sse_base,
            )
            assert cached_code == 200
            assert len(cached_events) == 1
            assert cached_events[0][0] == "result"
            assert cached_events[0][1]["stdout"] == "live-sse-ok\n"

            polled = nginx_owner.request("GET", f"/api/v1/custom-runs/{job_id}")
            assert polled.status_code == 200
            assert polled.json()["status"] == "OK"
            assert polled.json()["stdout"] == "live-sse-ok\n"

        for intruder in (peer, teacher, beta_student):
            assert intruder.request("GET", f"/api/v1/custom-runs/{job_id}").status_code == 404
            sse_status, _, _ = intruder.stream_sse(f"/api/v1/custom-runs/{job_id}/events")
            assert sse_status == 404

        with httpx.Client(timeout=10.0) as anon:
            assert anon.get(f"{_api_base_url()}/api/v1/custom-runs/{job_id}").status_code == 401
            assert anon.get(f"{_api_base_url()}/api/v1/custom-runs/{job_id}/events").status_code == 401


def test_custom_run_inflight_lock_cooldown_and_sliding_window_rate_limit(
    integration_settings: Settings,
    redis_clients: RedisClients,
    fixtures: dict[str, Any],
) -> None:
    user_id = fixtures["student_peer"]["id"]
    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(fixtures["student_peer"]["username"], fixtures["password"]).status_code == 200

        _clear_user_rate_state(redis_clients, user_id)
        slow_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={
                "language": "python3",
                "source_code": "import time\ntime.sleep(1.2)\nprint('done')\n",
                "stdin": "",
            },
        )
        assert slow_resp.status_code == 202
        slow_job_id = slow_resp.json()["job_id"]

        concurrent_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "python3", "source_code": "print(2)\n", "stdin": ""},
        )
        assert concurrent_resp.status_code == 429
        assert concurrent_resp.json()["code"] == "CUSTOM_RUN_IN_FLIGHT"
        retry_after = concurrent_resp.headers.get("retry-after")
        assert retry_after is not None and retry_after.isdigit() and int(retry_after) >= 1

        finished = _poll_until_terminal(client, slow_job_id)
        assert finished["status"] == "OK"
        assert redis_clients.cache.get(custom_run_inflight_key(user_id)) is None

        _clear_user_rate_state(redis_clients, user_id)
        fast_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "python3", "source_code": "print('fast')\n", "stdin": ""},
        )
        assert fast_resp.status_code == 202
        fast_done = _poll_until_terminal(client, fast_resp.json()["job_id"])
        assert fast_done["status"] == "OK"

        cooldown_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "python3", "source_code": "print('too-soon')\n", "stdin": ""},
        )
        assert cooldown_resp.status_code == 429
        assert cooldown_resp.json()["code"] == "CUSTOM_RUN_COOLDOWN"
        cd_retry = cooldown_resp.headers.get("retry-after")
        assert cd_retry is not None and cd_retry.isdigit() and int(cd_retry) >= 1

        _clear_user_rate_state(redis_clients, user_id)
        now_ms = int(time.time() * 1000)
        rate_key = custom_run_rate_limit_key(user_id)
        mapping = {f"{now_ms - 5000 - i * 1000}:cr_seed_{i}": now_ms - 5000 - i * 1000 for i in range(10)}
        redis_clients.cache.zadd(rate_key, mapping)
        redis_clients.cache.pexpire(rate_key, 120_000)

        window_resp = client.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "python3", "source_code": "print('over-quota')\n", "stdin": ""},
        )
        assert window_resp.status_code == 429
        assert window_resp.json()["code"] == "CUSTOM_RUN_RATE_LIMITED"
        win_retry = window_resp.headers.get("retry-after")
        assert win_retry is not None and win_retry.isdigit() and int(win_retry) >= 1

        _clear_user_rate_state(redis_clients, user_id)


def test_sse_disconnect_releases_async_redis_pool_and_unsubscribes_cleanly(
    integration_settings: Settings,
    db_engine: Engine,
    redis_clients: RedisClients,
    fixtures: dict[str, Any],
) -> None:
    import app.modules.custom_runs.router as cr_router

    cookie_name = integration_settings.session_cookie_name
    password = fixtures["password"]
    owner = fixtures["student_a"]
    other_org_user = fixtures["student_b"]

    with (
        _SessionClient(cookie_name) as owner_client,
        _SessionClient(cookie_name) as other_client,
    ):
        assert owner_client.login(owner["username"], password).status_code == 200
        assert other_client.login(other_org_user["username"], password).status_code == 200
        assert owner_client.session_id is not None
        assert other_client.session_id is not None
        owner_cookie_header = f"{cookie_name}={owner_client.session_id}".encode("latin-1")
        other_cookie_header = f"{cookie_name}={other_client.session_id}".encode("latin-1")

    suffix = secrets.token_hex(4)
    job_id = f"cr_sse_cancel_{suffix}"
    channel = custom_run_events_channel(job_id)
    record = CustomRunRecord(
        job_id=job_id,
        user_id=int(owner["id"]),
        org_id=int(fixtures["org_alpha_id"]),
        problem_id=None,
        language="python3",
        status="queued",
        time_limit_ms=2000,
        memory_limit_kb=262_144,
        created_at=utc_now_iso(),
    )
    save_custom_run_record(redis_clients.cache, record, ttl_seconds=60)

    session_factory = create_session_factory(db_engine)

    async def _verify_disconnect_and_cancel() -> None:
        async_cache = create_async_redis_cache(integration_settings)
        app = create_app(integration_settings)
        app.state.async_redis_cache = async_cache
        app.state.redis_clients = redis_clients
        app.state.session_factory = session_factory

        def _make_scope(headers: list[tuple[bytes, bytes]]) -> dict[str, Any]:
            return {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "GET",
                "path": f"/api/v1/custom-runs/{job_id}/events",
                "raw_path": f"/api/v1/custom-runs/{job_id}/events".encode(),
                "query_string": b"",
                "headers": headers,
                "app": app,
            }

        try:
            async def noop_receive() -> dict[str, Any]:
                return {"type": "http.disconnect"}

            # Real auth & ownership checks run end-to-end (no monkeypatch bypass):
            # unauthenticated -> 401, cross-org user -> 404, zero pool/pubsub leaks.
            with pytest.raises(ApiError) as unauth_exc:
                await cr_router.stream_custom_run_events(
                    job_id, Request(_make_scope([]), noop_receive)
                )
            assert unauth_exc.value.status_code == 401

            with pytest.raises(ApiError) as other_exc:
                await cr_router.stream_custom_run_events(
                    job_id,
                    Request(_make_scope([(b"cookie", other_cookie_header)]), noop_receive),
                )
            assert other_exc.value.status_code == 404
            assert len(async_cache.connection_pool._in_use_connections) == 0
            assert dict(redis_clients.cache.pubsub_numsub(channel))[channel] == 0

            status_sent = asyncio.Event()
            disconnect_gate = asyncio.Event()

            async def receive() -> dict[str, Any]:
                await disconnect_gate.wait()
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                if (
                    message.get("type") == "http.response.body"
                    and b"event: status" in message.get("body", b"")
                ):
                    status_sent.set()

            owner_scope = _make_scope([(b"cookie", owner_cookie_header)])
            request = Request(owner_scope, receive)
            response = await cr_router.stream_custom_run_events(job_id, request)

            async with anyio.create_task_group() as tg:
                async def _disconnect_after_status() -> None:
                    await asyncio.wait_for(status_sent.wait(), timeout=5.0)
                    await asyncio.sleep(0.05)
                    assert dict(redis_clients.cache.pubsub_numsub(channel))[channel] == 1
                    assert len(async_cache.connection_pool._in_use_connections) >= 1
                    disconnect_gate.set()

                tg.start_soon(_disconnect_after_status)
                await response(owner_scope, receive, send)

            assert len(async_cache.connection_pool._in_use_connections) == 0
            assert dict(redis_clients.cache.pubsub_numsub(channel))[channel] == 0

            async def idle_receive() -> dict[str, Any]:
                await asyncio.sleep(60.0)
                return {"type": "http.disconnect"}

            direct_request = Request(owner_scope, idle_receive)
            direct_response = await cr_router.stream_custom_run_events(job_id, direct_request)
            got_first_chunk = asyncio.Event()

            async def _consume() -> None:
                async for chunk in direct_response.body_iterator:
                    if isinstance(chunk, str) and "event: status" in chunk:
                        got_first_chunk.set()

            task = asyncio.create_task(_consume())
            await asyncio.wait_for(got_first_chunk.wait(), timeout=5.0)
            await asyncio.sleep(0.05)
            assert dict(redis_clients.cache.pubsub_numsub(channel))[channel] == 1
            assert len(async_cache.connection_pool._in_use_connections) >= 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            assert len(async_cache.connection_pool._in_use_connections) == 0
            assert dict(redis_clients.cache.pubsub_numsub(channel))[channel] == 0
        finally:
            await async_cache.aclose()

    try:
        asyncio.run(_verify_disconnect_and_cancel())
    finally:
        redis_clients.cache.delete(custom_run_key(job_id))


def test_atomic_terminal_write_lua_never_overwrites_first_verdict_under_concurrency(
    redis_clients: RedisClients,
) -> None:
    suffix = secrets.token_hex(4)
    created_keys: list[str] = []

    def _make_record(job_id: str, status: str = "queued", stdout: str = "", error: str | None = None) -> CustomRunRecord:
        return CustomRunRecord(
            job_id=job_id,
            user_id=9002,
            org_id=1,
            problem_id=None,
            language="python3",
            status=status,  # type: ignore[arg-type]
            time_limit_ms=2000,
            memory_limit_kb=262_144,
            created_at=utc_now_iso(),
            finished_at=utc_now_iso() if status not in ("queued", "running") else None,
            stdout=stdout,
            error_message=error,
        )

    try:
        seq_job = f"cr_lua_seq_{suffix}"
        created_keys.append(custom_run_key(seq_job))
        save_custom_run_record(redis_clients.cache, _make_record(seq_job, "queued"), ttl_seconds=60)
        redis_clients.cache.set(custom_run_inflight_key(9002), seq_job, ex=45)

        seq_channel = custom_run_events_channel(seq_job)
        pubsub = redis_clients.cache.pubsub(ignore_subscribe_messages=False)
        pubsub.subscribe(seq_channel)
        try:
            ack = pubsub.get_message(ignore_subscribe_messages=False, timeout=2.0)
            assert ack is not None and ack.get("type") == "subscribe"

            ok_ev = JudgeResultEvent(
                schema_version="1.0",
                job_id=seq_job,
                seq=1,
                event_type="finished",
                is_final=True,
                verdict="AC",
                error=None,
                compile=None,
                summary=None,
                exit_code=0,
                stdout="winner\n",
                stdout_truncated=False,
                stderr="",
                stderr_truncated=False,
                raw={},
            )
            se_ev = JudgeResultEvent(
                schema_version="1.0",
                job_id=seq_job,
                seq=2,
                event_type="finished",
                is_final=True,
                verdict="SE",
                error="late competing error",
                compile=None,
                summary=None,
                exit_code=None,
                stdout=None,
                stdout_truncated=False,
                stderr=None,
                stderr_truncated=False,
                raw={},
            )
            running_ev = JudgeResultEvent(
                schema_version="1.0",
                job_id=seq_job,
                seq=0,
                event_type="running",
                is_final=False,
                verdict=None,
                error=None,
                compile=None,
                summary=None,
                exit_code=None,
                stdout=None,
                stdout_truncated=False,
                stderr=None,
                stderr_truncated=False,
                raw={},
            )

            first = apply_custom_run_result(redis_clients.cache, ok_ev, result_ttl_seconds=60)
            second = apply_custom_run_result(redis_clients.cache, se_ev, result_ttl_seconds=60)
            third = apply_custom_run_result(redis_clients.cache, running_ev, result_ttl_seconds=60)

            assert first is not None and first.status == "OK"
            assert second is not None and second.status == "OK" and second.stdout == "winner\n"
            assert third is not None and third.status == "OK"
            stored = load_custom_run_record(redis_clients.cache, seq_job)
            assert stored is not None and stored.status == "OK" and stored.stdout == "winner\n"

            published_msgs: list[dict[str, Any]] = []
            for _ in range(5):
                msg = pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
                if msg is None:
                    break
                if msg.get("type") == "message":
                    published_msgs.append(json.loads(str(msg["data"])))
            assert len(published_msgs) == 1
            assert published_msgs[0]["status"] == "OK"
        finally:
            pubsub.unsubscribe(seq_channel)
            pubsub.close()

        for idx in range(15):
            race_job = f"cr_lua_race_{suffix}_{idx}"
            created_keys.append(custom_run_key(race_job))
            save_custom_run_record(redis_clients.cache, _make_record(race_job, "queued"), ttl_seconds=60)

            ok_rec = _make_record(race_job, "OK", stdout="ok-win\n")
            se_rec = _make_record(race_job, "SE", error="se-lose")
            barrier = threading.Barrier(2)
            outcomes: dict[str, bool] = {}

            def _writer(label: str, rec: CustomRunRecord) -> None:
                barrier.wait(timeout=5.0)
                outcomes[label] = save_custom_run_terminal_if_not_terminal(
                    redis_clients.cache,
                    rec,
                    ttl_seconds=60,
                )

            t1 = threading.Thread(target=_writer, args=("OK", ok_rec))
            t2 = threading.Thread(target=_writer, args=("SE", se_rec))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

            assert list(outcomes.values()).count(True) == 1
            assert list(outcomes.values()).count(False) == 1
            winner_status = "OK" if outcomes["OK"] else "SE"
            final_rec = load_custom_run_record(redis_clients.cache, race_job)
            assert final_rec is not None
            assert final_rec.status == winner_status

            tle_rec = _make_record(race_job, "TLE")
            assert (
                save_custom_run_terminal_if_not_terminal(
                    redis_clients.cache,
                    tle_rec,
                    ttl_seconds=60,
                )
                is False
            )
            after_tle = load_custom_run_record(redis_clients.cache, race_job)
            assert after_tle is not None and after_tle.status == winner_status
    finally:
        if created_keys:
            redis_clients.cache.delete(*created_keys)
        redis_clients.cache.delete(custom_run_inflight_key(9002))


def test_real_redis_xautoclaim_advances_past_empty_page_and_preserves_unhandled_job_types(
    redis_clients: RedisClients,
) -> None:
    suffix = secrets.token_hex(4)
    stream = f"test:judge:results:autoclaim:{suffix}"
    group = f"test-autoclaim-group-{suffix}"
    dispatched: list[str] = []

    dispatcher = ResultDispatcher()
    dispatcher.register("custom_run", lambda ev: dispatched.append(ev.job_id))
    consumer = JudgeResultConsumer(
        redis_mq=redis_clients.mq,
        stream=stream,
        group=group,
        dispatcher=dispatcher,
        consumer_name="recovery-worker",
        block_ms=10,
        autoclaim_idle_ms=150,
        autoclaim_interval_seconds=9999.0,
        autoclaim_count=1,
    )

    try:
        consumer.ensure_group()

        non_idle_ids: list[str] = []
        for idx in range(15):
            payload = json.dumps(
                {
                    "schema_version": "1.0",
                    "job_id": f"cr_nonidle_{idx}",
                    "seq": 1,
                    "event_type": "finished",
                    "is_final": True,
                    "verdict": "AC",
                }
            )
            non_idle_ids.append(str(redis_clients.mq.xadd(stream, {"payload": payload})))

        target_payload = json.dumps(
            {
                "schema_version": "1.0",
                "job_id": "cr_idle_page2",
                "seq": 1,
                "event_type": "finished",
                "is_final": True,
                "verdict": "AC",
            }
        )
        target_msg_id = str(redis_clients.mq.xadd(stream, {"payload": target_payload}))

        delivered = redis_clients.mq.xreadgroup(
            groupname=group,
            consumername="dead-worker",
            streams={stream: ">"},
            count=20,
        )
        assert delivered and len(delivered[0][1]) == 16

        time.sleep(0.25)

        redis_clients.mq.xclaim(
            stream,
            group,
            "live-worker",
            min_idle_time=0,
            message_ids=non_idle_ids,
            idle=0,
            justid=True,
        )

        probe = redis_clients.mq.xautoclaim(
            name=stream,
            groupname=group,
            consumername="probe-worker",
            min_idle_time=150,
            start_id="0-0",
            count=1,
        )
        assert probe[1] == []
        assert str(probe[0]) != "0-0"

        recovered = consumer.recover_idle_pending()
        assert recovered == 1
        assert dispatched == ["cr_idle_page2"]

        target_pending = redis_clients.mq.xpending_range(
            stream,
            group,
            min=target_msg_id,
            max=target_msg_id,
            count=1,
        )
        assert target_pending == []

        unhandled_payload = json.dumps(
            {
                "schema_version": "1.0",
                "job_id": "sub_unhandled_future",
                "seq": 1,
                "event_type": "finished",
                "is_final": True,
                "verdict": "AC",
            }
        )
        sub_msg_id = str(redis_clients.mq.xadd(stream, {"payload": unhandled_payload}))
        corrupt_msg_id = str(redis_clients.mq.xadd(stream, {"payload": "{not-valid-json"}))

        consumer._last_autoclaim_at = time.monotonic()
        consumer.poll_once()

        sub_pending = redis_clients.mq.xpending_range(
            stream,
            group,
            min=sub_msg_id,
            max=sub_msg_id,
            count=1,
        )
        assert len(sub_pending) == 1
        corrupt_pending = redis_clients.mq.xpending_range(
            stream,
            group,
            min=corrupt_msg_id,
            max=corrupt_msg_id,
            count=1,
        )
        assert corrupt_pending == []
    finally:
        redis_clients.mq.delete(stream)
