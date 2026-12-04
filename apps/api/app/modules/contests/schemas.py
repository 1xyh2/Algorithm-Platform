from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.auth.types import UserStatus
from app.modules.contests.scoring import (
    ContestStatus,
    EffectiveContestPhase,
    EnrolledVia,
    EnrollmentMode,
    ParticipationStatus,
    ScoringMode,
)
from app.modules.orgs.schemas import ClassStatus
from app.modules.problems.schemas import (
    ProblemDetailResponse,
    ProblemDifficulty,
    ProblemStatus,
    ProblemVisibility,
)
from app.modules.submissions.schemas import SubmissionSummaryResponse


def _strip_required(value: str, field_name: str, max_len: int) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} must be at most {max_len} characters")
    return cleaned


def _strip_optional(value: str | None, max_len: int | None = None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"Value must be at most {max_len} characters")
    return cleaned


class ContestConfigWarning(BaseModel):
    code: str
    severity: Literal["warning"] = "warning"
    problem_id: int
    problem_code: str
    label: str
    visibility: ProblemVisibility
    message: str


class ContestAnnouncementResponse(BaseModel):
    id: str
    author_user_id: int
    author_name: str
    content: str
    created_at: str


class ContestProblemInput(BaseModel):
    problem_id: int = Field(ge=1)
    label: str | None = Field(default=None, max_length=8)
    sort_order: int | None = Field(default=None, ge=0, le=1000)
    max_score: int = Field(default=100, ge=1, le=10000)
    wrong_penalty: int | None = Field(default=None, ge=0, le=10000)


class ContestCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    scoring_mode: ScoringMode
    enrollment_mode: EnrollmentMode
    access_code: str | None = Field(default=None, max_length=64)
    start_at: dt.datetime
    end_at: dt.datetime
    freeze_minutes_before_end: int = Field(default=0, ge=0, le=10080)
    upsolving_enabled: bool = False
    is_exam_mode: bool = False
    hide_standings_from_students: bool = False
    disclose_exam_rank_to_students: bool = False
    lock_workspace_tree: bool = False
    single_device_lock: bool = False
    problems: list[ContestProblemInput] | None = None
    class_ids: list[int] | None = None
    whitelist_user_ids: list[int] | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _strip_required(value, "title", 200)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value, 10000)

    @field_validator("access_code")
    @classmethod
    def validate_access_code(cls, value: str | None) -> str | None:
        return _strip_optional(value, 64)

    @model_validator(mode="after")
    def apply_exam_mode_defaults(self) -> ContestCreateRequest:
        if self.is_exam_mode:
            self.hide_standings_from_students = True
            if "lock_workspace_tree" not in self.model_fields_set:
                self.lock_workspace_tree = True
        return self


class ContestUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    scoring_mode: ScoringMode | None = None
    enrollment_mode: EnrollmentMode | None = None
    access_code: str | None = Field(default=None, max_length=64)
    start_at: dt.datetime | None = None
    end_at: dt.datetime | None = None
    freeze_minutes_before_end: int | None = Field(default=None, ge=0, le=10080)
    upsolving_enabled: bool | None = None
    is_exam_mode: bool | None = None
    hide_standings_from_students: bool | None = None
    disclose_exam_rank_to_students: bool | None = None
    lock_workspace_tree: bool | None = None
    single_device_lock: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value, "title", 200)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value, 10000)

    @field_validator("access_code")
    @classmethod
    def validate_access_code(cls, value: str | None) -> str | None:
        return _strip_optional(value, 64)


class ContestProblemsPutRequest(BaseModel):
    problems: list[ContestProblemInput] = Field(max_length=100)


class ContestTargetClassesPutRequest(BaseModel):
    class_ids: list[int] = Field(default_factory=list, max_length=100)


class ContestWhitelistPutRequest(BaseModel):
    user_ids: list[int] = Field(default_factory=list, max_length=2000)


