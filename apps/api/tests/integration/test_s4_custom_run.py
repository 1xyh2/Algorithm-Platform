from __future__ import annotations

import json
import os
import secrets
import time
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    Organization,
    Problem,
    ProblemStatement,
    TestBundle,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.custom_runs.store import (
    custom_run_inflight_key,
    custom_run_key,
    custom_run_rate_limit_key,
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
            assert "submissions" not in tables_before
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
