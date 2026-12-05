from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
import websockets
from sqlalchemy import func, inspect, select, text
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.core.clock import TEST_CLOCK_REDIS_KEY
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.redis_clients import create_async_redis_realtime, create_redis_clients
from app.modules.live_sessions.redis_store import AsyncLiveSessionStore, SyncLiveSessionStore
from app.models import (
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestTargetClass,
    LiveSession,
    LiveWhiteboardSnapshot,
    MediaAsset,
    Organization,
    Submission,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.custom_runs.store import custom_run_rate_limit_key
from app.modules.problems.asset_gc import sweep_orphan_pending_assets
from app.modules.problems.asset_storage import AssetStorage

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")
API2_URL = os.environ.get("INTEGRATION_API2_URL", "http://api-2:8000").rstrip("/")
NGINX_URL = os.environ.get("INTEGRATION_NGINX_URL", "http://nginx:80").rstrip("/")
NGINX_PUBLIC_PORT = int(os.environ.get("INTEGRATION_NGINX_PUBLIC_PORT", "18580"))
MOCK_WEBHOOK_ADMIN_URL = os.environ.get("MOCK_WEBHOOK_ADMIN_URL", "http://mock-webhook:9099").rstrip("/")
SUPER_ADMIN_USERNAME = os.environ.get("BOOTSTRAP_SUPER_ADMIN_USERNAME", "admin")
SUPER_ADMIN_PASSWORD = os.environ.get("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "")

CPP_ADD_SOURCE = """#include <iostream>
int main() {
    long long a = 0, b = 0;
    if (std::cin >> a >> b) {
        std::cout << (a + b) << "\\n";
    }
    return 0;
}
"""

MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _http_to_ws(base_url: str) -> tuple[str, str]:
    parsed = urlparse(base_url)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return f"{ws_scheme}://{parsed.netloc}", origin


def _login_session(base_url: str, username: str, password: str) -> tuple[httpx.Client, str]:
    client = httpx.Client(base_url=base_url, timeout=20.0, follow_redirects=False)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
    cookie_val = client.cookies.get("algo_session")
    assert cookie_val, "missing algo_session cookie"
    return client, cookie_val


def _ws_headers(cookie_val: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {"Cookie": f"algo_session={cookie_val}"}
    if extra:
        headers.update(extra)
    return headers


def _frame(msg_type: str, payload: dict[str, Any], seq: int = 1) -> str:
    return json.dumps({"v": 1, "type": msg_type, "seq": seq, "payload": payload})


async def _recv_type(
    ws: Any,
    expected_type: str,
    *,
    timeout: float = 8.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    seen: list[dict[str, Any]] = []
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise AssertionError(
                f"Timed out waiting for WS message type {expected_type!r}; saw {[m.get('type') for m in seen]}"
            )
        raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        msg = json.loads(raw)
        seen.append(msg)
        if msg.get("type") == expected_type:
            return msg


async def _drain_expect_none(
    ws: Any,
    forbidden_types: set[str],
    *,
    window_seconds: float = 0.6,
) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    deadline = time.monotonic() + window_seconds
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return seen
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        except asyncio.TimeoutError:
            return seen
        msg = json.loads(raw)
        seen.append(msg)
        assert msg.get("type") not in forbidden_types, (
            f"Received forbidden WS message type {msg.get('type')!r}: {msg}"
        )


def _seed_two_orgs(prefix: str) -> dict[str, Any]:
    settings = Settings()
    engine = create_db_engine(settings)
    sf = create_session_factory(engine)
    pw = "LiveTestPass#2026"
    pw_hash = hash_password(pw)
    try:
        with sf() as db:
            org1 = Organization(name=f"Live Org 1 {prefix}", slug=f"live-org1-{prefix}", timezone="UTC", status="active")
            org2 = Organization(name=f"Live Org 2 {prefix}", slug=f"live-org2-{prefix}", timezone="UTC", status="active")
            db.add_all([org1, org2])
            db.flush()

            def _mk_user(org_id: int, uname: str, dname: str, role: str) -> User:
                u = User(
                    org_id=org_id,
                    username=uname,
                    display_name=dname,
                    password_hash=pw_hash,
                    role=role,
                    status="active",
                    must_change_password=False,
                )
                db.add(u)
                db.flush()
                return u

            t1 = _mk_user(org1.id, f"{prefix}_t1", "Teacher One", "teacher")
            t2 = _mk_user(org1.id, f"{prefix}_t2", "Teacher Two", "teacher")
            t_unassigned = _mk_user(org1.id, f"{prefix}_tun", "Teacher Unassigned", "teacher")
            s1 = _mk_user(org1.id, f"{prefix}_s1", "Alice SecretName", "student")
            s2 = _mk_user(org1.id, f"{prefix}_s2", "Bob Bystander", "student")
            s_out = _mk_user(org1.id, f"{prefix}_sout", "Charlie Unenrolled", "student")
            t_org2 = _mk_user(org2.id, f"{prefix}_torg2", "Org2 Teacher", "teacher")
            s_org2 = _mk_user(org2.id, f"{prefix}_sorg2", "Org2 Student", "student")

            cls1 = Classroom(org_id=org1.id, name=f"OI Class 1 {prefix}", status="active")
            cls2 = Classroom(org_id=org1.id, name=f"OI Class 2 {prefix}", status="active")
            db.add_all([cls1, cls2])
            db.flush()

            db.add_all(
                [
                    ClassTeacher(class_id=cls1.id, teacher_id=t1.id, org_id=org1.id, is_lead=True),
                    ClassTeacher(class_id=cls1.id, teacher_id=t2.id, org_id=org1.id, is_lead=False),
                    ClassTeacher(class_id=cls2.id, teacher_id=t1.id, org_id=org1.id, is_lead=True),
                    ClassStudent(class_id=cls1.id, student_id=s1.id, org_id=org1.id),
                    ClassStudent(class_id=cls1.id, student_id=s2.id, org_id=org1.id),
                    ClassStudent(class_id=cls2.id, student_id=s1.id, org_id=org1.id),
                ]
            )
            db.commit()
            return {
                "password": pw,
                "org1_id": org1.id,
                "org2_id": org2.id,
                "cls1_id": cls1.id,
                "cls2_id": cls2.id,
                "t1": (t1.id, t1.username),
                "t2": (t2.id, t2.username),
                "t_unassigned": (t_unassigned.id, t_unassigned.username),
                "s1": (s1.id, s1.username, s1.display_name),
                "s2": (s2.id, s2.username, s2.display_name),
                "s_out": (s_out.id, s_out.username),
                "t_org2": (t_org2.id, t_org2.username),
                "s_org2": (s_org2.id, s_org2.username),
            }
    finally:
        engine.dispose()


def _wait_until(predicate: Any, *, timeout_seconds: float = 20.0, interval: float = 0.4) -> Any:
    deadline = time.monotonic() + timeout_seconds
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"Condition not met within {timeout_seconds}s (last={last!r})")


def _parse_metric(text_body: str, metric_name: str) -> float | None:
    prefix = f"{metric_name} "
    for line in text_body.splitlines():
        if line.startswith(prefix):
            return float(line.rsplit(" ", 1)[1])
    return None


def test_schema_36_tables_zero_triggers_and_single_active_session_concurrency() -> None:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names()) - {"alembic_version"}
        assert len(tables) == 36, f"Expected 36 tables, got {len(tables)}: {sorted(tables)}"
        assert {"live_sessions", "live_whiteboard_snapshots"} <= tables
        with engine.connect() as conn:
            revs = list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all())
            assert revs == ["20261206_0015"], f"Unexpected alembic_version: {revs}"
            triggers = conn.execute(
                text("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()")
            ).scalar_one()
            assert triggers == 0
            gen_col = conn.execute(
                text(
                    "SELECT EXTRA FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'live_sessions' AND COLUMN_NAME = 'active_flag'"
                )
            ).scalar_one()
            assert "STORED GENERATED" in str(gen_col).upper()
            att_fks = [fk["name"] for fk in insp.get_foreign_keys("attendance_sessions")]
            assert "fk_attendance_sessions_live_session_id_live_sessions" in att_fks
    finally:
        engine.dispose()

    fx = _seed_two_orgs(f"s8conc_{uuid.uuid4().hex[:6]}")
    t1_client, _ = _login_session(API_URL, fx["t1"][1], fx["password"])
    try:
        def _attempt_create(_idx: int) -> httpx.Response:
            with httpx.Client(
                base_url=API_URL,
                cookies={"algo_session": t1_client.cookies["algo_session"]},
                timeout=15.0,
            ) as c:
                return c.post(
                    "/api/v1/live-sessions",
                    json={
                        "class_id": fx["cls1_id"],
                        "title": "Concurrency Test",
                        "create_attendance_session": {"duration_minutes": 15, "late_grace_minutes": 5},
                    },
                )

        with ThreadPoolExecutor(max_workers=5) as pool:
            responses = list(pool.map(_attempt_create, range(5)))

        codes = sorted(r.status_code for r in responses)
        assert codes == [201, 409, 409, 409, 409], f"Expected 1x201 + 4x409, got {codes}"
        winner = next(r for r in responses if r.status_code == 201).json()
        assert winner["attendance_session_id"] is not None
        assert winner["attendance_session"]["live_session_id"] == winner["id"]

        extra_att = t1_client.post(
            f"/api/v1/live-sessions/{winner['public_id']}/attendance",
            json={"title": "Second Roll Call", "duration_minutes": 10},
        )
        assert extra_att.status_code == 201
        assert extra_att.json()["live_session_id"] == winner["id"]

        end1 = t1_client.post(f"/api/v1/live-sessions/{winner['public_id']}/end")
        assert end1.status_code == 200
        assert end1.json()["status"] == "ended"
        assert end1.json()["already_ended"] is False

        end2 = t1_client.post(f"/api/v1/live-sessions/{winner['public_id']}/end")
        assert end2.status_code == 200
        assert end2.json()["already_ended"] is True

        restarted = t1_client.post(
            "/api/v1/live-sessions",
            json={"class_id": fx["cls1_id"], "title": "Session Two"},
        )
        assert restarted.status_code == 201
        t1_client.post(f"/api/v1/live-sessions/{restarted.json()['public_id']}/end")
    finally:
        t1_client.close()


def test_ws_handshake_cswsh_auth_cross_org_non_enrolled_nginx_and_exam_mode() -> None:
    fx = _seed_two_orgs(f"s8sec_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    s_out_c, s_out_cookie = _login_session(API_URL, fx["s_out"][1], fx["password"])
    t_un_c, t_un_cookie = _login_session(API_URL, fx["t_unassigned"][1], fx["password"])
    s_org2_c, s_org2_cookie = _login_session(API_URL, fx["s_org2"][1], fx["password"])
    t_org2_c, t_org2_cookie = _login_session(API_URL, fx["t_org2"][1], fx["password"])
    sa_c, sa_cookie = _login_session(API_URL, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)

    try:
        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Security Session"})
        assert created.status_code == 201
        pub = created.json()["public_id"]

        assert s_org2_c.get(f"/api/v1/live-sessions/{pub}").status_code == 404
        assert t_org2_c.get(f"/api/v1/live-sessions/{pub}").status_code == 404
        assert s_out_c.get(f"/api/v1/live-sessions/{pub}").status_code == 403
        assert t_un_c.get(f"/api/v1/live-sessions/{pub}").status_code == 403
        assert s1_c.get(f"/api/v1/live-sessions/{pub}").status_code == 200

        ws_base, api_origin = _http_to_ws(API_URL)
        nginx_ws_base, nginx_origin = _http_to_ws(NGINX_URL)

        async def _run_security_checks() -> None:
            with pytest.raises(InvalidStatus) as exc_bad_origin:
                async with websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin="https://evil.example",
                    additional_headers=_ws_headers(s1_cookie),
                ):
                    pass
            assert exc_bad_origin.value.response.status_code == 403

            with pytest.raises(InvalidStatus) as exc_null_origin:
                async with websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin="null",
                    additional_headers=_ws_headers(s1_cookie),
                ):
                    pass
            assert exc_null_origin.value.response.status_code == 403

            async def _expect_close_code(
                url: str,
                origin: str,
                headers: dict[str, str],
                expected_code: int,
            ) -> None:
                async with websockets.connect(url, origin=origin, additional_headers=headers) as ws:
                    with pytest.raises(ConnectionClosed) as closed:
                        await asyncio.wait_for(ws.recv(), timeout=5.0)
                    assert closed.value.rcvd is not None
                    assert closed.value.rcvd.code == expected_code, (
                        f"Expected WS close {expected_code}, got {closed.value.rcvd}"
                    )

            await _expect_close_code(f"{ws_base}/api/v1/live-sessions/{pub}/ws", api_origin, {}, 4401)
            await _expect_close_code(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws", api_origin, _ws_headers(s_org2_cookie), 4404
            )
            await _expect_close_code(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws", api_origin, _ws_headers(t_org2_cookie), 4404
            )
            await _expect_close_code(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws", api_origin, _ws_headers(s_out_cookie), 4403
            )
            await _expect_close_code(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws", api_origin, _ws_headers(t_un_cookie), 4403
            )

            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws?acting_org_id={fx['org1_id']}",
                origin=api_origin,
                additional_headers=_ws_headers(sa_cookie),
            ) as ws_sa:
                sync_msg = await _recv_type(ws_sa, "session.state_sync")
                assert sync_msg["payload"]["role_in_session"] == "teacher"

            async with websockets.connect(
                f"{nginx_ws_base}/api/v1/live-sessions/{pub}/ws",
                origin=nginx_origin,
                additional_headers=_ws_headers(s1_cookie),
            ) as ws_nginx:
                sync_msg = await _recv_type(ws_nginx, "session.state_sync")
                assert sync_msg["v"] == 1
                assert sync_msg["payload"]["session"]["public_id"] == pub
                assert sync_msg["payload"]["role_in_session"] == "student"

            parsed_nginx = urlparse(NGINX_URL)
            nginx_host = parsed_nginx.hostname or "nginx"
            nginx_port = parsed_nginx.port or 80

            def _open_nginx_sock() -> socket.socket:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.connect((nginx_host, nginx_port))
                sock.setblocking(False)
                return sock

            public_origin = f"http://127.0.0.1:{NGINX_PUBLIC_PORT}"
            public_ws_url = f"ws://127.0.0.1:{NGINX_PUBLIC_PORT}/api/v1/live-sessions/{pub}/ws"

            sock_ok = _open_nginx_sock()
            async with websockets.connect(
                public_ws_url,
                origin=public_origin,
                additional_headers=_ws_headers(s1_cookie),
                sock=sock_ok,
            ) as ws_nginx_pub:
                sync_pub = await _recv_type(ws_nginx_pub, "session.state_sync")
                assert sync_pub["payload"]["session"]["public_id"] == pub

            sock_bad_port = _open_nginx_sock()
            with pytest.raises(InvalidStatus) as exc_bad_port:
                async with websockets.connect(
                    public_ws_url,
                    origin="http://127.0.0.1:9999",
                    additional_headers=_ws_headers(s1_cookie),
                    sock=sock_bad_port,
                ):
                    pass
            assert exc_bad_port.value.response.status_code == 403

            sock_evil = _open_nginx_sock()
            with pytest.raises(InvalidStatus) as exc_evil_nginx:
                async with websockets.connect(
                    public_ws_url,
                    origin="http://evil.example",
                    additional_headers=_ws_headers(s1_cookie),
                    sock=sock_evil,
                ):
                    pass
            assert exc_evil_nginx.value.response.status_code == 403

        asyncio.run(_run_security_checks())

        settings = Settings()
        engine = create_db_engine(settings)
        sf = create_session_factory(engine)
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        try:
            with sf() as db:
                exam = Contest(
                    org_id=fx["org1_id"],
                    title="Active Exam Lock",
                    created_by=fx["t1"][0],
                    scoring_mode="oi",
                    enrollment_mode="classes",
                    status="running",
                    start_at=now - dt.timedelta(minutes=5),
                    end_at=now + dt.timedelta(hours=1),
                    is_exam_mode=True,
                    lock_workspace_tree=True,
                )
                db.add(exam)
                db.flush()
                db.add(ContestTargetClass(contest_id=exam.id, class_id=fx["cls1_id"], org_id=fx["org1_id"]))
                db.commit()
        finally:
            engine.dispose()

        assert s1_c.get("/api/v1/live-sessions/active").status_code == 403
        assert s1_c.get(f"/api/v1/live-sessions/{pub}").status_code == 403
        assert s1_c.get(f"/api/v1/classes/{fx['cls1_id']}/whiteboard-snapshots").status_code == 403
        up_blocked = s1_c.post("/api/v1/assets", files={"file": ("shot.png", MINIMAL_PNG, "image/png")})
        assert up_blocked.status_code == 403

        async def _check_exam_ws() -> None:
            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                origin=api_origin,
                additional_headers=_ws_headers(s1_cookie),
            ) as ws_exam:
                with pytest.raises(ConnectionClosed) as closed:
                    await asyncio.wait_for(ws_exam.recv(), timeout=5.0)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.code == 4403

        asyncio.run(_check_exam_ws())
        t1_c.post(f"/api/v1/live-sessions/{pub}/end")
    finally:
        for c in (t1_c, s1_c, s_out_c, t_un_c, s_org2_c, t_org2_c, sa_c):
            c.close()


