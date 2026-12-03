import { clearActingOrgId, readActingOrgId } from "@/lib/acting-org";
import type {
  ActingOrg,
  AdminContextResponse,
  ChangePasswordResponse,
  LoginResponse,
  MeResponse,
  OrganizationSummary,
  OrgContextResponse,
  TeachContextResponse,
  UserSummary,
} from "@/lib/types";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, detail: string) {
    super(detail);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
  }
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
  if (options.body !== undefined) {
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
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    credentials: "same-origin",
    cache: "no-store",
    signal: options.signal,
  });

  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = `Request failed (${response.status})`;
    try {
      const payload = (await response.json()) as { code?: unknown; detail?: unknown };
      if (typeof payload.code === "string" && payload.code) {
        code = payload.code;
      }
      if (typeof payload.detail === "string" && payload.detail) {
        detail = payload.detail;
      }
    } catch {
      detail = `Request failed (${response.status})`;
    }
    throw new ApiClientError(response.status, code, detail);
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

export function fetchAdminOrganizations(signal?: AbortSignal): Promise<OrganizationSummary[]> {
  return apiFetch<OrganizationSummary[]>("/api/v1/admin/organizations", { signal });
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

export function fetchTeachContext(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachContextResponse> {
  return apiFetch<TeachContextResponse>("/api/v1/teach/context", { actingOrgId, signal });
}
