from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from app.modules.attendance.domain import AttendanceRecordStatus
from app.modules.auth.schemas import UserSummaryResponse
from app.modules.auth.types import Role, UserStatus
from app.modules.orgs.schemas import ClassStatus


class ProfileClassRef(BaseModel):
    id: int
    name: str
    status: ClassStatus


class ProfileAttendanceCounts(BaseModel):
    present: int = 0
    late: int = 0
    excused: int = 0
    absent: int = 0
    total_sessions: int = 0
    attendance_rate: float | None = None


class ProfileClassAttendanceSummary(ProfileAttendanceCounts):
    class_id: int
    class_name: str
    class_status: ClassStatus


class ProfileAttendanceCalendarItem(BaseModel):
    session_id: int
    class_id: int
    class_name: str
    session_title: str | None = None
    local_date: dt.date
    opens_at: dt.datetime
    status: AttendanceRecordStatus
    checked_in_at: dt.datetime | None = None
    note: str | None = None


class ProfileAttendanceOverview(BaseModel):
    selected_class_id: int | None = None
    summary: ProfileAttendanceCounts
    by_class: list[ProfileClassAttendanceSummary]
    calendar: list[ProfileAttendanceCalendarItem]


class ProfileDifficultyBreakdown(BaseModel):
    easy: int = 0
    medium: int = 0
    hard: int = 0


class ProfileTopicMasteryItem(BaseModel):
    category_id: int
    slug: str
    name: str
    solved_count: int


class ProfileDailyCheckinBadge(BaseModel):
    total_days: int = 0
    current_streak: int = 0
    checked_in_today: bool = False
    last_checkin_date: dt.date | None = None


class ProfilePracticeOverview(BaseModel):
    distinct_ac_count: int = 0
    attempted_count: int = 0
    difficulty_breakdown: ProfileDifficultyBreakdown = Field(
        default_factory=ProfileDifficultyBreakdown
    )
    heatmap_365d: dict[str, int] = Field(default_factory=dict)
    heatmap_start_date: dt.date
    heatmap_end_date: dt.date
    total_submissions_365d: int = 0
    topic_tag_mastery: list[ProfileTopicMasteryItem] = Field(default_factory=list)
    daily_checkin_badge: ProfileDailyCheckinBadge = Field(
        default_factory=ProfileDailyCheckinBadge
    )


class ProfileRecentSubmissionItem(BaseModel):
    submission_id: int
    problem_id: int
    problem_code: str
    problem_title: str
    problem_status: str
    problem_visibility: str
    can_view_problem_statement: bool
    can_view_submission_detail: bool
    language: str
    status: str
    verdict: str | None = None
    raw_score: int | None = None
    max_score: int | None = None
    time_ms: int | None = None
    memory_kb: int | None = None
    passed_cases: int = 0
    total_cases: int = 0
    created_at: dt.datetime


class ProfileContestHistoryItem(BaseModel):
    contest_id: int
    title: str
    scoring_mode: str
    start_at: dt.datetime
    final_score: int
    solved_count: int
    penalty: int
    final_rank: int | None = None
    total_participants: int
    percentile: float | None = None
    is_exam_mode: bool = False
    rank_hidden: bool = False
    proctor_alert_count: int | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if self.proctor_alert_count is None:
            data.pop("proctor_alert_count", None)
        return data


class ProfilePercentileTrendPoint(BaseModel):
    contest_id: int
    title: str
    start_at: dt.datetime
    final_rank: int
    total_participants: int
    percentile: float


class ProfileAssignmentProgressItem(BaseModel):
    assignment_id: int
    title: str
    due_at: dt.datetime | None = None
    hard_deadline: bool = False
    is_overdue: bool = False
    completed_on_time: int = 0
    completed_late: int = 0
    total_problems: int = 0
    completion_rate: float = 0.0


class ProfileExamProctorAlertItem(BaseModel):
    contest_id: int
    contest_title: str
    switched_at: str
    old_ip: str | None = None
    new_ip: str | None = None
    acknowledged_by: int | None = None
    acknowledged_at: str | None = None


class ProfileAnalyticsResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    role: Role
    status: UserStatus
    org_id: int | None = None
    org_name: str | None = None
    org_timezone: str
    avatar_url: str | None = None
    preferred_language: str
    bio: str | None = None
    classes: list[ProfileClassRef]
    is_self: bool
    can_manage: bool
    manage_class_id: int | None = None
    attendance: ProfileAttendanceOverview
    practice: ProfilePracticeOverview
    recent_submissions: list[ProfileRecentSubmissionItem]
    contest_history: list[ProfileContestHistoryItem] = Field(default_factory=list)
    percentile_trend: list[ProfilePercentileTrendPoint] = Field(default_factory=list)
    assignment_progress: list[ProfileAssignmentProgressItem] = Field(default_factory=list)
    exam_proctor_alerts: list[ProfileExamProctorAlertItem] | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if self.exam_proctor_alerts is None:
            data.pop("exam_proctor_alerts", None)
        return data


class SelfProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    avatar_url: str | None = None
    preferred_language: str | None = None
    bio: str | None = None
    current_password: str | None = None
    new_password: str | None = None


class SelfProfileUpdateResponse(BaseModel):
    user: UserSummaryResponse
    password_changed: bool = False
    revoked_sessions: int = 0
