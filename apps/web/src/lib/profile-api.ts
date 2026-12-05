import { readActingOrgId } from "@/lib/acting-org";
import { ApiClientError, apiFetch } from "@/lib/api-client";
import type {
  ProfileAnalyticsResponse,
  SelfProfileUpdatePayload,
  SelfProfileUpdateResponse,
} from "@/lib/profile-domain";

export {
  PROFILE_AVATAR_URL_MAX_LENGTH,
  PROFILE_BIO_MAX_LENGTH,
  buildAvatarInitials,
  buildHeatmapWeeks,
  buildPercentileTrendChartModel,
  computeDifficultySharePercent,
  computeProgressBarPercent,
  formatContestPercentile,
  heatmapLevelForCount,
  validateClientAvatarUrl,
  validateClientBio,
  type HeatmapCell,
  type HeatmapWeekColumn,
  type PercentileTrendChartDot,
  type PercentileTrendChartModel,
  type PercentileTrendGridLine,
  type ProfileAnalyticsResponse,
  type ProfileAssignmentProgressItem,
  type ProfileAttendanceCalendarItem,
  type ProfileAttendanceCounts,
  type ProfileAttendanceOverview,
  type ProfileClassAttendanceSummary,
  type ProfileClassRef,
  type ProfileContestHistoryItem,
  type ProfileDailyCheckinBadge,
  type ProfileDifficultyBreakdown,
  type ProfileExamProctorAlertItem,
  type ProfilePercentileTrendPoint,
  type ProfilePracticeOverview,
  type ProfileRecentSubmissionItem,
  type ProfileTopicMasteryItem,
  type SelfProfileUpdatePayload,
  type SelfProfileUpdateResponse,
} from "@/lib/profile-domain";

export function fetchProfileAnalytics(
  username: string,
  options: {
    classId?: number | null;
    actingOrgId?: number | null;
    signal?: AbortSignal;
  } = {},
): Promise<ProfileAnalyticsResponse> {
  const qs = new URLSearchParams();
  if (options.classId !== null && options.classId !== undefined) {
    qs.set("class_id", String(options.classId));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<ProfileAnalyticsResponse>(
    `/api/v1/profiles/${encodeURIComponent(username)}/analytics${suffix}`,
    {
      actingOrgId: options.actingOrgId,
      signal: options.signal,
    },
  );
}

export function updateMyProfile(
  payload: SelfProfileUpdatePayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<SelfProfileUpdateResponse> {
  return apiFetch<SelfProfileUpdateResponse>("/api/v1/users/me/profile", {
    method: "PATCH",
    body: payload,
    actingOrgId,
    signal,
  });
}

export async function downloadStudentProfileReportCsv(
  username: string,
  options: {
    classId?: number | null;
    actingOrgId?: number | null;
    signal?: AbortSignal;
  } = {},
): Promise<{ filename: string; content: string }> {
  const headers = new Headers();
  const resolvedActingOrgId =
    options.actingOrgId !== undefined ? options.actingOrgId : readActingOrgId();
  if (resolvedActingOrgId !== null) {
    headers.set("X-Acting-Org-Id", String(resolvedActingOrgId));
  }
  const qs = new URLSearchParams();
  if (options.classId !== null && options.classId !== undefined) {
    qs.set("class_id", String(options.classId));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";

  const response = await fetch(
    `/api/v1/profiles/${encodeURIComponent(username)}/report.csv${suffix}`,
    {
      method: "GET",
      headers,
      credentials: "same-origin",
      cache: "no-store",
      signal: options.signal,
    },
  );
  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = `Export failed (${response.status})`;
    try {
      const parsed = (await response.json()) as { code?: unknown; detail?: unknown };
      if (typeof parsed.code === "string" && parsed.code) {
        code = parsed.code;
      }
      if (typeof parsed.detail === "string" && parsed.detail) {
        detail = parsed.detail;
      }
    } catch {
      detail = `Export failed (${response.status})`;
    }
    throw new ApiClientError(response.status, code, detail);
  }

  const content = await response.text();
  if (options.signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }
  const safeSlug = username.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[._]+|[._]+$/g, "") || "student";
  const filename = `student-${safeSlug}-report.csv`;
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
