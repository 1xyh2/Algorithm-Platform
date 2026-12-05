"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  fetchDashboardHome,
  submitDailyCheckin,
  submitStudentAttendanceCheckin,
} from "@/lib/attendance-api";
import {
  attendanceStatusBadgeClass,
  formatUtcTimestamp,
  type DashboardHomeResponse,
} from "@/lib/attendance-types";
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import {
  SCORING_MODE_META,
  formatContestCountdown,
  parseUtcIsoMs,
  type ContestScoringMode,
} from "@/lib/contest-domain";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { computeProgressBarPercent } from "@/lib/profile-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
} from "@/lib/submission-api";
import { ROLE_LABELS, hasRoleAtLeast } from "@/lib/types";
import "./attendance-home.css";
import "./profile.css";
import "./workspace.css";

interface LoadedDashboardState {
  scopeKey: string;
  data: DashboardHomeResponse;
}

export function DashboardHomeView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedDashboardState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [checkingInDaily, setCheckingInDaily] = useState(false);
  const [dailyError, setDailyError] = useState<string | null>(null);

  const [codeInputs, setCodeInputs] = useState<Record<number, string>>({});
  const [submittingSessionId, setSubmittingSessionId] = useState<number | null>(null);
  const [sessionFeedback, setSessionFeedback] = useState<
    Record<number, { type: "success" | "danger"; message: string }>
  >({});

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerLoading, setDrawerLoading] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const [drawerDetail, setDrawerDetail] = useState<SubmissionDetail | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [tickMs, setTickMs] = useState(() => Date.now());

  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const dailyReqRef = useRef(0);
  const checkinReqRef = useRef(0);
  const dashboardControllerRef = useRef<AbortController | null>(null);
  const dailyControllerRef = useRef<AbortController | null>(null);
  const checkinControllerRef = useRef<AbortController | null>(null);
  const drawerControllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.id}:${user.org_id ?? "none"}`;

  const abortAllRequests = useCallback(() => {
    dashboardControllerRef.current?.abort();
    dashboardControllerRef.current = null;
    dailyControllerRef.current?.abort();
    dailyControllerRef.current = null;
    checkinControllerRef.current?.abort();
    checkinControllerRef.current = null;
    drawerControllerRef.current?.abort();
    drawerControllerRef.current = null;
  }, []);

  const loadDashboard = useCallback(
    async (silent = false) => {
      dashboardControllerRef.current?.abort();
      dashboardControllerRef.current = null;
      const epoch = scopeEpochRef.current;
      const requestId = ++requestIdRef.current;
      if (waitingForInitialOrg || switchingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(true);
        return;
      }
      const controller = new AbortController();
      dashboardControllerRef.current = controller;
      if (!silent) {
        setLoaded((prev) => (prev && prev.scopeKey === scopeKey ? prev : null));
        setLoading(true);
      }
      try {
        const res = await fetchDashboardHome(targetOrgId, controller.signal);
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, data: res });
        setError(null);
        const srvMs = parseUtcIsoMs(res.server_time_utc);
        if (!Number.isNaN(srvMs)) {
          setClockOffsetMs(srvMs - Date.now());
          setTickMs(Date.now());
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(err instanceof ApiClientError ? err.message : "Failed to load dashboard");
      } finally {
        if (
          !controller.signal.aborted &&
          requestId === requestIdRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoading(false);
        }
        if (dashboardControllerRef.current === controller) {
          dashboardControllerRef.current = null;
        }
      }
    },
    [waitingForInitialOrg, switchingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    dailyReqRef.current += 1;
    checkinReqRef.current += 1;
    abortAllRequests();
    setCheckingInDaily(false);
    setSubmittingSessionId(null);
    setCodeInputs({});
    setDailyError(null);
    setSessionFeedback({});
    void loadDashboard(false);
    return () => {
      scopeEpochRef.current += 1;
      abortAllRequests();
    };
  }, [loadDashboard, abortAllRequests]);

  const handleDailyCheckin = async () => {
    dailyControllerRef.current?.abort();
    const controller = new AbortController();
    dailyControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const reqId = ++dailyReqRef.current;
    const expectedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setCheckingInDaily(true);
    setDailyError(null);
    try {
      const result = await submitDailyCheckin(scopedOrgId, controller.signal);
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== dailyReqRef.current
      ) {
        return;
      }
      setLoaded((prev) =>
        prev && prev.scopeKey === expectedScopeKey
          ? {
              scopeKey: prev.scopeKey,
              data: {
                ...prev.data,
                daily_checkin: {
                  checked_in: result.checked_in,
                  checkin_date: result.checkin_date,
                  timezone: result.timezone,
                  streak: result.streak,
                  total_checkins: result.total_checkins,
                  checked_in_at: result.checked_in_at,
                  fortune: result.fortune,
                },
              },
            }
          : prev,
      );
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== dailyReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setDailyError(err instanceof ApiClientError ? err.message : "Daily check-in failed");
    } finally {
      if (epoch === scopeEpochRef.current && reqId === dailyReqRef.current) {
        setCheckingInDaily(false);
      }
      if (dailyControllerRef.current === controller) {
        dailyControllerRef.current = null;
      }
    }
  };

  const handleAttendanceSubmit = async (sessionId: number, event: FormEvent) => {
    event.preventDefault();
    const code = (codeInputs[sessionId] || "").trim();
    if (!code) {
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: { type: "danger", message: "Enter the check-in code provided by your teacher." },
      }));
      return;
    }

    checkinControllerRef.current?.abort();
    const controller = new AbortController();
    checkinControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const reqId = ++checkinReqRef.current;
    const scopedOrgId = targetOrgId;
    setSubmittingSessionId(sessionId);
    setSessionFeedback((prev) => {
      const next = { ...prev };
      delete next[sessionId];
      return next;
    });
    try {
      const res = await submitStudentAttendanceCheckin(
        sessionId,
        code,
        scopedOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== checkinReqRef.current
      ) {
        return;
      }
      setCodeInputs((prev) => ({ ...prev, [sessionId]: "" }));
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: {
          type: "success",
          message: res.already_checked_in
            ? `Already recorded as ${res.status}.`
            : `Checked in successfully (${res.status}).`,
        },
      }));
      await loadDashboard(true);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== checkinReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: {
          type: "danger",
          message: err instanceof ApiClientError ? err.message : "Attendance check-in failed",
        },
      }));
    } finally {
      if (epoch === scopeEpochRef.current && reqId === checkinReqRef.current) {
        setSubmittingSessionId(null);
      }
      if (checkinControllerRef.current === controller) {
        checkinControllerRef.current = null;
      }
    }
  };

  const handleOpenSubmissionDetail = async (submissionId: number) => {
    drawerControllerRef.current?.abort();
    const controller = new AbortController();
    drawerControllerRef.current = controller;
    setDrawerOpen(true);
    setDrawerLoading(true);
    setDrawerError(null);
    setDrawerDetail(null);
    try {
      const detail = await fetchSubmissionDetail(submissionId, targetOrgId, controller.signal);
      if (controller.signal.aborted) {
        return;
      }
      setDrawerDetail(detail);
    } catch (err: unknown) {
      if (controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setDrawerError(err instanceof ApiClientError ? err.message : "Failed to load submission");
    } finally {
      if (!controller.signal.aborted) {
        setDrawerLoading(false);
      }
    }
  };

  useEffect(() => {
    const timer = window.setInterval(() => setTickMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const data =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;
  const daily = data?.daily_checkin ?? null;
  const activeSessions = data?.active_attendance_sessions ?? [];
  const recentProblems = data?.recent_problems ?? [];
  const upcomingAssignments = data?.upcoming_assignments ?? [];
  const upcomingContests = data?.upcoming_contests ?? [];
  const nowServerMs = tickMs + clockOffsetMs;
  const practiceSummary = data?.practice_summary ?? {
    distinct_ac_count: 0,
    attempted_count: 0,
    total_submissions: 0,
    difficulty_breakdown: { easy: 0, medium: 0, hard: 0 },
  };
  const recentSubmissions = data?.recent_submissions ?? [];
  const tz = daily?.timezone ?? actingOrg?.timezone ?? "Asia/Shanghai";

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Welcome, {user.display_name}</h1>
          <p className="page-subtitle">
            Signed in as <span className="mono">{user.username}</span> ({ROLE_LABELS[user.role]})
            {user.org_name ? ` in ${user.org_name}` : " with platform scope"}.
          </p>
        </div>
        <div className="row-actions">
          <Link href="/problems" className="btn btn-primary btn-sm">
            Browse Problems
          </Link>
          <Link href="/workspace" className="btn btn-sm">
            Open Coding Workspace
          </Link>
          <Link
            href={`/profile/${encodeURIComponent(user.username)}`}
            className="btn btn-sm"
            data-testid="dashboard-my-profile-link"
          >
            My Profile
          </Link>
          {hasRoleAtLeast(user.role, "teacher") ? (
            <Link href="/teach" className="btn btn-sm">
              Teaching
            </Link>
          ) : null}
          {hasRoleAtLeast(user.role, "org_admin") ? (
            <Link href="/org" className="btn btn-sm">
              Org Admin
            </Link>
          ) : null}
          {user.role === "super_admin" ? (
            <Link href="/admin" className="btn btn-sm">
              Platform Admin
            </Link>
          ) : null}
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      {data && (!isSuperAdmin || actingOrgId !== null) && <HomeActivityCards key={scopeKey} />}

      {loading && !data ? (
        <section className="card" data-testid="dashboard-loading">
          Loading your dashboard...
        </section>
      ) : (
        <>
          {user.role === "student" ? (
            <section className="card" data-testid="dashboard-active-attendance">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Active Class Attendance Sessions
                  </h2>
                  <p className="muted-note">
                    Enter your teacher&apos;s check-in code to record formal class attendance.
                  </p>
                </div>
                <span className="badge badge-accent">{activeSessions.length} open</span>
              </div>

              {activeSessions.length === 0 ? (
                <p className="muted-note">No active class attendance sessions right now.</p>
              ) : (
                <div className="section-stack" style={{ gap: 12 }}>
                  {activeSessions.map((sess) => {
                    const fb = sessionFeedback[sess.session_id];
                    const canSubmit = sess.my_status === "absent";
                    return (
                      <div
                        key={sess.session_id}
                        className={`session-card-item${canSubmit ? " active-highlight" : ""}`}
                        data-testid={`active-attendance-session-${sess.session_id}`}
                      >
                        <div className="card-header-row" style={{ marginBottom: 0 }}>
                          <div>
                            <strong>{sess.class_name}</strong>
                            {sess.title ? <span> · {sess.title}</span> : null}
                            <div className="muted-note">
                              Closes {formatUtcTimestamp(sess.closes_at, tz)}
                              {sess.late_until !== sess.closes_at
                                ? ` · Late until ${formatUtcTimestamp(sess.late_until, tz)}`
                                : ""}
                            </div>
                          </div>
                          <div className="row-actions">
                            {sess.is_late_window ? (
                              <span className="badge badge-warning">Late Window</span>
                            ) : (
                              <span className="badge badge-success">On-Time Window</span>
                            )}
                            <span
                              className={attendanceStatusBadgeClass(sess.my_status)}
                              data-testid={`active-attendance-status-${sess.session_id}`}
                            >
                              {sess.my_status}
                            </span>
                          </div>
                        </div>

                        {canSubmit ? (
                          <form
                            className="row-actions"
                            onSubmit={(e) => void handleAttendanceSubmit(sess.session_id, e)}
                          >
                            <input
                              type="text"
                              inputMode="numeric"
                              className="input mono"
                              style={{ maxWidth: 200 }}
                              placeholder="Enter 6-digit code"
                              aria-label={`Attendance code for ${sess.class_name}`}
                              data-testid={`attendance-code-input-${sess.session_id}`}
                              value={codeInputs[sess.session_id] ?? ""}
                              onChange={(e) =>
                                setCodeInputs((prev) => ({
                                  ...prev,
                                  [sess.session_id]: e.target.value,
                                }))
                              }
                            />
                            <button
                              type="submit"
                              className="btn btn-primary"
                              disabled={submittingSessionId === sess.session_id}
                              data-testid={`attendance-checkin-submit-${sess.session_id}`}
                            >
                              {submittingSessionId === sess.session_id
                                ? "Checking in..."
                                : "Check In"}
                            </button>
                          </form>
                        ) : (
                          <p className="muted-note">
                            Recorded as <strong>{sess.my_status}</strong>
                            {sess.checked_in_at
                              ? ` at ${formatUtcTimestamp(sess.checked_in_at, tz)}`
                              : ""}
                            .
                          </p>
                        )}

                        {fb ? (
                          <div
                            className={`alert ${fb.type === "success" ? "alert-success" : "alert-danger"}`}
                            role="status"
                          >
                            {fb.message}
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          ) : null}

          {isFeatureEnabled("assignmentsAndContests") ? (
            <div className="home-two-col">
              {user.role === "student" ? (
                <section className="card" data-testid="dashboard-upcoming-assignments">
                  <div className="card-header-row">
                    <div>
                      <h2 className="section-heading" style={{ marginBottom: 2 }}>
                        Upcoming &amp; Due Assignments
                      </h2>
                      <p className="muted-note">
                        Published assignments targeting your classes or account.
                      </p>
                    </div>
                    <Link href="/assignments" className="btn btn-sm">
                      All Assignments
                    </Link>
                  </div>

                  {upcomingAssignments.length === 0 ? (
                    <p className="muted-note">No active assignments assigned to you right now.</p>
                  ) : (
                    <div className="section-stack" style={{ gap: 10 }}>
                      {upcomingAssignments.map((asgn) => {
                        const completedTotal = asgn.completed_on_time + asgn.completed_late;
                        const pctWidth = computeProgressBarPercent(asgn.completion_rate);
                        return (
                          <div
                            key={asgn.assignment_id}
                            className="session-card-item"
                            data-testid={`dashboard-assignment-item-${asgn.assignment_id}`}
                          >
                            <div className="card-header-row" style={{ marginBottom: 0 }}>
                              <Link
                                href={`/assignments/${asgn.assignment_id}`}
                                className="text-link"
                                style={{ fontWeight: 700 }}
                              >
                                {asgn.title}
                              </Link>
                              <div className="pill-list">
                                <span
                                  className={`badge ${asgn.hard_deadline ? "badge-danger" : "badge-accent"}`}
                                >
                                  {asgn.hard_deadline ? "Hard Deadline" : "Soft Deadline"}
                                </span>
                                {asgn.is_overdue ? (
                                  <span className="badge badge-danger">Overdue</span>
                                ) : null}
                              </div>
                            </div>
                            <div className="muted-note" style={{ fontSize: 12 }}>
                              Due: {formatAssignmentTimestamp(asgn.due_at, tz)}
                            </div>
                            <div className="profile-bar-row">
                              <div className="profile-bar-head">
                                <span className="mono">
                                  {completedTotal}/{asgn.total_problems} solved
                                  {asgn.completed_late > 0
                                    ? ` (${asgn.completed_late} late)`
                                    : ""}
                                </span>
                                <span className="mono">
                                  {formatCompletionPercent(asgn.completion_rate)}
                                </span>
                              </div>
                              <div className="profile-bar-track">
                                <div
                                  className="profile-bar-fill easy"
                                  style={{ width: `${pctWidth}%` }}
                                />
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              ) : null}

              <section className="card" data-testid="dashboard-upcoming-contests">
                <div className="card-header-row">
                  <div>
                    <h2 className="section-heading" style={{ marginBottom: 2 }}>
                      Upcoming &amp; Running Contests
                    </h2>
                    <p className="muted-note">
                      Live and scheduled contests available in your organization.
                    </p>
                  </div>
                  <Link href="/contests" className="btn btn-sm">
                    All Contests
                  </Link>
                </div>

                {upcomingContests.length === 0 ? (
                  <p className="muted-note">No upcoming or running contests right now.</p>
                ) : (
                  <div className="section-stack" style={{ gap: 10 }}>
                    {upcomingContests.map((contest) => {
                      const isRunning = contest.effective_phase === "running";
                      const modeMeta =
                        SCORING_MODE_META[contest.scoring_mode as ContestScoringMode] ?? null;
                      const countdownText = isRunning
                        ? `Ends in ${formatContestCountdown(contest.end_at, nowServerMs)}`
                        : `Starts in ${formatContestCountdown(contest.start_at, nowServerMs)}`;
                      return (
                        <div
                          key={contest.contest_id}
                          className={`session-card-item${isRunning ? " active-highlight" : ""}`}
                          data-testid={`dashboard-contest-item-${contest.contest_id}`}
                        >
                          <div className="card-header-row" style={{ marginBottom: 0 }}>
                            <div>
                              <strong>{contest.title}</strong>
                              <div className="pill-list" style={{ marginTop: 4 }}>
                                <span className="badge mono">
                                  {modeMeta
                                    ? modeMeta.shortLabel
                                    : contest.scoring_mode.toUpperCase()}
                                </span>
                                <span
                                  className={`badge ${isRunning ? "badge-success" : "badge-accent"}`}
                                >
                                  {isRunning ? "Running" : "Upcoming"}
                                </span>
                                {contest.is_exam_mode ? (
                                  <span
                                    className="badge badge-danger"
                                    data-testid={`dashboard-contest-exam-badge-${contest.contest_id}`}
                                  >
                                    Exam Mode
                                  </span>
                                ) : null}
                                {contest.is_enrolled ? (
                                  <span className="badge badge-success">Enrolled</span>
                                ) : null}
                              </div>
                            </div>
                            <Link
                              href={`/contests/${contest.contest_id}`}
                              className={`btn btn-sm ${isRunning ? "btn-primary" : ""}`}
                              data-testid={`dashboard-contest-enter-${contest.contest_id}`}
                            >
                              {isRunning ? "Enter Contest" : "View Contest"}
                            </Link>
                          </div>
                          <div className="muted-note mono" style={{ fontSize: 12 }}>
                            {countdownText} · {formatUtcTimestamp(contest.start_at, tz)}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </div>
          ) : null}

          <div className="home-two-col">
            <section className="card" data-testid="dashboard-practice-summary">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Practice Summary
                  </h2>
                  <p className="muted-note">
                    Live progress from <span className="mono">user_problem_status</span> and graded
                    submissions.
                  </p>
                </div>
                <Link
                  href={`/profile/${encodeURIComponent(user.username)}`}
                  className="btn btn-sm"
                >
                  Full Analytics
                </Link>
              </div>

              <div className="card-grid" style={{ marginBottom: 12 }}>
                <div className="limit-chip">
                  <span className="stat-label">Solved (AC)</span>
                  <strong data-testid="dashboard-distinct-ac-count">
                    {practiceSummary.distinct_ac_count}
                  </strong>
                </div>
                <div className="limit-chip">
                  <span className="stat-label">Attempted</span>
                  <strong data-testid="dashboard-attempted-count">
                    {practiceSummary.attempted_count}
                  </strong>
                </div>
                <div className="limit-chip">
                  <span className="stat-label">Total Submissions</span>
                  <strong data-testid="dashboard-total-submissions">
                    {practiceSummary.total_submissions}
                  </strong>
                </div>
              </div>

              <div className="pill-list">
                <span className="badge badge-success">
                  Easy: {practiceSummary.difficulty_breakdown.easy}
                </span>
                <span className="badge badge-warning">
                  Medium: {practiceSummary.difficulty_breakdown.medium}
                </span>
                <span className="badge badge-danger">
                  Hard: {practiceSummary.difficulty_breakdown.hard}
                </span>
              </div>
            </section>

            <section className="card" data-testid="dashboard-recent-submissions">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Recent Submissions
                  </h2>
                  <p className="muted-note">Latest graded submissions across all problems.</p>
                </div>
                <Link
                  href={`/profile/${encodeURIComponent(user.username)}`}
                  className="btn btn-sm"
                >
                  View History
                </Link>
              </div>

              {recentSubmissions.length === 0 ? (
                <p className="muted-note">
                  No submissions yet. Open a problem to submit your first solution.
                </p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Problem</th>
                        <th>Verdict</th>
                        <th>Time / Mem</th>
                        <th>Detail</th>
                      </tr>
                    </thead>
                    <tbody>
                      {recentSubmissions.map((sub) => (
                        <tr
                          key={sub.submission_id}
                          data-testid={`dashboard-submission-row-${sub.submission_id}`}
                        >
                          <td>
                            {sub.can_view_problem_statement ? (
                              <Link
                                href={`/problems/${encodeURIComponent(sub.problem_code)}`}
                                className="text-link"
                              >
                                <span className="mono">{sub.problem_code}</span> · {sub.problem_title}
                              </Link>
                            ) : (
                              <span>
                                <span className="mono">{sub.problem_code}</span> · {sub.problem_title}
                              </span>
                            )}
                          </td>
                          <td>
                            <span
                              className={`ws-verdict-pill ${verdictToneClass(sub.verdict ?? sub.status)}`}
                            >
                              {sub.verdict ?? sub.status}
                            </span>
                          </td>
                          <td className="mono" style={{ fontSize: 12 }}>
                            {sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} ·{" "}
                            {formatSubmissionMemoryKb(sub.memory_kb)}
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => void handleOpenSubmissionDetail(sub.submission_id)}
                            >
                              Inspect
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>

          <div className="home-two-col">
            <section className="card" data-testid="dashboard-daily-checkin">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Daily Check-in &amp; Fortune
                  </h2>
                  <p className="muted-note">
                    Personal daily streak in <span className="mono">{tz}</span> (separate from
                    class attendance).
                  </p>
                </div>
                {daily ? (
                  <span className="badge badge-accent" data-testid="daily-checkin-streak">
                    Streak: {daily.streak} {daily.streak === 1 ? "day" : "days"}
                  </span>
                ) : null}
              </div>

              {dailyError ? (
                <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
                  {dailyError}
                </div>
              ) : null}

              {daily ? (
                daily.checked_in && daily.fortune ? (
                  <div data-testid="daily-fortune-card">
                    <div className="fortune-banner">
                      <div>
                        <div className="stat-label">Today&apos;s Fortune ({daily.checkin_date})</div>
                        <div className="fortune-level" data-testid="daily-fortune-level">
                          {daily.fortune.level}
                        </div>
                      </div>
                      <div style={{ textAlign: "right" }}>
                        <div className="stat-label">Total Check-ins</div>
                        <div className="stat-value" style={{ marginTop: 2, fontSize: 20 }}>
                          {daily.total_checkins}
                        </div>
                      </div>
                    </div>

                    <div className="fortune-columns">
                      <div className="fortune-column" data-testid="daily-fortune-good">
                        <h3 className="fortune-column-title good">宜 · Recommended</h3>
                        {daily.fortune.good.map((item) => (
                          <div key={item.title} className="fortune-item">
                            <div className="fortune-item-title">{item.title}</div>
                            <div className="fortune-item-detail">{item.detail}</div>
                          </div>
                        ))}
                      </div>
                      <div className="fortune-column" data-testid="daily-fortune-bad">
                        <h3 className="fortune-column-title bad">忌 · Avoid</h3>
                        {daily.fortune.bad.map((item) => (
                          <div key={item.title} className="fortune-item">
                            <div className="fortune-item-title">{item.title}</div>
                            <div className="fortune-item-detail">{item.detail}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="section-stack" style={{ gap: 12 }}>
                    <p style={{ margin: 0, color: "var(--text-secondary)" }}>
                      Date: <span className="mono">{daily.checkin_date}</span> · Total check-ins:{" "}
                      <strong>{daily.total_checkins}</strong>. Check in today to extend your
                      consecutive streak and draw today&apos;s algorithm fortune.
                    </p>
                    <div>
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={checkingInDaily}
                        data-testid="daily-checkin-btn"
                        onClick={() => void handleDailyCheckin()}
                      >
                        {checkingInDaily ? "Checking in..." : "Daily Check-in"}
                      </button>
                    </div>
                  </div>
                )
              ) : null}
            </section>

            <section className="card" data-testid="dashboard-recent-problems">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Recent Published Problems
                  </h2>
                  <p className="muted-note">
                    Preferred language: <span className="mono">{user.preferred_language}</span>
                  </p>
                </div>
                <Link href="/problems" className="btn btn-sm">
                  All Problems
                </Link>
              </div>

              {recentProblems.length === 0 ? (
                <p className="muted-note">No published problems available yet.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Code</th>
                        <th>Title</th>
                        <th>Difficulty</th>
                      </tr>
                    </thead>
                    <tbody>
                      {recentProblems.map((prob) => (
                        <tr key={prob.id}>
                          <td className="mono">
                            <Link href={`/problems/${prob.problem_code}`} className="text-link">
                              {prob.problem_code}
                            </Link>
                          </td>
                          <td>
                            <Link href={`/problems/${prob.problem_code}`} className="text-link">
                              {prob.title}
                            </Link>
                          </td>
                          <td>
                            <span
                              className={`badge ${
                                prob.difficulty === "easy"
                                  ? "badge-success"
                                  : prob.difficulty === "hard"
                                    ? "badge-danger"
                                    : "badge-warning"
                              }`}
                            >
                              {prob.difficulty}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        </>
      )}

      {drawerOpen ? (
        <SubmissionDetailDrawer
          submission={drawerDetail}
          loading={drawerLoading}
          error={drawerError}
          onClose={() => {
            drawerControllerRef.current?.abort();
            setDrawerOpen(false);
            setDrawerDetail(null);
            setDrawerError(null);
          }}
        />
      ) : null}
    </div>
  );
}
