from __future__ import annotations

import csv
import datetime as dt
import io
import re
from collections import defaultdict
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from app.modules.attendance.domain import (
    AttendanceRecordStatus,
    compute_attendance_rate,
    format_attendance_rate_csv,
    resolve_local_date,
)
from app.modules.orgs.receipts import escape_csv_cell
from app.modules.profiles.cache import (
    PROFILE_ANALYTICS_CACHE_TTL_SECONDS,
    profile_analytics_cache_key,
    profile_analytics_cache_version_key,
)

PROFILE_BIO_MAX_LENGTH = 200
PROFILE_AVATAR_URL_MAX_LENGTH = 512
HEATMAP_WINDOW_DAYS = 365

_BIO_FORBIDDEN_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_AVATAR_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20\x7f]")
_SAFE_ASSET_PATH_RE = re.compile(r"^/api/v1/assets/[A-Za-z0-9._/@:%+-]+$")
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def validate_avatar_url(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > PROFILE_AVATAR_URL_MAX_LENGTH:
        raise ValueError(
            f"Avatar URL must be at most {PROFILE_AVATAR_URL_MAX_LENGTH} characters"
        )
    if _AVATAR_CONTROL_OR_SPACE_RE.search(cleaned):
        raise ValueError("Avatar URL must not contain whitespace or control characters")
    if cleaned.startswith("/"):
        if cleaned.startswith("//") or ".." in cleaned or "\\" in cleaned:
            raise ValueError("Relative avatar URL must point to /api/v1/assets/...")
        if not _SAFE_ASSET_PATH_RE.fullmatch(cleaned):
            raise ValueError("Relative avatar URL must point to /api/v1/assets/...")
        return cleaned

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Avatar URL must use http://, https://, or /api/v1/assets/...")
    if not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("Avatar URL must contain a valid host without embedded credentials")
    return cleaned


def validate_bio(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if _BIO_FORBIDDEN_CONTROL_RE.search(cleaned):
        raise ValueError("Bio must not contain control characters")
    if len(cleaned) > PROFILE_BIO_MAX_LENGTH:
        raise ValueError(f"Bio must be at most {PROFILE_BIO_MAX_LENGTH} characters")
    return cleaned


def safe_csv_filename_slug(username: str) -> str:
    cleaned = _FILENAME_SAFE_RE.sub("_", username.strip()).strip("._")
    return cleaned or "student"


def build_heatmap_365d(
    timestamps_utc: Sequence[dt.datetime],
    *,
    timezone_name: str,
    today_local: dt.date,
) -> tuple[dict[str, int], dt.date, dt.date, int]:
    start_date = today_local - dt.timedelta(days=HEATMAP_WINDOW_DAYS - 1)
    counts: dict[str, int] = {}
    total = 0
    for ts in timestamps_utc:
        local_day = resolve_local_date(ts, timezone_name)
        if local_day < start_date or local_day > today_local:
            continue
        key = local_day.isoformat()
        counts[key] = counts.get(key, 0) + 1
        total += 1
    ordered = dict(sorted(counts.items()))
    return ordered, start_date, today_local, total


@dataclass(frozen=True)
class TopicTagNode:
    id: int
    parent_id: int | None
    slug: str
    name: str
    sort_order: int


@dataclass(frozen=True)
class TopicMasteryCount:
    category_id: int
    slug: str
    name: str
    solved_count: int


def roll_up_topic_tag_mastery(
    tags: Sequence[TopicTagNode],
    solved_problem_tag_pairs: Sequence[tuple[int, int]],
) -> list[TopicMasteryCount]:
    by_id = {tag.id: tag for tag in tags}

    def _resolve_root(tag_id: int) -> TopicTagNode | None:
        node = by_id.get(tag_id)
        seen: set[int] = set()
        while node is not None and node.parent_id is not None:
            if node.id in seen:
                return None
            seen.add(node.id)
            parent = by_id.get(node.parent_id)
            if parent is None:
                break
            node = parent
        return node

    solved_by_root: dict[int, set[int]] = defaultdict(set)
    roots_by_id: dict[int, TopicTagNode] = {}
    for problem_id, tag_id in solved_problem_tag_pairs:
        root = _resolve_root(tag_id)
        if root is None:
            continue
        roots_by_id[root.id] = root
        solved_by_root[root.id].add(problem_id)

    items = [
        TopicMasteryCount(
            category_id=root_id,
            slug=roots_by_id[root_id].slug,
            name=roots_by_id[root_id].name,
            solved_count=len(problem_ids),
        )
        for root_id, problem_ids in solved_by_root.items()
        if problem_ids
    ]
    items.sort(
        key=lambda item: (
            -item.solved_count,
            roots_by_id[item.category_id].sort_order,
            item.category_id,
        )
    )
    return items


@dataclass(frozen=True)
class ClassSeed:
    id: int
    name: str
    status: str


@dataclass(frozen=True)
class AttendanceEntryData:
    session_id: int
    class_id: int
    class_name: str
    session_title: str | None
    local_date: str
    opens_at: str
    status: str
    checked_in_at: str | None
    note: str | None


@dataclass(frozen=True)
class AttendanceSummaryStats:
    present: int
    late: int
    excused: int
    absent: int
    total_sessions: int
    attendance_rate: float | None


@dataclass(frozen=True)
class ClassAttendanceSummaryStats:
    class_id: int
    class_name: str
    class_status: str
    present: int
    late: int
    excused: int
    absent: int
    total_sessions: int
    attendance_rate: float | None


def compute_attendance_summary_stats(statuses: Sequence[str]) -> AttendanceSummaryStats:
    present = sum(1 for s in statuses if s == AttendanceRecordStatus.PRESENT.value)
    late = sum(1 for s in statuses if s == AttendanceRecordStatus.LATE.value)
    excused = sum(1 for s in statuses if s == AttendanceRecordStatus.EXCUSED.value)
    absent = sum(1 for s in statuses if s == AttendanceRecordStatus.ABSENT.value)
    total = present + late + excused + absent
    return AttendanceSummaryStats(
        present=present,
        late=late,
        excused=excused,
        absent=absent,
        total_sessions=total,
        attendance_rate=compute_attendance_rate(
            present=present,
            late=late,
            excused=excused,
            absent=absent,
        ),
    )


def summarize_attendance_entries(
    entries: Sequence[AttendanceEntryData],
    enrolled_classes: Sequence[ClassSeed],
    *,
    allowed_class_ids: Collection[int] | None,
    selected_class_id: int | None,
) -> tuple[
    AttendanceSummaryStats,
    list[ClassAttendanceSummaryStats],
    list[AttendanceEntryData],
]:
    if allowed_class_ids is not None:
        allowed_set = set(allowed_class_ids)
        visible_entries = [e for e in entries if e.class_id in allowed_set]
        visible_classes = [c for c in enrolled_classes if c.id in allowed_set]
    else:
        visible_entries = list(entries)
        visible_classes = list(enrolled_classes)

    class_meta: dict[int, ClassSeed] = {c.id: c for c in visible_classes}
    statuses_by_class: dict[int, list[str]] = defaultdict(list)
    for entry in visible_entries:
        statuses_by_class[entry.class_id].append(entry.status)
        if entry.class_id not in class_meta:
            class_meta[entry.class_id] = ClassSeed(
                id=entry.class_id,
                name=entry.class_name,
                status="active",
            )

    by_class: list[ClassAttendanceSummaryStats] = []
    for cid in sorted(class_meta.keys()):
        meta = class_meta[cid]
        stats = compute_attendance_summary_stats(statuses_by_class.get(cid, ()))
        by_class.append(
            ClassAttendanceSummaryStats(
                class_id=meta.id,
                class_name=meta.name,
                class_status=meta.status,
                present=stats.present,
                late=stats.late,
                excused=stats.excused,
                absent=stats.absent,
                total_sessions=stats.total_sessions,
                attendance_rate=stats.attendance_rate,
            )
        )

    if selected_class_id is not None:
        filtered_entries = [e for e in visible_entries if e.class_id == selected_class_id]
    else:
        filtered_entries = visible_entries

    overall = compute_attendance_summary_stats([e.status for e in filtered_entries])
    return overall, by_class, filtered_entries


@dataclass(frozen=True)
class RawContestParticipationData:
    contest_id: int
    title: str
    scoring_mode: str
    start_at: str
    final_score: int
    solved_count: int
    penalty: int
    final_rank: int
    total_participants: int
    is_exam_mode: bool
    disclose_exam_rank_to_students: bool
    proctor_alert_count: int


@dataclass(frozen=True)
class ProjectedContestHistoryData:
    contest_id: int
    title: str
    scoring_mode: str
    start_at: str
    final_score: int
    solved_count: int
    penalty: int
    final_rank: int | None
    total_participants: int
    percentile: float | None
    is_exam_mode: bool
    rank_hidden: bool
    proctor_alert_count: int | None


@dataclass(frozen=True)
class ProjectedPercentileTrendPoint:
    contest_id: int
    title: str
    start_at: str
    final_rank: int
    total_participants: int
    percentile: float


@dataclass(frozen=True)
class RawExamProctorAlertData:
    contest_id: int
    contest_title: str
    switched_at: str
    old_ip: str | None
    new_ip: str | None
    acknowledged_by: int | None
    acknowledged_at: str | None


def compute_contest_percentile(
    final_rank: int | None,
    total_participants: int | None,
) -> float | None:
    if (
        final_rank is None
        or total_participants is None
        or final_rank < 1
        or total_participants < 1
    ):
        return None
    return round((final_rank / total_participants) * 100.0, 1)


def project_contest_history_and_trend(
    entries: Sequence[RawContestParticipationData],
    *,
    viewer_is_student: bool,
    authorized_contest_ids: Collection[int] | None = None,
) -> tuple[list[ProjectedContestHistoryData], list[ProjectedPercentileTrendPoint]]:
    ordered_desc = sorted(
        entries,
        key=lambda item: (item.start_at, item.contest_id),
        reverse=True,
    )
    history: list[ProjectedContestHistoryData] = []
    trend_candidates: list[ProjectedPercentileTrendPoint] = []
    authorized_set = set(authorized_contest_ids) if authorized_contest_ids is not None else None

    for entry in ordered_desc:
        viewer_can_view_privileged = (not viewer_is_student) and (
            authorized_set is None or entry.contest_id in authorized_set
        )
        rank_hidden = bool(
            (not viewer_can_view_privileged)
            and entry.is_exam_mode
            and not entry.disclose_exam_rank_to_students
        )
        computed_percentile = compute_contest_percentile(
            entry.final_rank,
            entry.total_participants,
        )
        final_rank = None if rank_hidden else entry.final_rank
        percentile = None if rank_hidden else computed_percentile
        proctor_alert_count = entry.proctor_alert_count if viewer_can_view_privileged else None

        history.append(
            ProjectedContestHistoryData(
                contest_id=entry.contest_id,
                title=entry.title,
                scoring_mode=entry.scoring_mode,
                start_at=entry.start_at,
                final_score=entry.final_score,
                solved_count=entry.solved_count,
                penalty=entry.penalty,
                final_rank=final_rank,
                total_participants=entry.total_participants,
                percentile=percentile,
                is_exam_mode=entry.is_exam_mode,
                rank_hidden=rank_hidden,
                proctor_alert_count=proctor_alert_count,
            )
        )
        if not rank_hidden and final_rank is not None and percentile is not None:
            trend_candidates.append(
                ProjectedPercentileTrendPoint(
                    contest_id=entry.contest_id,
                    title=entry.title,
                    start_at=entry.start_at,
                    final_rank=final_rank,
                    total_participants=entry.total_participants,
                    percentile=percentile,
                )
            )

    trend_asc = sorted(
        trend_candidates,
        key=lambda item: (item.start_at, item.contest_id),
    )
    return history, trend_asc


def project_exam_proctor_alerts(
    alerts: Sequence[RawExamProctorAlertData],
    *,
    viewer_is_student: bool,
    authorized_contest_ids: Collection[int] | None = None,
) -> list[RawExamProctorAlertData] | None:
    if viewer_is_student:
        return None
    if authorized_contest_ids is not None:
        authorized_set = set(authorized_contest_ids)
        filtered = [item for item in alerts if item.contest_id in authorized_set]
    else:
        filtered = list(alerts)
    return sorted(
        filtered,
        key=lambda item: (item.switched_at, item.contest_id),
        reverse=True,
    )


@dataclass(frozen=True)
class CsvRecentSubmissionRow:
    submission_id: int
    problem_code: str
    problem_title: str
    language: str
    verdict: str
    raw_score: int | None
    max_score: int | None
    time_ms: int | None
    memory_kb: int | None
    created_at: str


def iter_student_summary_report_csv(
    *,
    username: str,
    display_name: str,
    org_name: str | None,
    org_timezone: str,
    preferred_language: str,
    enrolled_class_names: Sequence[str],
    attendance_summary: AttendanceSummaryStats,
    by_class: Sequence[ClassAttendanceSummaryStats],
    distinct_ac_count: int,
    attempted_count: int,
    easy_ac: int,
    medium_ac: int,
    hard_ac: int,
    total_submissions_365d: int,
    daily_checkin_total: int,
    daily_checkin_streak: int,
    topic_mastery: Sequence[TopicMasteryCount],
    recent_submissions: Sequence[CsvRecentSubmissionRow],
) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)

    def _emit(values: Sequence[object]) -> str:
        writer.writerow(values)
        line = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return line

    yield _emit(["section", "field", "value"])
    yield _emit(["student", "username", escape_csv_cell(username)])
    yield _emit(["student", "display_name", escape_csv_cell(display_name)])
    yield _emit(["student", "organization", escape_csv_cell(org_name or "")])
    yield _emit(["student", "timezone", escape_csv_cell(org_timezone)])
    yield _emit(["student", "preferred_language", escape_csv_cell(preferred_language)])
    yield _emit(["student", "classes", escape_csv_cell("; ".join(enrolled_class_names))])

    yield _emit(["attendance", "present", attendance_summary.present])
    yield _emit(["attendance", "late", attendance_summary.late])
    yield _emit(["attendance", "excused", attendance_summary.excused])
    yield _emit(["attendance", "absent", attendance_summary.absent])
    yield _emit(["attendance", "total_sessions", attendance_summary.total_sessions])
    yield _emit(
        [
            "attendance",
            "attendance_rate",
            format_attendance_rate_csv(attendance_summary.attendance_rate),
        ]
    )

    yield _emit(["practice", "distinct_ac_count", distinct_ac_count])
    yield _emit(["practice", "attempted_count", attempted_count])
    yield _emit(["practice", "easy_ac", easy_ac])
    yield _emit(["practice", "medium_ac", medium_ac])
    yield _emit(["practice", "hard_ac", hard_ac])
    yield _emit(["practice", "submissions_365d", total_submissions_365d])
    yield _emit(["practice", "daily_checkin_total_days", daily_checkin_total])
    yield _emit(["practice", "daily_checkin_current_streak", daily_checkin_streak])

    if by_class:
        yield _emit([])
        yield _emit(
            [
                "class_attendance",
                "class_id",
                "class_name",
                "present",
                "late",
                "excused",
                "absent",
                "total_sessions",
                "attendance_rate",
            ]
        )
        for cls in by_class:
            yield _emit(
                [
                    "class_attendance",
                    cls.class_id,
                    escape_csv_cell(cls.class_name),
                    cls.present,
                    cls.late,
                    cls.excused,
                    cls.absent,
                    cls.total_sessions,
                    format_attendance_rate_csv(cls.attendance_rate),
                ]
            )

    if topic_mastery:
        yield _emit([])
        yield _emit(["topic_mastery", "slug", "category_name", "solved_count"])
        for topic in topic_mastery:
            yield _emit(
                [
                    "topic_mastery",
                    escape_csv_cell(topic.slug),
                    escape_csv_cell(topic.name),
                    topic.solved_count,
                ]
            )

    yield _emit([])
    yield _emit(
        [
            "recent_submissions",
            "submission_id",
            "problem_code",
            "problem_title",
            "language",
            "verdict",
            "score",
            "time_ms",
            "memory_kb",
            "created_at",
        ]
    )
    for sub in recent_submissions:
        score_str = (
            f"{sub.raw_score}/{sub.max_score}"
            if sub.raw_score is not None and sub.max_score is not None
            else ""
        )
        yield _emit(
            [
                "recent_submissions",
                sub.submission_id,
                escape_csv_cell(sub.problem_code),
                escape_csv_cell(sub.problem_title),
                escape_csv_cell(sub.language),
                escape_csv_cell(sub.verdict),
                score_str,
                sub.time_ms if sub.time_ms is not None else "",
                sub.memory_kb if sub.memory_kb is not None else "",
                escape_csv_cell(sub.created_at),
            ]
        )