def test_multi_worker_pubsub_grid_isolation_cadence_takeover_anonymous_stage_and_grace() -> None:
    fx = _seed_two_orgs(f"s8hub_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    t2_c, t2_cookie = _login_session(API2_URL, fx["t2"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API2_URL, fx["s1"][1], fx["password"])
    s2_c, s2_cookie = _login_session(API_URL, fx["s2"][1], fx["password"])
    redis_clients = create_redis_clients(Settings())
    redis_rt = redis_clients.effective_realtime

    try:
        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Multi-Worker Hub"})
        assert created.status_code == 201
        pub = created.json()["public_id"]

        ws1_base, origin1 = _http_to_ws(API_URL)
        ws2_base, origin2 = _http_to_ws(API2_URL)
        s1_id, s1_username, s1_display = fx["s1"]

        async def _scenario() -> None:
            async with (
                websockets.connect(
                    f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin1,
                    additional_headers=_ws_headers(t1_cookie),
                ) as ws_t1,
                websockets.connect(
                    f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin2,
                    additional_headers=_ws_headers(t2_cookie),
                ) as ws_t2,
                websockets.connect(
                    f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin2,
                    additional_headers=_ws_headers(s1_cookie),
                ) as ws_s1,
                websockets.connect(
                    f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin1,
                    additional_headers=_ws_headers(s2_cookie),
                ) as ws_s2,
            ):
                for ws in (ws_t1, ws_t2, ws_s1, ws_s2):
                    await _recv_type(ws, "session.state_sync")

                await ws_t1.send(_frame("grid.subscribe", {"student_ids": list(range(1, 14))}))
                err_grid = await _recv_type(ws_t1, "error")
                assert err_grid["payload"]["code"] == "GRID_SUBSCRIBE_LIMIT_EXCEEDED"

                await ws_t1.send(_frame("grid.subscribe", {"student_ids": [s1_id]}))
                await _recv_type(ws_t1, "grid.subscribed")

                await ws_s1.send(
                    _frame(
                        "share.start",
                        {"language": "cpp20", "file_name": "main.cpp", "code": "// initial"},
                    )
                )
                await _recv_type(ws_s1, "share.started")
                cad_default = await _recv_type(ws_s1, "share.set_cadence")
                assert cad_default["payload"]["cadence_ms"] == 500
                patch1 = await _recv_type(ws_t1, "code.grid_patch")
                assert patch1["payload"]["student_id"] == s1_id
                assert patch1["payload"]["code"] == "// initial"

                await _drain_expect_none(ws_t2, {"code.grid_patch"}, window_seconds=0.4)
                await _drain_expect_none(ws_s2, {"code.grid_patch", "stage.code_update"}, window_seconds=0.4)

                await ws_s1.send(_frame("share.code_update", {"code": "int x = 1;"}))
                patch2 = await _recv_type(ws_t1, "code.grid_patch")
                assert patch2["payload"]["code"] == "int x = 1;"
                await ws_s1.send(_frame("share.code_update", {"code": "int x = 1;"}))
                await _drain_expect_none(ws_t1, {"code.grid_patch"}, window_seconds=0.3)

                await ws_t1.send(_frame("focus.set", {"student_id": s1_id}))
                cad_high1 = await _recv_type(ws_s1, "share.set_cadence")
                assert cad_high1["payload"]["cadence_ms"] == 150
                await ws_t2.send(_frame("focus.set", {"student_id": s1_id}))
                await _recv_type(ws_t2, "focus.state")
                await ws_t1.send(_frame("focus.set", {"student_id": None}))
                cad_still_high = await _recv_type(ws_s1, "share.set_cadence")
                assert cad_still_high["payload"]["cadence_ms"] == 150
                await ws_t2.send(_frame("focus.set", {"student_id": None}))
                cad_back = await _recv_type(ws_s1, "share.set_cadence")
                assert cad_back["payload"]["cadence_ms"] == 500

                await ws_t1.send(
                    _frame(
                        "annotation.upsert",
                        {
                            "student_id": s1_id,
                            "annotation": {"line": 1, "message": "Check edge case", "color": "red"},
                        },
                    )
                )
                ann_s1 = await _recv_type(ws_s1, "annotation.upserted")
                assert ann_s1["payload"]["annotation"]["message"] == "Check edge case"
                ann_t2 = await _recv_type(ws_t2, "annotation.upserted")
                assert ann_t2["payload"]["student_id"] == s1_id

                await ws_t1.send(
                    _frame(
                        "stage.set",
                        {"mode": "showcase_code", "student_id": s1_id, "anonymous": True},
                    )
                )
                stage_s2 = await _recv_type(ws_s2, "stage.updated")
                assert stage_s2["payload"]["mode"] == "showcase_code"
                assert stage_s2["payload"]["anonymous"] is True
                assert stage_s2["payload"]["student_id"] is None
                assert stage_s2["payload"]["student_display_label"].startswith("Student #")
                raw_stage_s2 = json.dumps(stage_s2)
                assert s1_username not in raw_stage_s2
                assert s1_display not in raw_stage_s2

                stage_t2 = await _recv_type(ws_t2, "stage.updated")
                assert stage_t2["payload"]["student_id"] == s1_id
                assert stage_t2["payload"]["student_username"] == s1_username

                await ws_t1.send(_frame("takeover.acquire", {"student_id": s1_id}))
                tk_s1 = await _recv_type(ws_s1, "takeover.acquired")
                assert tk_s1["payload"]["read_only"] is True
                await _recv_type(ws_t2, "takeover.acquired")

                await ws_t2.send(_frame("takeover.acquire", {"student_id": s1_id}))
                tk_conflict = await _recv_type(ws_t2, "error")
                assert tk_conflict["payload"]["code"] == "TAKEOVER_CONFLICT"

                await ws_s1.send(_frame("share.code_update", {"code": "blocked while taken over"}))
                tk_blocked = await _recv_type(ws_s1, "error")
                assert tk_blocked["payload"]["code"] == "TAKEOVER_ACTIVE"

                await ws_t1.send(_frame("takeover.heartbeat", {"student_id": s1_id}))
                hb_ack = await _recv_type(ws_t1, "takeover.heartbeat_ack")
                assert hb_ack["payload"]["ttl_seconds"] == 60
                assert redis_rt.ttl(f"live:{pub}:takeover:{s1_id}") > 40

                await ws_t1.send(_frame("takeover.edit", {"student_id": s1_id, "code": "// teacher edit"}))
                tk_edit = await _recv_type(ws_s1, "takeover.edit")
                assert tk_edit["payload"]["code"] == "// teacher edit"
                assert tk_edit["payload"]["revision"] >= 3

                await ws_t1.close()
                tk_rel_s1 = await _recv_type(ws_s1, "takeover.released")
                assert tk_rel_s1["payload"]["reason"] == "teacher_disconnected"
                assert tk_rel_s1["payload"]["read_only"] is False

                await ws_t2.send(_frame("takeover.acquire", {"student_id": s1_id}))
                await _recv_type(ws_s1, "takeover.acquired")
                await ws_s1.send(_frame("takeover.reclaim", {}))
                reclaim_s1 = await _recv_type(ws_s1, "takeover.reclaimed")
                assert reclaim_s1["payload"]["read_only"] is False
                reclaim_t2 = await _recv_type(ws_t2, "takeover.reclaimed")
                assert reclaim_t2["payload"]["student_id"] == s1_id
                assert redis_rt.get(f"live:{pub}:takeover:{s1_id}") is None

                await ws_t2.send(
                    _frame("stage.set", {"mode": "split", "student_id": s1_id, "anonymous": False})
                )
                await _recv_type(ws_s2, "stage.updated")
                await ws_s1.close()

                recon_msg = await _recv_type(ws_t2, "share.roster_updated")
                assert recon_msg["payload"]["status"] == "reconnecting"

                removed_msg = await _recv_type(ws_t2, "share.roster_removed", timeout=10.0)
                assert removed_msg["payload"]["student_id"] == s1_id
                fallback_stage = await _recv_type(ws_s2, "stage.updated", timeout=10.0)
                assert fallback_stage["payload"]["mode"] == "whiteboard"
                assert fallback_stage["payload"]["student_id"] is None

        asyncio.run(_scenario())
        t1_c.post(f"/api/v1/live-sessions/{pub}/end")
    finally:
        redis_clients.close()
        for c in (t1_c, t2_c, s1_c, s2_c):
            c.close()


def test_teacher_custom_run_real_judge_billing_and_zero_submissions() -> None:
    fx = _seed_two_orgs(f"s8cr_{uuid.uuid4().hex[:6]}")
    t1_c, _ = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    engine = create_db_engine(Settings())
    sf = create_session_factory(engine)
    redis_clients = create_redis_clients(Settings())

    try:
        with sf() as db:
            subs_before = db.execute(select(func.count(Submission.id))).scalar_one()

        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Custom Run Lab"})
        assert created.status_code == 201
        pub = created.json()["public_id"]

        ws_base, origin = _http_to_ws(API_URL)

        async def _share_cpp() -> None:
            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                origin=origin,
                additional_headers=_ws_headers(s1_cookie),
            ) as ws_s1:
                await _recv_type(ws_s1, "session.state_sync")
                await ws_s1.send(
                    _frame(
                        "share.start",
                        {"language": "cpp20", "file_name": "add.cpp", "code": CPP_ADD_SOURCE},
                    )
                )
                await _recv_type(ws_s1, "share.started")

                cr_resp = t1_c.post(
                    f"/api/v1/live-sessions/{pub}/custom-runs",
                    json={
                        "student_id": fx["s1"][0],
                        "stdin": "19 23\n",
                        "broadcast_to_stage": True,
                    },
                )
                assert cr_resp.status_code == 202, cr_resp.text
                cr_body = cr_resp.json()
                assert cr_body["billed_user_id"] == fx["t1"][0]
                job_id = cr_body["job_id"]

                stage_cr = await _recv_type(ws_s1, "stage.custom_run")
                assert stage_cr["payload"]["job_id"] == job_id

                assert s1_c.get(f"/api/v1/custom-runs/{job_id}").status_code == 404

                def _poll_done() -> dict[str, Any] | None:
                    r = t1_c.get(f"/api/v1/custom-runs/{job_id}")
                    assert r.status_code == 200
                    body = r.json()
                    return body if body["status"] in ("OK", "CE", "TLE", "MLE", "RE", "OLE", "SE") else None

                final_run = _wait_until(_poll_done, timeout_seconds=30.0, interval=0.5)
                assert final_run["status"] == "OK", final_run
                assert final_run["stdout"].strip() == "42"

        asyncio.run(_share_cpp())

        with sf() as db:
            subs_after = db.execute(select(func.count(Submission.id))).scalar_one()
        assert subs_after == subs_before

        assert redis_clients.cache.zcard(custom_run_rate_limit_key(fx["t1"][0])) >= 1
        assert redis_clients.cache.zcard(custom_run_rate_limit_key(fx["s1"][0])) == 0

        t1_c.post(f"/api/v1/live-sessions/{pub}/end")
    finally:
        redis_clients.close()
        engine.dispose()
        t1_c.close()
        s1_c.close()


