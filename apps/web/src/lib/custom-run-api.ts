import { apiFetch } from "@/lib/api-client";
import type { WorkspaceLanguage } from "@/lib/workspace-domain";

export type CustomRunTerminalStatus = "OK" | "CE" | "TLE" | "MLE" | "RE" | "OLE" | "SE";
export type CustomRunStatus = "queued" | "running" | CustomRunTerminalStatus;

const TERMINAL_STATUS_SET = new Set<string>(["OK", "CE", "TLE", "MLE", "RE", "OLE", "SE"]);

export function isTerminalCustomRunStatus(status: string): status is CustomRunTerminalStatus {
  return TERMINAL_STATUS_SET.has(status);
}

export interface CustomRunCreatePayload {
  language: WorkspaceLanguage;
  source_code: string;
  stdin: string;
  problem_id?: number | null;
  problem_code?: string | null;
}

export interface CustomRunCreateResponse {
  job_id: string;
  status: "queued";
  time_limit_ms: number;
  memory_limit_kb: number;
}

export interface CustomRunResult {
  job_id: string;
  status: CustomRunStatus;
  language: string;
  problem_id: number | null;
  time_limit_ms: number;
  memory_limit_kb: number;
  compile_output: string;
  stdout: string;
  stderr: string;
  stdout_truncated: boolean;
  stderr_truncated: boolean;
  time_ms: number | null;
  memory_kb: number | null;
  exit_code: number | null;
  error_message: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface StoredCustomRunIO {
  stdin: string;
  expectedOutput: string;
}

export function createCustomRun(
  payload: CustomRunCreatePayload,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<CustomRunCreateResponse> {
  return apiFetch<CustomRunCreateResponse>("/api/v1/custom-runs", {
    method: "POST",
    body: payload,
    actingOrgId,
    signal,
  });
}

export function fetchCustomRunStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<CustomRunResult> {
  return apiFetch<CustomRunResult>(`/api/v1/custom-runs/${encodeURIComponent(jobId)}`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export function customRunEventsUrl(jobId: string): string {
  return `/api/v1/custom-runs/${encodeURIComponent(jobId)}/events`;
}

export function customRunFileStorageKey(userId: number, fileId: number): string {
  return `custom_run_io:${userId}:file:${fileId}`;
}

export function customRunProblemStorageKey(userId: number, problemId: number): string {
  return `custom_run_io:${userId}:problem:${problemId}`;
}

function getStorage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readCustomRunIO(key: string): StoredCustomRunIO {
  const storage = getStorage();
  if (!storage) {
    return { stdin: "", expectedOutput: "" };
  }
  try {
    const raw = storage.getItem(key);
    if (!raw) {
      return { stdin: "", expectedOutput: "" };
    }
    const parsed = JSON.parse(raw) as Partial<StoredCustomRunIO>;
    return {
      stdin: typeof parsed.stdin === "string" ? parsed.stdin : "",
      expectedOutput: typeof parsed.expectedOutput === "string" ? parsed.expectedOutput : "",
    };
  } catch {
    return { stdin: "", expectedOutput: "" };
  }
}

export function writeCustomRunIO(key: string, value: StoredCustomRunIO): void {
  const storage = getStorage();
  if (!storage) {
    return;
  }
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch {
    return;
  }
}
