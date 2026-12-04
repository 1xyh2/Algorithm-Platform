from __future__ import annotations

import datetime as dt
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_LOCK = threading.Lock()
_EVENTS: list[dict[str, Any]] = []


class MockWebhookHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        if path == "/events":
            with _LOCK:
                snapshot = list(_EVENTS)
            self._send_json(HTTPStatus.OK, {"events": snapshot})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/reset":
            with _LOCK:
                _EVENTS.clear()
            self._send_json(HTTPStatus.OK, {"cleared": True})
            return

        length = int(self.headers.get("Content-Length") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b""
        try:
            parsed: Any = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except ValueError:
            parsed = {"raw": raw_body.decode("utf-8", errors="replace")}

        record = {
            "path": self.path,
            "received_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "body": parsed,
        }
        with _LOCK:
            _EVENTS.append(record)
        self._send_json(HTTPStatus.OK, {"received": True})

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    host = os.environ.get("MOCK_WEBHOOK_HOST", "0.0.0.0")
    port = int(os.environ.get("MOCK_WEBHOOK_PORT", "9099"))
    server = ThreadingHTTPServer((host, port), MockWebhookHandler)
    server.daemon_threads = True
    server.serve_forever(poll_interval=0.2)


if __name__ == "__main__":
    main()
