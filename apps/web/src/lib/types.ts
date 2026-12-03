export type UserRole = "super_admin" | "org_admin" | "teacher" | "student";
export type UserStatus = "active" | "disabled";
export type OrgStatus = "active" | "suspended" | "archived";
export type ClassStatus = "active" | "archived";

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

export interface MemberActionResponse {
  user_id: number;
  status: UserStatus;
  must_change_password: boolean;
  revoked_sessions: number;
}

export interface CredentialReceiptItem {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  temporary_password: string;
  must_change_password: boolean;
}

export interface CredentialReceipt extends CredentialReceiptItem {
  org_slug: string | null;
  class_name: string | null;
  credentials_csv: string;
}

export interface CreateOrganizationResponse {
  organization: OrganizationSummary;
  initial_admin: UserSummary;
  credential_receipt: CredentialReceipt;
}

export interface ProvisionedUserResponse {
  user: UserSummary;
  credential_receipt: CredentialReceipt;
}

export interface PasswordResetReceipt {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  must_change_password: boolean;
  revoked_sessions: number;
  temporary_password: string;
  credentials_csv: string;
}

export interface ClassRef {
  id: number;
  name: string;
  status: ClassStatus;
}

export interface OrgUserDetail extends UserSummary {
  classes: ClassRef[];
}

export interface ClassTeacherMember {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  is_lead: boolean;
  assigned_at: string;
}

export interface ClassStudentMember {
  user_id: number;
  username: string;
  display_name: string;
  status: UserStatus;
  enrolled_at: string;
}

export interface ClassDetail {
  id: number;
  org_id: number;
  name: string;
  status: ClassStatus;
  created_at: string;
  updated_at: string;
  teacher_count: number;
  student_count: number;
  teachers: ClassTeacherMember[];
  students: ClassStudentMember[];
}

export interface BulkImportErrorItem {
  row_number: number;
  username: string | null;
  reason: string;
}

export interface BulkStudentImportResponse {
  class_id: number;
  class_name: string;
  total_rows: number;
  created_count: number;
  failed_count: number;
  created: CredentialReceiptItem[];
  failed: BulkImportErrorItem[];
  credentials_csv: string | null;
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
