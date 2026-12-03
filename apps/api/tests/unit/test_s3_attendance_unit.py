from __future__ import annotations

import csv
import datetime as dt
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import ValidationError

from app.modules.attendance import (
    FortuneLevel,
    compute_attendance_rate,
    compute_daily_checkin_streak,
    compute_daily_fortune,
    local_day_bounds_utc,
    resolve_local_date,
)
from app.modules.attendance.domain import (
    CsvSessionColumn,
    CsvStudentAttendanceRow,
    format_attendance_rate_csv,
    generate_checkin_code,
    iter_attendance_matrix_csv,
    resolve_timezone,
    validate_checkin_code,
    verify_checkin_code,
)
from app.modules.attendance.schemas import StudentCheckinRequest
from app.modules.homepages.judge_probe import probe_judge_engine


def test_timezone_day_rollover_shanghai_new_york_utc() -> None:
    instant_a = dt.datetime(2026, 12, 3, 16, 30, 0)
    assert resolve_local_date(instant_a, "Asia/Shanghai") == dt.date(2026, 12, 4)
    assert resolve_local_date(instant_a, "UTC") == dt.date(2026, 12, 3)
    assert resolve_local_date(instant_a, "America/New_York") == dt.date(2026, 12, 3)

    instant_b = dt.datetime(2026, 12, 4, 2, 30, 0, tzinfo=dt.timezone.utc)
    assert resolve_local_date(instant_b, "Asia/Shanghai") == dt.date(2026, 12, 4)
    assert resolve_local_date(instant_b, "UTC") == dt.date(2026, 12, 4)
    assert resolve_local_date(instant_b, "America/New_York") == dt.date(2026, 12, 3)

    assert resolve_timezone(None)[0] == "Asia/Shanghai"
    assert resolve_timezone("Invalid/Zone")[0] == "Asia/Shanghai"
    assert resolve_local_date(instant_a, None) == dt.date(2026, 12, 4)


def test_local_day_bounds_utc_handles_standard_and_dst_days() -> None:
    start_sh, end_sh = local_day_bounds_utc(dt.date(2026, 12, 3), "Asia/Shanghai")
    assert start_sh == dt.datetime(2026, 12, 2, 16, 0, 0)
    assert end_sh == dt.datetime(2026, 12, 3, 16, 0, 0)
    assert (end_sh - start_sh) == dt.timedelta(hours=24)

    start_dst, end_dst = local_day_bounds_utc(dt.date(2026, 3, 8), "America/New_York")
    assert (end_dst - start_dst) == dt.timedelta(hours=23)


def test_daily_checkin_streak_counts_and_resets_on_missed_day() -> None:
    today = dt.date(2026, 12, 3)

    assert compute_daily_checkin_streak([], today) == (0, False)
    assert compute_daily_checkin_streak([today], today) == (1, True)
    assert compute_daily_checkin_streak(
        [dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3)],
        today,
    ) == (3, True)
    assert compute_daily_checkin_streak(
        [dt.date(2026, 11, 30), dt.date(2026, 12, 1), dt.date(2026, 12, 2)],
        today,
    ) == (3, False)
    assert compute_daily_checkin_streak(
        [dt.date(2026, 11, 29), dt.date(2026, 11, 30), dt.date(2026, 12, 1)],
        today,
    ) == (0, False)
    assert compute_daily_checkin_streak(
        [dt.date(2026, 11, 30), dt.date(2026, 12, 1), dt.date(2026, 12, 3)],
        today,
    ) == (1, True)


def test_daily_fortune_is_deterministic_and_varied() -> None:
    day = dt.date(2026, 12, 3)
    salt = "unit-test-fortune-salt"

    f1 = compute_daily_fortune(42, day, salt)
    f2 = compute_daily_fortune(42, day, salt)
    assert f1 == f2
    assert f1.level in set(FortuneLevel)
    assert len(f1.good) == 2
    assert len(f1.bad) == 2
    assert f1.good[0] != f1.good[1]
    assert f1.bad[0] != f1.bad[1]

    seen_levels = {
        compute_daily_fortune(uid, day + dt.timedelta(days=offset), salt).level
        for uid in range(1, 12)
        for offset in range(7)
    }
    assert len(seen_levels) == len(FortuneLevel)

    diffs = sum(
        1
        for uid in range(1, 20)
        if compute_daily_fortune(uid, day, salt) != compute_daily_fortune(uid, day, "other-salt")
    )
    assert diffs > 10


def test_compute_attendance_rate_formula_and_edge_cases() -> None:
    assert compute_attendance_rate(present=0, late=0, excused=0, absent=0) is None
    assert compute_attendance_rate(present=0, late=0, excused=5, absent=0) is None
    assert compute_attendance_rate(present=2, late=1, excused=2, absent=1) == pytest.approx(0.75)
    assert compute_attendance_rate(present=0, late=0, excused=1, absent=3) == pytest.approx(0.0)
    assert compute_attendance_rate(present=3, late=2, excused=0, absent=0) == pytest.approx(1.0)
    assert format_attendance_rate_csv(None) == "—"
    assert format_attendance_rate_csv(0.75) == "75.0%"


