from __future__ import annotations

import datetime as dt
from enum import StrEnum

from pydantic import BaseModel, Field

from app.modules.auth.schemas import (
    MemberActionResponse,
    OrganizationSummaryResponse,
    UserSummaryResponse,
)
from app.modules.auth.types import OrgStatus, Role, UserStatus
from app.modules.orgs.validators import DEFAULT_ORG_TIMEZONE


class ClassStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class CredentialReceiptItem(BaseModel):
    user_id: int
    username: str
    display_name: str
    role: Role
    temporary_password: str
    must_change_password: bool = True


class CredentialReceiptResponse(CredentialReceiptItem):
    org_slug: str | None = None
    class_name: str | None = None
    credentials_csv: str


class InitialOrgAdminInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    initial_password: str | None = Field(default=None, max_length=128)


class CreateOrganizationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64)
    timezone: str = Field(default=DEFAULT_ORG_TIMEZONE, min_length=1, max_length=64)
    initial_admin: InitialOrgAdminInput


class CreateOrganizationResponse(BaseModel):
    organization: OrganizationSummaryResponse
    initial_admin: UserSummaryResponse
    credential_receipt: CredentialReceiptResponse


class UpdateOrganizationRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class UpdateOrganizationStatusRequest(BaseModel):
    status: OrgStatus
    reason: str | None = Field(default=None, max_length=255)


class OrganizationStatusTransitionResponse(BaseModel):
    organization: OrganizationSummaryResponse
    previous_status: OrgStatus
    status: OrgStatus
    revoked_sessions: int
    revoked_users: int
    cancelled_testcase_gen_jobs: int
    cancelled_rejudge_jobs: int = 0
    ended_live_sessions: int = 0
    published_lifecycle_event: bool


class UpdateOrganizationQuotasRequest(BaseModel):
    max_students: int | None = Field(default=None, ge=0, le=1_000_000)
    max_teachers: int | None = Field(default=None, ge=0, le=100_000)
    max_classes: int | None = Field(default=None, ge=0, le=100_000)
    max_storage_bytes: int | None = Field(default=None, ge=0, le=10 * 1024 * 1024 * 1024 * 1024)
    max_concurrent_submissions: int | None = Field(default=None, ge=0, le=100_000)
    max_low_inflight: int | None = Field(default=None, ge=0, le=1_000)


class OrganizationQuotasResponse(BaseModel):
    org_id: int
    org_name: str
    org_slug: str
    org_status: OrgStatus
    max_students: int | None
    max_teachers: int | None
    max_classes: int | None
    max_storage_bytes: int | None
    max_concurrent_submissions: int | None
    max_low_inflight: int | None
    students_count: int
    teachers_count: int
    classes_count: int
    storage_used_bytes: int
    active_judge_inflight: int
    active_low_inflight: int


class OrganizationDetailResponse(OrganizationSummaryResponse):
    students_count: int = 0
    teachers_count: int = 0
    classes_count: int = 0
    active_judge_inflight: int = 0
    active_low_inflight: int = 0


class CreateOrgAdminRequest(BaseModel):
    org_id: int = Field(gt=0)
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    initial_password: str | None = Field(default=None, max_length=128)


class CreateOrgUserRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    initial_password: str | None = Field(default=None, max_length=128)


class CreateOrgStudentRequest(CreateOrgUserRequest):
    class_ids: list[int] = Field(default_factory=list)


class UpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    preferred_language: str | None = Field(default=None, min_length=1, max_length=32)


class OptionalResetPasswordRequest(BaseModel):
    new_password: str | None = Field(default=None, max_length=128)


class ProvisionedUserResponse(BaseModel):
    user: UserSummaryResponse
    credential_receipt: CredentialReceiptResponse


class PasswordResetReceiptResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    role: Role
    status: UserStatus
    must_change_password: bool
    revoked_sessions: int
    temporary_password: str
    credentials_csv: str


class ClassRefResponse(BaseModel):
    id: int
    name: str
    status: ClassStatus


class OrgUserDetailResponse(UserSummaryResponse):
    classes: list[ClassRefResponse] = Field(default_factory=list)


class ClassTeacherMemberResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    role: Role
    status: UserStatus
    is_lead: bool
    assigned_at: dt.datetime


class ClassStudentMemberResponse(BaseModel):
    user_id: int
    username: str
    display_name: str
    status: UserStatus
    enrolled_at: dt.datetime


class ClassDetailResponse(BaseModel):
    id: int
    org_id: int
    name: str
    status: ClassStatus
    created_at: dt.datetime
    updated_at: dt.datetime
    teacher_count: int
    student_count: int
    teachers: list[ClassTeacherMemberResponse]
    students: list[ClassStudentMemberResponse]


class CreateClassRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    lead_teacher_id: int | None = Field(default=None, gt=0)
    teacher_ids: list[int] = Field(default_factory=list)
    student_ids: list[int] = Field(default_factory=list)


class UpdateClassRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class AssignClassTeacherRequest(BaseModel):
    teacher_id: int = Field(gt=0)
    is_lead: bool = False


class EnrollClassStudentRequest(BaseModel):
    student_id: int = Field(gt=0)


class BulkImportErrorItem(BaseModel):
    row_number: int
    username: str | None = None
    reason: str


class BulkStudentImportResponse(BaseModel):
    class_id: int
    class_name: str
    total_rows: int
    created_count: int
    failed_count: int
    created: list[CredentialReceiptItem]
    failed: list[BulkImportErrorItem]
    credentials_csv: str | None = None


__all__ = [
    "AssignClassTeacherRequest",
    "BulkImportErrorItem",
    "BulkStudentImportResponse",
    "ClassDetailResponse",
    "ClassRefResponse",
    "ClassStatus",
    "ClassStudentMemberResponse",
    "ClassTeacherMemberResponse",
    "CreateClassRequest",
    "CreateOrgAdminRequest",
    "CreateOrgStudentRequest",
    "CreateOrgUserRequest",
    "CreateOrganizationRequest",
    "CreateOrganizationResponse",
    "CredentialReceiptItem",
    "CredentialReceiptResponse",
    "EnrollClassStudentRequest",
    "InitialOrgAdminInput",
    "MemberActionResponse",
    "OptionalResetPasswordRequest",
    "OrgUserDetailResponse",
    "OrganizationDetailResponse",
    "OrganizationQuotasResponse",
    "OrganizationStatusTransitionResponse",
    "OrganizationSummaryResponse",
    "PasswordResetReceiptResponse",
    "ProvisionedUserResponse",
    "UpdateClassRequest",
    "UpdateOrganizationQuotasRequest",
    "UpdateOrganizationRequest",
    "UpdateOrganizationStatusRequest",
    "UpdateUserRequest",
    "UserSummaryResponse",
]
