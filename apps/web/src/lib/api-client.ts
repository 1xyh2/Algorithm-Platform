import { clearActingOrgId, readActingOrgId } from "@/lib/acting-org";
import { localizeApiError } from "@/lib/error-messages-zh";
import type {
  ActingOrg,
  AdminContextResponse,
  AuditLogListResponse,
  BulkStudentImportResponse,
  ChangePasswordResponse,
  CheckerMode,
  ClassDetail,
  CreateOrganizationResponse,
  DataIssueReasonCategory,
  DataIssueReportCreateResponse,
  DataIssueReportItem,
  DataIssueReportListResponse,
  DataIssueReportStatus,
  EditProposalItem,
  EditProposalListResponse,
  EditProposalStatus,
  EditProposalType,
  ImportApiTokenCreatedResponse,
  ImportApiTokenListResponse,
  ImportApiTokenSummary,
  ImportConflictPolicy,
  LoginResponse,
  MediaAssetUploadResponse,
  MemberActionResponse,
  MeResponse,
  OrganizationDetail,
  OrganizationQuotas,
  OrganizationStatusTransition,
  OrganizationSummary,
  OrgContextResponse,
  OrgExportListResponse,
  OrgExportSummary,
  OrgStatus,
  OrgUserDetail,
  PasswordResetReceipt,
  PracticeRejudgeResponse,
  ProblemCreatePayload,
  ProblemDetail,
  ProblemDifficulty,
  ProblemImportReport,
  ProblemListResponse,
  ProblemStatus,
  ProblemUpdatePayload,
  ProblemVisibility,
  PromotionRequestItem,
  PromotionRequestListResponse,
  PromotionRequestStatus,
  ProvisionedUserResponse,
  SourcePlatform,
  SystemHealthResponse,
  TeachContextResponse,
  TestBundleDetail,
  TestBundleListResponse,
  TestBundleSummary,
  TestcaseGenJobDetail,
  TestcaseGenJobListResponse,
  TestWebhookResponse,
  TopicTagSummary,
  TranslationStatusResponse,
  TriggerTestcaseGenPayload,
  UpdateOrganizationQuotasPayload,
  UserSummary,
} from "@/lib/types";

export const AUTH_UNAUTHENTICATED_EVENT = "alg-auth-unauthenticated";

function notifyUnauthenticatedIfSessionExpired(path: string, status: number): void {
  if (status !== 401 || typeof window === "undefined") {
    return;
  }
  if (path.startsWith("/api/v1/auth/login") || path.startsWith("/api/v1/auth/logout")) {
    return;
  }
  window.dispatchEvent(new CustomEvent(AUTH_UNAUTHENTICATED_EVENT));
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly rawMessage: string;
  readonly payload?: Record<string, unknown>;
  readonly retryAfter?: number | null;

  constructor(
    status: number,
    code: string,
    detail: string,
    payload?: Record<string, unknown>,
    retryAfter?: number | null,
  ) {
    super(detail);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.rawMessage = detail;
    this.payload = payload;
    this.retryAfter = retryAfter;
  }

  get localizedMessage(): string {
    return localizeApiError(this.rawMessage, "操作失败，请稍后重试", this.code);
  }
}

export function getLocalizedApiError(err: unknown, fallback = "操作失败，请稍后重试"): string {
  if (err instanceof ApiClientError) {
    return localizeApiError(err.rawMessage, fallback, err.code);
  }
  if (err instanceof Error) {
    return localizeApiError(err.message, fallback);
  }
  return fallback;
}

export function isAbortError(err: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      err instanceof DOMException &&
      err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

interface ApiFetchOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  actingOrgId?: number | null;
  includeStoredActingOrg?: boolean;
  signal?: AbortSignal;
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const headers = new Headers();
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body !== undefined && !isFormData) {
    headers.set("Content-Type", "application/json");
  }

  const shouldIncludeActingOrg = options.includeStoredActingOrg ?? true;
  const resolvedActingOrgId =
    options.actingOrgId !== undefined
      ? options.actingOrgId
      : shouldIncludeActingOrg
        ? readActingOrgId()
        : null;

  if (resolvedActingOrgId !== null) {
    headers.set("X-Acting-Org-Id", String(resolvedActingOrgId));
  }

  const response = await fetch(path, {
    method: options.method ?? "GET",
    headers,
    body:
      options.body === undefined
        ? undefined
        : isFormData
          ? (options.body as FormData)
          : JSON.stringify(options.body),
    credentials: "same-origin",
    cache: "no-store",
    signal: options.signal,
  });

  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = `Request failed (${response.status})`;
    let payload: Record<string, unknown> | undefined;
    try {
      const parsed = (await response.json()) as Record<string, unknown>;
      payload = parsed;
      if (typeof parsed.code === "string" && parsed.code) {
        code = parsed.code;
      }
      if (typeof parsed.detail === "string" && parsed.detail) {
        detail = parsed.detail;
      }
    } catch {
      detail = `Request failed (${response.status})`;
    }
    const rawRetryAfter = response.headers.get("Retry-After");
    const parsedRetryAfter =
      rawRetryAfter && /^\d+$/.test(rawRetryAfter.trim())
        ? Number.parseInt(rawRetryAfter.trim(), 10)
        : null;
    notifyUnauthenticatedIfSessionExpired(path, response.status);
    throw new ApiClientError(response.status, code, detail, payload, parsedRetryAfter);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export function loginRequest(username: string, password: string): Promise<LoginResponse> {
  return apiFetch<LoginResponse>("/api/v1/auth/login", {
    method: "POST",
    body: { username, password },
    includeStoredActingOrg: false,
  });
}

export async function logoutRequest(): Promise<void> {
  clearActingOrgId();
  await apiFetch<{ status: string }>("/api/v1/auth/logout", {
    method: "POST",
    includeStoredActingOrg: false,
  });
}

