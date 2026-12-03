export type UserRole = "super_admin" | "org_admin" | "teacher" | "student";
export type UserStatus = "active" | "disabled";
export type OrgStatus = "active" | "suspended" | "archived";

export interface UserSummary {
  id: number;
  org_id: number | null;
  org_name: string | null;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  must_change_password: boolean;
  avatar_url: string | null;
  preferred_language: string;
  bio: string | null;
}

export interface ActingOrg {
  id: number;
  name: string;
  slug: string;
  timezone: string;
  status: OrgStatus;
}

export interface OrganizationSummary extends ActingOrg {
  max_students: number | null;
  max_teachers: number | null;
  max_classes: number | null;
  max_storage_bytes: number | null;
  max_daily_judge_submissions: number | null;
  storage_used_bytes: number;
}

export interface LoginResponse {
  user: UserSummary;
  home_path: string;
}

export interface MeResponse {
  user: UserSummary;
  home_path: string;
  effective_org_id: number | null;
  is_acting_org: boolean;
  acting_org: ActingOrg | null;
}

export interface ChangePasswordResponse {
  status: string;
  user: UserSummary;
  home_path: string;
  revoked_sessions: number;
}

export interface AdminContextResponse {
  actor_user_id: number;
  organization_count: number;
  user_count: number;
  acting_org: ActingOrg | null;
}

export interface OrgContextResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
  member_count: number;
}

export interface TeachContextResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
}

const ROLE_RANK: Record<UserRole, number> = {
  student: 1,
  teacher: 2,
  org_admin: 3,
  super_admin: 4,
};

export const ROLE_LABELS: Record<UserRole, string> = {
  student: "Student",
  teacher: "Teacher",
  org_admin: "Org Admin",
  super_admin: "Super Admin",
};

export const ROLE_HOME_PATHS: Record<UserRole, string> = {
  student: "/dashboard",
  teacher: "/teach",
  org_admin: "/org",
  super_admin: "/admin",
};

export function roleHomePath(role: UserRole): string {
  return ROLE_HOME_PATHS[role];
}

export function hasRoleAtLeast(role: UserRole, minRole: UserRole): boolean {
  return ROLE_RANK[role] >= ROLE_RANK[minRole];
}

const SANITIZE_BASE_ORIGIN = "http://localhost.local";
const ASCII_CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;
const DISALLOWED_NEXT_PATHNAMES = new Set(["/", "/login", "/change-password", "/403"]);

export function sanitizeNextPath(raw: string | null | undefined): string | null {
  if (!raw) {
    return null;
  }
  if (raw.includes("\\") || ASCII_CONTROL_CHAR_RE.test(raw)) {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed, SANITIZE_BASE_ORIGIN);
  } catch {
    return null;
  }

  if (
    parsed.origin !== SANITIZE_BASE_ORIGIN ||
    !parsed.pathname.startsWith("/") ||
    parsed.pathname.startsWith("//")
  ) {
    return null;
  }

  const normalizedPathname = parsed.pathname.replace(/\/+$/, "") || "/";
  if (DISALLOWED_NEXT_PATHNAMES.has(normalizedPathname)) {
    return null;
  }

  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}
