"use client";

import { motion } from "motion/react";
import {
  ArrowLeft,
  ArrowUpRight,
  Building2,
  Code2,
  Eye,
  FileCode2,
  Play,
  Plus,
  RefreshCw,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Upload,
} from "lucide-react";
import Link from "next/link";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
} from "react";

import { useActingOrg } from "@/components/AppShell";
import { PromotionRequestModal } from "@/components/PromotionRequestModal";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { TestBundlePanel } from "@/components/TestBundlePanel";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  cancelAdminTestcaseGenJob,
  cancelTeachTestcaseGenJob,
  fetchAdminProblemDetail,
  fetchAdminTestcaseGenJobs,
  fetchTeachProblemDetail,
  fetchTeachTestcaseGenJobs,
  getLocalizedApiError,
  isAbortError,
  triggerAdminTestcaseGen,
  triggerTeachTestcaseGen,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_SELECTED_ROW_CLASS,
} from "@/lib/console-contrast";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { computeTierBreakdown, isActiveTestcaseGenStatus } from "@/lib/testcase-gen-domain";
import type {
  ManualInputItem,
  ProblemDetail,
  ProblemDifficulty,
  ProblemStatus,
  TestcaseGenJobDetail,
  TestcaseGenJobListResponse,
  TestcaseGenMode,
  TestcaseGenStatus,
} from "@/lib/types";

interface ProblemTestdataViewProps {
  mode: "teach" | "admin";
  problemIdOrCode: string;
}

const LANGUAGE_OPTIONS = [
  { value: "cpp17", label: "C++17" },
  { value: "cpp20", label: "C++20" },
  { value: "python3", label: "Python 3" },
  { value: "go", label: "Go" },
  { value: "java21", label: "Java 21" },
] as const;

const DEFAULT_GENERATOR_TEMPLATE = `import random, sys

tokens = sys.stdin.read().split()
tier = tokens[0] if tokens else "small"
seed = int(tokens[1]) if len(tokens) > 1 else 1
rng = random.Random(seed)

if tier == "small":
    a, b = rng.randint(1, 10), rng.randint(1, 10)
elif tier == "edge":
    a, b = 0, 10**9
else:
    a, b = rng.randint(10**8, 10**9), rng.randint(10**8, 10**9)
print(a, b)
`;

const DEFAULT_SOLUTION_TEMPLATE = `#include <iostream>
using namespace std;

int main() {
  long long a, b;
  if (cin >> a >> b) {
    cout << (a + b) << "\\n";
  }
  return 0;
}
`;

function problemStatusZh(status: ProblemStatus): {
  label: string;
  tone: "green" | "orange" | "neutral";
} {
  if (status === "published") return { label: "已发布", tone: "green" };
  if (status === "draft") return { label: "草稿", tone: "orange" };
  return { label: "已归档", tone: "neutral" };
}

function difficultyZh(difficulty: ProblemDifficulty): {
  label: string;
  tone: "green" | "orange" | "red";
} {
  if (difficulty === "easy") return { label: "简单", tone: "green" };
  if (difficulty === "hard") return { label: "困难", tone: "red" };
  return { label: "中等", tone: "orange" };
}

function genModeZh(genMode: TestcaseGenMode): string {
  if (genMode === "ai_auto") return "AI 自动生成";
  if (genMode === "manual_generator") return "自定义生成器";
  return "手动输入数据";
}

function genStatusZh(status: TestcaseGenStatus): {
  label: string;
  tone: "green" | "red" | "orange" | "blue";
} {
  switch (status) {
    case "queued":
      return { label: "排队中", tone: "blue" };
    case "analyzing":
      return { label: "分析 SPJ", tone: "blue" };
    case "generating_solution":
      return { label: "生成标程", tone: "blue" };
    case "verifying_samples":
      return { label: "校验样例", tone: "blue" };
    case "generating_inputs":
      return { label: "生成输入", tone: "blue" };
    case "cross_checking":
      return { label: "暴力对拍", tone: "blue" };
    case "generating_outputs":
      return { label: "生成输出", tone: "blue" };
    case "materializing":
      return { label: "打包数据", tone: "blue" };
    case "succeeded":
      return { label: "已完成", tone: "green" };
    case "halted_spj_required":
      return { label: "已暂停 · 需 SPJ", tone: "orange" };
    case "failed":
      return { label: "失败", tone: "red" };
    case "cancelled":
      return { label: "已取消", tone: "orange" };
  }
}