class ContestExtendRequest(BaseModel):
    add_minutes: int | None = Field(default=None, ge=1, le=1440)
    new_end_at: dt.datetime | None = None
    reason: str | None = Field(default=None, max_length=500)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str | None) -> str | None:
        return _strip_optional(value, 500)

    @model_validator(mode="after")
    def validate_target(self) -> ContestExtendRequest:
        if (self.add_minutes is None) == (self.new_end_at is None):
            raise ValueError("Provide exactly one of add_minutes or new_end_at")
        return self


class ContestAnnouncementCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return _strip_required(value, "content", 4000)


class ContestRegisterRequest(BaseModel):
    access_code: str | None = Field(default=None, max_length=64)

    @field_validator("access_code")
    @classmethod
    def validate_access_code(cls, value: str | None) -> str | None:
        return _strip_optional(value, 64)


class ContestTargetClassResponse(BaseModel):
    class_id: int
    class_name: str
    status: ClassStatus


class ContestWhitelistUserResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    status: UserStatus
    participation_status: ParticipationStatus
    submission_count: int


class TeachContestProblemResponse(BaseModel):
    id: int
    problem_id: int
    problem_code: str
    title: str
    difficulty: ProblemDifficulty
    status: ProblemStatus
    visibility: ProblemVisibility
    has_test_bundle: bool
    active_bundle_id: str | None = None
    active_bundle_version: int | None = None
    label: str
    sort_order: int
    max_score: int
    wrong_penalty: int
    pinned_bundle_id: str | None = None
    pinned_bundle_version: int | None = None
    pinned_time_limit_ms: int | None = None
    pinned_memory_limit_kb: int | None = None
    pinned_at: dt.datetime | None = None
    latest_bundle_version: int | None = None
    update_available: bool = False


class ProctorAlertResponse(BaseModel):
    switched_at: str
    old_ip: str | None = None
    new_ip: str | None = None
    old_session_prefix: str | None = None
    new_session_prefix: str | None = None
    acknowledged_by: int | None = None
    acknowledged_at: str | None = None


class TeachContestParticipantResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    enrolled_via: EnrolledVia
    participation_status: ParticipationStatus
    submission_count: int
    score: int
    solved_count: int
    penalty: int
    last_effective_at: dt.datetime | None = None
    problem_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    active_exam_ip: str | None = None
    active_exam_session_prefix: str | None = None
    proctor_alerts: list[ProctorAlertResponse] = Field(default_factory=list)
    unacknowledged_alert_count: int = 0
    joined_at: dt.datetime


class TeachContestSummaryResponse(BaseModel):
    id: int
    org_id: int
    title: str
    description: str | None
    created_by: int
    created_by_username: str
    created_by_display_name: str
    scoring_mode: ScoringMode
    enrollment_mode: EnrollmentMode
    has_access_code: bool
    status: ContestStatus
    effective_status: EffectiveContestPhase
    start_at: dt.datetime
    end_at: dt.datetime
    freeze_minutes_before_end: int
    unfrozen_at: dt.datetime | None
    upsolving_enabled: bool
    is_exam_mode: bool
    hide_standings_from_students: bool
    disclose_exam_rank_to_students: bool
    lock_workspace_tree: bool
    single_device_lock: bool
    problem_count: int
    target_class_count: int
    participant_count: int
    active_participant_count: int
    announcement_count: int
    warning_count: int
    unacknowledged_alert_count: int = 0
    server_time_utc: dt.datetime
    created_at: dt.datetime
    updated_at: dt.datetime


class TeachContestDetailResponse(TeachContestSummaryResponse):
    access_code: str | None = None
    problems: list[TeachContestProblemResponse] = Field(default_factory=list)
    target_classes: list[ContestTargetClassResponse] = Field(default_factory=list)
    whitelist_users: list[ContestWhitelistUserResponse] = Field(default_factory=list)
    participants: list[TeachContestParticipantResponse] = Field(default_factory=list)
    announcements: list[ContestAnnouncementResponse] = Field(default_factory=list)
    warnings: list[ContestConfigWarning] = Field(default_factory=list)


class TeachContestListResponse(BaseModel):
    items: list[TeachContestSummaryResponse]
    total: int


class ContestSubmissionItemResponse(SubmissionSummaryResponse):
    label: str | None = None


