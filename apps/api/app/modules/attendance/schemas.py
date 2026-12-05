from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field, field_validator

from app.modules.attendance.domain import (
    AttendanceRecordStatus,
    AttendanceSessionStatus,
    FortuneLevel,
    validate_checkin_code,
)
from app.modules.auth.types import UserStatus


class FortuneAdviceItemResponse(BaseModel):
    title: str
    detail: str


class DailyFortuneResponse(BaseModel):
    level: FortuneLevel
    good: list[FortuneAdviceItemResponse]
    bad: list[FortuneAdviceItemResponse]


class DailyCheckinStatusResponse(BaseModel):
    checked_in: bool
    checkin_date: dt.date
    timezone: str
    streak: int
    total_checkins: int
    checked_in_at: dt.datetime | None = None
    fortune: DailyFortuneResponse | None = None


class DailyCheckinActionResponse(DailyCheckinStatusResponse):
    already_checked_in: bool = False


class ActiveAttendanceSessionResponse(BaseModel):
    session_id: int
    class_id: int
    class_name: str
    title: str | None = None
    status: AttendanceSessionStatus
    opens_at: dt.datetime
    closes_at: dt.datetime
    late_until: dt.datetime
    is_late_window: bool
    my_status: AttendanceRecordStatus
    checked_in_at: dt.datetime | None = None


class StudentCheckinRequest(BaseModel):
    code: str = Field(min_length=1, max_length=16)

    @field_validator("code")
    @classmethod
    def _validate_ascii_digits(cls, value: str) -> str:
        return validate_checkin_code(value)


class StudentCheckinResponse(BaseModel):
    session_id: int
    status: AttendanceRecordStatus
    checked_in_at: dt.datetime | None = None
    already_checked_in: bool = False


class CreateAttendanceSessionRequest(BaseModel):
    title: str | None = Field(default=None, max_length=128)
    duration_minutes: int = Field(default=10, ge=1, le=240)
    late_grace_minutes: int = Field(default=0, ge=0, le=120)
    live_session_id: int | None = Field(default=None, gt=0)


class ExtendAttendanceSessionRequest(BaseModel):
    extend_minutes: int = Field(default=5, ge=1, le=240)
    late_grace_minutes: int | None = Field(default=None, ge=0, le=120)


class ManualOverrideRecordRequest(BaseModel):
    status: AttendanceRecordStatus
    note: str | None = Field(default=None, max_length=255)


class AttendanceCountsResponse(BaseModel):
    present: int
    late: int
    excused: int
    absent: int
    total_students: int
    attendance_rate: float | None = None


class AttendanceRecordResponse(BaseModel):
    id: int
    session_id: int
    student_id: int
    username: str
    display_name: str
    student_status: UserStatus
    status: AttendanceRecordStatus
    checked_in_at: dt.datetime | None = None
    note: str | None = None
    updated_by: int | None = None
    updated_by_username: str | None = None
    updated_at: dt.datetime


class AttendanceOverrideResponse(BaseModel):
    record: AttendanceRecordResponse
    audit_log_id: int


class AttendanceAuditLogResponse(BaseModel):
    id: int
    session_id: int
    record_id: int
    student_id: int
    student_username: str
    student_display_name: str
    actor_user_id: int
    actor_username: str
    actor_display_name: str
    from_status: AttendanceRecordStatus
    to_status: AttendanceRecordStatus
    note: str | None = None
    created_at: dt.datetime


class AttendanceSessionSummaryResponse(BaseModel):
    id: int
    org_id: int
    class_id: int
    class_name: str
    created_by: int
    live_session_id: int | None = None
    title: str | None = None
    checkin_code: str
    status: AttendanceSessionStatus
    is_active_window: bool
    opens_at: dt.datetime
    closes_at: dt.datetime
    late_until: dt.datetime
    closed_at: dt.datetime | None = None
    counts: AttendanceCountsResponse
    created_at: dt.datetime
    updated_at: dt.datetime


class AttendanceSessionDetailResponse(AttendanceSessionSummaryResponse):
    records: list[AttendanceRecordResponse]


class StudentAttendanceSummaryItem(BaseModel):
    student_id: int
    username: str
    display_name: str
    student_status: UserStatus
    is_currently_enrolled: bool
    present: int
    late: int
    excused: int
    absent: int
    total_sessions: int
    attendance_rate: float | None = None


class ClassAttendanceSummaryResponse(BaseModel):
    class_id: int
    class_name: str
    timezone: str
    session_count: int
    open_session_count: int
    closed_session_count: int
    present_count: int
    late_count: int
    excused_count: int
    absent_count: int
    attendance_rate: float | None = None
    students: list[StudentAttendanceSummaryItem]
