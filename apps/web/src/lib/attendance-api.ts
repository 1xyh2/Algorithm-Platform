import { readActingOrgId } from "@/lib/acting-org";
import { ApiClientError, apiFetch } from "@/lib/api-client";
import type {
  ActiveAttendanceSession,
  AdminHomeResponse,
  AttendanceAuditLogItem,
  AttendanceOverrideResponse,
  AttendanceRecordStatus,
  AttendanceSessionDetail,
  AttendanceSessionSummary,
  ClassAttendanceSummary,
  DailyCheckinAction,
  DailyCheckinStatus,
  DashboardHomeResponse,
  OrgHomeResponse,
  StudentCheckinResponse,
  TeachHomeResponse,
} from "@/lib/attendance-types";

export function fetchDailyCheckinToday(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DailyCheckinStatus> {
  return apiFetch<DailyCheckinStatus>("/api/v1/daily-checkin/today", { actingOrgId, signal });
}

export function submitDailyCheckin(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DailyCheckinAction> {
  return apiFetch<DailyCheckinAction>("/api/v1/daily-checkin", {
    method: "POST",
    actingOrgId,
    signal,
  });
}

export function fetchActiveAttendanceSessions(
  signal?: AbortSignal,
): Promise<ActiveAttendanceSession[]> {
  return apiFetch<ActiveAttendanceSession[]>("/api/v1/attendance-sessions/active", { signal });
}

export function submitStudentAttendanceCheckin(
  sessionId: number,
  code: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<StudentCheckinResponse> {
  return apiFetch<StudentCheckinResponse>(`/api/v1/attendance-sessions/${sessionId}/check-in`, {
    method: "POST",
    body: { code },
    actingOrgId,
    signal,
  });
}

export function fetchTeachClassAttendanceSessions(
  classId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionSummary[]> {
  return apiFetch<AttendanceSessionSummary[]>(
    `/api/v1/teach/classes/${classId}/attendance-sessions`,
    { actingOrgId, signal },
  );
}

export function createTeachAttendanceSession(
  classId: number,
  payload: {
    title?: string | null;
    duration_minutes: number;
    late_grace_minutes: number;
  },
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(
    `/api/v1/teach/classes/${classId}/attendance-sessions`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function fetchTeachAttendanceSessionDetail(
  sessionId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(`/api/v1/teach/attendance-sessions/${sessionId}`, {
    actingOrgId,
    signal,
  });
}

export function closeTeachAttendanceSession(
  sessionId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(
    `/api/v1/teach/attendance-sessions/${sessionId}/close`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function extendTeachAttendanceSession(
  sessionId: number,
  payload: { extend_minutes: number; late_grace_minutes?: number | null },
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(
    `/api/v1/teach/attendance-sessions/${sessionId}/extend`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function refreshTeachAttendanceCode(
  sessionId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(
    `/api/v1/teach/attendance-sessions/${sessionId}/refresh-code`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function overrideTeachAttendanceRecord(
  sessionId: number,
  studentId: number,
  payload: { status: AttendanceRecordStatus; note?: string | null },
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceOverrideResponse> {
  return apiFetch<AttendanceOverrideResponse>(
    `/api/v1/teach/attendance-sessions/${sessionId}/records/${studentId}`,
    {
      method: "PATCH",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function fetchTeachAttendanceAuditLogs(
  sessionId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceAuditLogItem[]> {
  return apiFetch<AttendanceAuditLogItem[]>(
    `/api/v1/teach/attendance-sessions/${sessionId}/audit-logs`,
    { actingOrgId, signal },
  );
}

export function fetchTeachClassAttendanceSummary(
  classId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ClassAttendanceSummary> {
  return apiFetch<ClassAttendanceSummary>(
    `/api/v1/teach/classes/${classId}/attendance/summary`,
    { actingOrgId, signal },
  );
}

export async function downloadTeachClassAttendanceCsv(
  classId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<{ filename: string; content: string }> {
  const headers = new Headers();
  const resolvedActingOrgId = actingOrgId !== undefined ? actingOrgId : readActingOrgId();
  if (resolvedActingOrgId !== null) {
    headers.set("X-Acting-Org-Id", String(resolvedActingOrgId));
  }

  const response = await fetch(`/api/v1/teach/classes/${classId}/attendance/export`, {
    method: "GET",
    headers,
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = `Export failed (${response.status})`;
    try {
      const payload = (await response.json()) as { code?: unknown; detail?: unknown };
      if (typeof payload.code === "string" && payload.code) {
        code = payload.code;
      }
      if (typeof payload.detail === "string" && payload.detail) {
        detail = payload.detail;
      }
    } catch {
      detail = `Export failed (${response.status})`;
    }
    throw new ApiClientError(response.status, code, detail);
  }

  const content = await response.text();
  if (signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }
  const filename = `class-${classId}-attendance.csv`;
  if (typeof window !== "undefined") {
    const blob = new Blob([content], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return { filename, content };
}

export function fetchDashboardHome(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DashboardHomeResponse> {
  return apiFetch<DashboardHomeResponse>("/api/v1/home/dashboard", { actingOrgId, signal });
}

export function fetchTeachHome(
  classId?: number | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachHomeResponse> {
  const qs = classId ? `?class_id=${classId}` : "";
  return apiFetch<TeachHomeResponse>(`/api/v1/home/teach${qs}`, { actingOrgId, signal });
}

export function fetchOrgHome(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<OrgHomeResponse> {
  return apiFetch<OrgHomeResponse>("/api/v1/home/org", { actingOrgId, signal });
}

export function fetchAdminHome(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AdminHomeResponse> {
  return apiFetch<AdminHomeResponse>("/api/v1/home/admin", { actingOrgId, signal });
}