def test_whiteboard_limits_student_raster_assets_snapshots_resume_and_orphan_gc() -> None:
    fx = _seed_two_orgs(f"s8wb_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    s_out_c, _ = _login_session(API_URL, fx["s_out"][1], fx["password"])
    s_org2_c, _ = _login_session(API_URL, fx["s_org2"][1], fx["password"])

    settings = Settings()
    engine = create_db_engine(settings)
    sf = create_session_factory(engine)
    redis_clients = create_redis_clients(settings)
    redis_rt = redis_clients.effective_realtime

    try:
        st_up = s1_c.post("/api/v1/assets", files={"file": ("note.png", MINIMAL_PNG, "image/png")})
        assert st_up.status_code == 201, st_up.text
        st_asset_id = st_up.json()["public_id"]
        assert s1_c.get(f"/api/v1/assets/{st_asset_id}").status_code == 200
        assert s_out_c.get(f"/api/v1/assets/{st_asset_id}").status_code == 404
        assert s_org2_c.get(f"/api/v1/assets/{st_asset_id}").status_code == 404

        svg_resp = s1_c.post(
            "/api/v1/assets",
            files={"file": ("evil.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml")},
        )
        assert svg_resp.status_code == 400
        too_big = s1_c.post(
            "/api/v1/assets",
            files={"file": ("huge.png", MINIMAL_PNG + b"0" * (5 * 1024 * 1024 + 10), "image/png")},
        )
        assert too_big.status_code == 413

        t_up = t1_c.post("/api/v1/assets", files={"file": ("diagram.png", MINIMAL_PNG, "image/png")})
        assert t_up.status_code == 201
        diagram_uuid = t_up.json()["public_id"]

        preview_up = t1_c.post("/api/v1/assets", files={"file": ("preview.png", MINIMAL_PNG, "image/png")})
        assert preview_up.status_code == 201
        preview_uuid = preview_up.json()["public_id"]

        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "WB Lab"})
        assert created.status_code == 201
        pub = created.json()["public_id"]
        ws_base, origin = _http_to_ws(API_URL)

        async def _wb_flow() -> None:
            async with (
                websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin,
                    additional_headers=_ws_headers(t1_cookie),
                ) as ws_t1,
                websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin,
                    additional_headers=_ws_headers(s1_cookie),
                ) as ws_s1,
            ):
                await _recv_type(ws_t1, "session.state_sync")
                await _recv_type(ws_s1, "session.state_sync")

                await ws_t1.send(_frame("wb.page_delete", {"page_id": "page-1"}))
                err_min = await _recv_type(ws_t1, "error")
                assert err_min["payload"]["code"] == "WB_MIN_PAGES_REQUIRED"

                created_pages: list[str] = []
                for idx in range(9):
                    await ws_t1.send(_frame("wb.page_create", {"title": f"Slide {idx + 2}"}))
                    p_msg = await _recv_type(ws_t1, "wb.page_created")
                    created_pages.append(p_msg["payload"]["page"]["id"])
                assert len(created_pages) == 9

                await ws_t1.send(_frame("wb.page_create", {"title": "Slide 11"}))
                err_max = await _recv_type(ws_t1, "error")
                assert err_max["payload"]["code"] == "WB_MAX_PAGES_REACHED"

                await ws_t1.send(_frame("wb.page_select", {"page_id": "page-1"}))
                await _recv_type(ws_t1, "wb.page_selected")

                await ws_t1.send(
                    _frame(
                        "wb.elements_delta",
                        {
                            "page_id": "page-1",
                            "elements": [
                                {"id": "b64", "version": 1, "dataURL": "data:image/png;base64,AAAA"}
                            ],
                        },
                    )
                )
                err_b64 = await _recv_type(ws_t1, "error")
                assert err_b64["payload"]["code"] == "WB_BASE64_IMAGE_FORBIDDEN"

                await ws_t1.send(
                    _frame(
                        "wb.elements_delta",
                        {
                            "page_id": "page-1",
                            "elements": [
                                {"id": "node-1", "type": "rectangle", "version": 1, "versionNonce": 1, "text": "DP[i]"},
                                {"id": "img-1", "type": "image", "fileId": "f-diag", "version": 1, "versionNonce": 1},
                            ],
                            "files": {
                                "f-diag": {
                                    "asset_public_id": diagram_uuid,
                                    "url": f"/api/v1/assets/{diagram_uuid}",
                                    "mimeType": "image/png",
                                }
                            },
                        },
                    )
                )
                delta_s1 = await _recv_type(ws_s1, "wb.elements_delta")
                assert len(delta_s1["payload"]["elements"]) == 2

                assert s1_c.get(f"/api/v1/assets/{diagram_uuid}").status_code == 200
                assert s_out_c.get(f"/api/v1/assets/{diagram_uuid}").status_code == 404
                assert s_org2_c.get(f"/api/v1/assets/{diagram_uuid}").status_code == 404

                await ws_t1.send(
                    _frame(
                        "wb.elements_delta",
                        {
                            "page_id": "page-1",
                            "elements": [{"id": "oversize", "version": 1, "blob": "x" * 70_000}],
                        },
                    )
                )
                err_delta_big = await _recv_type(ws_t1, "error")
                assert err_delta_big["payload"]["code"] == "PAYLOAD_TOO_LARGE"

                # Fill a second page through the same WS endpoint a drawing client uses.
                target = created_pages[0]
                for index in range(35):
                    await ws_t1.send(_frame("wb.elements_delta", {
                        "page_id": target,
                        "elements": [{"id": f"stroke-{index}", "version": 1, "text": "x" * 60000}],
                    }))
                    if index == 34:
                        rejected = await _recv_type(ws_t1, "error")
                        assert rejected["payload"]["code"] == "WB_PAGE_SIZE_LIMIT_EXCEEDED"
                    else:
                        await _recv_type(ws_t1, "wb.elements_delta")
                    await asyncio.sleep(0.05)

        asyncio.run(_wb_flow())

        snap_resp = t1_c.post(
            f"/api/v1/live-sessions/{pub}/whiteboard/snapshots",
            json={"label": "DP Lecture Checkpoint", "preview_asset_id": preview_uuid},
        )
        assert snap_resp.status_code == 201, snap_resp.text
        snap_body = snap_resp.json()
        snap_id = snap_body["id"]
        assert snap_body["page_count"] == 10
        assert snap_body["preview_asset_public_id"] == preview_uuid

        assert s1_c.get(f"/api/v1/assets/{preview_uuid}").status_code == 200
        assert s_org2_c.get(f"/api/v1/assets/{preview_uuid}").status_code == 404
        assert s1_c.get(f"/api/v1/classes/{fx['cls1_id']}/whiteboard-snapshots").status_code == 200
        assert s1_c.get(f"/api/v1/whiteboard-snapshots/{snap_id}").status_code == 200
        assert s_org2_c.get(f"/api/v1/whiteboard-snapshots/{snap_id}").status_code == 404

        with sf() as db:
            old_ts = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=48)
            for pid in (diagram_uuid, preview_uuid):
                row = db.execute(select(MediaAsset).where(MediaAsset.public_id == pid)).scalar_one()
                row.created_at = old_ts
            db.commit()
            sweep_orphan_pending_assets(db, AssetStorage(settings.assets_dir), max_age_hours=24)
            for pid in (diagram_uuid, preview_uuid):
                row = db.execute(select(MediaAsset).where(MediaAsset.public_id == pid)).scalar_one()
                assert row.status == "attached"

        end_resp = t1_c.post(f"/api/v1/live-sessions/{pub}/end")
        assert end_resp.status_code == 200
        assert end_resp.json()["auto_snapshot_id"] is not None
        assert list(redis_rt.scan_iter(match=f"live:{pub}:*")) == []

        resumed = t1_c.post(
            "/api/v1/live-sessions",
            json={"class_id": fx["cls1_id"], "title": "Resumed Session", "resume_snapshot_id": snap_id},
        )
        assert resumed.status_code == 201
        resumed_pub = resumed.json()["public_id"]

        async def _verify_resumed() -> None:
            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{resumed_pub}/ws",
                origin=origin,
                additional_headers=_ws_headers(s1_cookie),
            ) as ws_s1:
                sync_msg = await _recv_type(ws_s1, "session.state_sync")
                elem_ids = {e["id"] for e in sync_msg["payload"]["whiteboard"]["elements"]}
                assert "node-1" in elem_ids

        asyncio.run(_verify_resumed())
        t1_c.post(f"/api/v1/live-sessions/{resumed_pub}/end")

        with sf() as db:
            snapshot = db.get(LiveWhiteboardSnapshot, snap_id)
            assert snapshot is not None
            assert abs(snapshot.expires_at - snapshot.created_at - dt.timedelta(days=30)) < dt.timedelta(minutes=1)
            snapshot.expires_at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(seconds=1)
            db.commit()
        assert s1_c.get(f"/api/v1/whiteboard-snapshots/{snap_id}").status_code == 404
        expired_resume = t1_c.post("/api/v1/live-sessions", json={
            "class_id": fx["cls1_id"], "resume_snapshot_id": snap_id,
        })
        assert expired_resume.status_code == 410

        for _ in range(29):
            r = s1_c.post("/api/v1/assets", files={"file": ("rl.png", MINIMAL_PNG, "image/png")})
            assert r.status_code == 201
        rl_hit = s1_c.post("/api/v1/assets", files={"file": ("rl31.png", MINIMAL_PNG, "image/png")})
        assert rl_hit.status_code == 429
    finally:
        redis_clients.close()
        engine.dispose()
        for c in (t1_c, s1_c, s_out_c, s_org2_c):
            c.close()


