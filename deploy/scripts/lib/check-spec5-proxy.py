import json
import os
import socket
import sys
from urllib.parse import urlsplit

import httpx
from websockets.sync.client import connect

class_id, problem_code = sys.argv[1:]
with httpx.Client(trust_env=False) as client:
    for base, prefix in (("http://api:8000", ""), ("http://api-worker:8001", ""),
                         ("http://nginx", "/api/v1")):
        for path, expected in (("/healthz", "ok"), ("/readyz", "ready")):
            response = client.get(base + prefix + path).raise_for_status()
            assert response.json()["status"] == expected, (path, response.text)
    assert client.get("http://web:3000/healthz").raise_for_status().json()["status"] == "ok"

    base = "http://nginx/api/v1"
    client.post(f"{base}/auth/login", json={
        "username": "e2e_live_teacher1", "password": "E2eInitPass#2026",
    }).raise_for_status()
    session = client.post(f"{base}/live-sessions/", json={"class_id": int(class_id)}).raise_for_status()
    public_id = session.json()["public_id"]
    cookie = client.build_request("GET", f"{base}/live-sessions").headers["cookie"]
    origin = os.environ["APP_BASE_URL"]
    ws_url = f"ws://{urlsplit(origin).netloc}/api/v1/live-sessions/{public_id}/ws"
    with connect(ws_url, sock=socket.create_connection(("nginx", 80), timeout=10),
                 origin=origin, additional_headers={"Cookie": cookie}) as ws:
        frame = json.loads(ws.recv(timeout=10))
        assert frame["type"] == "session.state_sync", frame["type"]
        assert frame["payload"]["session"]["public_id"] == public_id
        assert frame["payload"]["role_in_session"] == "teacher"
    client.post(f"{base}/live-sessions/{public_id}/end").raise_for_status()

    # The restore drill checks a nonempty submissions table and the bundle's file hashes.
    client.post(f"{base}/auth/login", json={
        "username": "e2e_live_stu1", "password": "E2eInitPass#2026",
    }).raise_for_status()
    client.post(f"{base}/problems/{problem_code}/submissions", json={
        "language": "cpp17", "source_code": "int main() { return 0; }",
    }).raise_for_status()