def test_checkin_code_generation_and_verification() -> None:
    code = generate_checkin_code(6)
    assert len(code) == 6
    assert code.isdigit()
    assert code.isascii()
    assert validate_checkin_code(f" {code} ") == code
    assert verify_checkin_code(code, code) is True
    assert verify_checkin_code(f" {code} ", code) is True
    assert verify_checkin_code("000000" if code != "000000" else "999999", code) is False
    assert verify_checkin_code("", code) is False

    for invalid_code in ("１２３４５６", "١٢٣٤٥٦", "123", "1234567", "12ab56", "   ", "🎉1234"):
        assert verify_checkin_code(invalid_code, code) is False
        assert verify_checkin_code(invalid_code, invalid_code) is False
        with pytest.raises(ValueError):
            validate_checkin_code(invalid_code)
        with pytest.raises(ValidationError):
            StudentCheckinRequest(code=invalid_code)

    req = StudentCheckinRequest(code=f"  {code}  ")
    assert req.code == code

    with pytest.raises(ValueError):
        generate_checkin_code(3)


def test_attendance_matrix_csv_escapes_formulas_and_special_chars() -> None:
    sessions = [
        CsvSessionColumn(session_id=10, header_label='=HYPERLINK("bad")'),
        CsvSessionColumn(session_id=11, header_label="Week 2, Lab"),
    ]
    rows = [
        CsvStudentAttendanceRow(
            student_id=1,
            username="alice",
            display_name="=cmd|' /C calc'!A0",
            present=1,
            late=1,
            excused=0,
            absent=0,
            total_sessions=2,
            attendance_rate=1.0,
            statuses_by_session={10: "present", 11: "late"},
        ),
        CsvStudentAttendanceRow(
            student_id=2,
            username="+bob",
            display_name=' "Quoted", Name',
            present=0,
            late=0,
            excused=1,
            absent=0,
            total_sessions=1,
            attendance_rate=None,
            statuses_by_session={10: "excused"},
        ),
        CsvStudentAttendanceRow(
            student_id=3,
            username="charlie",
            display_name=" @SUM(A1:A2)",
            present=0,
            late=0,
            excused=0,
            absent=1,
            total_sessions=1,
            attendance_rate=0.0,
            statuses_by_session={11: "absent"},
        ),
    ]

    raw_csv = "".join(iter_attendance_matrix_csv(sessions, rows))
    assert "\r\n" in raw_csv

    parsed = list(csv.reader(io.StringIO(raw_csv)))
    assert parsed[0][9] == '\'=HYPERLINK("bad")'
    assert parsed[0][10] == "Week 2, Lab"

    assert parsed[1][2] == "'=cmd|' /C calc'!A0"
    assert parsed[1][8] == "100.0%"
    assert parsed[1][9:] == ["present", "late"]

    assert parsed[2][1] == "'+bob"
    assert parsed[2][8] == "—"
    assert parsed[2][9:] == ["excused", "—"]

    assert parsed[3][2] == "' @SUM(A1:A2)"
    assert parsed[3][8] == "0.0%"
    assert parsed[3][9:] == ["—", "absent"]


def test_judge_engine_probe_ready_degraded_and_unreachable() -> None:
    state = {"ready": True}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/readyz":
                if state["ready"]:
                    body = {
                        "status": "ready",
                        "dependencies": {
                            "redis_mq": {"status": "ok", "latency_ms": 1},
                            "judge_sandbox": {"status": "ok", "latency_ms": 2},
                            "consumer": {"status": "ok", "age_ms": 10},
                        },
                    }
                    code = 200
                else:
                    body = {
                        "status": "not_ready",
                        "dependencies": {
                            "redis_mq": {"status": "ok"},
                            "judge_sandbox": {"status": "error", "error": "down"},
                        },
                    }
                    code = 503
            elif self.path == "/v1/languages":
                body = {
                    "schema_version": "1.0",
                    "languages": [
                        {
                            "id": "cpp20",
                            "name": "C++ 20",
                            "compiler": "g++",
                            "source_file": "main.cpp",
                        },
                        {
                            "id": "python3",
                            "name": "Python 3",
                            "compiler": "python3",
                            "runtime": "python3",
                            "source_file": "main.py",
                        },
                    ],
                }
                code = 200
            else:
                self.send_response(404)
                self.end_headers()
                return

            encoded = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ok = probe_judge_engine(base_url=f"http://127.0.0.1:{port}", timeout_seconds=2.0)
        assert ok.ready is True
        assert ok.status == "ready"
        assert ok.readyz_http_status == 200
        assert ok.dependencies == {
            "redis_mq": "ok",
            "judge_sandbox": "ok",
            "consumer": "ok",
        }
        assert [lang.id for lang in ok.languages] == ["cpp20", "python3"]
        assert ok.error is None

        state["ready"] = False
        degraded = probe_judge_engine(base_url=f"http://127.0.0.1:{port}", timeout_seconds=2.0)
        assert degraded.ready is False
        assert degraded.status == "not_ready"
        assert degraded.readyz_http_status == 503
        assert degraded.dependencies["judge_sandbox"] == "error"
        assert len(degraded.languages) == 2
        assert degraded.error is not None
    finally:
        server.shutdown()
        server.server_close()

    unreachable = probe_judge_engine(
        base_url="http://127.0.0.1:1",
        timeout_seconds=0.5,
        secrets_to_redact=("super-secret-token",),
    )
    assert unreachable.ready is False
    assert unreachable.status == "unreachable"
    assert unreachable.readyz_http_status is None
    assert unreachable.languages == []
    assert unreachable.error is not None
