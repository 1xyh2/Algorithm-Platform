"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { WorkspaceEditorPane } from "@/components/WorkspaceEditorPane";
import { ApiClientError, fetchProblemDetail, isAbortError } from "@/lib/api-client";
import { hasRoleAtLeast, type ProblemDetail } from "@/lib/types";
import {
  ensureProblemWorkspaceFile,
  fetchWorkspaceFile,
  fetchWorkspaceTree,
} from "@/lib/workspace-api";
import {
  normalizeWorkspaceLanguage,
  type WorkspaceFileDetail,
  type WorkspaceNodeSummary,
} from "@/lib/workspace-domain";

import "./workspace.css";

interface ProblemDetailViewProps {
  problemId: string;
}

interface LoadedProblemDetail {
  scopeKey: string;
  problemId: string;
  data: ProblemDetail;
}

export function ProblemDetailView({ problemId }: ProblemDetailViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedProblemDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);

  const [boundFiles, setBoundFiles] = useState<WorkspaceNodeSummary[]>([]);
  const [activeFile, setActiveFile] = useState<WorkspaceFileDetail | null>(null);
  const [fileReloadToken, setFileReloadToken] = useState(0);
  const [loadingWorkspace, setLoadingWorkspace] = useState(false);
  const [creatingFile, setCreatingFile] = useState(false);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const flushSaveRef = useRef<(() => Promise<WorkspaceFileDetail | null>) | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const preferredLanguage = normalizeWorkspaceLanguage(user.preferred_language);
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    const epoch = scopeEpochRef.current;

    setLoaded(null);
    setError(null);
    setLoading(true);
    setBoundFiles([]);
    setActiveFile(null);
    setWorkspaceError(null);

    if (waitingForInitialOrg || switchingOrg) {
      return;
    }

    const controller = new AbortController();
    fetchProblemDetail(
      problemId,
      isSuperAdmin ? actingOrgId : undefined,
      controller.signal,
    )
      .then((detail) => {
        if (!controller.signal.aborted && epoch === scopeEpochRef.current) {
          setLoaded({ scopeKey, problemId, data: detail });
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
          return;
        }
        const message =
          err instanceof ApiClientError && err.status === 404
            ? "Problem not found or unavailable in your organization."
            : err instanceof Error
              ? err.message
              : "Failed to load problem";
        setLoaded(null);
        setError(message);
        setLoading(false);
      });
    return () => {
      scopeEpochRef.current += 1;
      controller.abort();
    };
  }, [actingOrgId, isSuperAdmin, problemId, scopeKey, switchingOrg, waitingForInitialOrg]);

  const problem =
    !waitingForInitialOrg &&
    !switchingOrg &&
    loaded?.scopeKey === scopeKey &&
    loaded?.problemId === problemId
      ? loaded.data
      : null;

  const resolvedProblemId = problem?.id ?? null;
  const resolvedProblemCode = problem?.problem_code ?? null;
  const lazyProblemTarget = useMemo(
    () =>
      resolvedProblemId !== null && resolvedProblemCode !== null
        ? { id: resolvedProblemId, problem_code: resolvedProblemCode }
        : null,
    [resolvedProblemCode, resolvedProblemId],
  );
  const problemSamples = useMemo(() => {
    if (!problem) {
      return [];
    }
    const stmtWithSamples = problem.statements.find((stmt) => stmt.samples.length > 0);
    return stmtWithSamples?.samples ?? [];
  }, [problem]);

  useEffect(() => {
    if (resolvedProblemId === null) {
      setBoundFiles([]);
      setActiveFile(null);
      setLoadingWorkspace(false);
      return;
    }
    const controller = new AbortController();
    setLoadingWorkspace(true);
    setWorkspaceError(null);

    fetchWorkspaceTree(controller.signal)
      .then(async (tree) => {
        if (controller.signal.aborted) {
          return;
        }
        const matching = tree.nodes
          .filter((n) => n.node_type === "file" && n.problem_id === resolvedProblemId)
          .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
        setBoundFiles(matching);
        if (matching.length > 0) {
          const detail = await fetchWorkspaceFile(matching[0].id, controller.signal);
          if (!controller.signal.aborted) {
            setActiveFile(detail);
            setFileReloadToken((n) => n + 1);
          }
        } else {
          setActiveFile(null);
        }
        setLoadingWorkspace(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setWorkspaceError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load bound workspace files",
        );
        setLoadingWorkspace(false);
      });

    return () => controller.abort();
  }, [resolvedProblemId]);

  const handleSelectBoundFile = useCallback(async (nodeId: number) => {
    if (flushSaveRef.current) {
      await flushSaveRef.current();
    }
    setLoadingWorkspace(true);
    setWorkspaceError(null);
    try {
      const detail = await fetchWorkspaceFile(nodeId);
      setActiveFile(detail);
      setFileReloadToken((n) => n + 1);
    } catch (err: unknown) {
      setWorkspaceError(err instanceof Error ? err.message : "Failed to load selected file");
    } finally {
      setLoadingWorkspace(false);
    }
  }, []);

  const handleFileMaterialized = useCallback((created: WorkspaceFileDetail) => {
    setActiveFile(created);
    setBoundFiles((prev) => {
      const exists = prev.some((n) => n.id === created.node.id);
      if (exists) {
        return prev.map((n) => (n.id === created.node.id ? created.node : n));
      }
      return [created.node, ...prev];
    });
  }, []);

  const handleFileUpdated = useCallback((updated: WorkspaceFileDetail) => {
    setActiveFile((prev) =>
      prev && prev.node.id === updated.node.id ? updated : prev,
    );
    setBoundFiles((prev) => prev.map((n) => (n.id === updated.node.id ? updated.node : n)));
  }, []);

  const handleNodePatched = useCallback((patched: WorkspaceNodeSummary) => {
    setActiveFile((prev) =>
      prev && prev.node.id === patched.id ? { ...prev, node: patched } : prev,
    );
    setBoundFiles((prev) => prev.map((n) => (n.id === patched.id ? patched : n)));
  }, []);

  const handleCreateAdditionalFile = useCallback(async () => {
    if (!problem) {
      return;
    }
    setCreatingFile(true);
    setWorkspaceError(null);
    try {
      if (flushSaveRef.current) {
        await flushSaveRef.current();
      }
      const nextLang = activeFile?.node.language ?? preferredLanguage;
      const created = await ensureProblemWorkspaceFile(
        problem.problem_code,
        { language: nextLang, create_new: true },
        isSuperAdmin ? actingOrgId : undefined,
      );
      handleFileMaterialized(created);
    } catch (err: unknown) {
      setWorkspaceError(err instanceof Error ? err.message : "Failed to create bound file");
    } finally {
      setCreatingFile(false);
    }
  }, [actingOrgId, activeFile, handleFileMaterialized, isSuperAdmin, preferredLanguage, problem]);

  if (loading) {
    return (
      <div className="app-main" data-testid="problem-detail-view">
        <div className="card">
          <p className="muted-note">Loading problem statement...</p>
        </div>
      </div>
    );
  }

  if (error || !problem) {
    return (
      <div className="app-main" data-testid="problem-detail-view">
        <div className="card error-card" data-testid="problem-not-found-card">
          <h1 className="page-title" style={{ marginBottom: 8 }}>
            Problem Unavailable
          </h1>
          <p className="page-subtitle" style={{ marginBottom: 16 }}>
            {error ?? "Problem not found."}
          </p>
          <Link href="/problems" className="btn btn-primary">
            Return to Problem Bank
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="problem-split-shell" data-testid="problem-detail-view">
      <section className="problem-split-left" aria-label="Problem statement">
        <div
          className="row-actions"
          style={{ justifyContent: "space-between", marginBottom: 12 }}
        >
          <Link href="/problems" className="btn btn-sm">
            Back to Problems
          </Link>
          {hasRoleAtLeast(user.role, "teacher") ? (
            <Link
              href={
                problem.visibility === "platform_public" ? "/admin/problems" : "/teach/problems"
              }
              className="btn btn-sm"
            >
              Manage in Problem Bank
            </Link>
          ) : null}
        </div>
        <ProblemStatementPanel problem={problem} />
      </section>

      <section className="problem-split-right" aria-label="Problem coding editor">
        {workspaceError ? (
          <div className="ws-error-bar" role="alert">
            {workspaceError}
          </div>
        ) : null}

        {loadingWorkspace ? (
          <div className="ws-empty-state">Loading workspace editor...</div>
        ) : (
          <WorkspaceEditorPane
            userId={user.id}
            file={activeFile}
            reloadToken={fileReloadToken}
            lazyProblem={lazyProblemTarget}
            problemSamples={problemSamples}
            preferredLanguage={preferredLanguage}
            actingOrgId={isSuperAdmin ? actingOrgId : undefined}
            flushSaveRef={flushSaveRef}
            onFileMaterialized={handleFileMaterialized}
            onFileUpdated={handleFileUpdated}
            onNodePatched={handleNodePatched}
            headerLeftSlot={
              <div className="ws-editor-toolbar-group">
                {boundFiles.length > 0 ? (
                  <select
                    aria-label="Bound workspace file"
                    data-testid="problem-file-switcher"
                    className="ws-select"
                    value={activeFile ? String(activeFile.node.id) : ""}
                    onChange={(event) => {
                      const nextId = Number(event.target.value);
                      if (Number.isInteger(nextId) && nextId > 0) {
                        void handleSelectBoundFile(nextId);
                      }
                    }}
                  >
                    {boundFiles.map((item) => (
                      <option key={item.id} value={String(item.id)}>
                        {item.path}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="ws-file-crumb" data-testid="problem-lazy-file-label">
                    Problems/{problem.problem_code}_solution
                  </span>
                )}
                <button
                  type="button"
                  className="ws-btn"
                  data-testid="problem-new-file-btn"
                  disabled={creatingFile}
                  onClick={() => void handleCreateAdditionalFile()}
                >
                  + New File
                </button>
              </div>
            }
            headerRightSlot={
              activeFile ? (
                <Link
                  href={`/workspace?file=${activeFile.node.id}`}
                  className="ws-btn"
                  data-testid="problem-open-in-workspace-link"
                >
                  Open in Workspace
                </Link>
              ) : null
            }
          />
        )}
      </section>
    </div>
  );
}
