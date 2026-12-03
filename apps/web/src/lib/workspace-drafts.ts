import type { WorkspaceLanguage } from "./workspace-domain.ts";

export interface WorkspaceEmergencyDraft {
  content: string;
  baseVersion: number;
  language: WorkspaceLanguage;
  updatedAt: string;
}

export function workspaceFileDraftKey(userId: number, nodeId: number): string {
  return `workspace_draft:${userId}:${nodeId}`;
}

export function workspaceProblemDraftKey(
  userId: number,
  problemId: number,
  language: WorkspaceLanguage,
): string {
  return `workspace_draft:${userId}:problem:${problemId}:${language}`;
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

export function readEmergencyDraft(key: string): WorkspaceEmergencyDraft | null {
  const storage = getStorage();
  if (!storage) {
    return null;
  }
  try {
    const raw = storage.getItem(key);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as Partial<WorkspaceEmergencyDraft>;
    if (
      typeof parsed.content !== "string" ||
      typeof parsed.baseVersion !== "number" ||
      typeof parsed.language !== "string" ||
      typeof parsed.updatedAt !== "string"
    ) {
      return null;
    }
    return parsed as WorkspaceEmergencyDraft;
  } catch {
    return null;
  }
}

export function writeEmergencyDraft(key: string, draft: WorkspaceEmergencyDraft): void {
  const storage = getStorage();
  if (!storage) {
    return;
  }
  try {
    storage.setItem(key, JSON.stringify(draft));
  } catch {
    return;
  }
}

export function clearEmergencyDraft(key: string): void {
  const storage = getStorage();
  if (!storage) {
    return;
  }
  try {
    storage.removeItem(key);
  } catch {
    return;
  }
}
