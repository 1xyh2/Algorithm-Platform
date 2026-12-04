"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  enterContest,
  fetchStudentContestDetail,
  fetchStudentContestSubmissions,
  registerStudentContest,
} from "@/lib/contest-api";
import {
  CONTEST_STATUS_META,
  ENROLLMENT_MODE_META,
  SCORING_MODE_META,
  canStudentViewContestStandings,
  formatContestCountdown,
  formatContestTimestamp,
  isUpsolvingActive,
  parseUtcIsoMs,
  type ContestSubmissionItem,
  type StudentContestDetail,
} from "@/lib/contest-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
} from "@/lib/submission-api";
import "./assignments.css";
import "./contests.css";
import "./workspace.css";

interface StudentContestDetailViewProps {
  contestId: number;
}

export function StudentContestDetailView({ contestId }: StudentContestDetailViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [contest, setContest] = useState<StudentContestDetail | null>(null);
  const [submissions, setSubmissions] = useState<ContestSubmissionItem[]>([]);
  const [activeTab, setActiveTab] = useState<"problems" | "submissions">("problems");
  const [accessCode, setAccessCode] = useState("");
  const [registering, setRegistering] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [selectedSub, setSelectedSub] = useState<SubmissionDetail | null>(null);
  const [loadingSub, setLoadingSub] = useState(false);
  const [subError, setSubError] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadContest = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const detail = await fetchStudentContestDetail(contestId, targetOrgId, controller.signal);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      setContest(detail);
      const srv = parseUtcIsoMs(detail.server_time_utc);
      if (!Number.isNaN(srv)) {
        setClockOffsetMs(srv - Date.now());
        setNowMs(srv);
      }
      if (detail.is_enrolled) {
        if (
          user.role === "student" &&
          detail.is_exam_mode &&
          detail.effective_status === "running"
        ) {
          await enterContest(contestId, targetOrgId).catch(() => undefined);
          if (controller.signal.aborted || reqId !== reqRef.current) {
            return;
          }
        }
        const subResp = await fetchStudentContestSubmissions(
          contestId,
          { page: 1, pageSize: 50 },
          targetOrgId,
          controller.signal,
        );
        if (!controller.signal.aborted && reqId === reqRef.current) {
          setSubmissions(subResp.items);
        }
      } else {
        setSubmissions([]);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError && err.status === 404
          ? "Contest not found or you are not enrolled."
          : err instanceof Error
            ? err.message
            : "Failed to load contest",
      );
      setLoading(false);
    }
  }, [contestId, targetOrgId, user.role]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg) {
      return;
    }
    void loadContest();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, loadContest]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const handleRegister = async (event: FormEvent) => {
    event.preventDefault();
    setRegistering(true);
    setError(null);
    setFeedback(null);
    try {
      const updated = await registerStudentContest(
        contestId,
        accessCode.trim() || null,
        targetOrgId,
      );
      setContest(updated);
      setFeedback("Registration confirmed.");
      setAccessCode("");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Registration failed");
    } finally {
      setRegistering(false);
    }
  };

  const handleOpenSubmission = async (submissionId: number) => {
    setLoadingSub(true);
    setSubError(null);
    setSelectedSub(null);
    try {
      const detail = await fetchSubmissionDetail(submissionId, targetOrgId);
      setSelectedSub(detail);
    } catch (err: unknown) {
      setSubError(err instanceof ApiClientError ? err.message : "Failed to load submission");
    } finally {
      setLoadingSub(false);
    }
  };

  if (loading) {
    return (
      <div className="app-main" data-testid="student-contest-detail-view">
        <div className="card">
          <p className="muted-note">Loading contest...</p>
        </div>
      </div>
    );
  }

  if (!contest) {
    return (
      <div className="app-main" data-testid="student-contest-detail-view">
        <div className="card error-card">
          <h1 className="page-title">Contest Unavailable</h1>
          <p className="muted-note">{error ?? "Contest not found."}</p>
          <Link href="/contests" className="btn btn-primary btn-sm">
            Back to Contests
          </Link>
        </div>
      </div>
    );
  }

  const statusMeta = CONTEST_STATUS_META[contest.effective_status];
  const modeMeta = SCORING_MODE_META[contest.scoring_mode];
  const enrollMeta = ENROLLMENT_MODE_META[contest.enrollment_mode];
  const upsolvingOpen = isUpsolvingActive(contest.effective_status, contest.upsolving_enabled);
  const canViewStandings = canStudentViewContestStandings(contest, user.role);
  const countdownText =
    contest.effective_status === "scheduled"
      ? `Starts in ${formatContestCountdown(contest.start_at, nowMs)}`
      : contest.effective_status === "running"
        ? `Ends in ${formatContestCountdown(contest.end_at, nowMs)}`
        : contest.effective_status === "finalized"
          ? "Contest Finalized"
          : "Contest Ended";

  return (
    <div className="app-main" data-testid="student-contest-detail-view">
      <div className="asgn-header-row" style={{ marginBottom: 14 }}>
        <div>
          <Link href="/contests" className="text-link">
            ← Back to Contests
          </Link>
          <h1 className="page-title" style={{ marginTop: 6 }}>
            {contest.title}
          </h1>
          <div className="contest-badge-row" style={{ marginTop: 6 }}>
            <span
              className={`contest-status-badge ${statusMeta.badgeClass}`}
              data-testid="student-contest-status-badge"
            >
              {statusMeta.label}
            </span>
            <span className="contest-mode-pill" data-testid="student-contest-scoring-mode">
              {modeMeta.label}
            </span>
            <span className="contest-mode-pill">{enrollMeta.label}</span>
            {contest.is_exam_mode ? <span className="contest-exam-pill">Exam Mode</span> : null}
            {upsolvingOpen ? (
              <span className="contest-upsolving-pill" data-testid="contest-upsolving-badge">
                Upsolving Open
              </span>
            ) : null}
          </div>
        </div>
        <div className="row-actions">
          <span className="contest-countdown-chip" data-testid="student-contest-countdown">
            {countdownText}
          </span>
          {canViewStandings ? (
            <Link
              href={`/contests/${contest.id}/standings`}
              className="btn btn-primary btn-sm"
              data-testid="student-open-standings-btn"
            >
              Standings
            </Link>
          ) : null}
          <button type="button" className="btn btn-sm" onClick={() => void loadContest()}>
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div className="alert alert-success" role="status">
          {feedback}
        </div>
      ) : null}

      <div className="card" style={{ marginBottom: 16 }}>
        <p style={{ margin: "0 0 8px" }}>{modeMeta.summary}</p>
        {contest.description ? <p className="muted-note">{contest.description}</p> : null}
        <p className="muted-note mono" style={{ margin: 0 }}>
          Window: {formatContestTimestamp(contest.start_at, tz)} →{" "}
          {formatContestTimestamp(contest.end_at, tz)}
          {contest.freeze_minutes_before_end > 0
            ? ` · Freeze ${contest.freeze_minutes_before_end}m before end`
            : ""}
        </p>
      </div>

      {contest.is_exam_mode && contest.effective_status === "running" ? (
        <div className="contest-exam-banner" data-testid="student-exam-mode-banner">
          <div>
            <strong>Exam Mode Active:</strong>{" "}
            {contest.lock_workspace_tree
              ? "External Coding Workspace is locked while this exam is running. "
              : ""}
            {contest.single_device_lock
              ? "Single-device session handover is enforced (signing in on another device kicks out earlier sessions and alerts proctors). "
              : ""}
            Standings remain hidden during the exam.
          </div>
        </div>
      ) : null}

      {upsolvingOpen ? (
        <div className="contest-upsolving-banner" data-testid="student-contest-upsolving-banner">
          <strong>Upsolving Enabled:</strong> This contest has ended. Submissions now run in
          Upsolving mode and update your personal practice progress without changing finalized
          contest standings.
        </div>
      ) : null}

      {contest.announcements.length > 0 ? (
        <section className="card" style={{ marginBottom: 16 }} data-testid="contest-announcements">
          <h2 className="section-heading">Announcements</h2>
          {contest.announcements.map((ann) => (
            <div key={ann.id} className="contest-announcement-card">
              <div style={{ fontWeight: 600, fontSize: 13 }}>
                {ann.author_name} ·{" "}
                <span className="muted-note mono">
                  {formatContestTimestamp(ann.created_at, tz)}
                </span>
              </div>
              <div style={{ marginTop: 4, whiteSpace: "pre-wrap" }}>{ann.content}</div>
            </div>
          ))}
        </section>
      ) : null}

      {!contest.is_enrolled ? (
        <section className="card" data-testid="contest-register-card">
          <h2 className="section-heading">Register to Participate</h2>
          <p className="muted-note">
            Self-registration is required before viewing problems or submitting solutions.
          </p>
          <form onSubmit={(event) => void handleRegister(event)} className="row-actions">
            {contest.requires_access_code ? (
              <input
                type="text"
                className="input"
                placeholder="Enter contest access code"
                value={accessCode}
                onChange={(event) => setAccessCode(event.target.value)}
                data-testid="contest-access-code-input"
                required
              />
            ) : null}
            <button
              type="submit"
              className="btn btn-primary"
              disabled={registering}
              data-testid="contest-register-btn"
            >
              {registering ? "Registering..." : "Register Now"}
            </button>
          </form>
        </section>
      ) : (
        <>
          <div className="contest-tabs-bar" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "problems"}
              className={`btn btn-sm ${activeTab === "problems" ? "btn-primary" : ""}`}
              data-testid="student-contest-tab-problems"
              onClick={() => setActiveTab("problems")}
            >
              Problems ({contest.problem_count})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "submissions"}
              className={`btn btn-sm ${activeTab === "submissions" ? "btn-primary" : ""}`}
              data-testid="student-contest-tab-submissions"
              onClick={() => setActiveTab("submissions")}
            >
              My Submissions ({submissions.length})
            </button>
          </div>

          {activeTab === "problems" ? (
            contest.effective_status === "scheduled" ? (
              <div className="card" data-testid="contest-locked-before-start">
                <h2 className="section-heading">Problems Locked Until Start</h2>
                <p className="muted-note">
                  This contest contains {contest.problem_count} problem(s). Statements unlock
                  automatically at {formatContestTimestamp(contest.start_at, tz)}.
                </p>
              </div>
            ) : (
              <section className="card" data-testid="student-contest-problems-table">
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Label</th>
                        <th>Title</th>
                        <th>Max Score</th>
                        <th>My Status</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {contest.problems.map((prob) => (
                        <tr key={prob.label} data-testid={`contest-problem-row-${prob.label}`}>
                          <td className="mono" style={{ fontWeight: 700 }}>
                            {prob.label}
                          </td>
                          <td>{prob.title}</td>
                          <td className="mono">{prob.max_score}</td>
                          <td className="mono">
                            {prob.blind_masked ? (
                              prob.my_attempts > 0 ? (
                                `Submitted (${prob.my_attempts}) · Blind`
                              ) : (
                                "Not submitted"
                              )
                            ) : prob.my_solved ? (
                              <span className="ws-verdict-pill ac">
                                Solved ({prob.my_score})
                              </span>
                            ) : prob.my_attempts > 0 ? (
                              <span>
                                {prob.my_last_verdict ?? "Attempted"} ({prob.my_score ?? 0})
                              </span>
                            ) : (
                              <span className="muted-note">Unattempted</span>
                            )}
                          </td>
                          <td>
                            <Link
                              href={`/contests/${contest.id}/problems/${prob.label}`}
                              className="btn btn-primary btn-sm"
                              data-testid={`open-contest-problem-${prob.label}`}
                            >
                              {upsolvingOpen ? "Upsolve" : "Solve"}
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )
          ) : (
            <section className="card" data-testid="student-contest-submissions-panel">
              {submissions.length === 0 ? (
                <p className="muted-note">No contest submissions yet.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>ID</th>
                        <th>Problem</th>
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
                          onClick={() => void handleOpenSubmission(sub.id)}
                          data-testid={`contest-submission-row-${sub.id}`}
                        >
                          <td className="mono">
                            #{sub.id}{" "}
                            {sub.context_type === "upsolving" ? (
                              <span className="contest-upsolving-pill">Upsolve</span>
                            ) : null}
                          </td>
                          <td className="mono">{sub.label ?? sub.problem_code ?? "-"}</td>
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
        </>
      )}

      <SubmissionDetailDrawer
        submission={selectedSub}
        loading={loadingSub}
        error={subError}
        onClose={() => {
          setSelectedSub(null);
          setLoadingSub(false);
          setSubError(null);
        }}
      />
    </div>
  );
}
