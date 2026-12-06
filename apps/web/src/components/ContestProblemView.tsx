"use client";

import { motion } from "motion/react";
import {
  AlertTriangle,
  ArrowLeft,
  CalendarClock,
  EyeOff,
  Play,
  Send,
  ShieldAlert,
  Sparkles,
  Trophy,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CustomRunDrawer, type CustomRunPhase } from "@/components/CustomRunDrawer";
import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { SubmissionStatusPanel, type SubmissionPhase } from "@/components/SubmissionStatusPanel";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  createContestSubmission,
  createContestUpsolveSubmission,
  enterContest,
  fetchContestProblemDetail,
  fetchStudentContestSubmissions,
  type ContestProblemDetailResponse,
} from "@/lib/contest-api";
import {
  SCORING_MODE_META,
  canStudentViewContestStandings,
  formatContestCountdownZh,
  formatContestTimestamp,
  isUpsolvingActive,
  parseUtcIsoMs,
  type ContestSubmissionItem,
} from "@/lib/contest-domain";
import {
  createCustomRun,
  customRunEventsUrl,
  fetchCustomRunStatus,
  isTerminalCustomRunStatus,
  type CustomRunResult,
} from "@/lib/custom-run-api";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  submissionEventsUrl,
  type SubmissionDetail,
  type SubmissionProgressPayload,
} from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";
import {
  WORKSPACE_LANGUAGES,
  normalizeWorkspaceLanguage,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";

interface ContestProblemViewProps {
  contestId: number;
  label: string;
}

const LANGUAGE_ORDER: readonly WorkspaceLanguage[] = [
  "cpp17",
  "cpp20",
  "python3",
  "java21",
  "go",
];

function buildContestModelPath(contestId: number, label: string, extension: string): string {
  return `contest-${contestId}-${label}${extension}`;
}

function draftStorageKey(
  userId: number,
  contestId: number,
  label: string,
  language: WorkspaceLanguage,
): string {
  return `contest_draft:${userId}:${contestId}:${label.toUpperCase()}:${language}`;
}

function readDraft(key: string, fallback: string): string {
  if (typeof window === "undefined") {
    return fallback;
  }
  try {
    const saved = window.localStorage.getItem(key);
    return saved !== null ? saved : fallback;
  } catch {
    return fallback;
  }
}

function writeDraft(key: string, value: string): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(key, value);
  } catch {
    return;
  }
}

