from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    ORG_ADMIN = "org_admin"
    TEACHER = "teacher"
    STUDENT = "student"


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class OrgStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


ROLE_CAPABILITY_RANK: dict[Role, int] = {
    Role.STUDENT: 1,
    Role.TEACHER: 2,
    Role.ORG_ADMIN: 3,
    Role.SUPER_ADMIN: 4,
}

ROLE_HOME_PATH: dict[Role, str] = {
    Role.STUDENT: "/dashboard",
    Role.TEACHER: "/teach",
    Role.ORG_ADMIN: "/org",
    Role.SUPER_ADMIN: "/admin",
}


def role_home_path(role: Role) -> str:
    return ROLE_HOME_PATH[role]


@dataclass(frozen=True)
class ActorUser:
    id: int
    org_id: int | None
    org_name: str | None
    username: str
    display_name: str
    role: Role
    status: UserStatus
    must_change_password: bool
    avatar_url: str | None
    preferred_language: str
    bio: str | None


@dataclass(frozen=True)
class ActingOrg:
    id: int
    name: str
    slug: str
    timezone: str
    status: OrgStatus


@dataclass(frozen=True)
class AuthContext:
    actor_user: ActorUser
    effective_org_id: int | None
    is_acting_org: bool
    session_id: str
    acting_org: ActingOrg | None = None

    @property
    def is_super_admin(self) -> bool:
        return self.actor_user.role == Role.SUPER_ADMIN

    def has_role_at_least(self, min_role: Role) -> bool:
        return ROLE_CAPABILITY_RANK[self.actor_user.role] >= ROLE_CAPABILITY_RANK[min_role]


@dataclass(frozen=True)
class OrgScopedAuthContext:
    auth: AuthContext
    org: ActingOrg

    @property
    def org_id(self) -> int:
        return self.org.id

    @property
    def actor_user(self) -> ActorUser:
        return self.auth.actor_user

    @property
    def is_acting_org(self) -> bool:
        return self.auth.is_acting_org
