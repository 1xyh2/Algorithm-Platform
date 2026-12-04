from __future__ import annotations

from pydantic import BaseModel, Field

from app.modules.auth.types import ActingOrg, ActorUser, OrgStatus, Role, UserStatus


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=128)


class ActingOrgEnterRequest(BaseModel):
    org_id: int = Field(gt=0)


class ActingOrgExitRequest(BaseModel):
    org_id: int | None = Field(default=None, gt=0)


class UserSummaryResponse(BaseModel):
    id: int
    org_id: int | None
    org_name: str | None = None
    username: str
    display_name: str
    role: Role
    status: UserStatus
    must_change_password: bool
    avatar_url: str | None = None
    preferred_language: str
    bio: str | None = None

    @classmethod
    def from_actor(cls, actor: ActorUser) -> UserSummaryResponse:
        return cls(
            id=actor.id,
            org_id=actor.org_id,
            org_name=actor.org_name,
            username=actor.username,
            display_name=actor.display_name,
            role=actor.role,
            status=actor.status,
            must_change_password=actor.must_change_password,
            avatar_url=actor.avatar_url,
            preferred_language=actor.preferred_language,
            bio=actor.bio,
        )


class ActingOrgResponse(BaseModel):
    id: int
    name: str
    slug: str
    timezone: str
    status: OrgStatus

    @classmethod
    def from_domain(cls, org: ActingOrg) -> ActingOrgResponse:
        return cls(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=org.status,
        )


class OrganizationSummaryResponse(ActingOrgResponse):
    max_students: int | None = None
    max_teachers: int | None = None
    max_classes: int | None = None
    max_storage_bytes: int | None = None
    max_daily_judge_submissions: int | None = None
    max_concurrent_submissions: int | None = None
    max_low_inflight: int | None = None
    storage_used_bytes: int = 0


class LoginResponse(BaseModel):
    user: UserSummaryResponse
    home_path: str


class MeResponse(BaseModel):
    user: UserSummaryResponse
    home_path: str
    effective_org_id: int | None
    is_acting_org: bool
    acting_org: ActingOrgResponse | None = None


class ChangePasswordResponse(BaseModel):
    status: str
    user: UserSummaryResponse
    home_path: str
    revoked_sessions: int


class LogoutResponse(BaseModel):
    status: str


class ActingOrgEnterResponse(BaseModel):
    acting_org: ActingOrgResponse
    actor_user_id: int


class ActingOrgExitResponse(BaseModel):
    status: str
    actor_user_id: int
    exited_org_id: int | None = None


class AdminContextResponse(BaseModel):
    actor_user_id: int
    organization_count: int
    user_count: int
    acting_org: ActingOrgResponse | None = None


class OrgContextResponse(BaseModel):
    organization: ActingOrgResponse
    actor_user_id: int
    actor_role: Role
    is_acting_org: bool
    member_count: int


class TeachContextResponse(BaseModel):
    organization: ActingOrgResponse
    actor_user_id: int
    actor_role: Role
    is_acting_org: bool


class MemberActionResponse(BaseModel):
    user_id: int
    status: UserStatus
    must_change_password: bool
    revoked_sessions: int
