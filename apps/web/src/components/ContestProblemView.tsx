"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CustomRunDrawer, type CustomRunPhase } from "@/components/CustomRunDrawer";
import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { SubmissionStatusPanel, type SubmissionPhase } from "@/components/SubmissionStatusPanel";
import { ApiClientError, isAbortError } from "@/lib/api-client";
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
  formatContestCountdown,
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
  verdictToneClass,
  type SubmissionDetail,
  type SubmissionProgressPayload,
} from "@/lib/submission-api";
import {
  WORKSPACE_LANGUAGES,
  normalizeWorkspaceLanguage,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";
import "./contests.css";
import "./workspace.css";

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
      const firstSample = probDetail.problem.statements.find((s) => s.samples.length > 0)?.samples[0];
      if (firstSample && !customRunStdin) {
        setCustomRunStdin(firstSample.input);
        setCustomRunExpected(firstSample.output);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load contest problem");
      setLoading(false);
    }
  }, [contestId, customRunStdin, isSuperAdmin, loadingOrgs, normalizedLabel, switchingOrg, targetOrgId, user.role]);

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
        message: err instanceof ApiClientError ? err.message : "Custom run failed",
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
        message: err instanceof ApiClientError ? err.message : "Submission failed",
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
      setSubDetailError(err instanceof ApiClientError ? err.message : "Failed to load submission");
    } finally {
      setLoadingSubDetail(false);
    }
  };

  if (loading) {
    return (
      <div className="app-main" data-testid="contest-problem-view">
        <div className="card">
          <p className="muted-note">Loading contest problem...</p>
        </div>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="app-main" data-testid="contest-problem-view">
        <div className="card error-card">
          <h1 className="page-title">Contest Problem Unavailable</h1>
          <p className="muted-note">{error ?? "Problem not available."}</p>
          <Link href={`/contests/${contestId}`} className="btn btn-primary btn-sm">
            Back to Contest
          </Link>
        </div>
      </div>
    );
  }

  const modeMeta = SCORING_MODE_META[detail.scoring_mode];
  const isUpsolvingMode = isUpsolvingActive(detail.effective_status, detail.upsolving_enabled);
  const canSubmit = detail.effective_status === "running" || isUpsolvingMode;
  const isSubmitting = subPhase.kind === "submitting" || subPhase.kind === "waiting";
  const isRunningCustom = customRunPhase.kind === "submitting" || customRunPhase.kind === "waiting";
  const canViewStandings = canStudentViewContestStandings(detail, user.role);

  return (
    <div className="problem-split-shell" data-testid="contest-problem-view">
      <section className="problem-split-left" aria-label="Contest problem statement">
        <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          <div className="row-actions">
            <Link href={`/contests/${contestId}`} className="btn btn-sm">
              ← {detail.contest_title}
            </Link>
            {canViewStandings ? (
              <Link href={`/contests/${contestId}/standings`} className="btn btn-sm">
                Standings
              </Link>
            ) : null}
            <span className="contest-mode-pill">{modeMeta.shortLabel}</span>
            <span className="contest-mode-pill mono">Max {detail.max_score} pts</span>
            {detail.is_exam_mode ? <span className="contest-exam-pill">Exam Mode</span> : null}
            {isUpsolvingMode ? (
              <span className="contest-upsolving-pill" data-testid="contest-problem-upsolving-pill">
                Upsolving
              </span>
            ) : null}
          </div>
          <span className="contest-countdown-chip" data-testid="contest-problem-countdown">
            {detail.effective_status === "running"
              ? `Ends in ${formatContestCountdown(detail.end_at, nowMs)}`
              : isUpsolvingMode
                ? "Upsolving Open"
                : "Ended"}
          </span>
        </div>

        <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 12 }}>
          <div className="contest-problem-nav-pills">
            {detail.problem_nav.map((item) => (
              <Link
                key={item.label}
                href={`/contests/${contestId}/problems/${item.label}`}
                className={`btn btn-sm ${item.label === detail.label ? "btn-primary" : ""}`}
                data-testid={`contest-nav-problem-${item.label}`}
              >
                {item.label}
              </Link>
            ))}
          </div>
          <div className="problem-left-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "statement"}
              className={`btn btn-sm ${leftTab === "statement" ? "btn-primary" : ""}`}
              onClick={() => setLeftTab("statement")}
            >
              Statement
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "submissions"}
              className={`btn btn-sm ${leftTab === "submissions" ? "btn-primary" : ""}`}
              onClick={() => setLeftTab("submissions")}
              data-testid="contest-problem-submissions-tab"
            >
              Submissions ({submissions.length})
            </button>
          </div>
        </div>

        {detail.is_exam_mode && detail.effective_status === "running" ? (
          <div className="contest-exam-banner" data-testid="contest-problem-exam-banner">
            <div>
              <strong>Exam Mode Active:</strong>{" "}
              {detail.lock_workspace_tree
                ? "External Coding Workspace is locked while this exam runs; in-contest editing, Custom Run, and submissions remain available here."
                : "Submissions are audited for proctoring review."}
              {detail.single_device_lock ? " Single-device lock is active." : ""}
            </div>
          </div>
        ) : null}

        {detail.oi_blind_active ? (
          <div className="contest-warning-box" data-testid="contest-oi-blind-banner">
            <strong>OI Blind Mode:</strong> Verdicts and scores stay hidden until contest end. Only
            your <strong>last submission</strong> counts toward scoring.
          </div>
        ) : null}

        {isUpsolvingMode ? (
          <div className="contest-upsolving-banner" data-testid="contest-upsolving-banner">
            <strong>Upsolving Mode:</strong> Submissions update your personal practice progress
            without modifying finalized contest standings.
          </div>
        ) : null}

        {leftTab === "statement" ? (
          <ProblemStatementPanel problem={detail.problem} />
        ) : (
          <section className="card" data-testid="contest-problem-submissions-list">
            {submissions.length === 0 ? (
              <p className="muted-note">No submissions yet for problem {detail.label}.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Verdict</th>
                      <th>Score</th>
                      <th>Language</th>
                      <th>Time / Memory</th>
                      <th>Submitted</th>
                    </tr>
                  </thead>
                  <tbody>
                    {submissions.map((sub) => (
                      <tr
                        key={sub.id}
                        style={{ cursor: "pointer" }}
                        onClick={() => void handleInspectSubmission(sub.id)}
                      >
                        <td className="mono">
                          #{sub.id}{" "}
                          {sub.context_type === "upsolving" ? (
                            <span className="contest-upsolving-pill">Upsolve</span>
                          ) : null}
                        </td>
                        <td>
                          {sub.blind_masked ? (
                            <span className="ws-verdict-pill pending">OI Blind</span>
                          ) : (
                            <span
                              className={`ws-verdict-pill ${verdictToneClass(sub.verdict ?? sub.status)}`}
                            >
                              {sub.verdict ?? sub.status}
                            </span>
                          )}
                        </td>
                        <td className="mono">
                          {sub.blind_masked
                            ? "Hidden"
                            : sub.raw_score !== null && sub.max_score !== null
                              ? `${sub.raw_score}/${sub.max_score}`
                              : `${sub.passed_cases ?? 0}/${sub.total_cases}`}
                        </td>
                        <td className="mono">{sub.language}</td>
                        <td className="mono">
                          {sub.blind_masked
                            ? "Hidden"
                            : `${sub.time_ms !== null ? `${sub.time_ms} ms` : "-"} / ${formatSubmissionMemoryKb(sub.memory_kb)}`}
                        </td>
                        <td className="muted-note mono">
                          {formatContestTimestamp(sub.created_at, tz)}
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

      <section className="problem-split-right" aria-label="Contest coding editor">
        <div className="contest-editor-shell">
          <div className="ws-editor-toolbar">
            <div className="ws-editor-toolbar-group">
              <span className="ws-file-crumb mono">
                Contest #{detail.contest_id} / {detail.label}
              </span>
              <select
                aria-label="Language"
                className="ws-select"
                value={language}
                onChange={(event) => setLanguage(event.target.value as WorkspaceLanguage)}
                data-testid="contest-language-select"
              >
                {LANGUAGE_ORDER.map((lang) => (
                  <option key={lang} value={lang}>
                    {WORKSPACE_LANGUAGES[lang].label}
                  </option>
                ))}
              </select>
            </div>
            <div className="ws-editor-toolbar-group">
              <button
                type="button"
                className="ws-btn"
                onClick={() => void handleRunCustom()}
                disabled={isRunningCustom}
                data-testid="contest-custom-run-btn"
              >
                {isRunningCustom ? "Running..." : "Custom Run"}
              </button>
              <button
                type="button"
                className="ws-btn ws-btn-primary"
                onClick={handleSubmitClick}
                disabled={!canSubmit || isSubmitting}
                data-testid="contest-submit-btn"
                data-upsolving={isUpsolvingMode ? "true" : "false"}
              >
                {isSubmitting
                  ? "Judging..."
                  : isUpsolvingMode
                    ? "Submit Upsolve"
                    : "Submit"}
              </button>
            </div>
          </div>

          {oiConfirmOpen ? (
            <div className="contest-oi-confirm-box" role="alertdialog" data-testid="oi-blind-confirm-box">
              <div>
                <strong>Confirm OI Blind Submission:</strong> Results will stay hidden until the
                contest ends, and <strong>only your last submission counts</strong> toward your score
                (overwriting earlier submissions for problem {detail.label}).
              </div>
              <div className="row-actions">
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => void executeContestSubmit()}
                  data-testid="oi-confirm-submit-btn"
                >
                  Confirm &amp; Submit
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setOiConfirmOpen(false)}
                  data-testid="oi-cancel-submit-btn"
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : null}

          <div className="contest-editor-body">
            <MonacoCodeEditor
              value={sourceCode}
              language={language}
              modelPath={`contest-${contestId}-${detail.label}${WORKSPACE_LANGUAGES[language].extension}`}
              onChange={handleCodeChange}
              policyHooks={editorPolicyHooks}
            />
          </div>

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
        </div>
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