export function changePasswordRequest(
  currentPassword: string,
  newPassword: string,
): Promise<ChangePasswordResponse> {
  return apiFetch<ChangePasswordResponse>("/api/v1/auth/change-password", {
    method: "POST",
    body: { current_password: currentPassword, new_password: newPassword },
    includeStoredActingOrg: false,
  });
}

export function fetchMe(): Promise<MeResponse> {
  return apiFetch<MeResponse>("/api/v1/auth/me");
}

export function fetchAdminOrganizations(
  signalOrOptions?: AbortSignal | { includeArchived?: boolean; signal?: AbortSignal },
): Promise<OrganizationSummary[]> {
  let includeArchived = false;
  let signal: AbortSignal | undefined;
  if (signalOrOptions) {
    if ("aborted" in signalOrOptions) {
      signal = signalOrOptions;
    } else {
      includeArchived = Boolean(signalOrOptions.includeArchived);
      signal = signalOrOptions.signal;
    }
  }
  const qs = includeArchived ? "?include_archived=true" : "";
  return apiFetch<OrganizationSummary[]>(`/api/v1/admin/organizations${qs}`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function fetchAdminOrganizationDetail(
  orgId: number,
  signal?: AbortSignal,
): Promise<OrganizationDetail> {
  return apiFetch<OrganizationDetail>(`/api/v1/admin/organizations/${orgId}`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function updateAdminOrganizationStatus(
  orgId: number,
  payload: { status: OrgStatus; reason?: string | null },
): Promise<OrganizationStatusTransition> {
  return apiFetch<OrganizationStatusTransition>(`/api/v1/admin/organizations/${orgId}/status`, {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export function fetchAdminOrganizationQuotas(
  orgId: number,
  signal?: AbortSignal,
): Promise<OrganizationQuotas> {
  return apiFetch<OrganizationQuotas>(`/api/v1/admin/organizations/${orgId}/quotas`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function updateAdminOrganizationQuotas(
  orgId: number,
  payload: UpdateOrganizationQuotasPayload,
): Promise<OrganizationQuotas> {
  return apiFetch<OrganizationQuotas>(`/api/v1/admin/organizations/${orgId}/quotas`, {
    method: "PATCH",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export function fetchOrgQuotas(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrganizationQuotas> {
  return apiFetch<OrganizationQuotas>("/api/v1/org/quotas", { actingOrgId, signal });
}

export function createAdminOrganization(payload: {
  name: string;
  slug: string;
  timezone: string;
  initial_admin: {
    username: string;
    display_name: string;
    initial_password?: string | null;
  };
}): Promise<CreateOrganizationResponse> {
  return apiFetch<CreateOrganizationResponse>("/api/v1/admin/organizations", {
    method: "POST",
    body: payload,
  });
}

export function updateAdminOrganization(
  orgId: number,
  payload: { name?: string; timezone?: string },
): Promise<OrganizationSummary> {
  return apiFetch<OrganizationSummary>(`/api/v1/admin/organizations/${orgId}`, {
    method: "PATCH",
    body: payload,
  });
}

export function fetchAdminOrgAdmins(
  orgId?: number | null,
  signal?: AbortSignal,
): Promise<UserSummary[]> {
  const qs = orgId ? `?org_id=${orgId}` : "";
  return apiFetch<UserSummary[]>(`/api/v1/admin/org-admins${qs}`, { signal });
}

export function createAdminOrgAdmin(payload: {
  org_id: number;
  username: string;
  display_name: string;
  initial_password?: string | null;
}): Promise<ProvisionedUserResponse> {
  return apiFetch<ProvisionedUserResponse>("/api/v1/admin/org-admins", {
    method: "POST",
    body: payload,
  });
}

export function updateAdminOrgAdmin(
  userId: number,
  payload: { display_name: string },
): Promise<UserSummary> {
  return apiFetch<UserSummary>(`/api/v1/admin/org-admins/${userId}`, {
    method: "PATCH",
    body: payload,
  });
}

export function resetAdminOrgAdminPassword(
  userId: number,
  newPassword?: string | null,
): Promise<PasswordResetReceipt> {
  return apiFetch<PasswordResetReceipt>(`/api/v1/admin/org-admins/${userId}/reset-password`, {
    method: "POST",
    body: newPassword ? { new_password: newPassword } : {},
  });
}

export function disableAdminOrgAdmin(userId: number): Promise<MemberActionResponse> {
  return apiFetch<MemberActionResponse>(`/api/v1/admin/org-admins/${userId}/disable`, {
    method: "POST",
  });
}

export function enableAdminOrgAdmin(userId: number): Promise<MemberActionResponse> {
  return apiFetch<MemberActionResponse>(`/api/v1/admin/org-admins/${userId}/enable`, {
    method: "POST",
  });
}

export function enterActingOrgRequest(
  orgId: number,
  signal?: AbortSignal,
): Promise<{ acting_org: ActingOrg; actor_user_id: number }> {
  return apiFetch<{ acting_org: ActingOrg; actor_user_id: number }>(
    "/api/v1/admin/acting-org/enter",
    {
      method: "POST",
      body: { org_id: orgId },
      actingOrgId: orgId,
      signal,
    },
  );
}

export function exitActingOrgRequest(
  orgId: number | null,
  signal?: AbortSignal,
): Promise<{ status: string; actor_user_id: number; exited_org_id: number | null }> {
  return apiFetch<{ status: string; actor_user_id: number; exited_org_id: number | null }>(
    "/api/v1/admin/acting-org/exit",
    {
      method: "POST",
      body: orgId !== null ? { org_id: orgId } : {},
      actingOrgId: orgId,
      signal,
    },
  );
}

export function fetchAdminContext(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AdminContextResponse> {
  return apiFetch<AdminContextResponse>("/api/v1/admin/context", { actingOrgId, signal });
}

export function fetchOrgContext(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgContextResponse> {
  return apiFetch<OrgContextResponse>("/api/v1/org/context", { actingOrgId, signal });
}

export function fetchOrgMembers(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<UserSummary[]> {
  return apiFetch<UserSummary[]>("/api/v1/org/members", { actingOrgId, signal });
}

export function fetchOrgTeachers(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgUserDetail[]> {
  return apiFetch<OrgUserDetail[]>("/api/v1/org/teachers", { actingOrgId, signal });
}

export function createOrgTeacher(
  payload: { username: string; display_name: string; initial_password?: string | null },
  actingOrgId?: number | null,
): Promise<ProvisionedUserResponse> {
  return apiFetch<ProvisionedUserResponse>("/api/v1/org/teachers", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function fetchOrgStudents(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgUserDetail[]> {
  return apiFetch<OrgUserDetail[]>("/api/v1/org/students", { actingOrgId, signal });
}

export function createOrgStudent(
  payload: {
    username: string;
    display_name: string;
    initial_password?: string | null;
    class_ids?: number[];
  },
  actingOrgId?: number | null,
): Promise<ProvisionedUserResponse> {
  return apiFetch<ProvisionedUserResponse>("/api/v1/org/students", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function updateOrgUser(
  userId: number,
  payload: { display_name?: string; preferred_language?: string },
  actingOrgId?: number | null,
): Promise<OrgUserDetail> {
  return apiFetch<OrgUserDetail>(`/api/v1/org/users/${userId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function resetOrgUserPassword(
  userId: number,
  newPassword?: string | null,
  actingOrgId?: number | null,
): Promise<PasswordResetReceipt> {
  return apiFetch<PasswordResetReceipt>(`/api/v1/org/users/${userId}/reset-password`, {
    method: "POST",
    body: newPassword ? { new_password: newPassword } : {},
    actingOrgId,
  });
}

export function disableOrgUser(
  userId: number,
  actingOrgId?: number | null,
): Promise<MemberActionResponse> {
  return apiFetch<MemberActionResponse>(`/api/v1/org/users/${userId}/disable`, {
    method: "POST",
    actingOrgId,
  });
}

export function enableOrgUser(
  userId: number,
  actingOrgId?: number | null,
): Promise<MemberActionResponse> {
  return apiFetch<MemberActionResponse>(`/api/v1/org/users/${userId}/enable`, {
    method: "POST",
    actingOrgId,
  });
}

export function fetchOrgClasses(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ClassDetail[]> {
  return apiFetch<ClassDetail[]>("/api/v1/org/classes", { actingOrgId, signal });
}

export function createOrgClass(
  payload: {
    name: string;
    lead_teacher_id?: number | null;
    teacher_ids?: number[];
    student_ids?: number[];
  },
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>("/api/v1/org/classes", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function updateOrgClass(
  classId: number,
  payload: { name: string },
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function archiveOrgClass(
  classId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/archive`, {
    method: "POST",
    actingOrgId,
  });
}

export function restoreOrgClass(
  classId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/restore`, {
    method: "POST",
    actingOrgId,
  });
}

export function assignOrgClassTeacher(
  classId: number,
  payload: { teacher_id: number; is_lead: boolean },
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/teachers`, {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function removeOrgClassTeacher(
  classId: number,
  teacherId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/teachers/${teacherId}`, {
    method: "DELETE",
    actingOrgId,
  });
}

export function enrollOrgClassStudent(
  classId: number,
  studentId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/students`, {
    method: "POST",
    body: { student_id: studentId },
    actingOrgId,
  });
}

export function removeOrgClassStudent(
  classId: number,
  studentId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/org/classes/${classId}/students/${studentId}`, {
    method: "DELETE",
    actingOrgId,
  });
}

export function fetchTeachContext(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachContextResponse> {
  return apiFetch<TeachContextResponse>("/api/v1/teach/context", { actingOrgId, signal });
}

export function fetchTeachClasses(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ClassDetail[]> {
  return apiFetch<ClassDetail[]>("/api/v1/teach/classes", { actingOrgId, signal });
}

export function fetchTeachOrgStudents(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgUserDetail[]> {
  return apiFetch<OrgUserDetail[]>("/api/v1/teach/students", { actingOrgId, signal });
}

export function createTeachClassStudent(
  classId: number,
  payload: { username: string; display_name: string; initial_password?: string | null },
  actingOrgId?: number | null,
): Promise<ProvisionedUserResponse> {
  return apiFetch<ProvisionedUserResponse>(`/api/v1/teach/classes/${classId}/students`, {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function enrollTeachClassStudent(
  classId: number,
  studentId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/teach/classes/${classId}/students/enroll`, {
    method: "POST",
    body: { student_id: studentId },
    actingOrgId,
  });
}

export function removeTeachClassStudent(
  classId: number,
  studentId: number,
  actingOrgId?: number | null,
): Promise<ClassDetail> {
  return apiFetch<ClassDetail>(`/api/v1/teach/classes/${classId}/students/${studentId}`, {
    method: "DELETE",
    actingOrgId,
  });
}

export function resetTeachClassStudentPassword(
  classId: number,
  studentId: number,
  newPassword?: string | null,
  actingOrgId?: number | null,
): Promise<PasswordResetReceipt> {
  return apiFetch<PasswordResetReceipt>(
    `/api/v1/teach/classes/${classId}/students/${studentId}/reset-password`,
    {
      method: "POST",
      body: newPassword ? { new_password: newPassword } : {},
      actingOrgId,
    },
  );
}

export function bulkImportTeachClassStudents(
  classId: number,
  file: File,
  actingOrgId?: number | null,
): Promise<BulkStudentImportResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  return apiFetch<BulkStudentImportResponse>(
    `/api/v1/teach/classes/${classId}/students/bulk-import`,
    {
      method: "POST",
      body: formData,
      actingOrgId,
    },
  );
}

export interface ProblemQueryParams {
  q?: string;
  difficulty?: ProblemDifficulty | "";
  tag_ids?: number[];
  contest_series?: string;
  contest_year?: number | null;
  source_platform?: SourcePlatform | "";
  status?: ProblemStatus | "";
  visibility?: ProblemVisibility | "";
  missing_test_data?: boolean;
  page?: number;
  page_size?: number;
}

function buildProblemQueryString(params: ProblemQueryParams = {}): string {
  const qs = new URLSearchParams();
  if (params.q && params.q.trim()) {
    qs.set("q", params.q.trim());
  }
  if (params.difficulty) {
    qs.set("difficulty", params.difficulty);
  }
  if (params.tag_ids && params.tag_ids.length > 0) {
    for (const id of params.tag_ids) {
      qs.append("tag_ids", String(id));
    }
  }
  if (params.contest_series && params.contest_series.trim()) {
    qs.set("contest_series", params.contest_series.trim());
  }
  if (params.contest_year) {
    qs.set("contest_year", String(params.contest_year));
  }
  if (params.source_platform) {
    qs.set("source_platform", params.source_platform);
  }
  if (params.status) {
    qs.set("status", params.status);
  }
  if (params.visibility) {
    qs.set("visibility", params.visibility);
  }
  if (typeof params.missing_test_data === "boolean") {
    qs.set("missing_test_data", String(params.missing_test_data));
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export function fetchTopicTags(signal?: AbortSignal): Promise<TopicTagSummary[]> {
  return apiFetch<TopicTagSummary[]>("/api/v1/topic-tags", { signal });
}

export function createAdminTopicTag(payload: {
  parent_id?: number | null;
  slug: string;
  name: string;
  aliases?: string[];
  sort_order?: number;
}): Promise<TopicTagSummary> {
  return apiFetch<TopicTagSummary>("/api/v1/admin/topic-tags", {
    method: "POST",
    body: payload,
  });
}

export function updateAdminTopicTag(
  tagId: number,
  payload: {
    parent_id?: number | null;
    slug?: string;
    name?: string;
    aliases?: string[];
    sort_order?: number;
  },
): Promise<TopicTagSummary> {
  return apiFetch<TopicTagSummary>(`/api/v1/admin/topic-tags/${tagId}`, {
    method: "PATCH",
    body: payload,
  });
}

export function deleteAdminTopicTag(tagId: number): Promise<void> {
  return apiFetch<void>(`/api/v1/admin/topic-tags/${tagId}`, {
    method: "DELETE",
  });
}

export function uploadMediaAsset(
  file: File,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<MediaAssetUploadResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  return apiFetch<MediaAssetUploadResponse>("/api/v1/assets", {
    method: "POST",
    body: formData,
    actingOrgId,
    signal,
  });
}

export function fetchProblems(
  params: ProblemQueryParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemListResponse> {
  return apiFetch<ProblemListResponse>(`/api/v1/problems${buildProblemQueryString(params)}`, {
    actingOrgId,
    signal,
  });
}

export function fetchProblemDetail(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(`/api/v1/problems/${encodeURIComponent(idOrCode)}`, {
    actingOrgId,
    signal,
  });
}

export function fetchTeachProblems(
  params: ProblemQueryParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemListResponse> {
  return apiFetch<ProblemListResponse>(
    `/api/v1/teach/problems${buildProblemQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function createTeachProblem(
  payload: ProblemCreatePayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>("/api/v1/teach/problems", {
    method: "POST",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function fetchTeachProblemDetail(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(`/api/v1/teach/problems/${encodeURIComponent(idOrCode)}`, {
    actingOrgId,
    signal,
  });
}

export function updateTeachProblem(
  idOrCode: string,
  payload: ProblemUpdatePayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(`/api/v1/teach/problems/${encodeURIComponent(idOrCode)}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function archiveTeachProblem(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/archive`,
    { method: "POST", actingOrgId, signal },
  );
}

export function restoreTeachProblem(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/restore`,
    { method: "POST", actingOrgId, signal },
  );
}

export function fetchAdminProblems(
  params: ProblemQueryParams = {},
  signal?: AbortSignal,
): Promise<ProblemListResponse> {
  return apiFetch<ProblemListResponse>(
    `/api/v1/admin/problems${buildProblemQueryString(params)}`,
    { signal },
  );
}

export function createAdminProblem(
  payload: ProblemCreatePayload,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>("/api/v1/admin/problems", {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
    signal,
  });
}

export function fetchAdminProblemDetail(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(`/api/v1/admin/problems/${encodeURIComponent(idOrCode)}`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function updateAdminProblem(
  idOrCode: string,
  payload: ProblemUpdatePayload,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(`/api/v1/admin/problems/${encodeURIComponent(idOrCode)}`, {
    method: "PATCH",
    body: payload,
    includeStoredActingOrg: false,
    signal,
  });
}

export function archiveAdminProblem(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/archive`,
    { method: "POST", includeStoredActingOrg: false, signal },
  );
}

export function restoreAdminProblem(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/restore`,
    { method: "POST", includeStoredActingOrg: false, signal },
  );
}

export function publishTeachProblem(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/publish`,
    { method: "POST", actingOrgId, signal },
  );
}

export function publishAdminProblem(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/publish`,
    { method: "POST", includeStoredActingOrg: false, signal },
  );
}

export function fetchTeachProblemBundles(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestBundleListResponse> {
  return apiFetch<TestBundleListResponse>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/test-bundles`,
    { actingOrgId, signal },
  );
}

export function fetchAdminProblemBundles(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<TestBundleListResponse> {
  return apiFetch<TestBundleListResponse>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/test-bundles`,
    { includeStoredActingOrg: false, signal },
  );
}

export interface UploadTestBundleParams {
  zipFile?: File | null;
  caseFiles?: File[];
  checkerType: CheckerMode;
  checkerEps?: string;
  spjFile?: File | null;
  spjSource?: string;
  subtasksJson?: string;
}

function buildTestBundleFormData(params: UploadTestBundleParams): FormData {
  const formData = new FormData();
  if (params.zipFile) {
    formData.append("file", params.zipFile, params.zipFile.name);
  } else if (params.caseFiles && params.caseFiles.length > 0) {
    for (const file of params.caseFiles) {
      formData.append("files", file, file.name);
    }
  }
  formData.append("checker_type", params.checkerType);
  if (params.checkerType === "float_tolerance" && params.checkerEps?.trim()) {
    formData.append("checker_eps", params.checkerEps.trim());
  }
  if (params.checkerType === "custom_spj") {
    if (params.spjFile) {
      formData.append("spj_file", params.spjFile, params.spjFile.name);
    } else if (params.spjSource?.trim()) {
      formData.append("spj_source", params.spjSource);
    }
  }
  if (params.subtasksJson?.trim()) {
    formData.append("subtasks_json", params.subtasksJson.trim());
  }
  return formData;
}

export function uploadTeachProblemBundle(
  idOrCode: string,
  params: UploadTestBundleParams,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestBundleDetail> {
  return apiFetch<TestBundleDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/test-bundles`,
    {
      method: "POST",
      body: buildTestBundleFormData(params),
      actingOrgId,
      signal,
    },
  );
}

export function uploadAdminProblemBundle(
  idOrCode: string,
  params: UploadTestBundleParams,
  signal?: AbortSignal,
): Promise<TestBundleDetail> {
  return apiFetch<TestBundleDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/test-bundles`,
    {
      method: "POST",
      body: buildTestBundleFormData(params),
      includeStoredActingOrg: false,
      signal,
    },
  );
}

export function verifyTeachProblemBundle(
  idOrCode: string,
  bundleId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestBundleSummary> {
  return apiFetch<TestBundleSummary>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/test-bundles/${bundleId}/verify`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function verifyAdminProblemBundle(
  idOrCode: string,
  bundleId: number,
  signal?: AbortSignal,
): Promise<TestBundleSummary> {
  return apiFetch<TestBundleSummary>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/test-bundles/${bundleId}/verify`,
    {
      method: "POST",
      includeStoredActingOrg: false,
      signal,
    },
  );
}

export interface ImportProblemsParams {
  file: File;
  onConflict: ImportConflictPolicy;
  visibility: ProblemVisibility;
  autoGenerateTests: boolean;
  autoTranslate?: boolean;
}

function buildImportFormData(params: ImportProblemsParams): FormData {
  const formData = new FormData();
  formData.append("file", params.file, params.file.name);
  formData.append("on_conflict", params.onConflict);
  formData.append("visibility", params.visibility);
  if (params.autoGenerateTests) {
    formData.append("auto_generate_tests", "true");
  }
  if (params.autoTranslate) {
    formData.append("auto_translate", "true");
  }
  return formData;
}

export function importTeachProblems(
  params: ImportProblemsParams,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemImportReport> {
  return apiFetch<ProblemImportReport>("/api/v1/teach/problems/import", {
    method: "POST",
    body: buildImportFormData(params),
    actingOrgId,
    signal,
  });
}

export function importAdminProblems(
  params: ImportProblemsParams,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemImportReport> {
  const includeOrg = params.visibility !== "platform_public";
  return apiFetch<ProblemImportReport>("/api/v1/admin/problems/import", {
    method: "POST",
    body: buildImportFormData(params),
    actingOrgId: includeOrg ? actingOrgId : undefined,
    includeStoredActingOrg: includeOrg,
    signal,
  });
}

export interface CreateImportTokenParams {
  name: string;
  default_visibility?: ProblemVisibility;
  expires_at?: string | null;
}

export function fetchAdminImportTokens(
  signal?: AbortSignal,
): Promise<ImportApiTokenListResponse> {
  return apiFetch<ImportApiTokenListResponse>("/api/v1/admin/import-tokens", {
    includeStoredActingOrg: false,
    signal,
  });
}

export function createAdminImportToken(
  payload: CreateImportTokenParams,
  signal?: AbortSignal,
): Promise<ImportApiTokenCreatedResponse> {
  return apiFetch<ImportApiTokenCreatedResponse>("/api/v1/admin/import-tokens", {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
    signal,
  });
}

export function revokeAdminImportToken(
  tokenId: number,
  signal?: AbortSignal,
): Promise<ImportApiTokenSummary> {
  return apiFetch<ImportApiTokenSummary>(`/api/v1/admin/import-tokens/${tokenId}`, {
    method: "DELETE",
    includeStoredActingOrg: false,
    signal,
  });
}

export function fetchOrgImportTokens(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ImportApiTokenListResponse> {
  return apiFetch<ImportApiTokenListResponse>("/api/v1/org/import-tokens", {
    actingOrgId,
    signal,
  });
}

export function createOrgImportToken(
  payload: CreateImportTokenParams,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ImportApiTokenCreatedResponse> {
  return apiFetch<ImportApiTokenCreatedResponse>("/api/v1/org/import-tokens", {
    method: "POST",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function revokeOrgImportToken(
  tokenId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ImportApiTokenSummary> {
  return apiFetch<ImportApiTokenSummary>(`/api/v1/org/import-tokens/${tokenId}`, {
    method: "DELETE",
    actingOrgId,
    signal,
  });
}

export function fetchTeachTestcaseGenJobs(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestcaseGenJobListResponse> {
  return apiFetch<TestcaseGenJobListResponse>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/testcase-gen`,
    { actingOrgId, signal },
  );
}

export function fetchAdminTestcaseGenJobs(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<TestcaseGenJobListResponse> {
  return apiFetch<TestcaseGenJobListResponse>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/testcase-gen`,
    { includeStoredActingOrg: false, signal },
  );
}

export function fetchTeachTestcaseGenJob(
  idOrCode: string,
  jobUuid: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/testcase-gen/${encodeURIComponent(jobUuid)}`,
    { actingOrgId, signal },
  );
}

export function fetchAdminTestcaseGenJob(
  idOrCode: string,
  jobUuid: string,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/testcase-gen/${encodeURIComponent(jobUuid)}`,
    { includeStoredActingOrg: false, signal },
  );
}

export function triggerTeachTestcaseGen(
  idOrCode: string,
  payload: TriggerTestcaseGenPayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/testcase-gen`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function triggerAdminTestcaseGen(
  idOrCode: string,
  payload: TriggerTestcaseGenPayload,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/testcase-gen`,
    {
      method: "POST",
      body: payload,
      includeStoredActingOrg: false,
      signal,
    },
  );
}

export function cancelTeachTestcaseGenJob(
  idOrCode: string,
  jobUuid: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/testcase-gen/${encodeURIComponent(jobUuid)}/cancel`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function cancelAdminTestcaseGenJob(
  idOrCode: string,
  jobUuid: string,
  signal?: AbortSignal,
): Promise<TestcaseGenJobDetail> {
  return apiFetch<TestcaseGenJobDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/testcase-gen/${encodeURIComponent(jobUuid)}/cancel`,
    {
      method: "POST",
      includeStoredActingOrg: false,
      signal,
    },
  );
}

export function fetchTeachProblemTranslationStatus(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TranslationStatusResponse> {
  return apiFetch<TranslationStatusResponse>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/translate/status`,
    { actingOrgId, signal },
  );
}

export function triggerTeachProblemTranslation(
  idOrCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TranslationStatusResponse> {
  return apiFetch<TranslationStatusResponse>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/translate`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function fetchAdminProblemTranslationStatus(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<TranslationStatusResponse> {
  return apiFetch<TranslationStatusResponse>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/translate/status`,
    { includeStoredActingOrg: false, signal },
  );
}

export function triggerAdminProblemTranslation(
  idOrCode: string,
  signal?: AbortSignal,
): Promise<TranslationStatusResponse> {
  return apiFetch<TranslationStatusResponse>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/translate`,
    {
      method: "POST",
      includeStoredActingOrg: false,
      signal,
    },
  );
}

export interface AuditLogQueryParams {
  acting_org_id?: number | null;
  actor_user_id?: number | null;
  action?: string;
  target_type?: string;
  target_id?: string;
  from?: string;
  to?: string;
  page?: number;
  page_size?: number;
}

function buildAuditQueryString(params: AuditLogQueryParams = {}, includeOrgFilter = true): string {
  const qs = new URLSearchParams();
  if (includeOrgFilter && params.acting_org_id) {
    qs.set("acting_org_id", String(params.acting_org_id));
  }
  if (params.actor_user_id) {
    qs.set("actor_user_id", String(params.actor_user_id));
  }
  if (params.action && params.action.trim()) {
    qs.set("action", params.action.trim());
  }
  if (params.target_type && params.target_type.trim()) {
    qs.set("target_type", params.target_type.trim());
  }
  if (params.target_id && params.target_id.trim()) {
    qs.set("target_id", params.target_id.trim());
  }
  if (params.from && params.from.trim()) {
    qs.set("from", params.from.trim());
  }
  if (params.to && params.to.trim()) {
    qs.set("to", params.to.trim());
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export function fetchAdminAuditLogs(
  params: AuditLogQueryParams = {},
  signal?: AbortSignal,
): Promise<AuditLogListResponse> {
  return apiFetch<AuditLogListResponse>(
    `/api/v1/admin/audit-logs${buildAuditQueryString(params, true)}`,
    { includeStoredActingOrg: false, signal },
  );
}

export function buildAdminAuditLogsCsvUrl(params: AuditLogQueryParams = {}): string {
  const { page: _page, page_size: _pageSize, ...exportParams } = params;
  return `/api/v1/admin/audit-logs/export.csv${buildAuditQueryString(exportParams, true)}`;
}

export function fetchOrgAuditLogs(
  params: AuditLogQueryParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AuditLogListResponse> {
  return apiFetch<AuditLogListResponse>(
    `/api/v1/org/audit-logs${buildAuditQueryString(params, false)}`,
    { actingOrgId, signal },
  );
}

export function fetchOrgExports(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgExportListResponse> {
  return apiFetch<OrgExportListResponse>("/api/v1/org/exports", { actingOrgId, signal });
}

export function createOrgExport(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgExportSummary> {
  return apiFetch<OrgExportSummary>("/api/v1/org/exports", {
    method: "POST",
    actingOrgId,
    signal,
  });
}

export function fetchAdminOrgExports(
  orgId: number,
  signal?: AbortSignal,
): Promise<OrgExportListResponse> {
  return apiFetch<OrgExportListResponse>(`/api/v1/admin/organizations/${orgId}/exports`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function createAdminOrgExport(
  orgId: number,
  signal?: AbortSignal,
): Promise<OrgExportSummary> {
  return apiFetch<OrgExportSummary>(`/api/v1/admin/organizations/${orgId}/exports`, {
    method: "POST",
    includeStoredActingOrg: false,
    signal,
  });
}

async function downloadAuthenticatedZip(
  path: string,
  fallbackFilename: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const headers = new Headers();
  const resolvedActingOrgId = actingOrgId !== undefined ? actingOrgId : readActingOrgId();
  if (resolvedActingOrgId !== null) {
    headers.set("X-Acting-Org-Id", String(resolvedActingOrgId));
  }
  const response = await fetch(path, {
    method: "GET",
    headers,
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = `Download failed (${response.status})`;
    try {
      const parsed = (await response.json()) as Record<string, unknown>;
      if (typeof parsed.code === "string" && parsed.code) {
        code = parsed.code;
      }
      if (typeof parsed.detail === "string" && parsed.detail) {
        detail = parsed.detail;
      }
    } catch {
      detail = `Download failed (${response.status})`;
    }
    notifyUnauthenticatedIfSessionExpired(path, response.status);
    throw new ApiClientError(response.status, code, detail);
  }
  const cd = response.headers.get("content-disposition") || "";
  const match = cd.match(/filename="?([^";]+)"?/i);
  const filename = match?.[1] || fallbackFilename;
  const blob = await response.blob();
  return { blob, filename };
}

export function downloadOrgExportZip(
  publicId: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  return downloadAuthenticatedZip(
    `/api/v1/org/exports/${encodeURIComponent(publicId)}/download`,
    `org-export-${publicId.slice(0, 8)}.zip`,
    actingOrgId,
    signal,
  );
}

export function downloadAdminOrgExportZip(
  orgId: number,
  publicId: string,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  return downloadAuthenticatedZip(
    `/api/v1/admin/organizations/${orgId}/exports/${encodeURIComponent(publicId)}/download`,
    `org-export-${orgId}-${publicId.slice(0, 8)}.zip`,
    null,
    signal,
  );
}

export function fetchAdminSystemHealth(signal?: AbortSignal): Promise<SystemHealthResponse> {
  return apiFetch<SystemHealthResponse>("/api/v1/admin/system/health", {
    includeStoredActingOrg: false,
    signal,
  });
}

export function sendAdminTestWebhook(signal?: AbortSignal): Promise<TestWebhookResponse> {
  return apiFetch<TestWebhookResponse>("/api/v1/admin/system/alerts/test-webhook", {
    method: "POST",
    includeStoredActingOrg: false,
    signal,
  });
}

function buildGovernanceQueryString(params: {
  status?: string;
  problem_id?: number;
  org_id?: number;
  page?: number;
  page_size?: number;
}): string {
  const qs = new URLSearchParams();
  if (params.status) {
    qs.set("status", params.status);
  }
  if (params.problem_id) {
    qs.set("problem_id", String(params.problem_id));
  }
  if (params.org_id) {
    qs.set("org_id", String(params.org_id));
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export function createTeachPromotionRequest(
  idOrCode: string,
  payload: { request_note?: string | null } = {},
  actingOrgId?: number | null,
): Promise<PromotionRequestItem> {
  return apiFetch<PromotionRequestItem>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/promotion-requests`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
    },
  );
}

export function fetchTeachPromotionRequests(
  params: { status?: PromotionRequestStatus; page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<PromotionRequestListResponse> {
  return apiFetch<PromotionRequestListResponse>(
    `/api/v1/teach/promotion-requests${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function fetchOrgPromotionRequests(
  params: { status?: PromotionRequestStatus; page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<PromotionRequestListResponse> {
  return apiFetch<PromotionRequestListResponse>(
    `/api/v1/org/promotion-requests${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function withdrawOrgPromotionRequest(
  requestId: number,
  note?: string | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<PromotionRequestItem> {
  return apiFetch<PromotionRequestItem>(
    `/api/v1/org/promotion-requests/${requestId}/withdraw`,
    {
      method: "POST",
      body: note ? { note } : {},
      actingOrgId,
      signal,
    },
  );
}

export function fetchAdminPromotionRequests(
  params: {
    status?: PromotionRequestStatus;
    org_id?: number;
    page?: number;
    page_size?: number;
  } = {},
  signal?: AbortSignal,
): Promise<PromotionRequestListResponse> {
  return apiFetch<PromotionRequestListResponse>(
    `/api/v1/admin/promotion-requests${buildGovernanceQueryString(params)}`,
    { includeStoredActingOrg: false, signal },
  );
}

export function approveAdminPromotionRequest(
  requestId: number,
  reviewNote?: string | null,
): Promise<PromotionRequestItem> {
  return apiFetch<PromotionRequestItem>(
    `/api/v1/admin/promotion-requests/${requestId}/approve`,
    {
      method: "POST",
      body: reviewNote ? { review_note: reviewNote } : {},
      includeStoredActingOrg: false,
    },
  );
}

export function rejectAdminPromotionRequest(
  requestId: number,
  reviewNote?: string | null,
): Promise<PromotionRequestItem> {
  return apiFetch<PromotionRequestItem>(
    `/api/v1/admin/promotion-requests/${requestId}/reject`,
    {
      method: "POST",
      body: reviewNote ? { review_note: reviewNote } : {},
      includeStoredActingOrg: false,
    },
  );
}

export function fetchTeachPromotedProblems(
  params: { page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemListResponse> {
  return apiFetch<ProblemListResponse>(
    `/api/v1/teach/promoted-problems${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function createTeachEditProposal(
  idOrCode: string,
  payload: {
    proposal_type: EditProposalType;
    summary: string;
    patch_json: Record<string, unknown>;
  },
  actingOrgId?: number | null,
): Promise<EditProposalItem> {
  return apiFetch<EditProposalItem>(
    `/api/v1/teach/problems/${encodeURIComponent(idOrCode)}/edit-proposals`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
    },
  );
}

export function fetchTeachEditProposals(
  params: { status?: EditProposalStatus; problem_id?: number; page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<EditProposalListResponse> {
  return apiFetch<EditProposalListResponse>(
    `/api/v1/teach/edit-proposals${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function fetchOrgEditProposals(
  params: { status?: EditProposalStatus; problem_id?: number; page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<EditProposalListResponse> {
  return apiFetch<EditProposalListResponse>(
    `/api/v1/org/edit-proposals${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function withdrawOrgEditProposal(
  proposalId: number,
  note?: string | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<EditProposalItem> {
  return apiFetch<EditProposalItem>(
    `/api/v1/org/edit-proposals/${proposalId}/withdraw`,
    {
      method: "POST",
      body: note ? { note } : {},
      actingOrgId,
      signal,
    },
  );
}

export function fetchAdminEditProposals(
  params: {
    status?: EditProposalStatus;
    problem_id?: number;
    org_id?: number;
    page?: number;
    page_size?: number;
  } = {},
  signal?: AbortSignal,
): Promise<EditProposalListResponse> {
  return apiFetch<EditProposalListResponse>(
    `/api/v1/admin/edit-proposals${buildGovernanceQueryString(params)}`,
    { includeStoredActingOrg: false, signal },
  );
}

export function applyAdminEditProposal(
  proposalId: number,
  reviewNote?: string | null,
): Promise<EditProposalItem> {
  return apiFetch<EditProposalItem>(
    `/api/v1/admin/edit-proposals/${proposalId}/apply`,
    {
      method: "POST",
      body: reviewNote ? { review_note: reviewNote } : {},
      includeStoredActingOrg: false,
    },
  );
}

export function rejectAdminEditProposal(
  proposalId: number,
  reviewNote?: string | null,
): Promise<EditProposalItem> {
  return apiFetch<EditProposalItem>(
    `/api/v1/admin/edit-proposals/${proposalId}/reject`,
    {
      method: "POST",
      body: reviewNote ? { review_note: reviewNote } : {},
      includeStoredActingOrg: false,
    },
  );
}

export function demoteAdminProblem(
  idOrCode: string,
  payload: { reason?: string | null; target_org_id?: number | null } = {},
): Promise<ProblemDetail> {
  return apiFetch<ProblemDetail>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/demote`,
    {
      method: "POST",
      body: payload,
      includeStoredActingOrg: false,
    },
  );
}

export function triggerAdminPracticeRejudge(
  idOrCode: string,
  payload: { submission_ids?: number[]; only_outdated_bundle?: boolean } = {},
): Promise<PracticeRejudgeResponse> {
  return apiFetch<PracticeRejudgeResponse>(
    `/api/v1/admin/problems/${encodeURIComponent(idOrCode)}/rejudge-practice`,
    {
      method: "POST",
      body: payload,
      includeStoredActingOrg: false,
    },
  );
}

export function createDataIssueReport(
  idOrCode: string,
  payload: {
    submission_id: number;
    reason_category: DataIssueReasonCategory;
    description: string;
  },
  actingOrgId?: number | null,
): Promise<DataIssueReportCreateResponse> {
  return apiFetch<DataIssueReportCreateResponse>(
    `/api/v1/problems/${encodeURIComponent(idOrCode)}/data-issue-reports`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
    },
  );
}

export function fetchAdminDataIssueReports(
  params: {
    status?: DataIssueReportStatus;
    problem_id?: number;
    org_id?: number;
    page?: number;
    page_size?: number;
  } = {},
  signal?: AbortSignal,
): Promise<DataIssueReportListResponse> {
  return apiFetch<DataIssueReportListResponse>(
    `/api/v1/admin/data-issue-reports${buildGovernanceQueryString(params)}`,
    { includeStoredActingOrg: false, signal },
  );
}

export function triageAdminDataIssueReport(
  reportId: number,
  action: "downgrade" | "resolve" | "dismiss",
  resolutionNote?: string | null,
): Promise<DataIssueReportItem> {
  return apiFetch<DataIssueReportItem>(
    `/api/v1/admin/data-issue-reports/${reportId}/${action}`,
    {
      method: "POST",
      body: resolutionNote ? { resolution_note: resolutionNote } : {},
      includeStoredActingOrg: false,
    },
  );
}

export function fetchOrgDataIssueReports(
  params: {
    status?: DataIssueReportStatus;
    problem_id?: number;
    page?: number;
    page_size?: number;
  } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DataIssueReportListResponse> {
  return apiFetch<DataIssueReportListResponse>(
    `/api/v1/org/data-issue-reports${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function triageOrgDataIssueReport(
  reportId: number,
  action: "downgrade" | "resolve" | "dismiss",
  resolutionNote?: string | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DataIssueReportItem> {
  return apiFetch<DataIssueReportItem>(
    `/api/v1/org/data-issue-reports/${reportId}/${action}`,
    {
      method: "POST",
      body: resolutionNote ? { resolution_note: resolutionNote } : {},
      actingOrgId,
      signal,
    },
  );
}

export function fetchTeachDataIssueReports(
  params: {
    status?: DataIssueReportStatus;
    problem_id?: number;
    page?: number;
    page_size?: number;
  } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DataIssueReportListResponse> {
  return apiFetch<DataIssueReportListResponse>(
    `/api/v1/teach/data-issue-reports${buildGovernanceQueryString(params)}`,
    { actingOrgId, signal },
  );
}

export function triageTeachDataIssueReport(
  reportId: number,
  action: "downgrade" | "resolve" | "dismiss",
  resolutionNote?: string | null,
  actingOrgId?: number | null,
): Promise<DataIssueReportItem> {
  return apiFetch<DataIssueReportItem>(
    `/api/v1/teach/data-issue-reports/${reportId}/${action}`,
    {
      method: "POST",
      body: resolutionNote ? { resolution_note: resolutionNote } : {},
      actingOrgId,
    },
  );
}
