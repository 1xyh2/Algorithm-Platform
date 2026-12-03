from __future__ import annotations

import datetime as dt

from pydantic import BaseModel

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


class DashboardHomeResponse(BaseModel):
    daily_checkin: DailyCheckinStatusResponse
    active_attendance_sessions: list[ActiveAttendanceSessionResponse]
    recent_problems: list[HomeProblemSummaryItem]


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


class StudentNeedingAttentionItem(BaseModel):
    student_id: int
    username: str
    display_name: str
    class_id: int
    class_name: str
    recent_submissions_7d: int
    absent_latest_closed_session: bool
    latest_closed_session_id: int | None = None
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
