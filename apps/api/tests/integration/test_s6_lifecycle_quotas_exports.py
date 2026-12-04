from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import secrets
import struct
import threading
import time
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import RedisClients, create_redis_clients
from app.models import (
    Organization,
    OrgExport,
    Problem,
    Submission,
    TestcaseGenJob,
    User,
)
from app.models.org_user import utc_now
from app.modules.auth.passwords import hash_password
from app.modules.org_exports.service import purge_expired_org_exports
from app.modules.orgs.quotas import (
    DEFAULT_MAX_CLASSES,
    DEFAULT_MAX_CONCURRENT_SUBMISSIONS,
    DEFAULT_MAX_LOW_INFLIGHT,
    DEFAULT_MAX_STORAGE_BYTES,
    DEFAULT_MAX_STUDENTS,
    DEFAULT_MAX_TEACHERS,
    ORG_LIFECYCLE_EVENTS_CHANNEL,
    get_org_judge_inflight,
)
from app.modules.submissions.reconcile import reconcile_platform_counters

pytestmark = pytest.mark.integration

CPP_APLUSB_FAST = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""

CPP_APLUSB_SLOW = """#include <chrono>
#include <iostream>
#include <thread>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1200));
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


def _make_png(width: int = 8, height: int = 8) -> bytes:
    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    raw = b"".join(b"\x00" + (b"\x25\x63\xeb" * width) for _ in range(height))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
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

    def login(self, username: str, password: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
            headers=headers,
        )


@dataclass(frozen=True)
class S6Env:
    settings: Settings
    engine: Engine
    redis_clients: RedisClients
    suffix: str
    password: str
    super_admin: str
    super_admin_pw: str
    org_a_id: int
    org_b_id: int
    org_admin_a: str
    org_admin_b: str
    teacher_a: str
    student_a: str
    student_b: str


@pytest.fixture(scope="module")
def s6_env() -> Iterator[S6Env]:
    settings = Settings()
    engine = create_db_engine(settings)
    run_seed(engine, settings)
    redis_clients = create_redis_clients(settings)
    suffix = secrets.token_hex(4)
    password = f"S6TestPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(engine) as db:
        org_a = Organization(
            name=f"S6 Alpha {suffix}",
            slug=f"s6-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"S6 Beta {suffix}",
            slug=f"s6-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def _add_user(org_id: int, username: str, display_name: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=username,
                display_name=display_name,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        oa_a = _add_user(org_a.id, f"s6_oa_a_{suffix}", "Org Admin A", "org_admin")
        oa_b = _add_user(org_b.id, f"s6_oa_b_{suffix}", "Org Admin B", "org_admin")
        t_a = _add_user(org_a.id, f"s6_teach_a_{suffix}", "Teacher A", "teacher")
        s_a = _add_user(org_a.id, f"s6_stu_a_{suffix}", "Student A", "student")
        s_b = _add_user(org_b.id, f"s6_stu_b_{suffix}", "Student B", "student")
        db.commit()

        env = S6Env(
            settings=settings,
            engine=engine,
            redis_clients=redis_clients,
            suffix=suffix,
            password=password,
            super_admin=settings.bootstrap_super_admin_username,
            super_admin_pw=settings.bootstrap_super_admin_password.get_secret_value(),
            org_a_id=org_a.id,
            org_b_id=org_b.id,
            org_admin_a=oa_a.username,
            org_admin_b=oa_b.username,
            teacher_a=t_a.username,
            student_a=s_a.username,
            student_b=s_b.username,
        )

    try:
        yield env
    finally:
        redis_clients.close()
        engine.dispose()


def _create_problem_with_bundle(
    client: _SessionClient,
    *,
    title: str,
    visibility: str,
    acting_org_id: int | None = None,
    admin_endpoint: bool = False,
    time_limit_ms: int = 3000,
    asset_url: str | None = None,
    external_id: str | None = None,
) -> dict[str, Any]:
    headers = {"X-Acting-Org-Id": str(acting_org_id)} if acting_org_id is not None else {}
    desc = f"Compute $a + b$.{f' ![img]({asset_url})' if asset_url else ''}"
    payload = {
        "visibility": visibility,
        "difficulty": "easy",
        "source_platform": "local",
        "external_id": external_id,
        "time_limit_ms": time_limit_ms,
        "memory_limit_kb": 262144,
        "strict_limits": False,
        "tag_ids": [],
        "statements": [
            {
                "lang": "en",
                "title": title,
                "description_md": desc,
                "input_format_md": "Two integers $a, b$.",
                "output_format_md": "Single integer $a + b$.",
                "constraints_and_hints_md": "0 <= a, b <= 10^9",
                "samples": [{"input": "1 2\n", "output": "3\n"}],
                "is_original": True,
            }
        ],
    }
    base = "/api/v1/admin/problems" if admin_endpoint else "/api/v1/teach/problems"
    created = client.request("POST", base, json=payload, headers=headers)
    assert created.status_code == 201, created.text
    problem = created.json()
    pid = problem["id"]

    bundle_zip = _make_zip(
        {
            "1.in": b"1 2\n",
            "1.out": b"3\n",
            "2.in": b"10 25\n",
            "2.out": b"35\n",
        }
    )
    bundle_resp = client.request(
        "POST",
        f"{base}/{pid}/test-bundles",
        data={"checker_type": "standard", "provenance": "manual"},
        files={"file": ("bundle.zip", bundle_zip, "application/zip")},
        headers=headers,
    )
    assert bundle_resp.status_code == 201, bundle_resp.text

    pub = client.request("PATCH", f"{base}/{pid}", json={"status": "published"}, headers=headers)
    assert pub.status_code == 200, pub.text
    return pub.json()


def _wait_submission_terminal(
    engine: Engine,
    submission_id: int,
    *,
    timeout_seconds: float = 30.0,
) -> Submission:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with Session(engine) as db:
            row = db.get(Submission, submission_id)
            if row is not None and row.is_terminal:
                return row
        time.sleep(0.25)
    raise AssertionError(f"Submission {submission_id} did not reach terminal state within {timeout_seconds}s")


def test_s6_audit_logs_bidirectional_visibility_append_only_and_csv_export(s6_env: S6Env) -> None:
    cookie_name = s6_env.settings.session_cookie_name
    probe_ua = f"S6AuditProbe/{s6_env.suffix}"

    with (
        _SessionClient(cookie_name) as sa,
        _SessionClient(cookie_name) as oa_a,
        _SessionClient(cookie_name) as oa_b,
        _SessionClient(cookie_name) as teach_a,
        _SessionClient(cookie_name) as stu_a,
    ):
        assert sa.login(s6_env.super_admin, s6_env.super_admin_pw).status_code == 200
        assert oa_a.login(s6_env.org_admin_a, s6_env.password).status_code == 200
        assert oa_b.login(s6_env.org_admin_b, s6_env.password).status_code == 200
        assert teach_a.login(s6_env.teacher_a, s6_env.password).status_code == 200
        assert stu_a.login(s6_env.student_a, s6_env.password).status_code == 200

        req_headers = {
            "X-Acting-Org-Id": str(s6_env.org_a_id),
            "X-Forwarded-For": "203.0.113.88",
            "User-Agent": probe_ua,
        }
        assert sa.request("POST", "/api/v1/admin/acting-org/enter", json={"org_id": s6_env.org_a_id}, headers=req_headers).status_code == 200
        cls_resp = sa.request(
            "POST",
            "/api/v1/org/classes",
            json={"name": f"=SUM(1,2) Class {s6_env.suffix}"},
            headers=req_headers,
        )
        assert cls_resp.status_code == 201, cls_resp.text
        prob_create = oa_a.request(
            "POST",
            "/api/v1/teach/problems",
            json={
                "visibility": "org_only",
                "difficulty": "easy",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "statements": [
                    {
                        "lang": "en",
                        "title": f"Audit Direct Patch {s6_env.suffix}",
                        "description_md": "Sum two integers.",
                        "input_format_md": "a b",
                        "output_format_md": "a+b",
                        "constraints_and_hints_md": "1<=a,b<=10",
                        "samples": [{"input": "1 2\n", "output": "3\n"}],
                        "is_original": True,
                    }
                ],
            },
        )
        assert prob_create.status_code == 201, prob_create.text
        prob_code = prob_create.json()["problem_code"]
        direct_patch = sa.request(
            "PATCH",
            f"/api/v1/problems/{prob_code}",
            json={"difficulty": "medium"},
            headers={"X-Forwarded-For": "203.0.113.88", "User-Agent": probe_ua},
        )
        assert direct_patch.status_code == 200, direct_patch.text
        assert sa.request("POST", "/api/v1/admin/acting-org/exit", json={"org_id": s6_env.org_a_id}, headers=req_headers).status_code == 200

        oa_cls = oa_a.request("POST", "/api/v1/org/classes", json={"name": f"Native OrgA Class {s6_env.suffix}"})
        assert oa_cls.status_code == 201
        oa_b_cls = oa_b.request("POST", "/api/v1/org/classes", json={"name": f"OrgB Private Class {s6_env.suffix}"})
        assert oa_b_cls.status_code == 201

        assert teach_a.request("GET", "/api/v1/org/audit-logs").status_code == 403
        assert stu_a.request("GET", "/api/v1/org/audit-logs").status_code == 403
        assert oa_a.request("GET", "/api/v1/admin/audit-logs").status_code == 403
        assert oa_a.request("GET", "/api/v1/admin/audit-logs/export.csv").status_code == 403

        org_a_logs_resp = oa_a.request("GET", "/api/v1/org/audit-logs?page_size=100")
        assert org_a_logs_resp.status_code == 200, org_a_logs_resp.text
        org_a_items = org_a_logs_resp.json()["items"]
        assert org_a_items
        assert all(item["acting_org_id"] == s6_env.org_a_id for item in org_a_items)
        actions_seen = {item["action"] for item in org_a_items}
        assert "org_context.enter" in actions_seen
        assert "org_context.exit" in actions_seen
        assert "super_admin.org_write" in actions_seen
        assert "org.class_created" in actions_seen

        sa_write_rows = [
            item for item in org_a_items if item["action"] == "super_admin.org_write" and item["actor_role"] == "super_admin"
        ]
        assert sa_write_rows
        assert any(
            row["target_type"] == "problem" and row["target_id"] == prob_code
            for row in sa_write_rows
        )
        assert sa_write_rows[0]["user_agent"] == probe_ua
        assert sa_write_rows[0]["ip_address"] is not None

        org_b_logs_resp = oa_b.request("GET", "/api/v1/org/audit-logs?page_size=100")
        assert org_b_logs_resp.status_code == 200
        assert all(item["acting_org_id"] == s6_env.org_b_id for item in org_b_logs_resp.json()["items"])

        first_id = org_a_items[0]["id"]
        for method, path in (
            ("PUT", f"/api/v1/admin/audit-logs/{first_id}"),
            ("PATCH", f"/api/v1/admin/audit-logs/{first_id}"),
            ("DELETE", f"/api/v1/admin/audit-logs/{first_id}"),
            ("DELETE", "/api/v1/admin/audit-logs"),
            ("DELETE", f"/api/v1/org/audit-logs/{first_id}"),
            ("PATCH", "/api/v1/org/audit-logs"),
        ):
            r = sa.request(method, path)
            assert r.status_code in (404, 405), f"Unexpected {r.status_code} for {method} {path}"

        admin_filtered = sa.request(
            "GET",
            f"/api/v1/admin/audit-logs?acting_org_id={s6_env.org_a_id}&action=super_admin.org_write",
        )
        assert admin_filtered.status_code == 200
        assert admin_filtered.json()["total"] >= 1

        csv_resp = sa.request(
            "GET",
            f"/api/v1/admin/audit-logs/export.csv?acting_org_id={s6_env.org_a_id}",
        )
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers.get("content-type", "")
        csv_rows = list(csv.reader(io.StringIO(csv_resp.text)))
        assert csv_rows[0][0] == "id"
        assert len(csv_rows) >= 4
        for row in csv_rows[1:]:
            for cell in row:
                assert not cell.startswith(("=", "+", "-", "@")), f"Unescaped formula cell in CSV: {cell!r}"


def test_s6_org_lifecycle_draining_sessions_tokens_pubsub_inflight_judge_and_public_preservation(
    s6_env: S6Env,
) -> None:
    cookie_name = s6_env.settings.session_cookie_name
    suffix = secrets.token_hex(3)

    with (
        _SessionClient(cookie_name) as sa,
        _SessionClient(cookie_name) as oa_a,
        _SessionClient(cookie_name) as stu_a,
        _SessionClient(cookie_name) as stu_b,
    ):
        assert sa.login(s6_env.super_admin, s6_env.super_admin_pw).status_code == 200
        assert oa_a.login(s6_env.org_admin_a, s6_env.password).status_code == 200
        assert stu_a.login(s6_env.student_a, s6_env.password).status_code == 200
        assert stu_b.login(s6_env.student_b, s6_env.password).status_code == 200

        tok_resp = oa_a.request(
            "POST",
            "/api/v1/org/import-tokens",
            json={"name": f"Lifecycle Token {suffix}", "default_visibility": "org_only"},
        )
        assert tok_resp.status_code == 201, tok_resp.text
        bearer_token = tok_resp.json()["token"]

        org_problem = _create_problem_with_bundle(
            oa_a,
            title=f"Org A Draining Sum {suffix}",
            visibility="org_only",
            time_limit_ms=5000,
        )
        pub_problem = _create_problem_with_bundle(
            sa,
            title=f"Org A Contributed Public Sum {suffix}",
            visibility="platform_public",
            admin_endpoint=True,
            time_limit_ms=3000,
        )
        with Session(s6_env.engine) as db:
            db.execute(
                update(Organization)
                .where(Organization.id == s6_env.org_a_id)
                .values(max_low_inflight=1)
            )
            db.execute(
                update(Problem)
                .where(Problem.id == pub_problem["id"])
                .values(origin_org_id=s6_env.org_a_id)
            )
            oa_user = db.execute(select(User).where(User.username == s6_env.org_admin_a)).scalar_one()
            running_job = TestcaseGenJob(
                job_uuid=f"64646464-0002-4000-8000-{secrets.token_hex(6)}",
                problem_id=org_problem["id"],
                org_id=s6_env.org_a_id,
                triggered_by=oa_user.id,
                mode="ai_auto",
                status="analyzing",
                started_at=utc_now(),
            )
            queued_job = TestcaseGenJob(
                job_uuid=f"64646464-0001-4000-8000-{secrets.token_hex(6)}",
                problem_id=org_problem["id"],
                org_id=s6_env.org_a_id,
                triggered_by=oa_user.id,
                mode="ai_auto",
                status="queued",
            )
            db.add_all([running_job, queued_job])
            db.commit()
            queued_job_id = queued_job.id
            running_job_id = running_job.id

        received_events: list[dict[str, Any]] = []
        subscribed = threading.Event()
        stop_sub = threading.Event()

        def _pubsub_listener() -> None:
            pubsub = s6_env.redis_clients.cache.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(ORG_LIFECYCLE_EVENTS_CHANNEL)
            subscribed.set()
            try:
                deadline = time.monotonic() + 15.0
                while not stop_sub.is_set() and time.monotonic() < deadline:
                    msg = pubsub.get_message(timeout=0.2)
                    if msg and msg.get("type") == "message":
                        raw_data = msg.get("data")
                        if isinstance(raw_data, bytes):
                            raw_data = raw_data.decode("utf-8")
                        parsed = json.loads(str(raw_data))
                        received_events.append(parsed)
                        if parsed.get("org_id") == s6_env.org_a_id and parsed.get("status") == "suspended":
                            break
            finally:
                pubsub.close()

        listener_thread = threading.Thread(target=_pubsub_listener, daemon=True)
        listener_thread.start()
        assert subscribed.wait(timeout=5.0)
        time.sleep(0.15)

        inflight_resp = stu_a.request(
            "POST",
            f"/api/v1/problems/{org_problem['id']}/submissions",
            json={
                "language": "cpp20",
                "source_code": CPP_APLUSB_SLOW,
            },
        )
        assert inflight_resp.status_code == 202, inflight_resp.text
        inflight_sub_id = inflight_resp.json()["id"]

        suspend_resp = sa.request(
            "POST",
            f"/api/v1/admin/organizations/{s6_env.org_a_id}/status",
            json={"status": "suspended", "reason": "integration lifecycle drain check"},
        )
        assert suspend_resp.status_code == 200, suspend_resp.text
        suspend_body = suspend_resp.json()
        assert suspend_body["previous_status"] == "active"
        assert suspend_body["status"] == "suspended"
        assert suspend_body["revoked_sessions"] >= 2
        assert suspend_body["cancelled_testcase_gen_jobs"] >= 1
        assert suspend_body["published_lifecycle_event"] is True

        listener_thread.join(timeout=5.0)
        stop_sub.set()
        matching_events = [
            e for e in received_events if e.get("org_id") == s6_env.org_a_id and e.get("status") == "suspended"
        ]
        assert matching_events, f"Expected org:lifecycle:events pubsub message, got {received_events}"
        assert matching_events[0]["disconnect_websockets"] is True

        assert stu_a.request("GET", "/api/v1/auth/me").status_code == 401
        relogin = stu_a.login(s6_env.student_a, s6_env.password)
        assert relogin.status_code == 401
        assert relogin.json()["code"] == "ORG_INACTIVE"

        token_probe = httpx.post(
            f"{_api_base_url()}/api/v1/import/problems",
            headers={"Authorization": f"Bearer {bearer_token}"},
            json={"schema_version": "1.0", "problems": []},
            timeout=15.0,
        )
        assert token_probe.status_code == 401
        assert token_probe.json()["code"] == "ORG_INACTIVE"

        blocked_sub = sa.request(
            "POST",
            f"/api/v1/problems/{org_problem['id']}/submissions",
            json={"language": "cpp20", "source_code": CPP_APLUSB_FAST},
            headers={"X-Acting-Org-Id": str(s6_env.org_a_id)},
        )
        assert blocked_sub.status_code == 403
        assert blocked_sub.json()["code"] == "ORG_INACTIVE"

        blocked_cr = sa.request(
            "POST",
            "/api/v1/custom-runs",
            json={"language": "python3", "source_code": "print(1)\n", "stdin": ""},
            headers={"X-Acting-Org-Id": str(s6_env.org_a_id)},
        )
        assert blocked_cr.status_code == 403
        assert blocked_cr.json()["code"] == "ORG_INACTIVE"

        with Session(s6_env.engine) as db:
            q_row = db.get(TestcaseGenJob, queued_job_id)
            r_row = db.get(TestcaseGenJob, running_job_id)
            assert q_row is not None and q_row.status == "cancelled" and q_row.error_code == "ORG_INACTIVE"
            assert r_row is not None and r_row.status == "analyzing"
            r_row.status = "cancelled"
            r_row.finished_at = utc_now()
            db.commit()

        drained = _wait_submission_terminal(s6_env.engine, inflight_sub_id, timeout_seconds=35.0)
        assert drained.verdict == "AC", f"Expected in-flight submission to drain to AC, got {drained.verdict}"

        stu_b_sub = stu_b.request(
            "POST",
            f"/api/v1/problems/{pub_problem['id']}/submissions",
            json={
                "language": "cpp20",
                "source_code": CPP_APLUSB_FAST,
            },
        )
        assert stu_b_sub.status_code == 202, stu_b_sub.text
        stu_b_done = _wait_submission_terminal(s6_env.engine, stu_b_sub.json()["id"], timeout_seconds=30.0)
        assert stu_b_done.verdict == "AC"

        archive_resp = sa.request(
            "POST",
            f"/api/v1/admin/organizations/{s6_env.org_a_id}/status",
            json={"status": "archived", "reason": "end of contract"},
        )
        assert archive_resp.status_code == 200
        assert archive_resp.json()["status"] == "archived"

        default_list = sa.request("GET", "/api/v1/admin/organizations").json()
        assert all(org["id"] != s6_env.org_a_id for org in default_list)

        with_archived = sa.request("GET", "/api/v1/admin/organizations?include_archived=true").json()
        archived_match = [org for org in with_archived if org["id"] == s6_env.org_a_id]
        assert len(archived_match) == 1 and archived_match[0]["status"] == "archived"

        del_org_resp = sa.request("DELETE", f"/api/v1/admin/organizations/{s6_env.org_a_id}")
        assert del_org_resp.status_code in (404, 405)

        reactivate = sa.request(
            "POST",
            f"/api/v1/admin/organizations/{s6_env.org_a_id}/status",
            json={"status": "active", "reason": "restored"},
        )
        assert reactivate.status_code == 200
        assert reactivate.json()["status"] == "active"
        assert stu_a.login(s6_env.student_a, s6_env.password).status_code == 200


def test_s6_three_tier_quotas_entity_storage_reconcile_and_judge_fairness(s6_env: S6Env) -> None:
    cookie_name = s6_env.settings.session_cookie_name
    suffix = secrets.token_hex(4)

    with _SessionClient(cookie_name) as sa:
        assert sa.login(s6_env.super_admin, s6_env.super_admin_pw).status_code == 200

        created_org_resp = sa.request(
            "POST",
            "/api/v1/admin/organizations",
            json={
                "name": f"Quota Org {suffix}",
                "slug": f"quota-org-{suffix}",
                "timezone": "Asia/Shanghai",
                "initial_admin": {
                    "username": f"quota_oa_{suffix}",
                    "display_name": "Quota Admin",
                    "initial_password": s6_env.password,
                },
            },
        )
        assert created_org_resp.status_code == 201, created_org_resp.text
        org_id = created_org_resp.json()["organization"]["id"]

        with Session(s6_env.engine) as db:
            db.execute(
                update(User)
                .where(User.username == f"quota_oa_{suffix}")
                .values(must_change_password=False)
            )
            db.commit()

        admin_quotas = sa.request("GET", f"/api/v1/admin/organizations/{org_id}/quotas")
        assert admin_quotas.status_code == 200
        q_defaults = admin_quotas.json()
        assert q_defaults["max_students"] == DEFAULT_MAX_STUDENTS
        assert q_defaults["max_teachers"] == DEFAULT_MAX_TEACHERS
        assert q_defaults["max_classes"] == DEFAULT_MAX_CLASSES
        assert q_defaults["max_storage_bytes"] == DEFAULT_MAX_STORAGE_BYTES
        assert q_defaults["max_concurrent_submissions"] == DEFAULT_MAX_CONCURRENT_SUBMISSIONS
        assert q_defaults["max_low_inflight"] == DEFAULT_MAX_LOW_INFLIGHT

        tight_resp = sa.request(
            "PATCH",
            f"/api/v1/admin/organizations/{org_id}/quotas",
            json={
                "max_students": 2,
                "max_teachers": 1,
                "max_classes": 1,
                "max_concurrent_submissions": 1,
                "max_low_inflight": 1,
            },
        )
        assert tight_resp.status_code == 200, tight_resp.text

        with _SessionClient(cookie_name) as oa_q:
            assert oa_q.login(f"quota_oa_{suffix}", s6_env.password).status_code == 200
            org_q = oa_q.request("GET", "/api/v1/org/quotas")
            assert org_q.status_code == 200
            assert org_q.json()["max_students"] == 2
            assert org_q.json()["max_concurrent_submissions"] == 1

            t1 = oa_q.request(
                "POST",
                "/api/v1/org/teachers",
                json={"username": f"qt1_{suffix}", "display_name": "Teacher One"},
            )
            assert t1.status_code == 201, t1.text
            t2 = oa_q.request(
                "POST",
                "/api/v1/org/teachers",
                json={"username": f"qt2_{suffix}", "display_name": "Teacher Two"},
            )
            assert t2.status_code == 422 and t2.json()["code"] == "QUOTA_EXCEEDED"

            c1 = oa_q.request("POST", "/api/v1/org/classes", json={"name": "Class One"})
            assert c1.status_code == 201
            c1_id = c1.json()["id"]
            c2 = oa_q.request("POST", "/api/v1/org/classes", json={"name": "Class Two"})
            assert c2.status_code == 422 and c2.json()["code"] == "QUOTA_EXCEEDED"

            s1 = oa_q.request(
                "POST",
                "/api/v1/org/students",
                json={
                    "username": f"qs1_{suffix}",
                    "display_name": "Student One",
                    "initial_password": s6_env.password,
                },
            )
            assert s1.status_code == 201, s1.text

            bulk_csv = f"username,display_name\nqs_b1_{suffix},Bulk One\nqs_b2_{suffix},Bulk Two\n".encode("utf-8")
            bulk_resp = oa_q.request(
                "POST",
                f"/api/v1/teach/classes/{c1_id}/students/bulk-import",
                files={"file": ("bulk.csv", bulk_csv, "text/csv")},
            )
            assert bulk_resp.status_code == 422 and bulk_resp.json()["code"] == "QUOTA_EXCEEDED"
            with Session(s6_env.engine) as db:
                stu_count = db.execute(
                    select(User).where(User.org_id == org_id, User.role == "student")
                ).scalars().all()
                assert len(stu_count) == 1

            s2 = oa_q.request(
                "POST",
                "/api/v1/org/students",
                json={
                    "username": f"qs2_{suffix}",
                    "display_name": "Student Two",
                    "initial_password": s6_env.password,
                },
            )
            assert s2.status_code == 201, s2.text
            s3 = oa_q.request(
                "POST",
                "/api/v1/org/students",
                json={"username": f"qs3_{suffix}", "display_name": "Student Three"},
            )
            assert s3.status_code == 422 and s3.json()["code"] == "QUOTA_EXCEEDED"

            assert (
                sa.request(
                    "PATCH",
                    f"/api/v1/admin/organizations/{org_id}/quotas",
                    json={"max_students": None},
                ).status_code
                == 200
            )
            s3_ok = oa_q.request(
                "POST",
                "/api/v1/org/students",
                json={"username": f"qs3_{suffix}", "display_name": "Student Three"},
            )
            assert s3_ok.status_code == 201, s3_ok.text

            png_data = _make_png(16, 16)
            asset_resp = oa_q.request(
                "POST",
                "/api/v1/assets",
                files={"file": ("diagram.png", png_data, "image/png")},
            )
            assert asset_resp.status_code == 201, asset_resp.text
            asset_url = asset_resp.json()["url"]

            prob = _create_problem_with_bundle(
                oa_q,
                title=f"Quota Storage Problem {suffix}",
                visibility="org_only",
                time_limit_ms=5000,
                asset_url=asset_url,
            )

            usage_after = oa_q.request("GET", "/api/v1/org/quotas").json()
            used_bytes = usage_after["storage_used_bytes"]
            assert used_bytes > len(png_data)

            assert (
                sa.request(
                    "PATCH",
                    f"/api/v1/admin/organizations/{org_id}/quotas",
                    json={"max_storage_bytes": used_bytes + 5},
                ).status_code
                == 200
            )

            over_asset = oa_q.request(
                "POST",
                "/api/v1/assets",
                files={"file": ("blocked.png", png_data, "image/png")},
            )
            assert over_asset.status_code == 422
            assert over_asset.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

            over_bundle = oa_q.request(
                "POST",
                f"/api/v1/teach/problems/{prob['id']}/test-bundles",
                data={"checker_type": "standard", "provenance": "manual"},
                files={"file": ("b2.zip", _make_zip({"1.in": b"1 2\n", "1.out": b"3\n"}), "application/zip")},
            )
            assert over_bundle.status_code == 422
            assert over_bundle.json()["code"] == "STORAGE_QUOTA_EXCEEDED"

            with Session(s6_env.engine) as db:
                db.execute(
                    update(User)
                    .where(User.username.in_((f"qs1_{suffix}", f"qs2_{suffix}")))
                    .values(must_change_password=False)
                )
                db.execute(
                    update(Organization)
                    .where(Organization.id == org_id)
                    .values(storage_used_bytes=999_999)
                )
                db.commit()
                reconcile_platform_counters(db)
                refreshed_org = db.get(Organization, org_id)
                assert refreshed_org is not None
                assert refreshed_org.storage_used_bytes == used_bytes

            with _SessionClient(cookie_name) as stu1, _SessionClient(cookie_name) as stu2:
                assert stu1.login(f"qs1_{suffix}", s6_env.password).status_code == 200
                assert stu2.login(f"qs2_{suffix}", s6_env.password).status_code == 200

                ws_file = stu1.request(
                    "POST",
                    "/api/v1/workspace/files",
                    json={"name": "main.cpp", "language": "cpp20", "content": CPP_APLUSB_FAST},
                )
                assert ws_file.status_code == 201, ws_file.text

                sub1 = stu1.request(
                    "POST",
                    f"/api/v1/problems/{prob['id']}/submissions",
                    json={"language": "cpp20", "source_code": CPP_APLUSB_SLOW},
                )
                assert sub1.status_code == 202, sub1.text
                sub1_id = sub1.json()["id"]

                sub2_burst = stu2.request(
                    "POST",
                    f"/api/v1/problems/{prob['id']}/submissions",
                    json={"language": "cpp20", "source_code": CPP_APLUSB_FAST},
                )
                assert sub2_burst.status_code == 429, sub2_burst.text
                assert sub2_burst.json()["code"] == "ORG_JUDGE_CONCURRENCY_EXCEEDED"
                assert sub2_burst.headers.get("retry-after") == "3"

                cr_burst = stu2.request(
                    "POST",
                    "/api/v1/custom-runs",
                    json={"language": "python3", "source_code": "print(7)\n", "stdin": ""},
                )
                assert cr_burst.status_code == 429, cr_burst.text
                assert cr_burst.json()["code"] == "ORG_JUDGE_CONCURRENCY_EXCEEDED"
                assert cr_burst.headers.get("retry-after") == "3"

                sub1_done = _wait_submission_terminal(s6_env.engine, sub1_id, timeout_seconds=35.0)
                assert sub1_done.verdict == "AC"

                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and get_org_judge_inflight(s6_env.redis_clients.cache, org_id) > 0:
                    time.sleep(0.1)
                assert get_org_judge_inflight(s6_env.redis_clients.cache, org_id) == 0

                sub2_after = stu2.request(
                    "POST",
                    f"/api/v1/problems/{prob['id']}/submissions",
                    json={"language": "cpp20", "source_code": CPP_APLUSB_FAST},
                )
                assert sub2_after.status_code == 202, sub2_after.text
                sub2_done = _wait_submission_terminal(s6_env.engine, sub2_after.json()["id"], timeout_seconds=30.0)
                assert sub2_done.verdict == "AC"


def test_s6_org_exports_24h_zip_roundtrip_isolation_archived_admin_and_gc(s6_env: S6Env) -> None:
    cookie_name = s6_env.settings.session_cookie_name
    suffix = secrets.token_hex(4)

    with (
        _SessionClient(cookie_name) as sa,
        _SessionClient(cookie_name) as oa_b,
    ):
        assert sa.login(s6_env.super_admin, s6_env.super_admin_pw).status_code == 200
        assert oa_b.login(s6_env.org_admin_b, s6_env.password).status_code == 200

        org_resp = sa.request(
            "POST",
            "/api/v1/admin/organizations",
            json={
                "name": f"Export Org {suffix}",
                "slug": f"export-org-{suffix}",
                "timezone": "Asia/Shanghai",
                "initial_admin": {
                    "username": f"exp_oa_{suffix}",
                    "display_name": "Export Org Admin",
                    "initial_password": s6_env.password,
                },
            },
        )
        assert org_resp.status_code == 201, org_resp.text
        org_e_id = org_resp.json()["organization"]["id"]

        with Session(s6_env.engine) as db:
            db.execute(
                update(User)
                .where(User.username == f"exp_oa_{suffix}")
                .values(must_change_password=False)
            )
            db.commit()

        with _SessionClient(cookie_name) as oa_e:
            assert oa_e.login(f"exp_oa_{suffix}", s6_env.password).status_code == 200

            cls_resp = oa_e.request("POST", "/api/v1/org/classes", json={"name": f"Export Class {suffix}"})
            assert cls_resp.status_code == 201
            cls_id = cls_resp.json()["id"]

            stu_resp = oa_e.request(
                "POST",
                "/api/v1/org/students",
                json={
                    "username": f"exp_stu_{suffix}",
                    "display_name": "Export Student",
                    "initial_password": s6_env.password,
                    "class_ids": [cls_id],
                },
            )
            assert stu_resp.status_code == 201, stu_resp.text
            with Session(s6_env.engine) as db:
                db.execute(
                    update(User)
                    .where(User.username == f"exp_stu_{suffix}")
                    .values(must_change_password=False)
                )
                db.commit()

            att_resp = oa_e.request(
                "POST",
                f"/api/v1/teach/classes/{cls_id}/attendance-sessions",
                json={"title": "Day 1 Roll Call", "duration_minutes": 30, "late_grace_minutes": 10},
            )
            assert att_resp.status_code == 201, att_resp.text

            png_data = _make_png(6, 6)
            asset_resp = oa_e.request(
                "POST",
                "/api/v1/assets",
                files={"file": ("fig.png", png_data, "image/png")},
            )
            assert asset_resp.status_code == 201
            prob = _create_problem_with_bundle(
                oa_e,
                title=f"Exportable Problem {suffix}",
                visibility="org_only",
                asset_url=asset_resp.json()["url"],
                external_id=f"EXP_EXT_{suffix}",
            )

            with _SessionClient(cookie_name) as stu_e:
                assert stu_e.login(f"exp_stu_{suffix}", s6_env.password).status_code == 200
                sub_resp = stu_e.request(
                    "POST",
                    f"/api/v1/problems/{prob['id']}/submissions",
                    json={"language": "cpp20", "source_code": CPP_APLUSB_FAST},
                )
                assert sub_resp.status_code == 202, sub_resp.text
                done = _wait_submission_terminal(s6_env.engine, sub_resp.json()["id"], timeout_seconds=30.0)
                assert done.verdict == "AC"

            create_exp = oa_e.request("POST", "/api/v1/org/exports")
            assert create_exp.status_code == 201, create_exp.text
            public_id = create_exp.json()["public_id"]

            exp_detail: dict[str, Any] = {}
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                poll = oa_e.request("GET", f"/api/v1/org/exports/{public_id}")
                assert poll.status_code == 200
                exp_detail = poll.json()
                if exp_detail["status"] == "ready":
                    break
                assert exp_detail["status"] in ("queued", "running"), exp_detail
                time.sleep(0.5)
            assert exp_detail.get("status") == "ready", f"Export did not finish: {exp_detail}"
            assert exp_detail["size_bytes"] > 0
            assert len(exp_detail["sha256"]) == 64
            assert exp_detail["expires_at"] is not None

            assert oa_b.request("GET", f"/api/v1/org/exports/{public_id}").status_code == 404
            assert oa_b.request("GET", f"/api/v1/org/exports/{public_id}/download").status_code == 404

            dl = oa_e.request("GET", f"/api/v1/org/exports/{public_id}/download")
            assert dl.status_code == 200
            assert "no-store" in dl.headers.get("cache-control", "")
            raw_zip = dl.content
            assert hashlib.sha256(raw_zip).hexdigest() == exp_detail["sha256"]
            assert b"password_hash" not in raw_zip
            assert b"$argon2" not in raw_zip

            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                names = set(zf.namelist())
                assert {
                    "manifest.json",
                    "organization.json",
                    "classes.json",
                    "users.json",
                    "problems/problems.json",
                    "attendance/sessions.json",
                    "attendance/records.json",
                    "attendance/audit_logs.json",
                    "submissions/submissions.json",
                }.issubset(names)
                users_doc = json.loads(zf.read("users.json").decode("utf-8"))
                assert len(users_doc) == 2
                assert all("password_hash" not in u for u in users_doc)
                subs_doc = json.loads(zf.read("submissions/submissions.json").decode("utf-8"))
                assert len(subs_doc) == 1 and subs_doc[0]["verdict"] == "AC"

            reimport = oa_b.request(
                "POST",
                "/api/v1/teach/problems/import",
                data={"visibility": "org_only", "on_conflict": "skip"},
                files={"file": ("org-export.zip", raw_zip, "application/zip")},
            )
            assert reimport.status_code == 200, reimport.text
            reimport_body = reimport.json()
            assert reimport_body["created"] == 1, reimport_body
            assert reimport_body["failed"] == 0, reimport_body
            assert reimport_body["items"][0]["has_test_bundle"] is True

        assert (
            sa.request(
                "POST",
                f"/api/v1/admin/organizations/{org_e_id}/status",
                json={"status": "archived", "reason": "offboarding"},
            ).status_code
            == 200
        )

        admin_exp = sa.request("POST", f"/api/v1/admin/organizations/{org_e_id}/exports")
        assert admin_exp.status_code == 201, admin_exp.text
        admin_pub_id = admin_exp.json()["public_id"]

        deadline = time.monotonic() + 30.0
        ready_admin: dict[str, Any] = {}
        while time.monotonic() < deadline:
            poll = sa.request("GET", f"/api/v1/admin/organizations/{org_e_id}/exports/{admin_pub_id}")
            assert poll.status_code == 200
            ready_admin = poll.json()
            if ready_admin["status"] == "ready":
                break
            time.sleep(0.5)
        assert ready_admin.get("status") == "ready", ready_admin

        admin_dl = sa.request(
            "GET",
            f"/api/v1/admin/organizations/{org_e_id}/exports/{admin_pub_id}/download",
        )
        assert admin_dl.status_code == 200
        assert hashlib.sha256(admin_dl.content).hexdigest() == ready_admin["sha256"]

        with Session(s6_env.engine) as db:
            exp_row = db.execute(select(OrgExport).where(OrgExport.public_id == public_id)).scalar_one()
            expected_path = Path(s6_env.settings.exports_dir) / (exp_row.file_rel_path or "")
            assert expected_path.is_file()
            exp_row.expires_at = utc_now() - dt.timedelta(minutes=5)
            db.commit()

            purged = purge_expired_org_exports(db, s6_env.settings.exports_dir)
            assert purged >= 1
            assert not expected_path.exists()
            db.refresh(exp_row)
            assert exp_row.status == "expired"
            assert exp_row.file_rel_path is None

        gone = sa.request(
            "GET",
            f"/api/v1/admin/organizations/{org_e_id}/exports/{public_id}/download",
        )
        assert gone.status_code == 410
        assert gone.json()["code"] == "EXPORT_EXPIRED"

        audit_check = sa.request(
            "GET",
            f"/api/v1/admin/audit-logs?acting_org_id={org_e_id}&page_size=100",
        )
        assert audit_check.status_code == 200
        audit_actions = {row["action"] for row in audit_check.json()["items"]}
        assert "org_export.created" in audit_actions
        assert "org_export.downloaded" in audit_actions
