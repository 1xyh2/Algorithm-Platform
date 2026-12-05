"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { DataIssueReportModal } from "@/components/DataIssueReportModal";
import { EditProposalModal } from "@/components/EditProposalModal";
import { WorkspaceLiveBar } from "@/components/live/WorkspaceLiveBar";
import { ProblemDiscussionPanel } from "@/components/ProblemDiscussionPanel";
import { ProblemRelatedTemplatesPanel } from "@/components/ProblemRelatedTemplatesPanel";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { WorkspaceEditorPane } from "@/components/WorkspaceEditorPane";
import { ApiClientError, fetchProblemDetail, isAbortError } from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  fetchProblemSubmissions,
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
  type SubmissionSummary,
} from "@/lib/submission-api";
import { hasRoleAtLeast, type ProblemDetail } from "@/lib/types";
import {
  ensureProblemWorkspaceFile,
  fetchWorkspaceFile,
  fetchWorkspaceTree,
} from "@/lib/workspace-api";
import {
  WORKSPACE_LANGUAGES,
  normalizeWorkspaceLanguage,
  type WorkspaceFileDetail,
  type WorkspaceNodeSummary,
} from "@/lib/workspace-domain";
import type { LiveShareAdapter } from "@/lib/workspace-seams";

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
  const [liveShareBridge, setLiveShareBridge] = useState<LiveShareAdapter | null>(null);
  const flushSaveRef = useRef<(() => Promise<WorkspaceFileDetail | null>) | null>(null);

  const [leftTab, setLeftTab] = useState<"statement" | "submissions" | "discussion">("statement");
  const [historyScope, setHistoryScope] = useState<"mine" | "org">("mine");
  const [submissions, setSubmissions] = useState<SubmissionSummary[]>([]);
  const [submissionsTotal, setSubmissionsTotal] = useState(0);
  const [loadingSubmissions, setLoadingSubmissions] = useState(false);
  const [submissionsError, setSubmissionsError] = useState<string | null>(null);
  const [historyReloadToken, setHistoryReloadToken] = useState(0);
  const [selectedSubmission, setSelectedSubmission] = useState<SubmissionDetail | null>(null);
  const [loadingSubmissionDetail, setLoadingSubmissionDetail] = useState(false);
  const [submissionDetailError, setSubmissionDetailError] = useState<string | null>(null);
  const detailReqSeqRef = useRef(0);

  const [reportModalOpen, setReportModalOpen] = useState(false);
  const [reportInitialSubmissionId, setReportInitialSubmissionId] = useState<number | null>(null);
  const [editProposalModalOpen, setEditProposalModalOpen] = useState(false);
  const [governanceBanner, setGovernanceBanner] = useState<string | null>(null);
  const [problemReloadTick, setProblemReloadTick] = useState(0);

  const governanceEnabled = isFeatureEnabled("problemGovernance");
  const isTeacherOrAbove = hasRoleAtLeast(user.role, "teacher");
  const isSuperAdmin = user.role === "super_admin";
  const effectiveOrgId = isSuperAdmin ? actingOrgId : user.org_id;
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
    setLeftTab("statement");
    setSubmissions([]);
    setSubmissionsTotal(0);
    setSubmissionsError(null);
    setSelectedSubmission(null);
    setSubmissionDetailError(null);
    setReportModalOpen(false);
    setReportInitialSubmissionId(null);
    setEditProposalModalOpen(false);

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
  }, [
    actingOrgId,
    isSuperAdmin,
    problemId,
    problemReloadTick,
    scopeKey,
    switchingOrg,
    waitingForInitialOrg,
  ]);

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

  useEffect(() => {
    if (!resolvedProblemCode || leftTab !== "submissions") {
      return;
    }
    const controller = new AbortController();
    setLoadingSubmissions(true);
    setSubmissionsError(null);

    fetchProblemSubmissions(
      resolvedProblemCode,
      { scope: isTeacherOrAbove ? historyScope : "mine", page: 1, page_size: 30 },
      isSuperAdmin ? actingOrgId : undefined,
      controller.signal,
    )
      .then((res) => {
        if (!controller.signal.aborted) {
          setSubmissions(res.items);
          setSubmissionsTotal(res.total);
          setLoadingSubmissions(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setSubmissionsError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load submission history",
        );
        setLoadingSubmissions(false);
      });

    return () => controller.abort();
  }, [
    actingOrgId,
    historyReloadToken,
    historyScope,
    isSuperAdmin,
    isTeacherOrAbove,
    leftTab,
    resolvedProblemCode,
  ]);

  const handleOpenSubmissionById = useCallback(
    async (submissionId: number) => {
      const seq = ++detailReqSeqRef.current;
      setLoadingSubmissionDetail(true);
      setSubmissionDetailError(null);
      setSelectedSubmission(null);
      try {
        const detail = await fetchSubmissionDetail(
          submissionId,
          isSuperAdmin ? actingOrgId : undefined,
        );
        if (seq === detailReqSeqRef.current) {
          setSelectedSubmission(detail);
        }
      } catch (err: unknown) {
        if (seq === detailReqSeqRef.current) {
          setSubmissionDetailError(
            err instanceof ApiClientError || err instanceof Error
              ? err.message
              : "Failed to load submission detail",
          );
        }
      } finally {
        if (seq === detailReqSeqRef.current) {
          setLoadingSubmissionDetail(false);
        }
      }
    },
    [actingOrgId, isSuperAdmin],
  );

  const handleSubmissionCreated = useCallback((summary: SubmissionSummary) => {
    setSubmissions((prev) => {
      const withoutDup = prev.filter((item) => item.id !== summary.id);
      return [summary, ...withoutDup];
    });
    setSubmissionsTotal((prev) => prev + 1);
  }, []);

  const handleSubmissionFinished = useCallback((detail: SubmissionDetail) => {
    setSubmissions((prev) => {
      const exists = prev.some((item) => item.id === detail.id);
      if (exists) {
        return prev.map((item) => (item.id === detail.id ? detail : item));
      }
      return [detail, ...prev];
    });
    setHistoryReloadToken((n) => n + 1);
    setLoaded((prev) => {
      if (!prev || prev.data.id !== detail.problem_id) {
        return prev;
      }
      const prevStatus = prev.data.user_status ?? "unattempted";
      const nextStatus =
        prevStatus === "ac" || detail.verdict === "AC" ? "ac" : "attempted";
      return {
        ...prev,
        data: {
          ...prev.data,
          user_status: nextStatus,
          submission_count: prev.data.submission_count + 1,
          accepted_count:
            prev.data.accepted_count + (detail.verdict === "AC" ? 1 : 0),
        },
      };
    });
  }, []);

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

  const handleOpenReportModal = useCallback(
    (submissionId?: number | null) => {
      setReportInitialSubmissionId(submissionId ?? null);
      setReportModalOpen(true);
      if (resolvedProblemCode && submissions.length === 0) {
        void fetchProblemSubmissions(
          resolvedProblemCode,
          { scope: "mine", page: 1, page_size: 30 },
          isSuperAdmin ? actingOrgId : undefined,
        )
          .then((res) => {
            setSubmissions(res.items);
            setSubmissionsTotal(res.total);
          })
          .catch(() => {});
      }
    },
    [actingOrgId, isSuperAdmin, resolvedProblemCode, submissions.length],
  );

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

  const canProposeEdit =
    governanceEnabled &&
    isTeacherOrAbove &&
    problem.visibility === "platform_public" &&
    problem.origin_org_id !== null &&
    effectiveOrgId !== null &&
    problem.origin_org_id === effectiveOrgId;

  return (
    <div className="problem-split-shell" data-testid="problem-detail-view">
      <section className="problem-split-left" aria-label="Problem statement">
        <div
          className="row-actions"
          style={{ justifyContent: "space-between", marginBottom: 12 }}
        >
          <div className="row-actions">
            <Link href="/problems" className="btn btn-sm">
              Back to Problems
            </Link>
            <div className="problem-left-tabs" role="tablist" aria-label="Problem panel view">
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "statement"}
                data-testid="problem-tab-statement"
                className={`btn btn-sm ${leftTab === "statement" ? "btn-primary" : ""}`}
                onClick={() => setLeftTab("statement")}
              >
                Statement
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "submissions"}
                data-testid="problem-tab-submissions"
                className={`btn btn-sm ${leftTab === "submissions" ? "btn-primary" : ""}`}
                onClick={() => setLeftTab("submissions")}
              >
                Submissions{submissionsTotal > 0 ? ` (${submissionsTotal})` : ""}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "discussion"}
                data-testid="problem-tab-discussion"
                className={`btn btn-sm ${leftTab === "discussion" ? "btn-primary" : ""}`}
                onClick={() => setLeftTab("discussion")}
              >
                Discussion
              </button>
            </div>
          </div>
          <div className="row-actions">
            {governanceEnabled && problem.has_test_bundle ? (
              <button
                type="button"
                className="btn btn-sm"
                data-testid="report-data-issue-btn"
                onClick={() => handleOpenReportModal(null)}
              >
                Report Data Issue
              </button>
            ) : null}
            {canProposeEdit ? (
              <button
                type="button"
                className="btn btn-sm btn-primary"
                data-testid="propose-edit-btn"
                onClick={() => setEditProposalModalOpen(true)}
              >
                Propose Edit
              </button>
            ) : null}
            {isTeacherOrAbove ? (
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
        </div>

        {governanceBanner ? (
          <div
            className="alert alert-success"
            role="status"
            style={{ marginBottom: 12 }}
            data-testid="problem-governance-banner"
          >
            {governanceBanner}
          </div>
        ) : null}

        {leftTab === "statement" ? (
          <>
            <ProblemStatementPanel problem={problem} />
            <ProblemRelatedTemplatesPanel
              tags={problem.tags}
              actingOrgId={isSuperAdmin ? actingOrgId : undefined}
              needsActingOrg={isSuperAdmin && actingOrgId === null}
            />
          </>
        ) : leftTab === "discussion" ? (
          <ProblemDiscussionPanel
            problemCode={problem.problem_code}
            isTeacherOrAbove={isTeacherOrAbove}
            actingOrgId={isSuperAdmin ? actingOrgId : undefined}
            needsActingOrg={isSuperAdmin && actingOrgId === null}
          />
        ) : (
          <section className="card" data-testid="problem-submissions-panel">
            <div className="card-header-row" style={{ marginBottom: 12 }}>
              <h2 className="section-heading" style={{ margin: 0 }}>
                Submission History
              </h2>
              <div className="row-actions">
                {isTeacherOrAbove ? (
                  <select
                    aria-label="Submission history scope"
                    className="select"
                    value={historyScope}
                    data-testid="submission-history-scope"
                    onChange={(event) => setHistoryScope(event.target.value as "mine" | "org")}
                  >
                    <option value="mine">My Submissions</option>
                    <option value="org">Org Submissions</option>
                  </select>
                ) : null}
                <button
                  type="button"
                  className="btn btn-sm"
                  data-testid="submission-history-refresh"
                  onClick={() => setHistoryReloadToken((n) => n + 1)}
                >
                  Refresh
                </button>
              </div>
            </div>

            {submissionsError ? (
              <div className="alert alert-danger" role="alert">
                {submissionsError}
              </div>
            ) : loadingSubmissions && submissions.length === 0 ? (
              <p className="muted-note">Loading submissions...</p>
            ) : submissions.length === 0 ? (
              <p className="muted-note" data-testid="submission-history-empty">
                No submissions yet for this problem.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" data-testid="submission-history-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      {historyScope === "org" && isTeacherOrAbove ? <th>User</th> : null}
                      <th>Verdict</th>
                      <th>Score</th>
                      <th>Language</th>
                      <th>Time / Memory</th>
                      <th>Submitted</th>
                    </tr>
                  </thead>
                  <tbody>
                    {submissions.map((item) => (
                      <tr
                        key={item.id}
                        data-testid={`submission-history-row-${item.id}`}
                        style={{ cursor: "pointer" }}
                        onClick={() => void handleOpenSubmissionById(item.id)}
                      >
                        <td className="mono">
                          <button
                            type="button"
                            className="text-link problem-sub-row-btn mono"
                            data-testid={`submission-history-open-${item.id}`}
                            onClick={(event) => {
                              event.stopPropagation();
                              void handleOpenSubmissionById(item.id);
                            }}
                          >
                            #{item.id}
                          </button>
                        </td>
                        {historyScope === "org" && isTeacherOrAbove ? (
                          <td>{item.display_name || item.username || `#${item.user_id}`}</td>
                        ) : null}
                        <td>
                          <span
                            className={`ws-verdict-pill ${verdictToneClass(item.verdict ?? item.status)}`}
                            data-testid={`submission-history-verdict-${item.id}`}
                          >
                            {item.verdict ?? item.status}
                          </span>
                        </td>
                        <td className="mono">
                          {item.blind_masked
                            ? "Hidden"
                            : item.raw_score !== null && item.max_score !== null
                              ? `${item.raw_score} / ${item.max_score}`
                              : `${item.passed_cases ?? 0}/${item.total_cases}`}
                        </td>
                        <td className="mono">{item.language}</td>
                        <td className="mono">
                          {item.time_ms !== null ? `${item.time_ms} ms` : "-"} /{" "}
                          {formatSubmissionMemoryKb(item.memory_kb)}
                        </td>
                        <td className="muted-note">
                          {new Date(item.created_at).toLocaleString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}
      </section>

      <section className="problem-split-right" aria-label="Problem coding editor">
        <WorkspaceLiveBar
          userRole={user.role}
          liveShareBridge={liveShareBridge}
          activeFileKey={
            activeFile
              ? `file:${activeFile.node.id}`
              : lazyProblemTarget
                ? `lazy:${lazyProblemTarget.id}`
                : null
          }
          activeFileName={activeFile?.node.name ?? `${problem.problem_code}_solution`}
          activeLanguage={
            activeFile ? normalizeWorkspaceLanguage(activeFile.node.language) : preferredLanguage
          }
          activeProblemCode={problem.problem_code}
          fallbackCode={activeFile?.content ?? WORKSPACE_LANGUAGES[preferredLanguage].starterCode}
        />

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
            onLiveShareReady={setLiveShareBridge}
            flushSaveRef={flushSaveRef}
            onFileMaterialized={handleFileMaterialized}
            onFileUpdated={handleFileUpdated}
            onNodePatched={handleNodePatched}
            onSubmissionCreated={handleSubmissionCreated}
            onSubmissionFinished={handleSubmissionFinished}
            onInspectSubmissionDetail={(detail) => {
              setSubmissionDetailError(null);
              setLoadingSubmissionDetail(false);
              setSelectedSubmission(detail);
            }}
            onReportDataIssue={
              governanceEnabled && problem.has_test_bundle
                ? (detail) => handleOpenReportModal(detail.id)
                : undefined
            }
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
      <SubmissionDetailDrawer
        submission={selectedSubmission}
        loading={loadingSubmissionDetail}
        error={submissionDetailError}
        onClose={() => {
          detailReqSeqRef.current += 1;
          setSelectedSubmission(null);
          setLoadingSubmissionDetail(false);
          setSubmissionDetailError(null);
        }}
        onReportDataIssue={
          governanceEnabled && problem.has_test_bundle
            ? (detail) => {
                setSelectedSubmission(null);
                handleOpenReportModal(detail.id);
              }
            : undefined
        }
      />

      <DataIssueReportModal
        open={reportModalOpen}
        problemCode={problem.problem_code}
        problemTitle={problem.title}
        submissions={submissions}
        initialSubmissionId={reportInitialSubmissionId}
        actingOrgId={isSuperAdmin ? actingOrgId : undefined}
        onClose={() => setReportModalOpen(false)}
        onSubmitted={(res) => {
          if (res.auto_downgraded) {
            setGovernanceBanner(
              `Report #${res.id} submitted. Problem ${problem.problem_code} was automatically downgraded to draft after ${res.distinct_open_student_reporters} distinct student reports on an unverified AI test bundle.`,
            );
            setProblemReloadTick((n) => n + 1);
          } else {
            setGovernanceBanner(
              `Data issue report #${res.id} submitted for ${problem.problem_code}. Maintainers have been notified.`,
            );
          }
        }}
      />

      <EditProposalModal
        open={editProposalModalOpen}
        problemCode={problem.problem_code}
        problemTitle={problem.title}
        initialTimeLimitMs={problem.time_limit_ms}
        initialMemoryLimitKb={problem.memory_limit_kb}
        actingOrgId={isSuperAdmin ? actingOrgId : undefined}
        onClose={() => setEditProposalModalOpen(false)}
        onSubmitted={(prop) => {
          setGovernanceBanner(
            `Edit proposal #${prop.id} ("${prop.summary}") submitted for Platform Admin review.`,
          );
        }}
      />
    </div>
  );
}