def test_slow_consumer_4408_isolation_metrics_and_alert_webhook() -> None:
    fx = _seed_two_orgs(f"s8bp_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    t2_c, t2_cookie = _login_session(API_URL, fx["t2"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    s2_c, s2_cookie = _login_session(API_URL, fx["s2"][1], fx["password"])
    sa_c, _ = _login_session(API_URL, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)

    httpx.post(f"{MOCK_WEBHOOK_ADMIN_URL}/reset", timeout=5.0)
    try:
        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Backpressure Lab"})
        assert created.status_code == 201
        pub = created.json()["public_id"]

        metrics_before = httpx.get(f"{API_URL}/metrics", timeout=5.0).text
        count_before = _parse_metric(metrics_before, "platform_ws_close_4408_total") or 0.0

        ws_base, origin = _http_to_ws(API_URL)

        async def _drive_slow_consumers() -> None:
            async with (
                websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin,
                    additional_headers=_ws_headers(t1_cookie),
                ) as ws_t1,
                websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin,
                    additional_headers=_ws_headers(t2_cookie),
                ) as ws_t2,
                websockets.connect(
                    f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin,
                    additional_headers=_ws_headers(s2_cookie),
                ) as ws_healthy,
            ):
                await _recv_type(ws_t1, "session.state_sync")
                await _recv_type(ws_t2, "session.state_sync")
                await _recv_type(ws_healthy, "session.state_sync")

                parsed_api = urlparse(API_URL)
                api_host = parsed_api.hostname or "api"
                api_port = parsed_api.port or 8000

                slow_sockets: list[Any] = []
                for _ in range(5):
                    raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    raw_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                    raw_sock.connect((api_host, api_port))
                    raw_sock.setblocking(False)
                    ws_slow = await websockets.connect(
                        f"{ws_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin,
                        additional_headers=_ws_headers(s1_cookie),
                        ping_interval=None,
                        compression=None,
                        max_queue=1,
                        sock=raw_sock,
                    )
                    await _recv_type(ws_slow, "session.state_sync")
                    transport = getattr(ws_slow, "transport", None)
                    if transport is not None:
                        transport.pause_reading()
                    slow_sockets.append(ws_slow)

                healthy_received = 0
                stop_healthy = asyncio.Event()

                async def _drain_healthy() -> None:
                    nonlocal healthy_received
                    while not stop_healthy.is_set():
                        try:
                            raw = await asyncio.wait_for(ws_healthy.recv(), timeout=0.2)
                            msg = json.loads(raw)
                            if msg.get("type") == "wb.elements_delta":
                                healthy_received += 1
                        except asyncio.TimeoutError:
                            continue

                drain_task = asyncio.create_task(_drain_healthy())
                chunk = os.urandom(25_000).hex()
                teachers = (ws_t1, ws_t2)
                try:
                    for i in range(180):
                        sender = teachers[i % 2]
                        await sender.send(
                            _frame(
                                "wb.elements_delta",
                                {
                                    "page_id": "page-1",
                                    "elements": [
                                        {"id": "bp-elem", "version": i + 1, "versionNonce": i + 1, "text": chunk}
                                    ],
                                },
                                seq=i + 1,
                            )
                        )
                        await asyncio.sleep(0.025)
                        if i >= 45 and i % 15 == 0:
                            m_text = httpx.get(f"{API_URL}/metrics", timeout=5.0).text
                            cur = _parse_metric(m_text, "platform_ws_close_4408_total") or 0.0
                            if cur >= count_before + 5:
                                break

                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline:
                        m_text = httpx.get(f"{API_URL}/metrics", timeout=5.0).text
                        cur = _parse_metric(m_text, "platform_ws_close_4408_total") or 0.0
                        if cur >= count_before + 5:
                            break
                        await asyncio.sleep(0.3)

                    assert healthy_received >= 30, (
                        f"Healthy sibling was stalled; only received {healthy_received} deltas"
                    )
                finally:
                    stop_healthy.set()
                    await drain_task
                    for ws_slow in slow_sockets:
                        transport = getattr(ws_slow, "transport", None)
                        if transport is not None:
                            try:
                                transport.resume_reading()
                            except Exception:
                                pass
                        try:
                            await asyncio.wait_for(ws_slow.close(), timeout=1.0)
                        except Exception:
                            pass

        asyncio.run(_drive_slow_consumers())

        metrics_after = httpx.get(f"{API_URL}/metrics", timeout=5.0).text
        count_after = _parse_metric(metrics_after, "platform_ws_close_4408_total") or 0.0
        assert count_after >= count_before + 5, (
            f"Expected >= {count_before + 5} 4408 closes, got {count_after}"
        )
        assert (_parse_metric(metrics_after, "platform_live_sessions_active") or 0.0) >= 1.0

        def _alert_and_webhook_fired() -> bool:
            h_resp = sa_c.get("/api/v1/admin/system/health")
            if h_resp.status_code != 200:
                return False
            body = h_resp.json()
            items = {i["rule"]: i for i in body["alerts"]["items"]}
            rule_4408 = items.get("ws_4408_slow_consumer")
            if not rule_4408 or rule_4408["status"] != "firing":
                return False
            events = httpx.get(f"{MOCK_WEBHOOK_ADMIN_URL}/events", timeout=5.0).json()["events"]
            return any(
                ev.get("body", {}).get("rule") == "ws_4408_slow_consumer"
                and ev.get("body", {}).get("event_type") == "firing"
                for ev in events
            )

        assert _wait_until(_alert_and_webhook_fired, timeout_seconds=25.0, interval=0.5)
        health_body = sa_c.get("/api/v1/admin/system/health").json()
        assert health_body["live_classroom"]["active_sessions"] >= 1
        assert health_body["live_classroom"]["ws_close_4408_total"] >= 5

        t1_c.post(f"/api/v1/live-sessions/{pub}/end")
    finally:
        for c in (t1_c, t2_c, s1_c, s2_c, sa_c):
            c.close()


