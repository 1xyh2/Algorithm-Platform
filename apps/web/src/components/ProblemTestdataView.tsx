"use client";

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
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  ApiClientError,
  cancelAdminTestcaseGenJob,
  cancelTeachTestcaseGenJob,
  fetchAdminProblemDetail,
  fetchAdminTestcaseGenJobs,
  fetchTeachProblemDetail,
  fetchTeachTestcaseGenJobs,
  isAbortError,
  triggerAdminTestcaseGen,
  triggerTeachTestcaseGen,
} from "@/lib/api-client";
import {
  computeTierBreakdown,
  isActiveTestcaseGenStatus,
  testcaseGenStatusBadgeClass,
  testcaseGenStatusLabel,
} from "@/lib/testcase-gen-domain";
import type {
  ManualInputItem,
  ProblemDetail,
  TestcaseGenJobDetail,
  TestcaseGenJobListResponse,
  TestcaseGenMode,
} from "@/lib/types";

interface ProblemTestdataViewProps {
  mode: "teach" | "admin";
  problemIdOrCode: string;
}

const LANGUAGE_OPTIONS = [
  { value: "cpp17", label: "C++17 (cpp17)" },
  { value: "cpp20", label: "C++20 (cpp20)" },
  { value: "python3", label: "Python 3 (python3)" },
  { value: "go", label: "Go (go)" },
  { value: "java21", label: "Java 21 (java21)" },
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
        setError(
          err instanceof ApiClientError
            ? `${err.message} (${err.code})`
            : err instanceof Error
              ? err.message
              : "Failed to load test data studio",
        );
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
    setFeedback(`Loaded draft code from job ${job.job_uuid.slice(0, 8)} into Manual Generator.`);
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
        `Queued ${created.mode} job ${created.job_uuid.slice(0, 8)} (${created.target_case_count} cases) on Judge Engine batch_run.`,
      );
      await loadAll({ silent: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Failed to queue generation job",
      );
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
      setFeedback(`Cancelled job ${jobUuid.slice(0, 8)}.`);
      await loadAll({ silent: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Failed to cancel job",
      );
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
      const stem = file.name.replace(/\.(in|txt)$/i, "").replace(/[^A-Za-z0-9._-]/g, "_") || "case";
      const text = await file.text();
      loaded.push({ case_id: stem.slice(0, 64), content: text });
    }
    setManualInputs(loaded.slice(0, 50));
    event.target.value = "";
  };

  if (waitingForInitialOrg) {
    return (
      <div className="card">
        <p className="muted-note">Loading organization context...</p>
      </div>
    );
  }

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Teaching · Test Data Studio" />;
  }

  const backHref = mode === "admin" ? "/admin/problems" : "/teach/problems";

  return (
    <div className="section-stack" data-testid={`problem-testdata-${mode}`}>
      <div className="page-header">
        <div>
          <h1 className="page-title">
            Test Data Studio ·{" "}
            <span className="mono">{problem?.problem_code ?? problemIdOrCode}</span>
            {problem ? ` (${problem.title})` : ""}
          </h1>
          <p className="page-subtitle">
            Generate, cross-check, and materialize immutable Test Bundles exclusively inside{" "}
            <span className="mono">Judge Engine batch_run</span> (low priority lane).
            {mode === "teach" && (actingOrg?.name || user.org_name)
              ? ` Organization: ${actingOrg?.name ?? user.org_name}.`
              : ""}
          </p>
        </div>

        <div className="row-actions">
          {problem ? (
            <span
              className={`badge ${
                problem.status === "published"
                  ? "badge-success"
                  : problem.status === "draft"
                    ? "badge-warning"
                    : ""
              }`}
              data-testid="testdata-problem-status-badge"
            >
              {problem.status}
            </span>
          ) : null}
          {problem ? (
            <span className="badge" data-testid="testdata-problem-difficulty-badge">
              {problem.difficulty}
            </span>
          ) : null}
          {governanceEnabled &&
          mode === "teach" &&
          problem &&
          problem.visibility === "org_only" &&
          problem.status === "published" &&
          problem.has_test_bundle ? (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              data-testid="testdata-request-promotion-btn"
              onClick={() => setPromotionModalOpen(true)}
            >
              Request Promotion
            </button>
          ) : null}
          <Link href={`/problems/${problem?.problem_code ?? problemIdOrCode}`} className="btn btn-sm">
            View Statement
          </Link>
          <Link href={backHref} className="btn btn-sm">
            Back to Problems
          </Link>
        </div>
      </div>

      {feedback ? (
        <div className="alert alert-success" role="status" data-testid="testdata-feedback-alert">
          {feedback}
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="testdata-error-alert">
          {error}
        </div>
      ) : null}

      <section className="card" data-testid="testcase-gen-runner-card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Sandboxed Test Case Generator (<span className="mono">batch_run</span>)
          </h2>
          <div className="row-actions" role="tablist" aria-label="Test case generation modes">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "ai_auto"}
              className={`btn btn-sm ${activeTab === "ai_auto" ? "btn-primary" : ""}`}
              data-testid="tab-mode-ai-auto"
              onClick={() => setActiveTab("ai_auto")}
            >
              AI Auto Generator
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "manual_generator"}
              className={`btn btn-sm ${activeTab === "manual_generator" ? "btn-primary" : ""}`}
              data-testid="tab-mode-manual-generator"
              onClick={() => setActiveTab("manual_generator")}
            >
              Manual Generator
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "manual_inputs"}
              className={`btn btn-sm ${activeTab === "manual_inputs" ? "btn-primary" : ""}`}
              data-testid="tab-mode-manual-inputs"
              onClick={() => setActiveTab("manual_inputs")}
            >
              Manual Inputs
            </button>
          </div>
        </div>

        <form className="form-stack" onSubmit={(e) => void handleTriggerSubmit(e)}>
          {activeTab === "ai_auto" ? (
            <>
              {jobsData && !jobsData.llm_configured ? (
                <div className="alert alert-warning" data-testid="llm-not-configured-warning">
                  LLM gateway is not configured on this server (set{" "}
                  <span className="mono">LLM_BASE_URL</span> and{" "}
                  <span className="mono">LLM_API_KEY</span>). Use Manual Generator or Manual Inputs
                  below, or upload a Test Bundle ZIP directly.
                </div>
              ) : null}

              <div className="form-grid">
                <div className="field">
                  <label htmlFor="ai-case-count">Target Test Case Count (1–50)</label>
                  <input
                    id="ai-case-count"
                    type="number"
                    min={1}
                    max={50}
                    className="input mono"
                    value={aiCaseCount}
                    data-testid="ai-case-count-input"
                    onChange={(e) => setAiCaseCount(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>Tier Distribution (&lt;tier&gt; &lt;seed&gt; protocol)</label>
                  <div className="row-actions" style={{ paddingTop: 6 }}>
                    <span className="badge">small (n &lt;= 10): {aiBreakdown.small}</span>
                    <span className="badge">edge: {aiBreakdown.edge}</span>
                    <span className="badge">large (&lt;= 0.8x TL): {aiBreakdown.large}</span>
                  </div>
                </div>
              </div>

              <p className="muted-note" style={{ margin: 0 }}>
                Reads the original statement (<span className="mono">is_original = true</span>),
                halts constructive/SPJ problems into <span className="mono">draft</span>, verifies
                100% of samples with at most 2 bounded self-repairs, cross-checks{" "}
                <span className="mono">hard</span> problems against brute-force on small cases, and
                auto-publishes only when every gate passes.
              </p>

              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting || hasActiveJob || switchingOrg || (jobsData !== null && !jobsData.llm_configured)}
                  data-testid="trigger-ai-gen-btn"
                >
                  {submitting
                    ? "Queuing AI Generator..."
                    : hasActiveJob
                      ? "Generation Job Active..."
                      : "Generate Test Cases with AI"}
                </button>
              </div>
            </>
          ) : null}

          {activeTab === "manual_generator" ? (
            <>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="manual-gen-count">Target Case Count (1–50)</label>
                  <input
                    id="manual-gen-count"
                    type="number"
                    min={1}
                    max={50}
                    className="input mono"
                    value={manualGenCount}
                    data-testid="manual-gen-count-input"
                    onChange={(e) => setManualGenCount(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="manual-gen-lang">Input Generator Language</label>
                  <select
                    id="manual-gen-lang"
                    className="select"
                    value={generatorLang}
                    data-testid="manual-gen-lang-select"
                    onChange={(e) => setGeneratorLang(e.target.value)}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="manual-sol-lang">Reference Solution Language</label>
                  <select
                    id="manual-sol-lang"
                    className="select"
                    value={manualSolutionLang}
                    data-testid="manual-sol-lang-select"
                    onChange={(e) => setManualSolutionLang(e.target.value)}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="field">
                <label htmlFor="manual-gen-code">
                  Input Generator Source (reads &lt;tier&gt; &lt;seed&gt; from stdin, prints .in to stdout)
                </label>
                <textarea
                  id="manual-gen-code"
                  className="md-textarea mono"
                  rows={8}
                  value={generatorCode}
                  data-testid="manual-gen-code-input"
                  onChange={(e) => setGeneratorCode(e.target.value)}
                />
              </div>

              <div className="field">
                <label htmlFor="manual-sol-code">Reference Solution Source (标程)</label>
                <textarea
                  id="manual-sol-code"
                  className="md-textarea mono"
                  rows={8}
                  value={manualSolutionCode}
                  data-testid="manual-sol-code-input"
                  onChange={(e) => setManualSolutionCode(e.target.value)}
                />
              </div>

              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting || hasActiveJob || switchingOrg}
                  data-testid="trigger-manual-gen-btn"
                >
                  {submitting ? "Queuing Manual Generator..." : "Run Manual Generator in Sandbox"}
                </button>
              </div>
            </>
          ) : null}

          {activeTab === "manual_inputs" ? (
            <>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="manual-inputs-sol-lang">Reference Solution Language</label>
                  <select
                    id="manual-inputs-sol-lang"
                    className="select"
                    value={manualInputsSolLang}
                    data-testid="manual-inputs-sol-lang-select"
                    onChange={(e) => setManualInputsSolLang(e.target.value)}
                  >
                    {LANGUAGE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="manual-inputs-file-picker">
                    Load .in Files (optional, replaces rows below)
                  </label>
                  <input
                    id="manual-inputs-file-picker"
                    type="file"
                    multiple
                    accept=".in,.txt"
                    className="input"
                    data-testid="manual-inputs-file-picker"
                    onChange={(e) => void handleManualInputFiles(e)}
                  />
                </div>
              </div>

              <div className="field">
                <label htmlFor="manual-inputs-sol-code">Reference Solution Source</label>
                <textarea
                  id="manual-inputs-sol-code"
                  className="md-textarea mono"
                  rows={7}
                  value={manualInputsSolCode}
                  data-testid="manual-inputs-sol-code-input"
                  onChange={(e) => setManualInputsSolCode(e.target.value)}
                />
              </div>

              <div className="field">
                <div className="card-header-row" style={{ marginBottom: 6 }}>
                  <label>Raw Input Cases ({manualInputs.length} / 50)</label>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={manualInputs.length >= 50}
                    onClick={() =>
                      setManualInputs((prev) => [
                        ...prev,
                        { case_id: String(prev.length + 1).padStart(3, "0"), content: "" },
                      ])
                    }
                  >
                    + Add Input Case
                  </button>
                </div>
                <div className="section-stack" style={{ gap: 10 }}>
                  {manualInputs.map((item, idx) => (
                    <div key={idx} className="sample-editor-card">
                      <div className="card-header-row" style={{ marginBottom: 6 }}>
                        <input
                          className="inline-input mono"
                          value={item.case_id}
                          aria-label={`Case ID #${idx + 1}`}
                          onChange={(e) =>
                            setManualInputs((prev) =>
                              prev.map((row, rIdx) =>
                                rIdx === idx ? { ...row, case_id: e.target.value } : row,
                              ),
                            )
                          }
                        />
                        {manualInputs.length > 1 ? (
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() =>
                              setManualInputs((prev) => prev.filter((_, rIdx) => rIdx !== idx))
                            }
                          >
                            Remove
                          </button>
                        ) : null}
                      </div>
                      <textarea
                        className="md-textarea mono"
                        rows={3}
                        value={item.content}
                        aria-label={`Input content for ${item.case_id}`}
                        onChange={(e) =>
                          setManualInputs((prev) =>
                            prev.map((row, rIdx) =>
                              rIdx === idx ? { ...row, content: e.target.value } : row,
                            ),
                          )
                        }
                      />
                    </div>
                  ))}
                </div>
              </div>

              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting || hasActiveJob || switchingOrg}
                  data-testid="trigger-manual-inputs-btn"
                >
                  {submitting ? "Queuing Manual Inputs..." : "Generate Outputs from Raw Inputs"}
                </button>
              </div>
            </>
          ) : null}
        </form>
      </section>

      <section className="card" data-testid="testcase-gen-jobs-card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Generation Jobs ({jobsData?.items.length ?? 0})
          </h2>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void loadAll({ silent: true })}
          >
            Refresh
          </button>
        </div>

        {loading && !jobsData ? (
          <p className="muted-note">Loading generation jobs...</p>
        ) : !jobsData || jobsData.items.length === 0 ? (
          <p className="muted-note">No test case generation jobs recorded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table" data-testid="testcase-gen-jobs-table">
              <thead>
                <tr>
                  <th>Job</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th>Cases</th>
                  <th>Repairs</th>
                  <th>Error / Bundle</th>
                  <th>Created</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {jobsData.items.map((job) => {
                  const isSelected = selectedJob?.job_uuid === job.job_uuid;
                  const isActive = isActiveTestcaseGenStatus(job.status);
                  return (
                    <tr
                      key={job.job_uuid}
                      data-testid={`testcase-gen-job-row-${job.job_uuid}`}
                      style={isSelected ? { background: "var(--surface-hover, rgba(0,0,0,0.03))" } : undefined}
                    >
                      <td className="mono">{job.job_uuid.slice(0, 8)}</td>
                      <td>
                        <span className="badge">{job.mode}</span>
                      </td>
                      <td>
                        <span
                          className={testcaseGenStatusBadgeClass(job.status)}
                          data-testid={`job-status-${job.job_uuid}`}
                        >
                          {testcaseGenStatusLabel(job.status)}
                        </span>
                      </td>
                      <td>{job.target_case_count}</td>
                      <td>{job.repair_attempts}</td>
                      <td className="mono">
                        {job.result_bundle_id
                          ? `Bundle #${job.result_bundle_id}`
                          : job.error_code ?? "—"}
                      </td>
                      <td className="muted-note">
                        {new Date(job.created_at).toLocaleString()}
                      </td>
                      <td>
                        <div className="row-actions">
                          <button
                            type="button"
                            className={`btn btn-sm ${isSelected ? "btn-primary" : ""}`}
                            data-testid={`inspect-job-${job.job_uuid}`}
                            onClick={() => setSelectedJobUuid(job.job_uuid)}
                          >
                            Inspect
                          </button>
                          {isActive ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={cancellingUuid === job.job_uuid}
                              data-testid={`cancel-job-${job.job_uuid}`}
                              onClick={() => void handleCancelJob(job.job_uuid)}
                            >
                              {cancellingUuid === job.job_uuid ? "Cancelling..." : "Cancel"}
                            </button>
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
            style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid var(--border)" }}
            data-testid="testcase-gen-job-detail"
          >
            <div className="card-header-row">
              <div>
                <h3 className="section-heading" style={{ fontSize: 15, margin: 0 }}>
                  Job Details · <span className="mono">{selectedJob.job_uuid}</span>
                </h3>
                <p className="muted-note" style={{ marginTop: 4 }}>
                  Mode: <span className="mono">{selectedJob.mode}</span> · Repairs:{" "}
                  <span className="mono">{selectedJob.repair_attempts}</span>
                  {selectedJob.judge_batch_job_id ? (
                    <>
                      {" "}
                      · Last batch_run: <span className="mono">{selectedJob.judge_batch_job_id}</span>
                    </>
                  ) : null}
                  {selectedJob.staging_rel_path ? (
                    <>
                      {" "}
                      · Staging: <span className="mono">/data/staging/{selectedJob.staging_rel_path}</span>
                    </>
                  ) : null}
                </p>
              </div>
              <div className="row-actions">
                <span
                  className={testcaseGenStatusBadgeClass(selectedJob.status)}
                  data-testid="selected-job-status-badge"
                >
                  {selectedJob.status}
                </span>
                {selectedJob.generator_code || selectedJob.solution_code ? (
                  <button
                    type="button"
                    className="btn btn-sm"
                    data-testid="takeover-manual-gen-btn"
                    onClick={() => handleLoadDraftIntoManual(selectedJob)}
                  >
                    Edit Draft in Manual Generator
                  </button>
                ) : null}
              </div>
            </div>

            {selectedJob.error_code || selectedJob.error_message ? (
              <div
                className={`alert ${
                  selectedJob.status === "halted_spj_required" ? "alert-warning" : "alert-danger"
                }`}
                style={{ marginBottom: 12 }}
                data-testid="selected-job-error-box"
              >
                <strong>{selectedJob.error_code ?? "ERROR"}:</strong>{" "}
                {selectedJob.error_message ?? "Generation did not complete."}
              </div>
            ) : null}

            {selectedJob.solution_code ? (
              <div className="field" style={{ marginBottom: 12 }}>
                <label>
                  Retained Reference Solution (
                  <span className="mono">{selectedJob.solution_lang ?? "unknown"}</span>)
                </label>
                <pre
                  className="code-preview mono"
                  style={{
                    maxHeight: 260,
                    overflow: "auto",
                    padding: 12,
                    borderRadius: 8,
                    border: "1px solid var(--border)",
                    margin: 0,
                  }}
                  data-testid="retained-solution-code"
                >
                  {selectedJob.solution_code}
                </pre>
              </div>
            ) : null}

            {selectedJob.generator_code ? (
              <div className="field" style={{ marginBottom: 12 }}>
                <label>
                  Retained Input Generator (
                  <span className="mono">{selectedJob.generator_lang ?? "unknown"}</span>)
                </label>
                <pre
                  className="code-preview mono"
                  style={{
                    maxHeight: 240,
                    overflow: "auto",
                    padding: 12,
                    borderRadius: 8,
                    border: "1px solid var(--border)",
                    margin: 0,
                  }}
                  data-testid="retained-generator-code"
                >
                  {selectedJob.generator_code}
                </pre>
              </div>
            ) : null}

            {selectedJob.brute_force_code ? (
              <div className="field" style={{ marginBottom: 12 }}>
                <label>
                  Retained Brute-Force Solution (
                  <span className="mono">{selectedJob.brute_force_lang ?? "unknown"}</span>)
                </label>
                <pre
                  className="code-preview mono"
                  style={{
                    maxHeight: 220,
                    overflow: "auto",
                    padding: 12,
                    borderRadius: 8,
                    border: "1px solid var(--border)",
                    margin: 0,
                  }}
                  data-testid="retained-brute-force-code"
                >
                  {selectedJob.brute_force_code}
                </pre>
              </div>
            ) : null}

            <div className="field">
              <label>Diagnostic Log</label>
              <pre
                className="code-preview mono"
                style={{
                  maxHeight: 260,
                  overflow: "auto",
                  padding: 12,
                  borderRadius: 8,
                  border: "1px solid var(--border)",
                  margin: 0,
                  whiteSpace: "pre-wrap",
                }}
                data-testid="testcase-gen-diagnostic-log"
              >
                {selectedJob.diagnostic_log || "No diagnostic entries recorded yet."}
              </pre>
            </div>
          </div>
        ) : null}
      </section>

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
          setFeedback(
            `Submitted promotion request #${req.id} for ${req.problem_code} to Platform Admin.`,
          );
        }}
      />
    </div>
  );
}
