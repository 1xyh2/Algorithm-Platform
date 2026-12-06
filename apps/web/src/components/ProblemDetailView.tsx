"use client";

import {
  ArrowLeft,
  ExternalLink,
  FilePenLine,
  FilePlus2,
  Flag,
  RefreshCw,
  Settings2,
} from "lucide-react";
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
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import {
  ApiClientError,
  fetchProblemDetail,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  fetchProblemSubmissions,
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  type SubmissionDetail,
  type SubmissionSummary,
} from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";
import { hasRoleAtLeast, type ProblemDetail } from "@/lib/types";
import {
  ensureProblemWorkspaceFile,
  fetchWorkspaceFile,
  fetchWorkspaceTree,
} from "@/lib/workspace-api";
import {
  WORKSPACE_LANGUAGES,
  buildProblemSolutionFilename,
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
            ? "题目不存在，或当前机构暂无访问权限。"
            : getLocalizedApiError(err, "题目加载失败");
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
        setWorkspaceError(getLocalizedApiError(err, "加载题目关联文件失败"));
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
        setSubmissionsError(getLocalizedApiError(err, "加载提交记录失败"));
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
          setSubmissionDetailError(getLocalizedApiError(err, "加载提交详情失败"));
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
      setWorkspaceError(getLocalizedApiError(err, "加载所选文件失败"));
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
      setWorkspaceError(getLocalizedApiError(err, "新建关联文件失败"));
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
      <div className="mx-auto w-full max-w-[1160px] p-5" data-testid="problem-detail-view">
        <AppleCard variant="elevated" className="py-12 text-center">
          <span className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载题目详情...</span>
        </AppleCard>
      </div>
    );
  }

  if (error || !problem) {
    return (
      <div className="mx-auto w-full max-w-[720px] p-5" data-testid="problem-detail-view">
        <AppleCard variant="elevated" data-testid="problem-not-found-card" className="space-y-4">
          <h1 className="apple-heading text-[22px] font-semibold text-[var(--apple-ink)]">
            题目暂不可用
          </h1>
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
          >
            {error ?? "未找到该题目。"}
          </div>
          <div>
            <Link
              href="/problems"
              className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-hover)]"
            >
              <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
              <span>返回题库</span>
            </Link>
          </div>
        </AppleCard>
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

  const lazyFileName = buildProblemSolutionFilename(problem.problem_code, preferredLanguage);

  return (
    <div
      data-testid="problem-detail-view"
      className="grid min-w-0 w-full flex-1 grid-cols-1 bg-[var(--apple-canvas)] lg:h-full lg:min-h-0 lg:grid-cols-[minmax(300px,45%)_minmax(0,1fr)] lg:overflow-hidden"
    >
      <section
        aria-label="题目详情"
        className="flex min-w-0 flex-col gap-3.5 bg-[var(--apple-canvas)] px-4 pt-4 pb-8 sm:px-5 lg:min-h-0 lg:overflow-x-hidden lg:overflow-y-auto lg:border-r lg:border-[var(--apple-glass-border)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href="/problems"
              className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回题库</span>
            </Link>

            <div
              role="tablist"
              aria-label="题目视图切换"
              className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "statement"}
                data-testid="problem-tab-statement"
                onClick={() => setLeftTab("statement")}
                className={`cursor-pointer rounded-full px-3 py-1 text-[13px] font-medium whitespace-nowrap transition-colors ${
                  leftTab === "statement"
                    ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                题面
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "submissions"}
                data-testid="problem-tab-submissions"
                onClick={() => setLeftTab("submissions")}
                className={`apple-tabular cursor-pointer rounded-full px-3 py-1 text-[13px] font-medium whitespace-nowrap transition-colors ${
                  leftTab === "submissions"
                    ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                提交记录{submissionsTotal > 0 ? ` (${submissionsTotal})` : ""}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={leftTab === "discussion"}
                data-testid="problem-tab-discussion"
                onClick={() => setLeftTab("discussion")}
                className={`cursor-pointer rounded-full px-3 py-1 text-[13px] font-medium whitespace-nowrap transition-colors ${
                  leftTab === "discussion"
                    ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                讨论区
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {governanceEnabled && problem.has_test_bundle ? (
              <AppleButton
                variant="secondary"
                size="sm"
                data-testid="report-data-issue-btn"
                onClick={() => handleOpenReportModal(null)}
              >
                <Flag className="h-3.5 w-3.5 text-[var(--apple-orange)]" strokeWidth={1.8} />
                <span>数据报错</span>
              </AppleButton>
            ) : null}
            {canProposeEdit ? (
              <AppleButton
                variant="primary"
                size="sm"
                data-testid="propose-edit-btn"
                onClick={() => setEditProposalModalOpen(true)}
              >
                <FilePenLine className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>修订建议</span>
              </AppleButton>
            ) : null}
            {isTeacherOrAbove ? (
              <Link
                href={
                  problem.visibility === "platform_public" ? "/admin/problems" : "/teach/problems"
                }
                className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <Settings2 className="h-3.5 w-3.5 text-[var(--apple-ink-secondary)]" strokeWidth={1.8} />
                <span>管理题目</span>
              </Link>
            ) : null}
          </div>
        </div>

        {governanceBanner ? (
          <div
            role="status"
            data-testid="problem-governance-banner"
            className="rounded-2xl border border-[var(--apple-green)]/25 bg-[var(--apple-green-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-green)]"
          >
            {governanceBanner}
          </div>
        ) : null}

        {leftTab === "statement" ? (
          <div className="space-y-4">
            <ProblemStatementPanel problem={problem} />
            <ProblemRelatedTemplatesPanel
              tags={problem.tags}
              actingOrgId={isSuperAdmin ? actingOrgId : undefined}
              needsActingOrg={isSuperAdmin && actingOrgId === null}
            />
          </div>
        ) : leftTab === "discussion" ? (
          <ProblemDiscussionPanel
            problemCode={problem.problem_code}
            isTeacherOrAbove={isTeacherOrAbove}
            actingOrgId={isSuperAdmin ? actingOrgId : undefined}
            needsActingOrg={isSuperAdmin && actingOrgId === null}
          />
        ) : (
          <AppleCard
            variant="elevated"
            data-testid="problem-submissions-panel"
            className="!p-0 overflow-hidden"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-5 py-3.5">
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                提交记录
              </h2>
              <div className="flex items-center gap-2">
                {isTeacherOrAbove ? (
                  <select
                    aria-label="提交记录范围"
                    value={historyScope}
                    data-testid="submission-history-scope"
                    onChange={(event) => setHistoryScope(event.target.value as "mine" | "org")}
                    className="h-8 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                  >
                    <option value="mine">我的提交</option>
                    <option value="org">本机构提交</option>
                  </select>
                ) : null}
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="submission-history-refresh"
                  onClick={() => setHistoryReloadToken((n) => n + 1)}
                >
                  <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>刷新</span>
                </AppleButton>
              </div>
            </div>

            {submissionsError ? (
              <div className="p-4">
                <div
                  role="alert"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {submissionsError}
                </div>
              </div>
            ) : loadingSubmissions && submissions.length === 0 ? (
              <div className="px-5 py-10 text-center text-[13.5px] text-[var(--apple-ink-secondary)]">
                正在加载提交记录...
              </div>
            ) : submissions.length === 0 ? (
              <div
                data-testid="submission-history-empty"
                data-ui-state="empty"
                className="px-5 py-10 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
              >
                本题暂无提交记录
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left" data-testid="submission-history-table">
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/55 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="py-2.5 pr-3 pl-5 whitespace-nowrap">提交 ID</th>
                      {historyScope === "org" && isTeacherOrAbove ? (
                        <th className="px-3 py-2.5 whitespace-nowrap">提交者</th>
                      ) : null}
                      <th className="px-3 py-2.5 whitespace-nowrap">结果</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">得分</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">语言</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">耗时 / 内存</th>
                      <th className="py-2.5 pr-5 pl-3 whitespace-nowrap">提交时间</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)] text-[13px]">
                    {submissions.map((item) => (
                      <tr
                        key={item.id}
                        data-testid={`submission-history-row-${item.id}`}
                        onClick={() => void handleOpenSubmissionById(item.id)}
                        className="cursor-pointer transition-colors hover:bg-[var(--apple-surface-secondary)]/50"
                      >
                        <td className="py-3 pr-3 pl-5 font-mono whitespace-nowrap">
                          <button
                            type="button"
                            data-testid={`submission-history-open-${item.id}`}
                            onClick={(event) => {
                              event.stopPropagation();
                              void handleOpenSubmissionById(item.id);
                            }}
                            className="cursor-pointer font-mono font-semibold text-[var(--apple-blue)] hover:underline"
                          >
                            #{item.id}
                          </button>
                        </td>
                        {historyScope === "org" && isTeacherOrAbove ? (
                          <td className="px-3 py-3 whitespace-nowrap text-[var(--apple-ink)]">
                            {item.display_name || item.username || `#${item.user_id}`}
                          </td>
                        ) : null}
                        <td className="px-3 py-3 whitespace-nowrap">
                          <AppleBadge
                            tone={
                              item.blind_masked
                                ? "blue"
                                : getSubmissionBadgeTone(item.verdict, item.status)
                            }
                            data-testid={`submission-history-verdict-${item.id}`}
                          >
                            {item.blind_masked
                              ? "已隐藏"
                              : formatSubmissionStatusZh(item.verdict, item.status)}
                          </AppleBadge>
                        </td>
                        <td className="apple-tabular px-3 py-3 font-mono whitespace-nowrap text-[var(--apple-ink)]">
                          {item.blind_masked
                            ? "已隐藏"
                            : item.raw_score !== null && item.max_score !== null
                              ? `${item.raw_score} / ${item.max_score}`
                              : `${item.passed_cases ?? 0}/${item.total_cases}`}
                        </td>
                        <td className="px-3 py-3 font-mono whitespace-nowrap text-[var(--apple-ink-secondary)]">
                          {item.language}
                        </td>
                        <td className="apple-tabular px-3 py-3 font-mono whitespace-nowrap text-[var(--apple-ink-secondary)]">
                          {item.time_ms !== null ? `${item.time_ms} ms` : "—"} /{" "}
                          {formatSubmissionMemoryKb(item.memory_kb)}
                        </td>
                        <td className="apple-tabular py-3 pr-5 pl-3 text-[12px] text-[var(--apple-ink-secondary)] whitespace-nowrap">
                          {new Date(item.created_at).toLocaleString("zh-CN")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </AppleCard>
        )}
      </section>

      <section
        aria-label="在线编程区"
        className="flex min-h-[540px] min-w-0 flex-col border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface)] lg:min-h-0 lg:overflow-hidden lg:border-t-0"
      >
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
          activeFileName={activeFile?.node.name ?? lazyFileName}
          activeLanguage={
            activeFile ? normalizeWorkspaceLanguage(activeFile.node.language) : preferredLanguage
          }
          activeProblemCode={problem.problem_code}
          fallbackCode={activeFile?.content ?? WORKSPACE_LANGUAGES[preferredLanguage].starterCode}
        />

        {workspaceError ? (
          <div
            role="alert"
            className="border-b border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--apple-red)]"
          >
            {workspaceError}
          </div>
        ) : null}

        {loadingWorkspace ? (
          <div className="flex flex-1 items-center justify-center p-8 text-[13.5px] text-[var(--apple-ink-secondary)]">
            正在加载编辑器...
          </div>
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
              <div className="flex flex-wrap items-center gap-1.5">
                {boundFiles.length > 0 ? (
                  <select
                    aria-label="已关联工作区文件"
                    data-testid="problem-file-switcher"
                    value={activeFile ? String(activeFile.node.id) : ""}
                    onChange={(event) => {
                      const nextId = Number(event.target.value);
                      if (Number.isInteger(nextId) && nextId > 0) {
                        void handleSelectBoundFile(nextId);
                      }
                    }}
                    className="h-8 max-w-[220px] rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 font-mono text-[12.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                  >
                    {boundFiles.map((item) => (
                      <option key={item.id} value={String(item.id)}>
                        {item.path}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span
                    data-testid="problem-lazy-file-label"
                    className="max-w-[240px] truncate rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 py-1 font-mono text-[12px] font-medium text-[var(--apple-ink)]"
                  >
                    {lazyFileName}
                  </span>
                )}
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="problem-new-file-btn"
                  disabled={creatingFile}
                  onClick={() => void handleCreateAdditionalFile()}
                  className="!h-8 !rounded-lg !px-2.5 !text-[12px]"
                >
                  <FilePlus2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>新建文件</span>
                </AppleButton>
              </div>
            }
            headerRightSlot={
              activeFile ? (
                <Link
                  href={`/workspace?file=${activeFile.node.id}`}
                  data-testid="problem-open-in-workspace-link"
                  className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
                >
                  <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>在在线编程中打开</span>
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
              `报错 #${res.id} 已提交。因累计 ${res.distinct_open_student_reporters} 名学生对未验证的 AI 测试数据包提交报错，题目 ${problem.problem_code} 已自动降级为草稿状态。`,
            );
            setProblemReloadTick((n) => n + 1);
          } else {
            setGovernanceBanner(
              `数据报错 #${res.id} 已提交（${problem.problem_code}），已通知维护者处理。`,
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
            `修订建议 #${prop.id}（“${prop.summary}”）已提交至平台管理员审核。`,
          );
        }}
      />
    </div>
  );
}