def test_org_suspend_and_archive_drain_live_sessions_and_ws_4403() -> None:
    fx = _seed_two_orgs(f"s8org_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API2_URL, fx["s1"][1], fx["password"])
    sa_c, _ = _login_session(API_URL, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD)
    settings = Settings()
    engine = create_db_engine(settings)
    sf = create_session_factory(engine)
    redis_clients = create_redis_clients(settings)
    redis_rt = redis_clients.effective_realtime

    try:
        for target_status, expected_reason in (("suspended", "org_suspended"), ("archived", "org_archived")):
            created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": f"Drain {target_status}"})
            assert created.status_code == 201
            pub = created.json()["public_id"]

            ws1_base, origin1 = _http_to_ws(API_URL)
            ws2_base, origin2 = _http_to_ws(API2_URL)

            async def _test_drain() -> None:
                async with (
                    websockets.connect(
                        f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin1,
                        additional_headers=_ws_headers(t1_cookie),
                    ) as ws_t1,
                    websockets.connect(
                        f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin2,
                        additional_headers=_ws_headers(s1_cookie),
                    ) as ws_s1,
                ):
                    await _recv_type(ws_t1, "session.state_sync")
                    await _recv_type(ws_s1, "session.state_sync")

                    tr = sa_c.post(
                        f"/api/v1/admin/organizations/{fx['org1_id']}/status",
                        json={"status": target_status, "reason": "compliance drain"},
                    )
                    assert tr.status_code == 200, tr.text
                    assert tr.json()["ended_live_sessions"] == 1

                    for ws in (ws_t1, ws_s1):
                        closed_code: int | None = None
                        deadline = time.monotonic() + 8.0
                        while time.monotonic() < deadline:
                            try:
                                await asyncio.wait_for(ws.recv(), timeout=1.0)
                            except ConnectionClosed as exc:
                                closed_code = exc.rcvd.code if exc.rcvd else None
                                break
                        assert closed_code == 4403, f"Expected WS drain close 4403, got {closed_code}"

            asyncio.run(_test_drain())

            with sf() as db:
                sess = db.execute(select(LiveSession).where(LiveSession.public_id == pub)).scalar_one()
                assert sess.status == "ended"
                assert sess.end_reason == expected_reason
            assert list(redis_rt.scan_iter(match=f"live:{pub}:*")) == []

            if target_status == "suspended":
                react = sa_c.post(
                    f"/api/v1/admin/organizations/{fx['org1_id']}/status",
                    json={"status": "active", "reason": "restore for archive check"},
                )
                assert react.status_code == 200
                t1_c.close()
                s1_c.close()
                t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
                s1_c, s1_cookie = _login_session(API2_URL, fx["s1"][1], fx["password"])
    finally:
        redis_clients.close()
        engine.dispose()
        for c in (t1_c, s1_c, sa_c):
            c.close()


def test_watchdog_4h_30m_and_whiteboard_snapshot_30d_gc_with_injected_clock() -> None:
    fx = _seed_two_orgs(f"s8wd_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    settings = Settings()
    engine = create_db_engine(settings)
    sf = create_session_factory(engine)
    redis_clients = create_redis_clients(settings)
    redis_cache = redis_clients.cache
    redis_rt = redis_clients.effective_realtime

    try:
        r1 = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Idle 30m Session"})
        r2 = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls2_id"], "title": "Timeout 4h Session"})
        assert r1.status_code == 201 and r2.status_code == 201
        pub_idle = r1.json()["public_id"]
        pub_4h = r2.json()["public_id"]
        id_idle = r1.json()["id"]
        id_4h = r2.json()["id"]

        ws_base, origin = _http_to_ws(API_URL)

        async def _draw_on_idle_session() -> None:
            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{pub_idle}/ws",
                origin=origin,
                additional_headers=_ws_headers(t1_cookie),
            ) as ws_t1:
                await _recv_type(ws_t1, "session.state_sync")
                await ws_t1.send(
                    _frame(
                        "wb.elements_delta",
                        {
                            "page_id": "page-1",
                            "elements": [{"id": "auto-elem", "version": 1, "versionNonce": 1, "text": "Keep me"}],
                        },
                    )
                )
                await _recv_type(ws_t1, "wb.elements_delta")

        asyncio.run(_draw_on_idle_session())

        manual_snap = t1_c.post(
            f"/api/v1/live-sessions/{pub_4h}/whiteboard/snapshots",
            json={"label": "30d GC target"},
        )
        assert manual_snap.status_code == 201
        manual_snap_id = manual_snap.json()["id"]

        base_now = dt.datetime.now(dt.timezone.utc)
        with sf() as db:
            s_4h = db.get(LiveSession, id_4h)
            assert s_4h is not None
            s_4h.started_at = (base_now - dt.timedelta(hours=3, minutes=40)).replace(tzinfo=None)
            s_4h.last_teacher_seen_at = (base_now + dt.timedelta(minutes=25)).replace(tzinfo=None)
            db.commit()

        future_35m = base_now + dt.timedelta(minutes=35)
        redis_cache.set(TEST_CLOCK_REDIS_KEY, future_35m.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))

        def _both_watchdog_ended() -> bool:
            with sf() as db:
                row_idle = db.get(LiveSession, id_idle)
                row_4h = db.get(LiveSession, id_4h)
                return (
                    row_idle is not None
                    and row_idle.status == "ended"
                    and row_4h is not None
                    and row_4h.status == "ended"
                )

        assert _wait_until(_both_watchdog_ended, timeout_seconds=15.0, interval=0.5)

        with sf() as db:
            row_idle = db.get(LiveSession, id_idle)
            row_4h = db.get(LiveSession, id_4h)
            assert row_idle is not None and row_idle.end_reason == "teacher_idle_30m"
            assert row_4h is not None and row_4h.end_reason == "timeout_4h"
            auto_snaps = db.execute(
                select(LiveWhiteboardSnapshot).where(
                    LiveWhiteboardSnapshot.live_session_id == id_idle,
                    LiveWhiteboardSnapshot.snapshot_type == "auto_end",
                )
            ).scalars().all()
            assert len(auto_snaps) == 1

        assert list(redis_rt.scan_iter(match=f"live:{pub_idle}:*")) == []
        assert list(redis_rt.scan_iter(match=f"live:{pub_4h}:*")) == []

        future_31d = base_now + dt.timedelta(days=31)
        redis_cache.set(TEST_CLOCK_REDIS_KEY, future_31d.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))

        def _snapshots_gc_purged() -> bool:
            with sf() as db:
                return db.get(LiveWhiteboardSnapshot, manual_snap_id) is None

        assert _wait_until(_snapshots_gc_purged, timeout_seconds=15.0, interval=0.5)
    finally:
        redis_cache.delete(TEST_CLOCK_REDIS_KEY)
        redis_clients.close()
        engine.dispose()
        t1_c.close()


