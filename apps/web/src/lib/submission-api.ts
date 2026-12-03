import { apiFetch } from "@/lib/api-client";
import type {
  SubmissionDetail,
  SubmissionListResponse,
  SubmissionSummary,
} from "@/lib/submission-domain";
import type { WorkspaceLanguage } from "@/lib/workspace-domain";

export {
  formatSubmissionMemoryKb,
  formatSubmissionStageLabel,
  submissionEventsUrl,
  verdictToneClass,
  type SubmissionCaseResult,
  type SubmissionContextType,
  type SubmissionDetail,
  type SubmissionListResponse,
  type SubmissionProgressPayload,
  type SubmissionStatus,
  type SubmissionSummary,
  type SubmissionVerdict,
} from "@/lib/submission-domain";

export interface SubmissionCreatePayload {
  language: WorkspaceLanguage;
  source_code: string;
}

export function createProblemSubmission(
  problemIdOrCode: string,
  payload: SubmissionCreatePayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<SubmissionSummary> {
  return apiFetch<SubmissionSummary>(
    `/api/v1/problems/${encodeURIComponent(problemIdOrCode)}/submissions`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function fetchProblemSubmissions(
  problemIdOrCode: string,
  params: { scope?: "mine" | "org"; page?: number; page_size?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<SubmissionListResponse> {
  const qs = new URLSearchParams();
  if (params.scope) {
    qs.set("scope", params.scope);
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<SubmissionListResponse>(
    `/api/v1/problems/${encodeURIComponent(problemIdOrCode)}/submissions${suffix}`,
    {
      actingOrgId,
      signal,
    },
  );
}

export function fetchSubmissionDetail(
  submissionId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<SubmissionDetail> {
  return apiFetch<SubmissionDetail>(`/api/v1/submissions/${submissionId}`, {
    actingOrgId,
    signal,
  });
}