class ContestSubmissionListResponse(BaseModel):
    items: list[ContestSubmissionItemResponse]
    total: int
    page: int
    page_size: int
    blind_masked: bool = False


class StudentContestSummaryResponse(BaseModel):
    id: int
    org_id: int
    title: str
    description: str | None
    scoring_mode: ScoringMode
    enrollment_mode: EnrollmentMode
    requires_access_code: bool
    status: ContestStatus
    effective_status: EffectiveContestPhase
    start_at: dt.datetime
    end_at: dt.datetime
    freeze_minutes_before_end: int
    upsolving_enabled: bool
    is_exam_mode: bool
    hide_standings_from_students: bool
    disclose_exam_rank_to_students: bool = False
    lock_workspace_tree: bool = False
    single_device_lock: bool = False
    problem_count: int
    is_enrolled: bool
    enrolled_via: EnrolledVia | None = None
    participation_status: ParticipationStatus | None = None
    server_time_utc: dt.datetime


class StudentContestListResponse(BaseModel):
    items: list[StudentContestSummaryResponse]
    total: int


class StudentContestProblemSummary(BaseModel):
    label: str
    sort_order: int
    title: str
    difficulty: ProblemDifficulty
    max_score: int
    wrong_penalty: int
    my_score: int | None = None
    my_solved: bool | None = None
    my_attempts: int = 0
    my_wrong_attempts: int | None = None
    my_last_verdict: str | None = None
    blind_masked: bool = False


class StudentContestParticipantSummary(BaseModel):
    enrolled_via: EnrolledVia
    participation_status: ParticipationStatus
    submission_count: int
    score: int | None = None
    solved_count: int | None = None
    penalty: int | None = None
    last_effective_at: dt.datetime | None = None
    blind_masked: bool = False
    problem_states: dict[str, dict[str, Any]] = Field(default_factory=dict)


class StudentContestDetailResponse(StudentContestSummaryResponse):
    announcements: list[ContestAnnouncementResponse] = Field(default_factory=list)
    problems: list[StudentContestProblemSummary] = Field(default_factory=list)
    my_participant: StudentContestParticipantSummary | None = None


class ContestProblemNavItem(BaseModel):
    label: str
    title: str
    max_score: int


class ContestProblemDetailResponse(BaseModel):
    contest_id: int
    contest_title: str
    scoring_mode: ScoringMode
    effective_status: EffectiveContestPhase
    start_at: dt.datetime
    end_at: dt.datetime
    server_time_utc: dt.datetime
    is_exam_mode: bool
    hide_standings_from_students: bool = False
    disclose_exam_rank_to_students: bool = False
    lock_workspace_tree: bool = False
    single_device_lock: bool = False
    oi_blind_active: bool
    upsolving_enabled: bool = False
    label: str
    sort_order: int
    max_score: int
    wrong_penalty: int
    pinned_bundle_id: str | None = None
    pinned_bundle_version: int | None = None
    pinned_time_limit_ms: int | None = None
    pinned_memory_limit_kb: int | None = None
    pinned_at: dt.datetime | None = None
    latest_bundle_version: int | None = None
    update_available: bool = False
    problem: ProblemDetailResponse
    problem_nav: list[ContestProblemNavItem] = Field(default_factory=list)


class ContestStandingsProblemColumnResponse(BaseModel):
    problem_id: int
    label: str
    max_score: int
    sort_order: int


class ContestStandingsCellResponse(BaseModel):
    problem_id: int
    label: str
    attempts: int
    wrong_before_ac: int | None = None
    solved: bool | None = None
    score: int | None = None
    max_score: int | None = None
    penalty: int | None = None
    first_ac_at: str | None = None
    effective_submission_id: int | None = None
    effective_at: str | None = None
    last_verdict: str | None = None
    pending_after_freeze: int = 0
    blind_masked: bool = False


class ContestStandingsRowResponse(BaseModel):
    rank: int | None = None
    user_id: int
    username: str
    display_name: str
    participation_status: ParticipationStatus
    submission_count: int
    score: int | None = None
    solved_count: int | None = None
    penalty: int | None = None
    last_effective_at: str | None = None
    pending_after_freeze: int = 0
    is_finalized: bool = False
    blind_masked: bool = False
    problems: dict[str, ContestStandingsCellResponse] = Field(default_factory=dict)


