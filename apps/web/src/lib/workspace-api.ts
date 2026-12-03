import { ApiClientError, apiFetch } from "@/lib/api-client";
import type {
  WorkspaceFileDetail,
  WorkspaceLanguage,
  WorkspaceNodeSummary,
  WorkspaceTreePayload,
} from "@/lib/workspace-domain";

export interface WorkspaceSoftDeletePayload {
  deleted_ids: number[];
  deleted_at: string;
}

export interface WorkspaceRestorePayload {
  restored_ids: number[];
  restored_to_root: boolean;
  node: WorkspaceNodeSummary;
}

export interface WorkspacePurgePayload {
  purged_ids: number[];
}

export interface WorkspaceNodeDuplicatePayload {
  node: WorkspaceNodeSummary;
  created_ids: number[];
  file: WorkspaceFileDetail | null;
}

export function extractVersionConflictState(err: unknown): WorkspaceFileDetail | null {
  if (
    !(err instanceof ApiClientError) ||
    err.status !== 409 ||
    err.code !== "WORKSPACE_VERSION_CONFLICT" ||
    !err.payload
  ) {
    return null;
  }
  const p = err.payload;
  if (
    typeof p.content === "string" &&
    typeof p.version === "number" &&
    typeof p.sha256 === "string" &&
    typeof p.updated_at === "string" &&
    p.node &&
    typeof p.node === "object"
  ) {
    return {
      node: p.node as WorkspaceNodeSummary,
      content: p.content,
      version: p.version,
      size_bytes: typeof p.size_bytes === "number" ? p.size_bytes : (p.node as WorkspaceNodeSummary).size_bytes,
      sha256: p.sha256,
      updated_at: p.updated_at,
    };
  }
  return null;
}

export function extractRestoreConflictSuggestion(
  err: unknown,
): { suggestedName: string; targetParentId: number | null } | null {
  if (
    !(err instanceof ApiClientError) ||
    err.status !== 409 ||
    err.code !== "WORKSPACE_RESTORE_NAME_CONFLICT" ||
    !err.payload
  ) {
    return null;
  }
  const suggestedName = err.payload.suggested_name;
  const targetParentId = err.payload.target_parent_id;
  if (typeof suggestedName === "string" && suggestedName.length > 0) {
    return {
      suggestedName,
      targetParentId: typeof targetParentId === "number" ? targetParentId : null,
    };
  }
  return null;
}

export async function fetchWorkspaceTree(signal?: AbortSignal): Promise<WorkspaceTreePayload> {
  return apiFetch<WorkspaceTreePayload>("/api/v1/workspace/tree", {
    includeStoredActingOrg: false,
    signal,
  });
}

export async function createWorkspaceFolder(payload: {
  name: string;
  parent_id?: number | null;
  idempotent?: boolean;
}): Promise<WorkspaceNodeSummary> {
  return apiFetch<WorkspaceNodeSummary>("/api/v1/workspace/folders", {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function createWorkspaceFile(payload: {
  name: string;
  parent_id?: number | null;
  language?: WorkspaceLanguage;
  content?: string;
  problem_id?: number | null;
}): Promise<WorkspaceFileDetail> {
  return apiFetch<WorkspaceFileDetail>("/api/v1/workspace/files", {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function ensureProblemWorkspaceFile(
  problemIdOrCode: string | number,
  payload: {
    language?: WorkspaceLanguage;
    content?: string;
    name?: string;
    create_new?: boolean;
  },
  actingOrgId?: number | null,
): Promise<WorkspaceFileDetail> {
  return apiFetch<WorkspaceFileDetail>(
    `/api/v1/workspace/problems/${encodeURIComponent(String(problemIdOrCode))}/ensure-file`,
    {
      method: "POST",
      body: payload,
      actingOrgId,
    },
  );
}

export async function fetchWorkspaceFile(
  nodeId: number,
  signal?: AbortSignal,
): Promise<WorkspaceFileDetail> {
  return apiFetch<WorkspaceFileDetail>(`/api/v1/workspace/files/${nodeId}`, {
    includeStoredActingOrg: false,
    signal,
  });
}

export async function saveWorkspaceFile(
  nodeId: number,
  payload: {
    content: string;
    expected_version: number;
    force_overwrite?: boolean;
    language?: WorkspaceLanguage;
  },
): Promise<WorkspaceFileDetail> {
  return apiFetch<WorkspaceFileDetail>(`/api/v1/workspace/files/${nodeId}`, {
    method: "PUT",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function patchWorkspaceNode(
  nodeId: number,
  payload: {
    name?: string;
    parent_id?: number | null;
    language?: WorkspaceLanguage;
    problem_id?: number | null;
  },
  actingOrgId?: number | null,
): Promise<WorkspaceNodeSummary> {
  return apiFetch<WorkspaceNodeSummary>(`/api/v1/workspace/nodes/${nodeId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export async function duplicateWorkspaceFile(
  nodeId: number,
  payload: {
    name?: string;
    parent_id?: number | null;
    content?: string;
    language?: WorkspaceLanguage;
  } = {},
): Promise<WorkspaceFileDetail> {
  return apiFetch<WorkspaceFileDetail>(`/api/v1/workspace/files/${nodeId}/duplicate`, {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function duplicateWorkspaceNode(
  nodeId: number,
  payload: {
    name?: string;
    parent_id?: number | null;
    content?: string;
    language?: WorkspaceLanguage;
  } = {},
): Promise<WorkspaceNodeDuplicatePayload> {
  return apiFetch<WorkspaceNodeDuplicatePayload>(`/api/v1/workspace/nodes/${nodeId}/duplicate`, {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function softDeleteWorkspaceNode(nodeId: number): Promise<WorkspaceSoftDeletePayload> {
  return apiFetch<WorkspaceSoftDeletePayload>(`/api/v1/workspace/nodes/${nodeId}`, {
    method: "DELETE",
    includeStoredActingOrg: false,
  });
}

export async function restoreWorkspaceNode(
  nodeId: number,
  payload: {
    parent_id?: number | null;
    name?: string;
    restore_to_root?: boolean;
  } = {},
): Promise<WorkspaceRestorePayload> {
  return apiFetch<WorkspaceRestorePayload>(`/api/v1/workspace/nodes/${nodeId}/restore`, {
    method: "POST",
    body: payload,
    includeStoredActingOrg: false,
  });
}

export async function purgeWorkspaceNode(nodeId: number): Promise<WorkspacePurgePayload> {
  return apiFetch<WorkspacePurgePayload>(`/api/v1/workspace/nodes/${nodeId}/purge`, {
    method: "DELETE",
    includeStoredActingOrg: false,
  });
}
