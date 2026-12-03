from __future__ import annotations

import csv
import datetime as dt
import io

import pytest
from pydantic import ValidationError

from app.modules.profiles.domain import (
    AttendanceEntryData,
    ClassSeed,
    CsvRecentSubmissionRow,
    TopicMasteryCount,
    TopicTagNode,
    build_heatmap_365d,
    iter_student_summary_report_csv,
    profile_analytics_cache_key,
    roll_up_topic_tag_mastery,
    safe_csv_filename_slug,
    summarize_attendance_entries,
    validate_avatar_url,
    validate_bio,
)
from app.modules.profiles.schemas import SelfProfileUpdateRequest


def test_validate_avatar_url_allows_safe_http_https_and_assets() -> None:
    assert validate_avatar_url(None) is None
    assert validate_avatar_url("   ") is None
    assert (
        validate_avatar_url("https://cdn.example.com/avatars/u1.png")
        == "https://cdn.example.com/avatars/u1.png"
    )
    assert (
        validate_avatar_url("http://assets.internal/img/a.jpg")
        == "http://assets.internal/img/a.jpg"
    )
    assert (
        validate_avatar_url("/api/v1/assets/550e8400-e29b-41d4-a716-446655440000")
        == "/api/v1/assets/550e8400-e29b-41d4-a716-446655440000"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:image/png;base64,AAAA",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.example.com/x.png",
        "/api/v1/assets/../secrets",
        "/other/path.png",
        "https://user:pass@example.com/a.png",
        "https://example.com/has space.png",
        "https://example.com/" + ("a" * 510),
    ],
)
def test_validate_avatar_url_rejects_unsafe_inputs(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_avatar_url(bad_url)


def test_validate_bio_enforces_200_char_limit_and_sanitizes_blanks() -> None:
    assert validate_bio(None) is None
    assert validate_bio("   ") is None
    assert validate_bio("  OI learner & DP fan  ") == "OI learner & DP fan"
    assert validate_bio("a" * 200) == "a" * 200
    with pytest.raises(ValueError, match="200"):
        validate_bio("a" * 201)
    with pytest.raises(ValueError, match="control"):
        validate_bio("bad\x00bio")


@pytest.mark.parametrize(
    "locked_payload",
    [
        {"username": "hijacked"},
        {"display_name": "Hacked Name"},
        {"role": "super_admin"},
        {"org_id": 99},
        {"status": "disabled"},
        {"class_ids": [1, 2]},
        {"classes": [{"id": 1}]},
        {"bio": "valid", "username": "sneaky"},
    ],
)
def test_self_profile_request_rejects_locked_fields(locked_payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SelfProfileUpdateRequest.model_validate(locked_payload)


def test_build_heatmap_365d_respects_org_timezone_and_window() -> None:
    today_shanghai = dt.date(2026, 12, 3)
    timestamps = [
        dt.datetime(2026, 12, 2, 16, 30, 0),
        dt.datetime(2026, 12, 2, 15, 30, 0),
        dt.datetime(2026, 12, 3, 2, 0, 0),
        dt.datetime(2025, 12, 3, 0, 0, 0),
    ]
    counts, start_date, end_date, total = build_heatmap_365d(
        timestamps,
        timezone_name="Asia/Shanghai",
        today_local=today_shanghai,
    )
    assert start_date == dt.date(2025, 12, 4)
    assert end_date == dt.date(2026, 12, 3)
    assert counts == {"2026-12-02": 1, "2026-12-03": 2}
    assert total == 3

    counts_ny, _, _, total_ny = build_heatmap_365d(
        [dt.datetime(2026, 12, 3, 2, 0, 0)],
        timezone_name="America/New_York",
        today_local=dt.date(2026, 12, 3),
    )
    assert counts_ny == {"2026-12-02": 1}
    assert total_ny == 1


def test_roll_up_topic_tag_mastery_deduplicates_child_tags_per_category() -> None:
    tags = [
        TopicTagNode(id=1, parent_id=None, slug="dp", name="Dynamic Programming", sort_order=1),
        TopicTagNode(id=2, parent_id=1, slug="knapsack", name="Knapsack DP", sort_order=1),
        TopicTagNode(id=3, parent_id=1, slug="tree-dp", name="Tree DP", sort_order=2),
        TopicTagNode(id=4, parent_id=None, slug="graph", name="Graph Theory", sort_order=2),
        TopicTagNode(id=5, parent_id=4, slug="shortest-path", name="Shortest Path", sort_order=1),
    ]
    pairs = [
        (100, 2),
        (100, 3),
        (101, 1),
        (102, 5),
    ]
    mastery = roll_up_topic_tag_mastery(tags, pairs)
    assert mastery == [
        TopicMasteryCount(category_id=1, slug="dp", name="Dynamic Programming", solved_count=2),
        TopicMasteryCount(category_id=4, slug="graph", name="Graph Theory", solved_count=1),
    ]


def test_summarize_attendance_entries_rate_and_class_scoping() -> None:
    classes = [
        ClassSeed(id=10, name="Class A", status="active"),
        ClassSeed(id=20, name="Class B", status="active"),
    ]
    entries = [
        AttendanceEntryData(
            session_id=1,
            class_id=10,
            class_name="Class A",
            session_title="S1",
            local_date="2026-12-01",
            opens_at="2026-12-01T01:00:00",
            status="present",
            checked_in_at="2026-12-01T01:01:00",
            note=None,
        ),
        AttendanceEntryData(
            session_id=2,
            class_id=10,
            class_name="Class A",
            session_title="S2",
            local_date="2026-12-02",
            opens_at="2026-12-02T01:00:00",
            status="excused",
            checked_in_at=None,
            note="Sick leave",
        ),
        AttendanceEntryData(
            session_id=3,
            class_id=10,
            class_name="Class A",
            session_title="S3",
            local_date="2026-12-03",
            opens_at="2026-12-03T01:00:00",
            status="absent",
            checked_in_at=None,
            note=None,
        ),
        AttendanceEntryData(
            session_id=4,
            class_id=20,
            class_name="Class B",
            session_title="B1",
            local_date="2026-12-03",
            opens_at="2026-12-03T03:00:00",
            status="excused",
            checked_in_at=None,
            note="Excused",
        ),
    ]

    overall, by_class, calendar = summarize_attendance_entries(
        entries,
        classes,
        allowed_class_ids={10},
        selected_class_id=None,
    )
    assert len(by_class) == 1
    assert by_class[0].class_id == 10
    assert overall.present == 1
    assert overall.excused == 1
    assert overall.absent == 1
    assert overall.total_sessions == 3
    assert overall.attendance_rate == pytest.approx(0.5)
    assert len(calendar) == 3

    only_excused, _, cal_b = summarize_attendance_entries(
        entries,
        classes,
        allowed_class_ids=None,
        selected_class_id=20,
    )
    assert only_excused.excused == 1
    assert only_excused.total_sessions == 1
    assert only_excused.attendance_rate is None
    assert len(cal_b) == 1


def test_student_summary_report_csv_neutralizes_formula_injection() -> None:
    overall, by_class, _ = summarize_attendance_entries(
        [],
        [ClassSeed(id=1, name="=CMD('calc')", status="active")],
        allowed_class_ids=None,
        selected_class_id=None,
    )
    raw_csv = "".join(
        iter_student_summary_report_csv(
            username="alice",
            display_name="+SUM(A1:A2)",
            org_name="@OrgEvil",
            org_timezone="Asia/Shanghai",
            preferred_language="cpp20",
            enrolled_class_names=["=CMD('calc')"],
            attendance_summary=overall,
            by_class=by_class,
            distinct_ac_count=2,
            attempted_count=1,
            easy_ac=1,
            medium_ac=1,
            hard_ac=0,
            total_submissions_365d=4,
            daily_checkin_total=3,
            daily_checkin_streak=2,
            topic_mastery=[TopicMasteryCount(1, "dp", "-DP", 2)],
            recent_submissions=[
                CsvRecentSubmissionRow(
                    submission_id=10,
                    problem_code="P1001",
                    problem_title="=HYPERLINK(\"http://evil\")",
                    language="cpp20",
                    verdict="AC",
                    raw_score=100,
                    max_score=100,
                    time_ms=10,
                    memory_kb=512,
                    created_at="2026-12-03T01:00:00",
                )
            ],
        )
    )
    rows = list(csv.reader(io.StringIO(raw_csv)))
    flat_values = [cell for row in rows for cell in row]
    assert "'+SUM(A1:A2)" in flat_values
    assert "'@OrgEvil" in flat_values
    assert "'=CMD('calc')" in flat_values
    assert "'-DP" in flat_values
    assert "'=HYPERLINK(\"http://evil\")" in flat_values
    assert "—" in flat_values
    assert profile_analytics_cache_key(7) == "profile:analytics:7"
    assert safe_csv_filename_slug("../evil/user!") == "evil_user"
