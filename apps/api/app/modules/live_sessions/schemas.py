from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.attendance.schemas import AttendanceSessionDetailResponse


class LinkedAttendanceCreateInput(BaseModel):
    title: str | None = Field(default=None, max_length=128)
    duration_minutes: int = Field(default=10, ge=1, le=240)
    late_grace_minutes: int = Field(default=0, ge=0, le=120)


class CreateLiveSessionRequest(BaseModel):
    class_id: int = Field(gt=0)
    title: str | None = Field(default=None, max_length=160)
    resume_snapshot_id: int | None = Field(default=None, gt=0)
    create_attendance_session: LinkedAttendanceCreateInput | None = None


class LiveSessionStageSummaryResponse(BaseModel):
    mode: Literal["idle", "whiteboard", "showcase_code", "split"]
    student_id: int | None = None
    anonymous: bool = False
    student_display_label: str | None = None
    updated_at: str | None = None


class LiveSessionSummaryResponse(BaseModel):
    id: int
    public_id: str
    org_id: int
    class_id: int
    class_name: str
    started_by: int
    ended_by: int | None = None
    title: str | None = None
    status: Literal["active", "ended"]
    end_reason: str | None = None
    resumed_from_snapshot_id: int | None = None
    attendance_session_id: int | None = None
    started_at: dt.datetime
    last_teacher_seen_at: dt.datetime
    ended_at: dt.datetime | None = None
    stage: LiveSessionStageSummaryResponse
    active_teacher_count: int = 0
    active_student_share_count: int = 0
    whiteboard_page_count: int = 1


class LiveSessionDetailResponse(LiveSessionSummaryResponse):
    attendance_session: AttendanceSessionDetailResponse | None = None
    auto_snapshot_id: int | None = None
    already_ended: bool = False


class LiveCustomRunRequest(BaseModel):
    student_id: int | None = Field(default=None, gt=0)
    source_code: str | None = None
    language: str | None = None
    stdin: str = ""
    problem_id: int | str | None = None
    problem_code: str | None = None
    broadcast_to_stage: bool = False


class LiveCustomRunResponse(BaseModel):
    job_id: str
    status: Literal["queued"]
    time_limit_ms: int
    memory_limit_kb: int
    billed_user_id: int
    student_id: int | None = None
    broadcast_to_stage: bool = False


class CreateWhiteboardSnapshotRequest(BaseModel):
    label: str | None = Field(default=None, max_length=160)
    preview_asset_id: str | int | None = None


class WhiteboardSnapshotSummaryResponse(BaseModel):
    id: int
    org_id: int
    live_session_id: int
    class_id: int
    created_by: int
    snapshot_type: Literal["manual", "auto_end"]
    label: str | None = None
    page_count: int
    active_page_id: str
    preview_asset_id: int | None = None
    preview_asset_public_id: str | None = None
    preview_asset_url: str | None = None
    expires_at: dt.datetime
    created_at: dt.datetime


class WhiteboardSnapshotDetailResponse(WhiteboardSnapshotSummaryResponse):
    scene: dict[str, Any]
    scene_json: str


class AttachLiveSessionAssetsRequest(BaseModel):
    public_ids: list[str] = Field(min_length=1, max_length=20)


class AttachLiveSessionAssetsResponse(BaseModel):
    attached_public_ids: list[str]
