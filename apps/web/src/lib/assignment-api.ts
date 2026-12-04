import { readActingOrgId } from "@/lib/acting-org";
import { ApiClientError, apiFetch } from "@/lib/api-client";
import type {
  AssignmentCellSubmissionsResponse,
  AssignmentMatrixResponse,
  AssignmentStatus,
  StudentAssignmentDetail,
  StudentAssignmentListResponse,
  TeachAssignmentDetail,
  TeachAssignmentListResponse,
} from "@/lib/assignment-domain";

export interface CreateAssignmentPayload {
  title: string;
  description?: string | null;
  due_at?: string | null;
  hard_deadline?: boolean;
  problem_ids?: number[];
  class_ids?: number[];
  student_ids?: number[];
}

export interface UpdateAssignmentPayload {
  title?: string;
  description?: string | null;
  due_at?: string | null;
  hard_deadline?: boolean;
}

export function fetchTeachAssignments(
  params: { status?: AssignmentStatus | ""; classId?: number | null } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentListResponse> {
  const search = new URLSearchParams();
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.classId) {
    search.set("class_id", String(params.classId));
  }
  const qs = search.toString();
  return apiFetch<TeachAssignmentListResponse>(
    `/api/v1/teach/assignments${qs ? `?${qs}` : ""}`,
    { actingOrgId, signal },
  );
}

export function createTeachAssignment(
  payload: CreateAssignmentPayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>("/api/v1/teach/assignments", {
    method: "POST",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function fetchTeachAssignmentDetail(
  assignmentId: number | string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}`,
    { actingOrgId, signal },
  );
}

export function updateTeachAssignment(
  assignmentId: number | string,
  payload: UpdateAssignmentPayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}`,
    {
      method: "PATCH",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function publishTeachAssignment(
  assignmentId: number | string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/publish`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function archiveTeachAssignment(
  assignmentId: number | string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/archive`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function putTeachAssignmentProblems(
  assignmentId: number | string,
  problemIds: number[],
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/problems`,
    {
      method: "PUT",
      body: { problem_ids: problemIds },
      actingOrgId,
      signal,
    },
  );
}

export function putTeachAssignmentTargets(
  assignmentId: number | string,
  payload: { class_ids: number[]; student_ids: number[] },
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachAssignmentDetail> {
  return apiFetch<TeachAssignmentDetail>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/targets`,
    {
      method: "PUT",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function fetchTeachAssignmentMatrix(
  assignmentId: number | string,
  classId?: number | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AssignmentMatrixResponse> {
  const qs = classId ? `?class_id=${encodeURIComponent(String(classId))}` : "";
  return apiFetch<AssignmentMatrixResponse>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/matrix${qs}`,
    { actingOrgId, signal },
  );
}

export async function downloadTeachAssignmentMatrixCsv(
  assignmentId: number | string,
  classId?: number | null,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<{ filename: string; content: string }> {
  const headers = new Headers();
  const resolvedActingOrgId = actingOrgId !== undefined ? actingOrgId : readActingOrgId();
  if (resolvedActingOrgId !== null) {
    headers.set("X-Acting-Org-Id", String(resolvedActingOrgId));
  }
  const qs = classId ? `?class_id=${encodeURIComponent(String(classId))}` : "";
  const response = await fetch(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/matrix/export.csv${qs}`,
    {
      method: "GET",
      headers,
      credentials: "same-origin",
      cache: "no-store",
      signal,
    },
  );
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

  const rawBytes = new Uint8Array(await response.arrayBuffer());
  if (signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }
  const content = new TextDecoder("utf-8", { ignoreBOM: true }).decode(rawBytes);
  const filename = `assignment-${assignmentId}-matrix.csv`;
  if (typeof window !== "undefined") {
    const blob = new Blob([rawBytes], { type: "text/csv;charset=utf-8" });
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

export function fetchTeachAssignmentCellSubmissions(
  assignmentId: number | string,
  studentId: number,
  problemId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AssignmentCellSubmissionsResponse> {
  return apiFetch<AssignmentCellSubmissionsResponse>(
    `/api/v1/teach/assignments/${encodeURIComponent(String(assignmentId))}/students/${studentId}/problems/${problemId}/submissions`,
    { actingOrgId, signal },
  );
}

export function fetchStudentAssignments(
  signal?: AbortSignal,
): Promise<StudentAssignmentListResponse> {
  return apiFetch<StudentAssignmentListResponse>("/api/v1/assignments", {
    includeStoredActingOrg: false,
    signal,
  });
}

export function fetchStudentAssignmentDetail(
  assignmentId: number | string,
  signal?: AbortSignal,
): Promise<StudentAssignmentDetail> {
  return apiFetch<StudentAssignmentDetail>(
    `/api/v1/assignments/${encodeURIComponent(String(assignmentId))}`,
    {
      includeStoredActingOrg: false,
      signal,
    },
  );
}