class ContestStandingsResponse(BaseModel):
    contest_id: int
    contest_title: str
    scoring_mode: ScoringMode
    status: ContestStatus
    effective_status: EffectiveContestPhase
    standings_version: int
    view_scope: Literal["live", "frozen", "oi_blind"]
    is_frozen: bool
    blind_masked: bool = False
    start_at: str
    end_at: str
    freeze_minutes_before_end: int
    freeze_at: str | None = None
    unfrozen_at: str | None = None
    is_finalized: bool = False
    finalized_at: str | None = None
    total_participants: int
    server_time_utc: str
    etag: str
    problems: list[ContestStandingsProblemColumnResponse] = Field(default_factory=list)
    rows: list[ContestStandingsRowResponse] = Field(default_factory=list)


class ContestRejudgeRequest(BaseModel):
    submission_ids: list[int] | None = Field(default=None, max_length=2000)
    problem_id: int | None = Field(default=None, ge=1)
    label: str | None = Field(default=None, max_length=8)
    upgrade_pinned_bundle: bool = False

    @field_validator("submission_ids")
    @classmethod
    def validate_submission_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        deduped = list(dict.fromkeys(int(sid) for sid in value))
        if not deduped:
            raise ValueError("submission_ids must not be empty when provided")
        if any(sid <= 0 for sid in deduped):
            raise ValueError("submission_ids must contain positive integers")
        return deduped

    @field_validator("label")
    @classmethod
    def validate_label(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value, 8)
        return cleaned.upper() if cleaned is not None else None


class ContestRejudgeResponse(BaseModel):
    contest_id: int
    upgraded_problem_ids: list[int] = Field(default_factory=list)
    queued_count: int
    submission_ids: list[int] = Field(default_factory=list)
    org_pending_queue_length: int


class ContestRejudgeStatusResponse(BaseModel):
    contest_id: int
    total_submissions: int
    pending_count: int
    queued_count: int
    running_count: int
    in_progress: bool


class ActiveExamLockResponse(BaseModel):
    is_locked: bool
    in_active_exam: bool
    contest_id: int | None = None
    contest_title: str | None = None
    end_at: dt.datetime | None = None
    lock_workspace_tree: bool = False
    single_device_lock: bool = False
    server_time_utc: dt.datetime


class ExamEnterResponse(BaseModel):
    contest_id: int
    is_exam_mode: bool
    lock_workspace_tree: bool
    single_device_lock: bool
    session_bound: bool
    handover_detected: bool
    revoked_other_sessions: int
    active_exam_ip: str | None = None
    server_time_utc: dt.datetime


class TeachContestProctorParticipantResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    enrolled_via: EnrolledVia
    participation_status: ParticipationStatus
    submission_count: int
    score: int
    solved_count: int
    penalty: int
    last_effective_at: dt.datetime | None = None
    problem_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    active_exam_ip: str | None = None
    active_exam_session_prefix: str | None = None
    proctor_alerts: list[ProctorAlertResponse] = Field(default_factory=list)
    unacknowledged_alert_count: int = 0
    joined_at: dt.datetime | None = None


class TeachContestProctorResponse(BaseModel):
    contest_id: int
    contest_title: str
    scoring_mode: ScoringMode
    status: ContestStatus
    effective_status: EffectiveContestPhase
    is_exam_mode: bool
    hide_standings_from_students: bool
    disclose_exam_rank_to_students: bool
    lock_workspace_tree: bool
    single_device_lock: bool
    total_participants: int
    active_participants: int
    total_alerts: int
    unacknowledged_alerts: int
    server_time_utc: dt.datetime
    participants: list[TeachContestProctorParticipantResponse] = Field(default_factory=list)


class ProctorAlertsAcknowledgeResponse(BaseModel):
    contest_id: int
    user_id: int
    acknowledged_count: int
    unacknowledged_alert_count: int
    proctor_alerts: list[ProctorAlertResponse] = Field(default_factory=list)