def test_large_10_page_whiteboard_snapshot_longtext_and_resumed_asset_resave() -> None:
    fx = _seed_two_orgs(f"s8lg_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, _ = _login_session(API_URL, fx["s1"][1], fx["password"])
    t_org2_c, _ = _login_session(API_URL, fx["t_org2"][1], fx["password"])
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    redis_rt = redis_clients.effective_realtime

    try:
        with engine.connect() as conn:
            col_type = conn.execute(
                text(
                    "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'live_whiteboard_snapshots' "
                    "AND COLUMN_NAME = 'scene_json'"
                )
            ).scalar_one()
            assert str(col_type).lower() == "longtext"

        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Large 10p WB"})
        assert created.status_code == 201
        pub_large = created.json()["public_id"]

        pages_meta = [{"id": f"page-{idx + 1}", "title": f"Slide {idx + 1}", "order": idx} for idx in range(10)]
        blob_1_85mb = "A" * (1_850_000)
        pages_data = {
            f"page-{idx + 1}": {
                "elements": {
                    f"el-{idx + 1}": {
                        "id": f"el-{idx + 1}",
                        "type": "text",
                        "version": 1,
                        "versionNonce": 1,
                        "text": blob_1_85mb,
                    }
                },
                "files": {},
                "page_version": 1,
            }
            for idx in range(10)
        }
        for page_content in pages_data.values():
            assert len(json.dumps(page_content, separators=(",", ":")).encode("utf-8")) <= 2 * 1024 * 1024

        SyncLiveSessionStore(redis_rt).seed_session_state(
            pub_large,
            resumed_scene={
                "active_page_id": "page-1",
                "pages": pages_meta,
                "pages_data": pages_data,
                "viewport": {"page_id": "page-1", "scrollX": 0.0, "scrollY": 0.0, "zoom": 1.0},
            },
        )

        big_snap_resp = t1_c.post(
            f"/api/v1/live-sessions/{pub_large}/whiteboard/snapshots",
            json={"label": "18.5 MiB 10-page board"},
        )
        assert big_snap_resp.status_code == 201, big_snap_resp.text
        big_snap = big_snap_resp.json()
        assert big_snap["page_count"] == 10
        assert len(big_snap["scene_json"]) > 17 * 1024 * 1024

        fetched_big = t1_c.get(f"/api/v1/whiteboard-snapshots/{big_snap['id']}")
        assert fetched_big.status_code == 200
        assert len(fetched_big.json()["scene_json"]) > 17 * 1024 * 1024

        end_big = t1_c.post(f"/api/v1/live-sessions/{pub_large}/end")
        assert end_big.status_code == 200
        auto_id = end_big.json()["auto_snapshot_id"]
        assert auto_id is not None
        fetched_auto = t1_c.get(f"/api/v1/whiteboard-snapshots/{auto_id}")
        assert fetched_auto.status_code == 200
        assert len(fetched_auto.json()["scene_json"]) > 17 * 1024 * 1024

        img_live = t1_c.post("/api/v1/assets", files={"file": ("live.png", MINIMAL_PNG, "image/png")}).json()["public_id"]
        img_snap = t1_c.post("/api/v1/assets", files={"file": ("snap.png", MINIMAL_PNG, "image/png")}).json()["public_id"]
        img_cls2 = t1_c.post("/api/v1/assets", files={"file": ("cls2.png", MINIMAL_PNG, "image/png")}).json()["public_id"]
        img_org2 = t_org2_c.post("/api/v1/assets", files={"file": ("org2.png", MINIMAL_PNG, "image/png")}).json()["public_id"]

        sess_cls2 = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls2_id"], "title": "Other Class"})
        assert sess_cls2.status_code == 201
        pub_cls2 = sess_cls2.json()["public_id"]
        attach_cls2 = t1_c.post(
            f"/api/v1/live-sessions/{pub_cls2}/whiteboard/assets",
            json={"public_ids": [img_cls2]},
        )
        assert attach_cls2.status_code == 200

        sess_a = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Resume Origin"})
        assert sess_a.status_code == 201
        pub_a = sess_a.json()["public_id"]

        ws_base, origin = _http_to_ws(API_URL)

        async def _draw_img(pub_id: str, elem_id: str, asset_uuid: str, version: int = 1) -> dict[str, Any]:
            async with websockets.connect(
                f"{ws_base}/api/v1/live-sessions/{pub_id}/ws",
                origin=origin,
                additional_headers=_ws_headers(t1_cookie),
            ) as ws_t:
                await _recv_type(ws_t, "session.state_sync")
                await ws_t.send(
                    _frame(
                        "wb.elements_delta",
                        {
                            "page_id": "page-1",
                            "elements": [
                                {"id": elem_id, "type": "image", "fileId": "f1", "version": version, "versionNonce": version}
                            ],
                            "files": {
                                "f1": {
                                    "asset_public_id": asset_uuid,
                                    "url": f"/api/v1/assets/{asset_uuid}",
                                    "mimeType": "image/png",
                                }
                            },
                        },
                    )
                )
                return await _recv_type(ws_t, "wb.elements_delta")

        asyncio.run(_draw_img(pub_a, "img-a", img_live, version=1))
        snap_a = t1_c.post(
            f"/api/v1/live-sessions/{pub_a}/whiteboard/snapshots",
            json={"label": "Snap A with images", "preview_asset_id": img_snap},
        )
        assert snap_a.status_code == 201, snap_a.text
        snap_a_id = snap_a.json()["id"]
        assert t1_c.post(f"/api/v1/live-sessions/{pub_a}/end").status_code == 200

        sess_b = t1_c.post(
            "/api/v1/live-sessions",
            json={"class_id": fx["cls1_id"], "title": "Resumed B", "resume_snapshot_id": snap_a_id},
        )
        assert sess_b.status_code == 201, sess_b.text
        pub_b = sess_b.json()["public_id"]

        assert s1_c.get(f"/api/v1/assets/{img_live}").status_code == 200
        assert s1_c.get(f"/api/v1/assets/{img_snap}").status_code == 200

        asyncio.run(_draw_img(pub_b, "img-a", img_live, version=2))
        snap_b = t1_c.post(
            f"/api/v1/live-sessions/{pub_b}/whiteboard/snapshots",
            json={"label": "Re-saved Resumed Snap B", "preview_asset_id": img_snap},
        )
        assert snap_b.status_code == 201, f"Resumed snapshot re-save failed: {snap_b.status_code} {snap_b.text}"

        cross_cls = t1_c.post(
            f"/api/v1/live-sessions/{pub_b}/whiteboard/snapshots",
            json={"label": "Cross Class Should Fail", "preview_asset_id": img_cls2},
        )
        assert cross_cls.status_code == 409, cross_cls.text

        cross_org = t1_c.post(
            f"/api/v1/live-sessions/{pub_b}/whiteboard/snapshots",
            json={"label": "Cross Org Should Fail", "preview_asset_id": img_org2},
        )
        assert cross_org.status_code == 404, cross_org.text

        t1_c.post(f"/api/v1/live-sessions/{pub_b}/end")
        t1_c.post(f"/api/v1/live-sessions/{pub_cls2}/end")
    finally:
        redis_clients.close()
        engine.dispose()
        for c in (t1_c, s1_c, t_org2_c):
            c.close()


def test_atomic_takeover_wb_merge_stage_fallback_and_stale_anonymous_ordering() -> None:
    fx = _seed_two_orgs(f"s8atom_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    t2_c, t2_cookie = _login_session(API2_URL, fx["t2"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    s2_c, s2_cookie = _login_session(API2_URL, fx["s2"][1], fx["password"])
    settings = Settings()
    redis_clients = create_redis_clients(settings)
    redis_rt = redis_clients.effective_realtime

    try:
        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Atomicity Lab"})
        assert created.status_code == 201
        pub = created.json()["public_id"]

        ws1_base, origin1 = _http_to_ws(API_URL)
        ws2_base, origin2 = _http_to_ws(API2_URL)
        s1_id, s1_username, s1_display = fx["s1"]
        s2_id, _s2_username, _s2_display = fx["s2"]

        async def _scenario() -> None:
            async_rt = create_async_redis_realtime(settings)
            store = AsyncLiveSessionStore(async_rt)
            try:
                async with (
                    websockets.connect(
                        f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin1,
                        additional_headers=_ws_headers(t1_cookie),
                    ) as ws_t1,
                    websockets.connect(
                        f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin2,
                        additional_headers=_ws_headers(t2_cookie),
                    ) as ws_t2,
                    websockets.connect(
                        f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin1,
                        additional_headers=_ws_headers(s1_cookie),
                    ) as ws_s1,
                    websockets.connect(
                        f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin2,
                        additional_headers=_ws_headers(s2_cookie),
                    ) as ws_s2,
                ):
                    for ws in (ws_t1, ws_t2, ws_s1, ws_s2):
                        await _recv_type(ws, "session.state_sync")

                    await ws_s1.send(_frame("share.start", {"language": "cpp20", "code": "int s1 = 1;"}))
                    await _recv_type(ws_s1, "share.started")
                    await ws_s2.send(_frame("share.start", {"language": "cpp20", "code": "int s2 = 2;"}))
                    await _recv_type(ws_s2, "share.started")

                    await ws_t1.send(_frame("takeover.acquire", {"student_id": s1_id}))
                    tk_acq = await _recv_type(ws_s1, "takeover.acquired")
                    t1_conn_id = tk_acq["payload"]["teacher_conn_id"]
                    await ws_s1.send(_frame("takeover.reclaim", {}))
                    await _recv_type(ws_s1, "takeover.reclaimed")

                    ok_after_reclaim, rev_after, _, _ = await store.apply_takeover_edit_atomic(
                        pub,
                        s1_id,
                        teacher_conn_id=t1_conn_id,
                        teacher_id=fx["t1"][0],
                        snapshot_template={"student_id": s1_id, "code": "// stale overwrite", "language": "cpp20"},
                        updated_at="2026-12-06T00:00:00.000Z",
                    )
                    assert ok_after_reclaim is False
                    assert rev_after == 0
                    snap_now = await store.get_code_snapshot(pub, s1_id)
                    assert snap_now is not None and snap_now["code"] == "int s1 = 1;"

                    await ws_t1.send(_frame("takeover.acquire", {"student_id": s1_id}))
                    tk_acq2 = await _recv_type(ws_s1, "takeover.acquired")
                    t1_conn_id2 = tk_acq2["payload"]["teacher_conn_id"]
                    edit_results = await asyncio.gather(
                        *[
                            store.apply_takeover_edit_atomic(
                                pub,
                                s1_id,
                                teacher_conn_id=t1_conn_id2,
                                teacher_id=fx["t1"][0],
                                snapshot_template={"student_id": s1_id, "code": f"// edit {i}", "language": "cpp20"},
                                updated_at="2026-12-06T00:00:01.000Z",
                            )
                            for i in range(5)
                        ]
                    )
                    revs = sorted(r[1] for r in edit_results)
                    assert all(r[0] for r in edit_results)
                    assert len(set(revs)) == 5
                    assert revs[-1] - revs[0] == 4
                    await ws_s1.send(_frame("takeover.reclaim", {}))
                    await _recv_type(ws_s1, "takeover.reclaimed")

                    async def _send_wb_batch(ws_teacher: Any, prefix: str) -> None:
                        for i in range(6):
                            await ws_teacher.send(
                                _frame(
                                    "wb.elements_delta",
                                    {
                                        "page_id": "page-1",
                                        "elements": [
                                            {"id": f"{prefix}-{i}", "type": "rectangle", "version": 1, "versionNonce": i}
                                        ],
                                    },
                                    seq=100 + i,
                                )
                            )

                    await asyncio.gather(_send_wb_batch(ws_t1, "t1e"), _send_wb_batch(ws_t2, "t2e"))
                    deadline = time.monotonic() + 8.0
                    wb_content: dict[str, Any] = {}
                    while time.monotonic() < deadline:
                        wb_content = await store.get_wb_page_content(pub, "page-1")
                        if len(wb_content.get("elements") or {}) >= 12:
                            break
                        await asyncio.sleep(0.1)
                    elem_keys = set((wb_content.get("elements") or {}).keys())
                    expected_keys = {f"t1e-{i}" for i in range(6)} | {f"t2e-{i}" for i in range(6)}
                    assert expected_keys <= elem_keys, f"Lost concurrent whiteboard elements: missing {expected_keys - elem_keys}"
                    assert int(wb_content.get("page_version") or 0) >= 12

                    await ws_t1.send(_frame("stage.set", {"mode": "showcase_code", "student_id": s1_id, "anonymous": False}))
                    st1 = await _recv_type(ws_s2, "stage.updated")
                    v1 = st1["payload"]["stage_version"]
                    assert v1 >= 1

                    await ws_t2.send(_frame("stage.set", {"mode": "showcase_code", "student_id": s2_id, "anonymous": False}))
                    st2 = await _recv_type(ws_s2, "stage.updated")
                    v2 = st2["payload"]["stage_version"]
                    assert v2 > v1

                    changed_stale, stage_after_stale = await store.fallback_stage_if_student_atomic(
                        pub, s1_id, updated_at="2026-12-06T00:00:02.000Z"
                    )
                    assert changed_stale is False
                    assert stage_after_stale["student_id"] == s2_id
                    assert stage_after_stale["mode"] == "showcase_code"

                    changed_cur, stage_after_cur = await store.fallback_stage_if_student_atomic(
                        pub, s2_id, updated_at="2026-12-06T00:00:03.000Z"
                    )
                    assert changed_cur is True
                    assert stage_after_cur["mode"] == "idle"
                    assert stage_after_cur["stage_version"] == v2 + 1

                    await ws_t1.send(_frame("stage.set", {"mode": "showcase_code", "student_id": s1_id, "anonymous": False}))
                    st_named = await _recv_type(ws_s2, "stage.updated")
                    named_ver = st_named["payload"]["stage_version"]

                    await ws_t2.send(_frame("stage.set", {"mode": "showcase_code", "student_id": s1_id, "anonymous": True}))
                    st_anon = await _recv_type(ws_s2, "stage.updated")
                    anon_ver = st_anon["payload"]["stage_version"]
                    assert anon_ver > named_ver
                    assert st_anon["payload"]["anonymous"] is True
                    assert st_anon["payload"]["student_id"] is None
                    assert s1_display not in json.dumps(st_anon)
                    assert s1_username not in json.dumps(st_anon)

                    await store.publish_broadcast(
                        pub,
                        "stage.updated",
                        {
                            "mode": "showcase_code",
                            "student_id": s1_id,
                            "student_username": s1_username,
                            "student_display_label": s1_display,
                            "anonymous": False,
                            "stage_version": named_ver,
                        },
                    )
                    drained = await _drain_expect_none(ws_s2, {"stage.updated"}, window_seconds=0.5)
                    for msg in drained:
                        assert s1_display not in json.dumps(msg)
                        assert s1_username not in json.dumps(msg)

                    await ws_t1.send(
                        _frame(
                            "stage.custom_run",
                            {"job_id": "cr_anon_1", "status": "OK", "language": "cpp20", "stdout": "42\n"},
                        )
                    )
                    cr_msg = await _recv_type(ws_s2, "stage.custom_run")
                    assert cr_msg["payload"]["student_id"] is None
                    assert cr_msg["payload"]["anonymous"] is True
                    assert s1_display not in json.dumps(cr_msg)
                    assert s1_username not in json.dumps(cr_msg)

                    await ws_t1.send(
                        _frame(
                            "annotation.upsert",
                            {
                                "student_id": s1_id,
                                "annotation": {"line": 1, "message": "Nice DP", "color": "blue"},
                            },
                        )
                    )
                    ann_msg = await _recv_type(ws_s2, "stage.annotations_updated")
                    assert ann_msg["payload"]["student_id"] is None
                    assert ann_msg["payload"]["anonymous"] is True
                    assert s1_display not in json.dumps(ann_msg)
                    assert s1_username not in json.dumps(ann_msg)

                    async with websockets.connect(
                        f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                        origin=origin2,
                        additional_headers=_ws_headers(s2_cookie),
                    ) as ws_s2_late:
                        late_sync = await _recv_type(ws_s2_late, "session.state_sync")
                        assert late_sync["payload"]["stage"]["anonymous"] is True
                        assert late_sync["payload"]["stage"]["student_id"] is None
                        assert s1_display not in json.dumps(late_sync["payload"]["stage"])
                        assert s1_username not in json.dumps(late_sync["payload"]["stage"])
            finally:
                await async_rt.aclose()

        asyncio.run(_scenario())
        t1_c.post(f"/api/v1/live-sessions/{pub}/end")
    finally:
        redis_clients.close()
        for c in (t1_c, t2_c, s1_c, s2_c):
            c.close()


def test_mid_session_exam_mode_disconnects_student_and_org_suspend_start_serialization() -> None:
    fx = _seed_two_orgs(f"s8exm_{uuid.uuid4().hex[:6]}")
    t1_c, t1_cookie = _login_session(API_URL, fx["t1"][1], fx["password"])
    s1_c, s1_cookie = _login_session(API_URL, fx["s1"][1], fx["password"])
    s2_c, s2_cookie = _login_session(API2_URL, fx["s2"][1], fx["password"])
    settings = Settings()
    engine = create_db_engine(settings)
    sf = create_session_factory(engine)

    try:
        created = t1_c.post("/api/v1/live-sessions", json={"class_id": fx["cls1_id"], "title": "Mid-Session Exam"})
        assert created.status_code == 201
        pub = created.json()["public_id"]
        ws1_base, origin1 = _http_to_ws(API_URL)
        ws2_base, origin2 = _http_to_ws(API2_URL)
        s1_id = fx["s1"][0]

        async def _mid_session_exam() -> None:
            async with (
                websockets.connect(
                    f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin1,
                    additional_headers=_ws_headers(t1_cookie),
                ) as ws_t1,
                websockets.connect(
                    f"{ws1_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin1,
                    additional_headers=_ws_headers(s1_cookie),
                ) as ws_s1,
                websockets.connect(
                    f"{ws2_base}/api/v1/live-sessions/{pub}/ws",
                    origin=origin2,
                    additional_headers=_ws_headers(s2_cookie),
                ) as ws_s2,
            ):
                for ws in (ws_t1, ws_s1, ws_s2):
                    await _recv_type(ws, "session.state_sync")

                await ws_s1.send(_frame("share.start", {"language": "cpp20", "code": "int exam = 0;"}))
                await _recv_type(ws_s1, "share.started")
                await ws_t1.send(_frame("stage.set", {"mode": "showcase_code", "student_id": s1_id, "anonymous": False}))
                await _recv_type(ws_t1, "stage.updated")

                now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                with sf() as db:
                    exam = Contest(
                        org_id=fx["org1_id"],
                        title="Mid-Session Exam Lock",
                        created_by=fx["t1"][0],
                        scoring_mode="oi",
                        enrollment_mode="classes",
                        status="running",
                        start_at=now - dt.timedelta(minutes=1),
                        end_at=now + dt.timedelta(hours=1),
                        is_exam_mode=True,
                        lock_workspace_tree=True,
                    )
                    db.add(exam)
                    db.flush()
                    db.add(ContestTargetClass(contest_id=exam.id, class_id=fx["cls1_id"], org_id=fx["org1_id"]))
                    db.commit()

                await ws_s1.send(_frame("share.code_update", {"code": "int exam = 1;"}))

                async def _await_4403(ws: Any) -> int | None:
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        try:
                            await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except ConnectionClosed as exc:
                            return exc.rcvd.code if exc.rcvd else None
                        except asyncio.TimeoutError:
                            continue
                    return None

                c1, c2 = await asyncio.gather(_await_4403(ws_s1), _await_4403(ws_s2))
                assert c1 == 4403, f"Expected active student closed with 4403, got {c1}"
                assert c2 == 4403, f"Expected silent student closed with 4403 on heartbeat, got {c2}"

                fallback = await _recv_type(ws_t1, "stage.updated", timeout=6.0)
                assert fallback["payload"]["mode"] == "idle"
                assert fallback["payload"]["student_id"] is None

        asyncio.run(_mid_session_exam())
        assert t1_c.post(f"/api/v1/live-sessions/{pub}/end").status_code == 200

        with engine.connect() as lock_conn:
            trans = lock_conn.begin()
            try:
                lock_conn.execute(
                    text("SELECT id FROM organizations WHERE id = :oid FOR UPDATE"),
                    {"oid": fx["org1_id"]},
                ).one()
                lock_conn.execute(
                    text("UPDATE organizations SET status = 'suspended' WHERE id = :oid"),
                    {"oid": fx["org1_id"]},
                )

                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(
                        lambda: t1_c.post(
                            "/api/v1/live-sessions",
                            json={"class_id": fx["cls1_id"], "title": "Should Block Then 403"},
                        )
                    )
                    time.sleep(0.5)
                    assert not fut.done(), "create_live_session did not block on organizations FOR SHARE lock"
                    trans.commit()
                    resp = fut.result(timeout=15.0)
                    assert resp.status_code == 403, f"Expected 403 ORG_INACTIVE, got {resp.status_code} {resp.text}"
            except Exception:
                if trans.is_active:
                    trans.rollback()
                raise

        with sf() as db:
            active_in_suspended = db.execute(
                select(func.count(LiveSession.id)).where(
                    LiveSession.org_id == fx["org1_id"],
                    LiveSession.status == "active",
                )
            ).scalar_one()
            assert active_in_suspended == 0
    finally:
        engine.dispose()
        for c in (t1_c, s1_c, s2_c):
            c.close()
