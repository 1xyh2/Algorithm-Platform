import { apiFetch } from "@/lib/api-client";
import type {
  ContestEnrollmentMode,
  ContestProblemNavItem,
  ContestScoringMode,
  ContestStatus,
  ContestSubmissionListResponse,
  StudentContestDetail,
  StudentContestListResponse,
  TeachContestDetail,
  TeachContestListResponse,
} from "@/lib/contest-domain";
import type { SubmissionSummary } from "@/lib/submission-domain";
import type { ProblemDetail } from "@/lib/types";
import type { WorkspaceLanguage } from "@/lib/workspace-domain";

export interface ContestProblemPayload {
  problem_id: number;
  label?: string | null;
  sort_order?: number | null;
  max_score?: number;
  wrong_penalty?: number | null;
}

export interface ContestCreatePayload {
  title: string;
  description?: string | null;
  scoring_mode: ContestScoringMode;
  enrollment_mode: ContestEnrollmentMode;
  access_code?: string | null;
  start_at: string;
  end_at: string;
  freeze_minutes_before_end?: number;
  upsolving_enabled?: boolean;
  is_exam_mode?: boolean;
  hide_standings_from_students?: boolean;
  disclose_exam_rank_to_students?: boolean;
  lock_workspace_tree?: boolean;
  single_device_lock?: boolean;
  problems?: ContestProblemPayload[];
  class_ids?: number[];
  whitelist_user_ids?: number[];
}

export interface ContestUpdatePayload {
  title?: string;
  description?: string | null;
  scoring_mode?: ContestScoringMode;
  enrollment_mode?: ContestEnrollmentMode;
  access_code?: string | null;
  start_at?: string;
  end_at?: string;
  freeze_minutes_before_end?: number;
  upsolving_enabled?: boolean;
  is_exam_mode?: boolean;
  hide_standings_from_students?: boolean;
  disclose_exam_rank_to_students?: boolean;
  lock_workspace_tree?: boolean;
  single_device_lock?: boolean;
}

export interface ContestProblemDetailResponse {
  contest_id: number;
  contest_title: string;
  scoring_mode: ContestScoringMode;
  effective_status: ContestStatus;
  start_at: string;
  end_at: string;
  server_time_utc: string;
  is_exam_mode: boolean;
  oi_blind_active: boolean;
  label: string;
  sort_order: number;
  max_score: number;
  wrong_penalty: number;
  pinned_bundle_id: string | null;
  pinned_bundle_version: number | null;
  pinned_time_limit_ms: number | null;
  pinned_memory_limit_kb: number | null;
  pinned_at: string | null;
  problem: ProblemDetail;
  problem_nav: ContestProblemNavItem[];
}

export function fetchTeachContests(
  params: {
    status?: ContestStatus | "";
    scoringMode?: ContestScoringMode | "";
    classId?: number | null;
  } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachContestListResponse> {
  const qs = new URLSearchParams();
  if (params.status) {
    qs.set("status", params.status);
  }
  if (params.scoringMode) {
    qs.set("scoring_mode", params.scoringMode);
  }
  if (params.classId) {
    qs.set("class_id", String(params.classId));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<TeachContestListResponse>(`/api/v1/teach/contests${suffix}`, {
    actingOrgId,
    signal,
  });
}

export function createTeachContest(
  payload: ContestCreatePayload,
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>("/api/v1/teach/contests", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function fetchTeachContestDetail(
  contestId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}`, {
    actingOrgId,
    signal,
  });
}

export function updateTeachContest(
  contestId: number,
  payload: ContestUpdatePayload,
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function replaceTeachContestProblems(
  contestId: number,
  problems: ContestProblemPayload[],
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/problems`, {
    method: "PUT",
    body: { problems },
    actingOrgId,
  });
}

export function replaceTeachContestTargetClasses(
  contestId: number,
  classIds: number[],
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/target-classes`, {
    method: "PUT",
    body: { class_ids: classIds },
    actingOrgId,
  });
}

export function replaceTeachContestWhitelist(
  contestId: number,
  userIds: number[],
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/whitelist`, {
    method: "PUT",
    body: { user_ids: userIds },
    actingOrgId,
  });
}

export function publishTeachContest(
  contestId: number,
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/publish`, {
    method: "POST",
    actingOrgId,
  });
}

export function extendTeachContest(
  contestId: number,
  payload: { add_minutes?: number; new_end_at?: string; reason?: string | null },
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/extend`, {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function postTeachContestAnnouncement(
  contestId: number,
  content: string,
  actingOrgId?: number | null,
): Promise<TeachContestDetail> {
  return apiFetch<TeachContestDetail>(`/api/v1/teach/contests/${contestId}/announcements`, {
    method: "POST",
    body: { content },
    actingOrgId,
  });
}

export function fetchTeachContestSubmissions(
  contestId: number,
  params: { label?: string; page?: number; pageSize?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ContestSubmissionListResponse> {
  const qs = new URLSearchParams();
  if (params.label) {
    qs.set("label", params.label);
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.pageSize) {
    qs.set("page_size", String(params.pageSize));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<ContestSubmissionListResponse>(
    `/api/v1/teach/contests/${contestId}/submissions${suffix}`,
    { actingOrgId, signal },
  );
}

export function fetchStudentContests(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<StudentContestListResponse> {
  return apiFetch<StudentContestListResponse>("/api/v1/contests", {
    actingOrgId,
    signal,
  });
}

export function fetchStudentContestDetail(
  contestId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<StudentContestDetail> {
  return apiFetch<StudentContestDetail>(`/api/v1/contests/${contestId}`, {
    actingOrgId,
    signal,
  });
}

export function registerStudentContest(
  contestId: number,
  accessCode?: string | null,
  actingOrgId?: number | null,
): Promise<StudentContestDetail> {
  return apiFetch<StudentContestDetail>(`/api/v1/contests/${contestId}/register`, {
    method: "POST",
    body: accessCode ? { access_code: accessCode } : {},
    actingOrgId,
  });
}

export function fetchContestProblemDetail(
  contestId: number,
  label: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ContestProblemDetailResponse> {
  return apiFetch<ContestProblemDetailResponse>(
    `/api/v1/contests/${contestId}/problems/${encodeURIComponent(label)}`,
    { actingOrgId, signal },
  );
}

export function createContestSubmission(
  contestId: number,
  label: string,
  payload: { language: WorkspaceLanguage; source_code: string },
  actingOrgId?: number | null,
): Promise<SubmissionSummary> {
  return apiFetch<SubmissionSummary>(
    `/api/v1/contests/${contestId}/problems/${encodeURIComponent(label)}/submissions`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
    },
  );
}

export function fetchStudentContestSubmissions(
  contestId: number,
  params: { label?: string; page?: number; pageSize?: number } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ContestSubmissionListResponse> {
  const qs = new URLSearchParams();
  if (params.label) {
    qs.set("label", params.label);
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.pageSize) {
    qs.set("page_size", String(params.pageSize));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<ContestSubmissionListResponse>(
    `/api/v1/contests/${contestId}/submissions${suffix}`,
    { actingOrgId, signal },
  );
}