function languageLabelZh(lang: string | null | undefined): string {
  if (!lang) return "未知";
  const matched = LANGUAGE_OPTIONS.find((item) => item.value === lang);
  return matched ? matched.label : lang;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function ProblemTestdataView({ mode, problemIdOrCode }: ProblemTestdataViewProps) {
  const { user, actingOrgId, actingOrg, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const requiresActingOrg = mode === "teach" && isSuperAdmin;
  const waitingForInitialOrg = requiresActingOrg && loadingOrgs;
  const needsActingOrg = requiresActingOrg && !loadingOrgs && actingOrgId === null;
  const targetOrgId = mode === "teach" && isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = `${mode}:${problemIdOrCode}:${
    isSuperAdmin
      ? actingOrgId !== null
        ? `acting:${actingOrgId}`
        : "none"
      : `native:${user.org_id ?? "none"}`
  }`;

  const [problem, setProblem] = useState<ProblemDetail | null>(null);
  const [jobsData, setJobsData] = useState<TestcaseGenJobListResponse | null>(null);
  const [selectedJobUuid, setSelectedJobUuid] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<TestcaseGenMode>("ai_auto");
  const [aiCaseCount, setAiCaseCount] = useState("20");

  const [manualGenCount, setManualGenCount] = useState("10");
  const [generatorLang, setGeneratorLang] = useState("python3");
  const [generatorCode, setGeneratorCode] = useState(DEFAULT_GENERATOR_TEMPLATE);
  const [manualSolutionLang, setManualSolutionLang] = useState("cpp17");
  const [manualSolutionCode, setManualSolutionCode] = useState(DEFAULT_SOLUTION_TEMPLATE);

  const [manualInputsSolLang, setManualInputsSolLang] = useState("cpp17");
  const [manualInputsSolCode, setManualInputsSolCode] = useState(DEFAULT_SOLUTION_TEMPLATE);
  const [manualInputs, setManualInputs] = useState<ManualInputItem[]>([
    { case_id: "001", content: "1 2\n" },
  ]);

  const [submitting, setSubmitting] = useState(false);
  const [cancellingUuid, setCancellingUuid] = useState<string | null>(null);
  const [bundleRefreshTick, setBundleRefreshTick] = useState(0);
  const [promotionModalOpen, setPromotionModalOpen] = useState(false);
  const governanceEnabled = isFeatureEnabled("problemGovernance");

  const scopeEpochRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const prevHadActiveRef = useRef(false);

  const abortAll = useCallback(() => {
    loadControllerRef.current?.abort();
    loadControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const loadAll = useCallback(
    async (opts?: { silent?: boolean }) => {
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setProblem(null);
        setJobsData(null);
        setLoading(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      loadControllerRef.current = controller;
      const epoch = scopeEpochRef.current;

      if (!opts?.silent) {
        setLoading(true);
      }

      try {
        const [probDetail, jobsRes] = await Promise.all([
          mode === "admin"
            ? fetchAdminProblemDetail(problemIdOrCode, controller.signal)
            : fetchTeachProblemDetail(problemIdOrCode, targetOrgId, controller.signal),
          mode === "admin"
            ? fetchAdminTestcaseGenJobs(problemIdOrCode, controller.signal)
            : fetchTeachTestcaseGenJobs(problemIdOrCode, targetOrgId, controller.signal),
        ]);
        if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
          return;
        }
        setProblem(probDetail);
        setJobsData(jobsRes);
        setError(null);
        setLoading(false);

        setSelectedJobUuid((prev) => {
          if (prev && jobsRes.items.some((j) => j.job_uuid === prev)) {
            return prev;
          }
          return jobsRes.items[0]?.job_uuid ?? null;
        });

        const hasActive = jobsRes.items.some((j) => isActiveTestcaseGenStatus(j.status));
        if (prevHadActiveRef.current && !hasActive) {
          setBundleRefreshTick((tick) => tick + 1);
        }
        prevHadActiveRef.current = hasActive;
      } catch (err: unknown) {
        if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
          return;
        }
        const msg = getLocalizedApiError(err, "加载测试数据生成器失败");
        setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
        setLoading(false);
      }
    },
    [mode, needsActingOrg, problemIdOrCode, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAll();
    prevHadActiveRef.current = false;
    setProblem(null);
    setJobsData(null);
    setSelectedJobUuid(null);
    setError(null);
    setFeedback(null);
    setSubmitting(false);
    setCancellingUuid(null);
    setPromotionModalOpen(false);
    if (!switchingOrg && !waitingForInitialOrg && !needsActingOrg) {
      void loadAll();
    }
    return () => {
      scopeEpochRef.current += 1;
      abortAll();
    };
  }, [scopeKey, switchingOrg, waitingForInitialOrg, needsActingOrg, abortAll, loadAll]);

  const hasActiveJob = useMemo(
    () => (jobsData?.items ?? []).some((job) => isActiveTestcaseGenStatus(job.status)),
    [jobsData],
  );

  useEffect(() => {
    if (!hasActiveJob || switchingOrg || waitingForInitialOrg || needsActingOrg) {
      if (pollTimerRef.current !== null) {
        clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      return;
    }
    const epoch = scopeEpochRef.current;
    pollTimerRef.current = setTimeout(() => {
      if (epoch === scopeEpochRef.current) {
        void loadAll({ silent: true });
      }
    }, 1500);
    return () => {
      if (pollTimerRef.current !== null) {
        clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [hasActiveJob, jobsData, loadAll, needsActingOrg, switchingOrg, waitingForInitialOrg]);

  const selectedJob: TestcaseGenJobDetail | null = useMemo(() => {
    if (!jobsData || jobsData.items.length === 0) {
      return null;
    }
    if (selectedJobUuid) {
      const matched = jobsData.items.find((j) => j.job_uuid === selectedJobUuid);
      if (matched) {
        return matched;
      }
    }
    return jobsData.items[0] ?? null;
  }, [jobsData, selectedJobUuid]);

  const parsedAiCount = Number.parseInt(aiCaseCount, 10) || 20;
  const aiBreakdown = useMemo(() => computeTierBreakdown(parsedAiCount), [parsedAiCount]);

  const handleLoadDraftIntoManual = (job: TestcaseGenJobDetail) => {
    if (job.generator_code) {
      setGeneratorCode(job.generator_code);
    }
    if (job.generator_lang) {
      setGeneratorLang(job.generator_lang);
    }
    if (job.solution_code) {
      setManualSolutionCode(job.solution_code);
      setManualInputsSolCode(job.solution_code);
    }
    if (job.solution_lang) {
      setManualSolutionLang(job.solution_lang);
      setManualInputsSolLang(job.solution_lang);
    }
    setManualGenCount(String(job.target_case_count || 20));
    setActiveTab("manual_generator");
    setFeedback(`已将任务 ${job.job_uuid.slice(0, 8)} 的代码草稿载入自定义生成器。`);
  };

  const handleTriggerSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (switchingOrg || waitingForInitialOrg || needsActingOrg) {
      return;
    }
    setError(null);
    setFeedback(null);

    const payload =
      activeTab === "ai_auto"
        ? {
            mode: "ai_auto" as const,
            target_case_count: Math.max(1, Math.min(50, Number.parseInt(aiCaseCount, 10) || 20)),
          }
        : activeTab === "manual_generator"
          ? {
              mode: "manual_generator" as const,
              target_case_count: Math.max(
                1,
                Math.min(50, Number.parseInt(manualGenCount, 10) || 10),
              ),
              generator_lang: generatorLang,
              generator_code: generatorCode,
              solution_lang: manualSolutionLang,
              solution_code: manualSolutionCode,
            }
          : {
              mode: "manual_inputs" as const,
              solution_lang: manualInputsSolLang,
              solution_code: manualInputsSolCode,
              manual_inputs: manualInputs.map((item) => ({
                case_id: item.case_id.trim(),
                content: item.content,
              })),
            };

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setSubmitting(true);

    try {
      const created =
        mode === "admin"
          ? await triggerAdminTestcaseGen(problemIdOrCode, payload, controller.signal)
          : await triggerTeachTestcaseGen(problemIdOrCode, payload, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setSelectedJobUuid(created.job_uuid);
      setFeedback(
        `已提交${genModeZh(created.mode)}任务 ${created.job_uuid.slice(0, 8)}（目标 ${created.target_case_count} 组测试点）。`,
      );
      await loadAll({ silent: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "提交测试数据生成任务失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleCancelJob = async (jobUuid: string) => {
    if (switchingOrg) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setCancellingUuid(jobUuid);
    setError(null);
    try {
      await (mode === "admin"
        ? cancelAdminTestcaseGenJob(problemIdOrCode, jobUuid, controller.signal)
        : cancelTeachTestcaseGenJob(problemIdOrCode, jobUuid, targetOrgId, controller.signal));
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(`已取消生成任务 ${jobUuid.slice(0, 8)}。`);
      await loadAll({ silent: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "取消生成任务失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setCancellingUuid(null);
      }
    }
  };

  const handleManualInputFiles = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    if (files.length === 0) {
      return;
    }
    const loaded: ManualInputItem[] = [];
    for (const file of files) {
      const stem =
        file.name.replace(/\.(in|txt)$/i, "").replace(/[^A-Za-z0-9._-]/g, "_") || "case";
      const text = await file.text();
      loaded.push({ case_id: stem.slice(0, 64), content: text });
    }
    setManualInputs(loaded.slice(0, 50));
    event.target.value = "";
  };

  if (waitingForInitialOrg) {
    return <AppleCard>正在加载机构上下文...</AppleCard>;
  }

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="测试数据生成器" />;
  }

  const backHref = mode === "admin" ? "/admin/problems" : "/teach/problems";
  const orgName = actingOrg?.name ?? user.org_name;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid={`problem-testdata-${mode}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]">
            测试数据生成器 · <span className="font-mono">{problem?.problem_code ?? problemIdOrCode}</span>
            {problem ? `（${problem.title}）` : ""}
          </h1>
          {mode === "teach" && orgName ? (
            <AppleBadge tone="blue">
              <Building2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{orgName}</span>
            </AppleBadge>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {problem ? (
            <AppleBadge
              tone={problemStatusZh(problem.status).tone}
              data-testid="testdata-problem-status-badge"
            >
              {problemStatusZh(problem.status).label}
            </AppleBadge>
          ) : null}
          {problem ? (
            <AppleBadge
              tone={difficultyZh(problem.difficulty).tone}
              data-testid="testdata-problem-difficulty-badge"
            >
              {difficultyZh(problem.difficulty).label}
            </AppleBadge>
          ) : null}
          {governanceEnabled &&
          mode === "teach" &&
          problem &&
          problem.visibility === "org_only" &&
          problem.status === "published" &&
          problem.has_test_bundle ? (
            <AppleButton
              variant="primary"
              size="sm"
              data-testid="testdata-request-promotion-btn"
              onClick={() => setPromotionModalOpen(true)}
            >
              <ArrowUpRight className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>申请公开</span>
            </AppleButton>
          ) : null}
          <Link
            href={`/problems/${problem?.problem_code ?? problemIdOrCode}`}
            className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <Eye className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>查看题面</span>
          </Link>
          <Link
            href={backHref}
            className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>返回题库</span>
          </Link>
        </div>
      </div>

      {feedback ? (
        <div
          role="status"
          data-testid="testdata-feedback-alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          data-testid="testdata-error-alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      <AppleCard data-testid="testcase-gen-runner-card" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
            >
              <Sparkles className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              评测沙箱生成流水线
            </h2>
          </div>

          <div
            role="tablist"
            aria-label="测试数据生成模式"
            className="inline-flex flex-wrap items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
          >
            {(
              [
                { value: "ai_auto", label: "AI 自动生成", testId: "tab-mode-ai-auto" },
                { value: "manual_generator", label: "自定义生成器", testId: "tab-mode-manual-generator" },
                { value: "manual_inputs", label: "手动输入数据", testId: "tab-mode-manual-inputs" },
              ] as const
            ).map((tab) => {
              const active = activeTab === tab.value;
              return (
                <button
                  key={tab.value}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={tab.testId}
                  onClick={() => setActiveTab(tab.value)}
                  className={`relative z-10 cursor-pointer rounded-full px-3.5 py-1 text-[13px] font-medium transition-colors whitespace-nowrap ${
                    active
                      ? "text-[var(--apple-ink)]"
                      : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
                  }`}
                >
                  {active ? (
                    <motion.span
                      layoutId="testdata-gen-mode-tabs"
                      transition={APPLE_SPRING_SNAPPY}
                      className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                    />
                  ) : null}
                  {tab.label}
                </button>
              );
            })}
          </div>
        </div>

        <form className="space-y-4" onSubmit={(e) => void handleTriggerSubmit(e)}>
          {activeTab === "ai_auto" ? (
            <>
              {jobsData && !jobsData.llm_configured ? (
                <div
                  role="alert"
                  data-testid="llm-not-configured-warning"
                  className={`rounded-2xl px-4 py-3 text-[13.5px] font-medium ${CONSOLE_BANNER_TONES.orange}`}
                >
                  当前服务器尚未配置大模型网关，请切换至自定义生成器、手动输入数据或直接上传测试数据包。
                </div>
              ) : null}

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label
                    htmlFor="ai-case-count"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    目标测试点数量（1–50）
                  </label>
                  <input
                    id="ai-case-count"
                    type="number"
                    min={1}
                    max={50}
                    value={aiCaseCount}
                    data-testid="ai-case-count-input"
                    onChange={(e) => setAiCaseCount(e.target.value)}
                    className={`${INPUT_CLASS} apple-tabular font-mono`}
                  />
                </div>
                <div className="space-y-1.5">
                  <div className="text-[13px] font-medium text-[var(--apple-ink)]">数据梯度分配</div>
                  <div className="flex flex-wrap items-center gap-2 pt-1.5">
                    <AppleBadge tone="blue">小规模 {aiBreakdown.small}</AppleBadge>
                    <AppleBadge tone="orange">边界 {aiBreakdown.edge}</AppleBadge>
                    <AppleBadge tone="purple">大规模 {aiBreakdown.large}</AppleBadge>
                  </div>
                </div>
              </div>

              <div>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={
                    submitting ||
                    hasActiveJob ||
                    switchingOrg ||
                    (jobsData !== null && !jobsData.llm_configured)
                  }
                  data-testid="trigger-ai-gen-btn"
                >
                  <Sparkles className="h-4 w-4" strokeWidth={1.8} />
                  <span>
                    {submitting
                      ? "正在提交 AI 生成任务..."
                      : hasActiveJob
                        ? "已有任务执行中..."
                        : "启动 AI 生成测试数据"}
                  </span>
                </AppleButton>
              </div>
            </>
          ) : null}

          {activeTab === "manual_generator" ? (
            <>
              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-3">
                <div className="space-y-1.5">
                  <label
                    htmlFor="manual-gen-count"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    测试点数量（1–50）
                  </label>
                  <input
                    id="manual-gen-count"
                    type="number"
                    min={1}
                    max={50}
                    value={manualGenCount}
                    data-testid="manual-gen-count-input"
                    onChange={(e) => setManualGenCount(e.target.value)}
                    className={`${INPUT_CLASS} apple-tabular font-mono`}
                  />
                </div>
                <div className="space-y-1.5">
                  <label
                    htmlFor="manual-gen-lang"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    输入数据生成器语言
                  </label>
                  <select
                    id="manual-gen-lang"
                    value={generatorLang}
                    data-testid="manual-gen-lang-select"
                    onChange={(e) => setGeneratorLang(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1.5">
                  <label
                    htmlFor="manual-sol-lang"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    标程语言
                  </label>
                  <select
                    id="manual-sol-lang"
                    value={manualSolutionLang}
                    data-testid="manual-sol-lang-select"
                    onChange={(e) => setManualSolutionLang(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="manual-gen-code"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  输入数据生成器源码（从标准输入读取梯度与随机种子，输出单组测试输入）
                </label>
                <textarea
                  id="manual-gen-code"
                  rows={8}
                  value={generatorCode}
                  data-testid="manual-gen-code-input"
                  onChange={(e) => setGeneratorCode(e.target.value)}
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="manual-sol-code"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  标程源码
                </label>
                <textarea
                  id="manual-sol-code"
                  rows={8}
                  value={manualSolutionCode}
                  data-testid="manual-sol-code-input"
                  onChange={(e) => setManualSolutionCode(e.target.value)}
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
              </div>

              <div>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={submitting || hasActiveJob || switchingOrg}
                  data-testid="trigger-manual-gen-btn"
                >
                  <Play className="h-4 w-4" strokeWidth={1.8} />
                  <span>{submitting ? "正在提交任务..." : "在评测沙箱运行自定义生成器"}</span>
                </AppleButton>
              </div>
            </>
          ) : null}

          {activeTab === "manual_inputs" ? (
            <>
              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label
                    htmlFor="manual-inputs-sol-lang"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    标程语言
                  </label>
                  <select
                    id="manual-inputs-sol-lang"
                    value={manualInputsSolLang}
                    data-testid="manual-inputs-sol-lang-select"
                    onChange={(e) => setManualInputsSolLang(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1.5">
                  <label
                    htmlFor="manual-inputs-file-picker"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    批量导入输入文件（可选，将替换下方列表）
                  </label>
                  <input
                    id="manual-inputs-file-picker"
                    type="file"
                    multiple
                    accept=".in,.txt"
                    data-testid="manual-inputs-file-picker"
                    onChange={(e) => void handleManualInputFiles(e)}
                    className="w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-2 text-[13px] text-[var(--apple-ink)] file:mr-3 file:rounded-lg file:border-0 file:bg-[var(--apple-surface)] file:px-3 file:py-1 file:text-[13px] file:font-medium file:text-[var(--apple-ink)]"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="manual-inputs-sol-code"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  标程源码
                </label>
                <textarea
                  id="manual-inputs-sol-code"
                  rows={7}
                  value={manualInputsSolCode}
                  data-testid="manual-inputs-sol-code-input"
                  onChange={(e) => setManualInputsSolCode(e.target.value)}
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
              </div>

              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                    原始测试输入（{manualInputs.length} / 50）
                  </span>
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    disabled={manualInputs.length >= 50}
                    onClick={() =>
                      setManualInputs((prev) => [
                        ...prev,
                        { case_id: String(prev.length + 1).padStart(3, "0"), content: "" },
                      ])
                    }
                  >
                    <Plus className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>添加输入点</span>
                  </AppleButton>
                </div>

                <div className="space-y-2.5">
                  {manualInputs.map((item, idx) => (
                    <div
                      key={idx}
                      className="space-y-2 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <input
                          value={item.case_id}
                          aria-label={`测试点编号 #${idx + 1}`}
                          onChange={(e) =>
                            setManualInputs((prev) =>
                              prev.map((row, rIdx) =>
                                rIdx === idx ? { ...row, case_id: e.target.value } : row,
                              ),
                            )
                          }
                          className="h-8 w-36 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                        />
                        {manualInputs.length > 1 ? (
                          <AppleButton
                            variant="danger"
                            size="sm"
                            className={CONSOLE_DANGER_BTN_CLASS}
                            onClick={() =>
                              setManualInputs((prev) => prev.filter((_, rIdx) => rIdx !== idx))
                            }
                          >
                            <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>移除</span>
                          </AppleButton>
                        ) : null}
                      </div>
                      <textarea
                        rows={3}
                        value={item.content}
                        aria-label={`测试点 ${item.case_id} 输入内容`}
                        onChange={(e) =>
                          setManualInputs((prev) =>
                            prev.map((row, rIdx) =>
                              rIdx === idx ? { ...row, content: e.target.value } : row,
                            ),
                          )
                        }
                        className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                      />
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={submitting || hasActiveJob || switchingOrg}
                  data-testid="trigger-manual-inputs-btn"
                >
                  <Upload className="h-4 w-4" strokeWidth={1.8} />
                  <span>{submitting ? "正在提交任务..." : "运行标程生成标准输出"}</span>
                </AppleButton>
              </div>
            </>
          ) : null}
        </form>
      </AppleCard>

      <AppleCard data-testid="testcase-gen-jobs-card" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <Terminal className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              生成任务队列
            </h2>
            <AppleBadge tone="neutral">{jobsData?.items.length ?? 0}</AppleBadge>
          </div>
          <AppleButton variant="secondary" size="sm" onClick={() => void loadAll({ silent: true })}>
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
        </div>

        {loading && !jobsData ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载生成任务...</div>
        ) : !jobsData || jobsData.items.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无测试数据生成记录
          </div>
        ) : (
          <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table
              data-testid="testcase-gen-jobs-table"
              className="w-full min-w-[820px] border-collapse text-left text-[13px]"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="whitespace-nowrap px-3.5 py-2.5">任务编号</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">模式</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">测试点</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">修复轮次</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">结果 / 错误码</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">创建时间</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {jobsData.items.map((job) => {
                  const isSelected = selectedJob?.job_uuid === job.job_uuid;
                  const isActive = isActiveTestcaseGenStatus(job.status);
                  const statusMeta = genStatusZh(job.status);
                  return (
                    <tr
                      key={job.job_uuid}
                      data-testid={`testcase-gen-job-row-${job.job_uuid}`}
                      className={isSelected ? CONSOLE_SELECTED_ROW_CLASS : undefined}
                    >
                      <td className="px-3.5 py-2.5 font-mono">{job.job_uuid.slice(0, 8)}</td>
                      <td className="px-3.5 py-2.5">
                        <AppleBadge tone="neutral">{genModeZh(job.mode)}</AppleBadge>
                      </td>
                      <td className="px-3.5 py-2.5">
                        <AppleBadge
                          tone={statusMeta.tone}
                          data-testid={`job-status-${job.job_uuid}`}
                        >
                          {statusMeta.label}
                        </AppleBadge>
                      </td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono">
                        {job.target_case_count}
                      </td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono">
                        {job.repair_attempts}
                      </td>
                      <td className="px-3.5 py-2.5 font-mono text-[12.5px]">
                        {job.result_bundle_id
                          ? `数据包 #${job.result_bundle_id}`
                          : job.error_code ?? "—"}
                      </td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {new Date(job.created_at).toLocaleString("zh-CN")}
                      </td>
                      <td className="whitespace-nowrap px-3.5 py-2.5">
                        <div className="flex items-center justify-end gap-2 whitespace-nowrap">
                          <AppleButton
                            variant={isSelected ? "primary" : "secondary"}
                            size="sm"
                            data-testid={`inspect-job-${job.job_uuid}`}
                            onClick={() => setSelectedJobUuid(job.job_uuid)}
                          >
                            详情
                          </AppleButton>
                          {isActive ? (
                            <AppleButton
                              variant="danger"
                              size="sm"
                              className={CONSOLE_DANGER_BTN_CLASS}
                              disabled={cancellingUuid === job.job_uuid}
                              data-testid={`cancel-job-${job.job_uuid}`}
                              onClick={() => void handleCancelJob(job.job_uuid)}
                            >
                              <Square className="h-3 w-3" strokeWidth={1.8} />
                              <span>{cancellingUuid === job.job_uuid ? "取消中..." : "取消"}</span>
                            </AppleButton>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {selectedJob ? (
          <div
            data-testid="testcase-gen-job-detail"
            className="space-y-4 border-t border-[var(--apple-glass-border)] pt-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <h3 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                  任务详情 · <span className="break-all font-mono">{selectedJob.job_uuid}</span>
                </h3>
                <div
                  data-ui-meta=""
                  className="apple-tabular mt-1 flex flex-wrap items-center gap-2 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                >
                  <span>模式：{genModeZh(selectedJob.mode)}</span>
                  <span>· 修复轮次：{selectedJob.repair_attempts}</span>
                  {selectedJob.judge_batch_job_id ? (
                    <span>· 沙箱任务：{selectedJob.judge_batch_job_id}</span>
                  ) : null}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span
                  data-testid="selected-job-status-badge"
                  data-status={selectedJob.status}
                >
                  <AppleBadge tone={genStatusZh(selectedJob.status).tone}>
                    {genStatusZh(selectedJob.status).label}
                  </AppleBadge>
                </span>
                {selectedJob.generator_code || selectedJob.solution_code ? (
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    data-testid="takeover-manual-gen-btn"
                    onClick={() => handleLoadDraftIntoManual(selectedJob)}
                  >
                    <Code2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>载入自定义生成器</span>
                  </AppleButton>
                ) : null}
              </div>
            </div>

            {selectedJob.error_code || selectedJob.error_message ? (
              <div
                role="alert"
                data-testid="selected-job-error-box"
                className={`rounded-2xl px-4 py-3 text-[13.5px] font-medium ${
                  selectedJob.status === "halted_spj_required"
                    ? CONSOLE_BANNER_TONES.orange
                    : CONSOLE_BANNER_TONES.red
                }`}
              >
                <strong className="font-mono">{selectedJob.error_code ?? "错误"}：</strong>{" "}
                {selectedJob.error_message ?? "生成流程未能完成。"}
              </div>
            ) : null}

            {selectedJob.solution_code ? (
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--apple-ink)]">
                  <FileCode2
                    className="h-4 w-4 text-[#0055b3] dark:text-[#60a5fa]"
                    strokeWidth={1.8}
                  />
                  <span>保留标程代码（{languageLabelZh(selectedJob.solution_lang)}）</span>
                </div>
                <pre
                  data-testid="retained-solution-code"
                  className="max-h-64 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
                >
                  {selectedJob.solution_code}
                </pre>
              </div>
            ) : null}

            {selectedJob.generator_code ? (
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--apple-ink)]">
                  <FileCode2
                    className="h-4 w-4 text-[#6b21a8] dark:text-[#d8b4fe]"
                    strokeWidth={1.8}
                  />
                  <span>保留输入数据生成器（{languageLabelZh(selectedJob.generator_lang)}）</span>
                </div>
                <pre
                  data-testid="retained-generator-code"
                  className="max-h-60 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
                >
                  {selectedJob.generator_code}
                </pre>
              </div>
            ) : null}

            {selectedJob.brute_force_code ? (
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--apple-ink)]">
                  <FileCode2
                    className="h-4 w-4 text-[#9a3412] dark:text-[#fdba74]"
                    strokeWidth={1.8}
                  />
                  <span>保留暴力对拍程序（{languageLabelZh(selectedJob.brute_force_lang)}）</span>
                </div>
                <pre
                  data-testid="retained-brute-force-code"
                  className="max-h-56 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
                >
                  {selectedJob.brute_force_code}
                </pre>
              </div>
            ) : null}

            <div className="space-y-1.5">
              <div className="text-[13px] font-semibold text-[var(--apple-ink)]">诊断日志</div>
              <pre
                data-testid="testcase-gen-diagnostic-log"
                className="max-h-64 overflow-auto whitespace-pre-wrap rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]"
              >
                {selectedJob.diagnostic_log || "暂无诊断日志。"}
              </pre>
            </div>
          </div>
        ) : null}
      </AppleCard>

      {problem ? (
        <TestBundlePanel
          key={`${scopeKey}:bundles:${bundleRefreshTick}`}
          mode={mode}
          problemCode={problem.problem_code}
          problemTitle={problem.title}
          problemStatus={problem.status}
          hasTestBundle={problem.has_test_bundle}
          actingOrgId={targetOrgId}
          scopeKey={`${scopeKey}:${bundleRefreshTick}`}
          switchingOrg={switchingOrg}
          hideClose
          hideTestdataStudioLink
          onProblemMutated={async () => {
            await loadAll({ silent: true });
          }}
        />
      ) : null}

      <PromotionRequestModal
        open={promotionModalOpen && problem !== null}
        problemCode={problem?.problem_code ?? ""}
        problemTitle={problem?.title ?? ""}
        actingOrgId={targetOrgId}
        onClose={() => setPromotionModalOpen(false)}
        onSubmitted={(req) => {
          setFeedback(`已向平台管理员提交公开题库审核申请 #${req.id}（${req.problem_code}）。`);
        }}
      />
    </motion.div>
  );
}
