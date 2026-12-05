import { readActingOrgId } from "@/lib/acting-org";
import { apiFetch } from "@/lib/api-client";
import type { AttendanceSessionDetail } from "@/lib/attendance-types";
import type { StageMode } from "@/lib/live-session-domain";

export interface LinkedAttendanceCreateInput {
  title?: string | null;
  duration_minutes: number;
  late_grace_minutes: number;
}

export interface CreateLiveSessionPayload {
  class_id: number;
  title?: string | null;
  resume_snapshot_id?: number | null;
  create_attendance_session?: LinkedAttendanceCreateInput | null;
}

export interface LiveSessionStageSummary {
  mode: StageMode;
  student_id: number | null;
  anonymous: boolean;
  student_display_label: string | null;
  updated_at: string | null;
}

export interface LiveSessionSummary {
  id: number;
  public_id: string;
  org_id: number;
  class_id: number;
  class_name: string;
  started_by: number;
  ended_by: number | null;
  title: string | null;
  status: "active" | "ended";
  end_reason: string | null;
  resumed_from_snapshot_id: number | null;
  attendance_session_id: number | null;
  started_at: string;
  last_teacher_seen_at: string;
  ended_at: string | null;
  stage: LiveSessionStageSummary;
  active_teacher_count: number;
  active_student_share_count: number;
  whiteboard_page_count: number;
}

export interface LiveSessionDetail extends LiveSessionSummary {
  attendance_session: AttendanceSessionDetail | null;
  auto_snapshot_id: number | null;
  already_ended: boolean;
}

export interface LiveCustomRunPayload {
  student_id?: number | null;
  source_code?: string | null;
  language?: string | null;
  stdin: string;
  problem_id?: number | string | null;
  problem_code?: string | null;
  broadcast_to_stage: boolean;
}

export interface LiveCustomRunResponse {
  job_id: string;
  status: "queued";
  time_limit_ms: number;
  memory_limit_kb: number;
  billed_user_id: number;
  student_id: number | null;
  broadcast_to_stage: boolean;
}

export interface WhiteboardSnapshotSummary {
  id: number;
  org_id: number;
  live_session_id: number;
  class_id: number;
  created_by: number;
  snapshot_type: "manual" | "auto_end";
  label: string | null;
  page_count: number;
  active_page_id: string;
  preview_asset_id: number | null;
  preview_asset_public_id: string | null;
  preview_asset_url: string | null;
  expires_at: string;
  created_at: string;
}

export interface WhiteboardSnapshotDetail extends WhiteboardSnapshotSummary {
  scene: Record<string, unknown>;
  scene_json: string;
}

export function createLiveSession(
  payload: CreateLiveSessionPayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<LiveSessionDetail> {
  return apiFetch<LiveSessionDetail>("/api/v1/live-sessions/", {
    method: "POST",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function fetchActiveLiveSessions(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<LiveSessionSummary[]> {
  return apiFetch<LiveSessionSummary[]>("/api/v1/live-sessions/active", {
    actingOrgId,
    signal,
  });
}

export function fetchLiveSessionDetail(
  publicId: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<LiveSessionDetail> {
  return apiFetch<LiveSessionDetail>(
    `/api/v1/live-sessions/${encodeURIComponent(publicId)}`,
    {
      actingOrgId,
      signal,
    },
  );
}

export function endLiveSession(
  publicId: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<LiveSessionDetail> {
  return apiFetch<LiveSessionDetail>(
    `/api/v1/live-sessions/${encodeURIComponent(publicId)}/end`,
    {
      method: "POST",
      actingOrgId,
      signal,
    },
  );
}

export function createLinkedAttendanceSession(
  publicId: string,
  payload: LinkedAttendanceCreateInput,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<AttendanceSessionDetail> {
  return apiFetch<AttendanceSessionDetail>(
    `/api/v1/live-sessions/${encodeURIComponent(publicId)}/attendance`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function triggerLiveCustomRun(
  publicId: string,
  payload: LiveCustomRunPayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<LiveCustomRunResponse> {
  return apiFetch<LiveCustomRunResponse>(
    `/api/v1/live-sessions/${encodeURIComponent(publicId)}/custom-runs`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function createManualWhiteboardSnapshot(
  publicId: string,
  payload: { label?: string | null; preview_asset_id?: string | number | null },
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<WhiteboardSnapshotDetail> {
  return apiFetch<WhiteboardSnapshotDetail>(
    `/api/v1/live-sessions/${encodeURIComponent(publicId)}/whiteboard/snapshots`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
      signal,
    },
  );
}

export function fetchClassWhiteboardSnapshots(
  classId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<WhiteboardSnapshotSummary[]> {
  return apiFetch<WhiteboardSnapshotSummary[]>(
    `/api/v1/classes/${classId}/whiteboard-snapshots`,
    {
      actingOrgId,
      signal,
    },
  );
}

export function buildLiveSessionWsUrl(
  publicId: string,
  actingOrgId?: number | null,
  locationLike?: { protocol: string; host: string },
): string {
  const loc =
    locationLike ??
    (typeof window !== "undefined"
      ? { protocol: window.location.protocol, host: window.location.host }
      : { protocol: "http:", host: "127.0.0.1" });
  const wsProto = loc.protocol === "https:" ? "wss:" : "ws:";
  const resolvedActingOrg =
    actingOrgId !== undefined ? actingOrgId : readActingOrgId();
  const qs =
    resolvedActingOrg !== null
      ? `?acting_org_id=${encodeURIComponent(String(resolvedActingOrg))}`
      : "";
  return `${wsProto}//${loc.host}/api/v1/live-sessions/${encodeURIComponent(publicId)}/ws${qs}`;
}
