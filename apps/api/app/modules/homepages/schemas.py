from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

from app.modules.attendance.domain import AttendanceSessionStatus
from app.modules.attendance.schemas import (
    ActiveAttendanceSessionResponse,
    DailyCheckinStatusResponse,
)
from app.modules.auth.schemas import ActingOrgResponse
from app.modules.auth.types import Role
from app.modules.orgs.schemas import ClassStatus


class HomeProblemSummaryItem(BaseModel):
    id: int
    problem_code: str
    title: str
    difficulty: str
    visibility: str
    status: str
    has_test_bundle: bool
    updated_at: dt.datetime


class DashboardDifficultyBreakdown(BaseModel):
    easy: int = 0
    medium: int = 0
    hard: int = 0


class DashboardPracticeSummary(BaseModel):
    distinct_ac_count: int = 0
    attempted_count: int = 0
    total_submissions: int = 0
    difficulty_breakdown: DashboardDifficultyBreakdown = Field(
        default_factory=DashboardDifficultyBreakdown
    )


class DashboardRecentSubmissionItem(BaseModel):
    submission_id: int
    problem_id: int
    problem_code: str
    problem_title: str
    problem_status: str
    problem_visibility: str
    can_view_problem_statement: bool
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


class DashboardAssignmentItem(BaseModel):
    assignment_id: int
    title: str
    due_at: dt.datetime | None = None
    hard_deadline: bool = False
    is_overdue: bool = False
    completed_on_time: int = 0
    completed_late: int = 0
    total_problems: int = 0
    completion_rate: float = 0.0


class DashboardContestItem(BaseModel):
    contest_id: int
    title: str
    scoring_mode: str
    effective_phase: str
    start_at: dt.datetime
    end_at: dt.datetime
    is_exam_mode: bool = False
    is_enrolled: bool = False
    single_device_lock: bool = False
    lock_workspace_tree: bool = False


class DashboardHomeResponse(BaseModel):
    daily_checkin: DailyCheckinStatusResponse
    active_attendance_sessions: list[ActiveAttendanceSessionResponse]
    recent_problems: list[HomeProblemSummaryItem]
    practice_summary: DashboardPracticeSummary = Field(
        default_factory=DashboardPracticeSummary
    )
    recent_submissions: list[DashboardRecentSubmissionItem] = Field(default_factory=list)
    upcoming_assignments: list[DashboardAssignmentItem] = Field(default_factory=list)
    upcoming_contests: list[DashboardContestItem] = Field(default_factory=list)
    server_time_utc: dt.datetime | None = None


class TeachClassOption(BaseModel):
    id: int
    name: str
    status: ClassStatus
    student_count: int


class HomeAttendanceSessionItem(BaseModel):
    id: int
    class_id: int
    class_name: str
    title: str | None = None
    status: AttendanceSessionStatus
    is_active_window: bool
    opens_at: dt.datetime
    closes_at: dt.datetime
    late_until: dt.datetime
    present_count: int
    late_count: int
    excused_count: int
    absent_count: int
    total_students: int


class TeachTodayAttendanceSummary(BaseModel):
    sessions_today: int
    open_sessions: int
    present_count: int
    late_count: int
    excused_count: int
    absent_count: int
    attendance_rate: float | None = None
    recent_sessions: list[HomeAttendanceSessionItem]


class TeachProblemQueueSummary(BaseModel):
    draft_count: int
    missing_test_data_count: int
    items: list[HomeProblemSummaryItem]


class TeachHomeAssignmentItem(BaseModel):
    assignment_id: int
    title: str
    due_at: dt.datetime | None = None
    hard_deadline: bool = False
    problem_count: int = 0
    target_student_count: int = 0
    avg_completion_rate: float = 0.0


class TeachHomeContestItem(BaseModel):
    contest_id: int
    title: str
    scoring_mode: str
    effective_phase: str
    start_at: dt.datetime
    end_at: dt.datetime
    is_exam_mode: bool = False
    participant_count: int = 0
    unacknowledged_alert_count: int = 0


class StudentNeedingAttentionItem(BaseModel):
    student_id: int
    username: str
    display_name: str
    class_id: int
    class_name: str
    recent_submissions_7d: int
    absent_latest_closed_session: bool
    latest_closed_session_id: int | None = None
    overdue_assignment_count: int = 0
    reasons: list[str]


class TeachHomeResponse(BaseModel):
    organization: ActingOrgResponse
    actor_user_id: int
    actor_role: Role
    is_acting_org: bool
    today_local_date: dt.date
    selected_class_id: int | None = None
    classes: list[TeachClassOption]
    today_attendance: TeachTodayAttendanceSummary
    problem_queue: TeachProblemQueueSummary
    students_needing_attention: list[StudentNeedingAttentionItem]
    ongoing_assignments: list[TeachHomeAssignmentItem] = Field(default_factory=list)
    active_contests: list[TeachHomeContestItem] = Field(default_factory=list)
    server_time_utc: dt.datetime | None = None


class OrgAttendanceSummary(BaseModel):
    total_sessions: int
    open_sessions: int
    sessions_today: int
    present_count: int
    late_count: int
    excused_count: int
    absent_count: int
    attendance_rate: float | None = None
    recent_sessions: list[HomeAttendanceSessionItem]


class OrgHomeResponse(BaseModel):
    organization: ActingOrgResponse
    actor_user_id: int
    actor_role: Role
    is_acting_org: bool
    member_count: int
    active_class_count: int
    total_class_count: int
    active_teacher_count: int
    total_teacher_count: int
    active_student_count: int
    total_student_count: int
    attendance_summary: OrgAttendanceSummary
    active_assignments_count: int = 0
    active_contests_count: int = 0
    running_contests_count: int = 0
    finalized_contests_count: int = 0


class JudgeLanguageSummary(BaseModel):
    id: str
    name: str
    compiler: str
    runtime: str | None = None
    source_file: str


class JudgeEngineStatusResponse(BaseModel):
    status: str
    ready: bool
    readyz_http_status: int | None = None
    latency_ms: int | None = None
    dependencies: dict[str, str]
    languages: list[JudgeLanguageSummary]
    error: str | None = None


class AdminHomeResponse(BaseModel):
    actor_user_id: int
    acting_org: ActingOrgResponse | None = None
    active_organization_count: int
    total_organization_count: int
    user_count: int
    platform_public_problem_count: int
    published_platform_public_problem_count: int
    total_problem_count: int
    judge_engine: JudgeEngineStatusResponse


class HomeLiveClass(BaseModel):
    public_id: str
    class_id: int
    class_name: str
    title: str | None


class HomeHighlight(BaseModel):
    id: int
    title: str


class HomeCommunity(BaseModel):
    discussions: list[HomeHighlight]
    templates: list[HomeHighlight]
    discussion_count: int
    shared_template_count: int
    moderation_count: int | None


class HomeActivity(BaseModel):
    live_classes: list[HomeLiveClass] | None
    community: HomeCommunity | None