function localizeProblemActionError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "CONTEST_ENDED") {
      return "比赛已结束，已停止正式提交";
    }
    if (err.status === 404) {
      return "题目暂不可访问或比赛尚未开赛";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function ContestProblemView({ contestId, label }: ContestProblemViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const normalizedLabel = label.trim().toUpperCase();
  const isSuperAdmin = user.role === "super_admin";
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const [detail, setDetail] = useState<ContestProblemDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [leftTab, setLeftTab] = useState<"statement" | "submissions">("statement");

  const [language, setLanguage] = useState<WorkspaceLanguage>(() =>
    normalizeWorkspaceLanguage(user.preferred_language),
  );
  const [sourceCode, setSourceCode] = useState<string>(() =>
    readDraft(
      draftStorageKey(
        user.id,
        contestId,
        normalizedLabel,
        normalizeWorkspaceLanguage(user.preferred_language),
      ),
      WORKSPACE_LANGUAGES[normalizeWorkspaceLanguage(user.preferred_language)].starterCode,
    ),
  );

  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [customRunOpen, setCustomRunOpen] = useState(false);
  const [customRunStdin, setCustomRunStdin] = useState("");
  const [customRunExpected, setCustomRunExpected] = useState("");
  const [customRunPhase, setCustomRunPhase] = useState<CustomRunPhase>({ kind: "idle" });
  const customRunEsRef = useRef<EventSource | null>(null);
  const customRunPollRef = useRef<number | null>(null);
  const sampleSeededKeyRef = useRef<string | null>(null);

  const [oiConfirmOpen, setOiConfirmOpen] = useState(false);
  const [subPanelOpen, setSubPanelOpen] = useState(true);
  const [subPhase, setSubPhase] = useState<SubmissionPhase>({ kind: "idle" });
  const subEsRef = useRef<EventSource | null>(null);
  const subPollRef = useRef<number | null>(null);

  const [submissions, setSubmissions] = useState<ContestSubmissionItem[]>([]);
  const [selectedSub, setSelectedSub] = useState<SubmissionDetail | null>(null);
  const [loadingSubDetail, setLoadingSubDetail] = useState(false);
  const [subDetailError, setSubDetailError] = useState<string | null>(null);

  const cleanupStreams = useCallback(() => {
    if (customRunEsRef.current) {
      customRunEsRef.current.close();
      customRunEsRef.current = null;
    }
    if (customRunPollRef.current !== null) {
      window.clearInterval(customRunPollRef.current);
      customRunPollRef.current = null;
    }
    if (subEsRef.current) {
      subEsRef.current.close();
      subEsRef.current = null;
    }
    if (subPollRef.current !== null) {
      window.clearInterval(subPollRef.current);
      subPollRef.current = null;
    }
  }, []);

  useEffect(() => cleanupStreams, [cleanupStreams]);

  useEffect(() => {
    const key = draftStorageKey(user.id, contestId, normalizedLabel, language);
    setSourceCode(readDraft(key, WORKSPACE_LANGUAGES[language].starterCode));
  }, [contestId, language, normalizedLabel, user.id]);

  const loadProblem = useCallback(async () => {
    if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [probDetail, subResp] = await Promise.all([
        fetchContestProblemDetail(contestId, normalizedLabel, targetOrgId),
        fetchStudentContestSubmissions(
          contestId,
          { label: normalizedLabel, page: 1, pageSize: 50 },
          targetOrgId,
        ),
      ]);
      setDetail(probDetail);
      setSubmissions(subResp.items);
      if (
        user.role === "student" &&
        probDetail.is_exam_mode &&
        probDetail.effective_status === "running"
      ) {
        void enterContest(contestId, targetOrgId).catch(() => undefined);
      }
      const srv = parseUtcIsoMs(probDetail.server_time_utc);
      if (!Number.isNaN(srv)) {
        setClockOffsetMs(srv - Date.now());
        setNowMs(srv);
      }
      const seedKey = `${contestId}:${normalizedLabel}`;
      if (sampleSeededKeyRef.current !== seedKey) {
        sampleSeededKeyRef.current = seedKey;
        const firstSample = probDetail.problem.statements.find((s) => s.samples.length > 0)?.samples[0];
        setCustomRunStdin(firstSample?.input ?? "");
        setCustomRunExpected(firstSample?.output ?? "");
      }
      setLoading(false);
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      setError(localizeProblemActionError(err, "比赛题目加载失败"));
      setLoading(false);
    }
  }, [contestId, isSuperAdmin, loadingOrgs, normalizedLabel, switchingOrg, targetOrgId, user.role]);

  useEffect(() => {
    void loadProblem();
  }, [loadProblem]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const problemSamples = useMemo(() => {
    if (!detail) {
      return [];
    }
    return detail.problem.statements.find((s) => s.samples.length > 0)?.samples ?? [];
  }, [detail]);

  const isExamWorkspaceLocked = Boolean(
    detail &&
      user.role === "student" &&
      detail.is_exam_mode &&
      detail.lock_workspace_tree &&
      detail.effective_status === "running",
  );
  const editorPolicyHooks = useMemo(
    () => ({ isWorkspaceTreeLocked: isExamWorkspaceLocked }),
    [isExamWorkspaceLocked],
  );

  const handleCodeChange = (next: string) => {
    setSourceCode(next);
    writeDraft(draftStorageKey(user.id, contestId, normalizedLabel, language), next);
  };

  const handleRunCustom = async () => {
    if (customRunEsRef.current) {
      customRunEsRef.current.close();
      customRunEsRef.current = null;
    }
    if (customRunPollRef.current !== null) {
      window.clearInterval(customRunPollRef.current);
      customRunPollRef.current = null;
    }
    setCustomRunOpen(true);
    setCustomRunPhase({ kind: "submitting" });
    try {
      const created = await createCustomRun(
        {
          language,
          source_code: sourceCode,
          stdin: customRunStdin,
        },
        targetOrgId,
      );
      setCustomRunPhase({
        kind: "waiting",
        jobId: created.job_id,
        status: "queued",
        transport: "sse",
        timeLimitMs: created.time_limit_ms,
        memoryLimitKb: created.memory_limit_kb,
      });

      const startPolling = () => {
        if (customRunPollRef.current !== null) {
          return;
        }
        customRunPollRef.current = window.setInterval(async () => {
          try {
            const snap = await fetchCustomRunStatus(created.job_id);
            if (isTerminalCustomRunStatus(snap.status)) {
              if (customRunPollRef.current !== null) {
                window.clearInterval(customRunPollRef.current);
                customRunPollRef.current = null;
              }
              setCustomRunPhase({ kind: "finished", result: snap, transport: "polling" });
            }
          } catch {
            return;
          }
        }, 1200);
      };

      const es = new EventSource(customRunEventsUrl(created.job_id));
      customRunEsRef.current = es;
      es.addEventListener("result", (ev) => {
        try {
          const parsed = JSON.parse((ev as MessageEvent).data) as CustomRunResult;
          es.close();
          customRunEsRef.current = null;
          setCustomRunPhase({ kind: "finished", result: parsed, transport: "sse" });
        } catch {
          es.close();
          startPolling();
        }
      });
      es.onerror = () => {
        es.close();
        customRunEsRef.current = null;
        startPolling();
      };
    } catch (err: unknown) {
      setCustomRunPhase({
        kind: "error",
        message: getLocalizedApiError(err, "自测运行失败"),
      });
    }
  };

  const refreshSubmissions = useCallback(async () => {
    try {
      const resp = await fetchStudentContestSubmissions(
        contestId,
        { label: normalizedLabel, page: 1, pageSize: 50 },
        targetOrgId,
      );
      setSubmissions(resp.items);
    } catch {
      return;
    }
  }, [contestId, normalizedLabel, targetOrgId]);

  const executeContestSubmit = async () => {
    setOiConfirmOpen(false);
    if (subEsRef.current) {
      subEsRef.current.close();
      subEsRef.current = null;
    }
    if (subPollRef.current !== null) {
      window.clearInterval(subPollRef.current);
      subPollRef.current = null;
    }
    setSubPanelOpen(true);
    setSubPhase({ kind: "submitting" });

    try {
      const submitInUpsolve = Boolean(
        detail && isUpsolvingActive(detail.effective_status, detail.upsolving_enabled),
      );
      const created = submitInUpsolve
        ? await createContestUpsolveSubmission(
            contestId,
            normalizedLabel,
            { language, source_code: sourceCode },
            targetOrgId,
          )
        : await createContestSubmission(
            contestId,
            normalizedLabel,
            { language, source_code: sourceCode },
            targetOrgId,
          );
      setSubPhase({
        kind: "waiting",
        submissionId: created.id,
        status: created.status,
        passedCases: created.passed_cases ?? 0,
        judgedCases: 0,
        totalCases: created.total_cases,
        liveCases: [],
        transport: "sse",
      });
      void refreshSubmissions();

      const startPolling = () => {
        if (subPollRef.current !== null) {
          return;
        }
        subPollRef.current = window.setInterval(async () => {
          try {
            const snap = await fetchSubmissionDetail(created.id, targetOrgId);
            if (snap.is_terminal) {
              if (subPollRef.current !== null) {
                window.clearInterval(subPollRef.current);
                subPollRef.current = null;
              }
              setSubPhase({ kind: "finished", result: snap, transport: "polling" });
              void refreshSubmissions();
            } else {
              setSubPhase((prev) =>
                prev.kind !== "waiting" || prev.submissionId !== created.id
                  ? prev
                  : {
                      ...prev,
                      status: snap.status,
                      passedCases: snap.passed_cases ?? prev.passedCases,
                      judgedCases: snap.case_results?.length ?? prev.judgedCases,
                      totalCases: snap.total_cases || prev.totalCases,
                      liveCases:
                        !snap.blind_masked && snap.case_results
                          ? snap.case_results
                          : prev.liveCases,
                      transport: "polling",
                    },
              );
            }
          } catch {
            return;
          }
        }, 1200);
      };

      const es = new EventSource(submissionEventsUrl(created.id));
      subEsRef.current = es;
      es.addEventListener("progress", (ev) => {
        try {
          const parsed = JSON.parse((ev as MessageEvent).data) as SubmissionProgressPayload;
          setSubPhase((prev) => {
            if (prev.kind !== "waiting" || prev.submissionId !== created.id) {
              return prev;
            }
            const nextCases =
              parsed.case && !parsed.blind_masked
                ? [...prev.liveCases.filter((c) => c.case_id !== parsed.case!.case_id), parsed.case]
                : prev.liveCases;
            return {
              ...prev,
              status: parsed.status,
              passedCases: parsed.passed_cases ?? 0,
              judgedCases: parsed.judged_cases ?? nextCases.length,
              totalCases: parsed.total_cases,
              liveCases: nextCases,
            };
          });
        } catch {
          return;
        }
      });
      es.addEventListener("result", (ev) => {
        try {
          const parsed = JSON.parse((ev as MessageEvent).data) as SubmissionDetail;
          es.close();
          subEsRef.current = null;
          setSubPhase({ kind: "finished", result: parsed, transport: "sse" });
          void refreshSubmissions();
        } catch {
          es.close();
          startPolling();
        }
      });
      es.onerror = () => {
        es.close();
        subEsRef.current = null;
        startPolling();
      };
    } catch (err: unknown) {
      setSubPhase({
        kind: "error",
        message: localizeProblemActionError(err, "提交失败，请稍后重试"),
      });
    }
  };

  const handleSubmitClick = () => {
    if (detail && detail.scoring_mode === "oi" && detail.oi_blind_active) {
      setOiConfirmOpen(true);
      return;
    }
    void executeContestSubmit();
  };

  const handleInspectSubmission = async (submissionId: number) => {
    setLoadingSubDetail(true);
    setSubDetailError(null);
    setSelectedSub(null);
    try {
      const snap = await fetchSubmissionDetail(submissionId, targetOrgId);
      setSelectedSub(snap);
    } catch (err: unknown) {
      setSubDetailError(getLocalizedApiError(err, "提交详情加载失败"));
    } finally {
      setLoadingSubDetail(false);
    }
  };

  if (loading) {
    return (
      <div className="mx-auto w-full max-w-[1280px] p-5" data-testid="contest-problem-view">
        <AppleCard>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载比赛题目...</div>
        </AppleCard>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="mx-auto w-full max-w-[1280px] p-5" data-testid="contest-problem-view">
        <AppleCard className="max-w-[560px] space-y-4">
          <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
            题目暂不可访问
          </h1>
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
          >
            {error ?? "未找到该比赛题目。"}
          </div>
          <div>
            <Link
              href={`/contests/${contestId}`}
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回比赛</span>
            </Link>
          </div>
        </AppleCard>
      </div>
    );
  }

  const modeMeta = SCORING_MODE_META[detail.scoring_mode];
  const isUpsolvingMode = isUpsolvingActive(detail.effective_status, detail.upsolving_enabled);
  const isRunning = detail.effective_status === "running";
  const canSubmit = isRunning || isUpsolvingMode;
  const isSubmitting = subPhase.kind === "submitting" || subPhase.kind === "waiting";
  const isRunningCustom = customRunPhase.kind === "submitting" || customRunPhase.kind === "waiting";
  const canViewStandings = canStudentViewContestStandings(detail, user.role);
  const modelPath = buildContestModelPath(
    contestId,
    detail.label,
    WORKSPACE_LANGUAGES[language].extension,
  );

  return (
    <div
      className="grid min-w-0 w-full flex-1 grid-cols-1 bg-[var(--apple-canvas)] lg:h-full lg:min-h-0 lg:grid-cols-[minmax(300px,45%)_minmax(0,1fr)] lg:overflow-hidden"
      data-testid="contest-problem-view"
    >
      <section
        aria-label="比赛题目描述"
        className="flex min-w-0 flex-col gap-3.5 border-b border-[var(--apple-glass-border)] bg-[var(--apple-canvas)] p-4 sm:p-5 lg:min-h-0 lg:overflow-x-hidden lg:overflow-y-auto lg:border-r lg:border-b-0"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Link
              href={`/contests/${contestId}`}
              className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span className="max-w-[200px] truncate">{detail.contest_title}</span>
            </Link>
            {canViewStandings ? (
              <Link
                href={`/contests/${contestId}/standings`}
                className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <Trophy className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
                <span>排行榜</span>
              </Link>
            ) : null}
            <AppleBadge tone="neutral">{modeMeta.shortLabel}</AppleBadge>
            <AppleBadge tone="neutral">满分 {detail.max_score}</AppleBadge>
            {detail.is_exam_mode ? (
              <AppleBadge tone="red">
                <ShieldAlert className="h-3 w-3" strokeWidth={2} />
                <span>考试模式</span>
              </AppleBadge>
            ) : null}
            {isUpsolvingMode ? (
              <AppleBadge tone="purple" data-testid="contest-problem-upsolving-pill">
                <Sparkles className="h-3 w-3" strokeWidth={2} />
                <span>赛后补题</span>
              </AppleBadge>
            ) : null}
          </div>

          <span
            data-testid="contest-problem-countdown"
            className={`apple-tabular inline-flex h-8 items-center gap-1.5 rounded-full px-3 font-mono text-[12.5px] font-semibold ${
              isRunning
                ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                : detail.effective_status === "scheduled"
                  ? "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                  : isUpsolvingMode
                    ? "bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]"
                    : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]"
            }`}
          >
            <CalendarClock className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>
              {detail.effective_status === "scheduled"
                ? `距开始 ${formatContestCountdownZh(detail.start_at, nowMs)}`
                : isRunning
                  ? `距结束 ${formatContestCountdownZh(detail.end_at, nowMs)}`
                  : isUpsolvingMode
                    ? "赛后补题"
                    : "已结束"}
            </span>
          </span>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <nav aria-label="比赛题目导航" className="flex flex-wrap items-center gap-1.5">
            {detail.problem_nav.map((item) => {
              const active = item.label === detail.label;
              return (
                <Link
                  key={item.label}
                  href={`/contests/${contestId}/problems/${item.label}`}
                  data-testid={`contest-nav-problem-${item.label}`}
                  className={`apple-tabular inline-flex h-8 min-w-8 items-center justify-center rounded-full px-2.5 font-mono text-[13px] font-semibold transition-colors ${
                    active
                      ? "bg-[var(--apple-blue-solid)] text-white shadow-[0_2px_8px_rgba(0,113,227,0.28)] hover:bg-[var(--apple-blue-solid-hover)]"
                      : "border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
                  }`}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>

          <div
            role="tablist"
            aria-label="题目视图切换"
            className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "statement"}
              onClick={() => setLeftTab("statement")}
              className={`relative z-10 cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                leftTab === "statement"
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {leftTab === "statement" ? (
                <motion.span
                  layoutId="contest-problem-left-tab"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              题目描述
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "submissions"}
              data-testid="contest-problem-submissions-tab"
              onClick={() => setLeftTab("submissions")}
              className={`relative z-10 cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                leftTab === "submissions"
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {leftTab === "submissions" ? (
                <motion.span
                  layoutId="contest-problem-left-tab"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              提交记录（{submissions.length}）
            </button>
          </div>
        </div>

        {detail.is_exam_mode && isRunning ? (
          <div
            data-testid="contest-problem-exam-banner"
            className="flex items-start gap-2.5 rounded-2xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-red)]"
          >
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.8} />
            <div>
              <strong className="font-semibold">考试模式进行中：</strong>
              {detail.lock_workspace_tree
                ? "外部在线编程文件树已锁定，赛内编辑、自测运行与代码提交可正常使用。"
                : "本场提交均纳入监考审计。"}
              {detail.single_device_lock ? " 单设备会话锁已开启。" : ""}
            </div>
          </div>
        ) : null}

        {detail.oi_blind_active ? (
          <div
            data-testid="contest-oi-blind-banner"
            className="flex items-start gap-2.5 rounded-2xl border border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-orange)]"
          >
            <EyeOff className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.8} />
            <div>
              <strong className="font-semibold">OI 赛制隐藏模式：</strong>
              比赛结束前不公开评测结果与得分，仅<strong className="font-semibold">最后一次提交</strong>
              计入最终成绩。
            </div>
          </div>
        ) : null}

        {isUpsolvingMode ? (
          <div
            data-testid="contest-upsolving-banner"
            className="flex items-start gap-2.5 rounded-2xl border border-[var(--apple-purple)]/25 bg-[var(--apple-purple-soft)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-purple)]"
          >
            <Sparkles className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.8} />
            <div>
              <strong className="font-semibold">赛后补题模式：</strong>
              提交将更新个人练习进度，不影响已终榜的比赛排名。
            </div>
          </div>
        ) : null}

        {leftTab === "statement" ? (
          <div className="min-w-0">
            <ProblemStatementPanel problem={detail.problem} />
          </div>
        ) : (
          <AppleCard
            data-testid="contest-problem-submissions-list"
            className={submissions.length === 0 ? "" : "overflow-hidden p-0"}
          >
            {submissions.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                题目 {detail.label} 暂无提交记录
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/70 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-4 py-3">编号</th>
                      <th className="px-3 py-3">评测结果</th>
                      <th className="px-3 py-3">得分</th>
                      <th className="px-3 py-3">语言</th>
                      <th className="px-3 py-3">耗时 / 内存</th>
                      <th className="px-4 py-3 text-right">提交时间</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {submissions.map((sub) => (
                      <tr
                        key={sub.id}
                        onClick={() => void handleInspectSubmission(sub.id)}
                        className="cursor-pointer transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                      >
                        <td className="apple-tabular px-4 py-3 font-mono text-[13px] font-medium text-[var(--apple-ink)]">
                          <span className="inline-flex items-center gap-1.5">
                            <span>#{sub.id}</span>
                            {sub.context_type === "upsolving" ? (
                              <AppleBadge tone="purple">赛后补题</AppleBadge>
                            ) : null}
                          </span>
                        </td>
                        <td className="px-3 py-3">
                          {sub.blind_masked ? (
                            <AppleBadge tone="blue">OI 隐藏</AppleBadge>
                          ) : (
                            <AppleBadge tone={getSubmissionBadgeTone(sub.verdict, sub.status)}>
                              {formatSubmissionStatusZh(sub.verdict, sub.status)}
                            </AppleBadge>
                          )}
                        </td>
                        <td className="apple-tabular px-3 py-3 font-mono text-[13px] text-[var(--apple-ink)]">
                          {sub.blind_masked
                            ? "已隐藏"
                            : sub.raw_score !== null && sub.max_score !== null
                              ? `${sub.raw_score}/${sub.max_score}`
                              : `${sub.passed_cases ?? 0}/${sub.total_cases}`}
                        </td>
                        <td className="px-3 py-3 font-mono text-[12.5px] text-[var(--apple-ink-secondary)]">
                          {sub.language}
                        </td>
                        <td className="apple-tabular px-3 py-3 font-mono text-[12.5px] text-[var(--apple-ink-secondary)]">
                          {sub.blind_masked
                            ? "已隐藏"
                            : `${sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} / ${formatSubmissionMemoryKb(sub.memory_kb)}`}
                        </td>
                        <td className="apple-tabular px-4 py-3 text-right font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                          {formatContestTimestamp(sub.created_at, tz)}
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
        aria-label="比赛代码编辑器"
        className="flex min-h-[540px] min-w-0 flex-col border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface)] lg:min-h-0 lg:overflow-hidden lg:border-t-0"
      >
        <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-2 border-b px-3.5 py-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="apple-tabular rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 py-1 font-mono text-[12px] font-semibold text-[var(--apple-ink)]">
              比赛 #{detail.contest_id} / {detail.label}
            </span>
            <select
              aria-label="编程语言"
              value={language}
              onChange={(event) => setLanguage(event.target.value as WorkspaceLanguage)}
              data-testid="contest-language-select"
              className="h-8 cursor-pointer rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[12.5px] font-medium text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)]"
            >
              {LANGUAGE_ORDER.map((lang) => (
                <option key={lang} value={lang}>
                  {WORKSPACE_LANGUAGES[lang].label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleRunCustom()}
              disabled={isRunningCustom}
              data-testid="contest-custom-run-btn"
              className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" strokeWidth={2} />
              <span>{isRunningCustom ? "运行中..." : "自测运行"}</span>
            </button>
            <button
              type="button"
              onClick={handleSubmitClick}
              disabled={!canSubmit || isSubmitting}
              data-testid="contest-submit-btn"
              data-upsolving={isUpsolvingMode ? "true" : "false"}
              className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[12.5px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.3)] transition-colors hover:bg-[var(--apple-blue-solid-hover)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" strokeWidth={2} />
              <span>
                {isSubmitting ? "评测中..." : isUpsolvingMode ? "补题提交" : "提交代码"}
              </span>
            </button>
          </div>
        </div>

        {oiConfirmOpen ? (
          <div
            role="alertdialog"
            aria-label="确认 OI 赛制提交"
            data-testid="oi-blind-confirm-box"
            className="mx-3 mt-3 shrink-0 space-y-3 rounded-2xl border border-[var(--apple-orange)]/30 bg-[var(--apple-orange-soft)] px-4 py-3 text-[13px] text-[var(--apple-ink)]"
          >
            <div className="flex items-start gap-2.5 leading-relaxed">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--apple-orange)]" strokeWidth={2} />
              <div>
                <strong className="font-semibold">确认 OI 赛制提交：</strong>
                比赛结束前评测结果将保持隐藏，且<strong className="font-semibold">仅最后一次提交计分</strong>
                （会覆盖题目 {detail.label} 之前的提交）。
              </div>
            </div>
            <div className="flex items-center gap-2">
              <AppleButton
                variant="primary"
                size="sm"
                onClick={() => void executeContestSubmit()}
                data-testid="oi-confirm-submit-btn"
              >
                确认提交
              </AppleButton>
              <AppleButton
                variant="secondary"
                size="sm"
                onClick={() => setOiConfirmOpen(false)}
                data-testid="oi-cancel-submit-btn"
              >
                取消
              </AppleButton>
            </div>
          </div>
        ) : null}

        <MonacoCodeEditor
          value={sourceCode}
          language={language}
          modelPath={modelPath}
          onChange={handleCodeChange}
          policyHooks={editorPolicyHooks}
        />

        <SubmissionStatusPanel
          phase={subPhase}
          open={subPanelOpen}
          onToggleOpen={() => setSubPanelOpen((prev) => !prev)}
          onDismiss={() => setSubPhase({ kind: "idle" })}
          onInspectDetail={(snap) => setSelectedSub(snap)}
        />

        <CustomRunDrawer
          open={customRunOpen}
          onToggleOpen={() => setCustomRunOpen((prev) => !prev)}
          phase={customRunPhase}
          samples={problemSamples}
          stdin={customRunStdin}
          expectedOutput={customRunExpected}
          onStdinChange={setCustomRunStdin}
          onExpectedOutputChange={setCustomRunExpected}
          onApplySample={(sample) => {
            setCustomRunStdin(sample.input);
            setCustomRunExpected(sample.output);
          }}
          onRun={() => void handleRunCustom()}
          runDisabled={isRunningCustom}
        />
      </section>

      <SubmissionDetailDrawer
        submission={selectedSub}
        loading={loadingSubDetail}
        error={subDetailError}
        onClose={() => {
          setSelectedSub(null);
          setLoadingSubDetail(false);
          setSubDetailError(null);
        }}
      />
    </div>
  );
}
