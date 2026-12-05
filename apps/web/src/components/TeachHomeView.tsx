"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchTeachHome } from "@/lib/attendance-api";
import {
  attendanceSessionBadgeClass,
  attendanceSessionStatusLabel,
  formatAttendanceRate,
  formatUtcTimestamp,
  type TeachHomeResponse,
} from "@/lib/attendance-types";
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import { SCORING_MODE_META, type ContestScoringMode } from "@/lib/contest-domain";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { computeProgressBarPercent } from "@/lib/profile-domain";
import { ROLE_LABELS } from "@/lib/types";
import "./attendance-home.css";
import "./profile.css";

interface LoadedTeachHomeState {
  scopeKey: string;
  classFilter: number | null;
  data: TeachHomeResponse;
}

interface ScopedClassSelection {
  scopeKey: string;
  classId: number | null;
}

export function TeachHomeView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [classSelection, setClassSelection] = useState<ScopedClassSelection>({
    scopeKey: "",
    classId: null,
  });
  const [loaded, setLoaded] = useState<LoadedTeachHomeState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;
  const selectedClassId = classSelection.scopeKey === scopeKey ? classSelection.classId : null;

  useEffect(() => {
    scopeEpochRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    setClassSelection({ scopeKey, classId: null });
    setLoaded(null);
    setError(null);
    setLoading(false);
    return () => {
      scopeEpochRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, [scopeKey, switchingOrg]);

  useEffect(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    const epoch = scopeEpochRef.current;
    const requestId = ++requestIdRef.current;

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    setError(null);
    setLoaded((prev) => (prev && prev.scopeKey === scopeKey ? prev : null));
    setLoading(true);

    fetchTeachHome(selectedClassId, targetOrgId, controller.signal)
      .then((res) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, classFilter: selectedClassId, data: res });
        setError(null);
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(err instanceof ApiClientError ? err.message : "Failed to load teaching overview");
      })
      .finally(() => {
        if (
          !controller.signal.aborted &&
          requestId === requestIdRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoading(false);
        }
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      });

    return () => {
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey, selectedClassId]);

  const current =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Teaching · Overview</h1>
          <p className="page-subtitle">
            Daily attendance monitoring, draft problem queue, and students needing attention.
          </p>
        </div>

        {current ? (
          <div className="row-actions">
            <label className="row-actions" htmlFor="teach-home-class-filter">
              <span className="muted-note" style={{ fontWeight: 600 }}>
                Class Filter
              </span>
              <select
                id="teach-home-class-filter"
                aria-label="Filter by class"
                data-testid="teach-home-class-filter"
                className="select"
                style={{ width: "auto", minWidth: 200 }}
                value={selectedClassId !== null ? String(selectedClassId) : ""}
                onChange={(e) => {
                  const raw = e.target.value;
                  setClassSelection({
                    scopeKey,
                    classId: raw ? Number.parseInt(raw, 10) : null,
                  });
                }}
              >
                <option value="">All Classes ({current.classes.length})</option>
                {current.classes.map((cls) => (
                  <option key={cls.id} value={String(cls.id)}>
                    {cls.name} ({cls.student_count} students)
                  </option>
                ))}
              </select>
            </label>
            <Link href="/teach/attendance" className="btn btn-primary btn-sm">
              Start Attendance
            </Link>
            {isFeatureEnabled("assignmentsAndContests") ? (
              <>
                <Link
                  href="/teach/assignments?create=1"
                  className="btn btn-sm"
                  data-testid="teach-quick-create-assignment"
                >
                  Create Assignment
                </Link>
                <Link
                  href="/teach/assignments?tab=contests&create=1"
                  className="btn btn-sm"
                  data-testid="teach-quick-create-contest"
                >
                  Create Contest
                </Link>
              </>
            ) : null}
            <Link href="/teach/classes" className="btn btn-sm">
              Classes
            </Link>
            <Link href="/teach/problems" className="btn btn-sm">
              Problems
            </Link>
          </div>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching overview...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="teaching endpoints" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : current ? (
        <>
          <HomeActivityCards key={scopeKey} classId={selectedClassId} />
          <div className="card-grid" style={{ marginBottom: 0 }}>
            <section className="card">
              <div className="stat-label">Active Organization</div>
              <div className="stat-value" style={{ fontSize: 20 }}>
                {current.organization.name}
              </div>
              <div className="stat-meta">
                {ROLE_LABELS[current.actor_role]} · {current.today_local_date} (
                {current.organization.timezone})
              </div>
            </section>

            <section className="card" data-testid="teach-today-attendance-card">
              <div className="stat-label">Today&apos;s Attendance</div>
              <div className="stat-value">
                {formatAttendanceRate(current.today_attendance.attendance_rate)}
              </div>
              <div className="stat-meta">
                {current.today_attendance.sessions_today} sessions today ·{" "}
                {current.today_attendance.open_sessions} open · P:
                {current.today_attendance.present_count} L:{current.today_attendance.late_count} E:
                {current.today_attendance.excused_count} A:{current.today_attendance.absent_count}
              </div>
            </section>

            <section className="card">
              <div className="stat-label">Draft &amp; Data Queue</div>
              <div className="stat-value">{current.problem_queue.draft_count}</div>
              <div className="stat-meta">
                {current.problem_queue.missing_test_data_count} problems missing a Test Bundle
              </div>
            </section>

            <section className="card">
              <div className="stat-label">Students Needing Attention</div>
              <div className="stat-value">{current.students_needing_attention.length}</div>
              <div className="stat-meta">
                0 submissions (7d), absent latest session, or overdue incomplete assignments
              </div>
            </section>
          </div>

          {isFeatureEnabled("assignmentsAndContests") ? (
            <div className="home-two-col">
              <section className="card" data-testid="teach-ongoing-assignments-card">
                <div className="card-header-row">
                  <div>
                    <h2 className="section-heading" style={{ marginBottom: 2 }}>
                      Ongoing Assignments
                    </h2>
                    <p className="muted-note">
                      Published assignment completion rates in the selected class scope.
                    </p>
                  </div>
                  <Link href="/teach/assignments" className="btn btn-sm">
                    Manage Assignments
                  </Link>
                </div>

                {(current.ongoing_assignments ?? []).length === 0 ? (
                  <p className="muted-note">No published assignments in this scope yet.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Assignment</th>
                          <th>Due</th>
                          <th>Students</th>
                          <th>Avg Completion</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(current.ongoing_assignments ?? []).map((asgn) => (
                          <tr
                            key={asgn.assignment_id}
                            data-testid={`teach-assignment-row-${asgn.assignment_id}`}
                          >
                            <td>
                              <Link
                                href="/teach/assignments"
                                className="text-link"
                                style={{ fontWeight: 600 }}
                              >
                                {asgn.title}
                              </Link>
                              <div className="pill-list" style={{ marginTop: 4 }}>
                                <span className="badge mono">{asgn.problem_count} probs</span>
                                <span
                                  className={`badge ${asgn.hard_deadline ? "badge-danger" : "badge-accent"}`}
                                >
                                  {asgn.hard_deadline ? "Hard" : "Soft"}
                                </span>
                              </div>
                            </td>
                            <td className="mono" style={{ fontSize: 12 }}>
                              {formatAssignmentTimestamp(asgn.due_at, current.organization.timezone)}
                            </td>
                            <td className="mono">{asgn.target_student_count}</td>
                            <td style={{ minWidth: 120 }}>
                              <div className="profile-bar-row">
                                <div className="profile-bar-head">
                                  <span className="mono">
                                    {formatCompletionPercent(asgn.avg_completion_rate)}
                                  </span>
                                </div>
                                <div className="profile-bar-track">
                                  <div
                                    className="profile-bar-fill easy"
                                    style={{
                                      width: `${computeProgressBarPercent(asgn.avg_completion_rate)}%`,
                                    }}
                                  />
                                </div>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <section className="card" data-testid="teach-active-contests-card">
                <div className="card-header-row">
                  <div>
                    <h2 className="section-heading" style={{ marginBottom: 2 }}>
                      Active &amp; Upcoming Contests
                    </h2>
                    <p className="muted-note">
                      Live status, participant counts, and Exam Mode proctor alerts.
                    </p>
                  </div>
                  <Link href="/teach/assignments?tab=contests" className="btn btn-sm">
                    Manage Contests
                  </Link>
                </div>

                {(current.active_contests ?? []).length === 0 ? (
                  <p className="muted-note">No active or upcoming contests in this scope.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Contest</th>
                          <th>Phase</th>
                          <th>Participants</th>
                          <th>Alerts</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(current.active_contests ?? []).map((contest) => {
                          const isRunning = contest.effective_phase === "running";
                          const modeMeta =
                            SCORING_MODE_META[contest.scoring_mode as ContestScoringMode] ?? null;
                          return (
                            <tr
                              key={contest.contest_id}
                              data-testid={`teach-contest-row-${contest.contest_id}`}
                            >
                              <td>
                                <Link
                                  href="/teach/assignments?tab=contests"
                                  className="text-link"
                                  style={{ fontWeight: 600 }}
                                >
                                  {contest.title}
                                </Link>
                                <div className="pill-list" style={{ marginTop: 4 }}>
                                  <span className="badge mono">
                                    {modeMeta
                                      ? modeMeta.shortLabel
                                      : contest.scoring_mode.toUpperCase()}
                                  </span>
                                  {contest.is_exam_mode ? (
                                    <span className="badge badge-danger">Exam Mode</span>
                                  ) : null}
                                </div>
                              </td>
                              <td>
                                <span
                                  className={`badge ${isRunning ? "badge-success" : "badge-accent"}`}
                                >
                                  {isRunning ? "Running" : "Upcoming"}
                                </span>
                                <div className="muted-note mono" style={{ fontSize: 11, marginTop: 2 }}>
                                  {formatUtcTimestamp(
                                    contest.start_at,
                                    current.organization.timezone,
                                  )}
                                </div>
                              </td>
                              <td className="mono">{contest.participant_count}</td>
                              <td className="mono">
                                {contest.unacknowledged_alert_count > 0 ? (
                                  <span
                                    className="badge badge-danger"
                                    data-testid={`teach-contest-alerts-badge-${contest.contest_id}`}
                                  >
                                    {contest.unacknowledged_alert_count} alert
                                    {contest.unacknowledged_alert_count === 1 ? "" : "s"}
                                  </span>
                                ) : (
                                  <span className="muted-note">0</span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>
          ) : null}

          <div className="home-two-col">
            <section className="card" data-testid="teach-attention-card">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Students Needing Attention
                  </h2>
                  <p className="muted-note">
                    Flagged for 0 valid submissions in the last 7 local days, absent on the most
                    recent closed attendance session, or overdue incomplete published assignments.
                  </p>
                </div>
                {loading ? <span className="badge">Refreshing...</span> : null}
              </div>

              {current.students_needing_attention.length === 0 ? (
                <p className="muted-note">No students flagged in this scope.</p>
              ) : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Student</th>
                        <th>Class</th>
                        <th>7d Subs</th>
                        <th>Signals</th>
                      </tr>
                    </thead>
                    <tbody>
                      {current.students_needing_attention.map((student) => (
                        <tr
                          key={`${student.student_id}-${student.class_id}`}
                          data-testid={`attention-student-${student.username}`}
                        >
                          <td>
                            <Link
                              href={`/profile/${encodeURIComponent(student.username)}`}
                              className="text-link"
                            >
                              <strong>{student.display_name}</strong>{" "}
                              <span className="mono muted-note">({student.username})</span>
                            </Link>
                          </td>
                          <td>{student.class_name}</td>
                          <td className="mono">{student.recent_submissions_7d}</td>
                          <td>
                            <div className="pill-list">
                              {student.absent_latest_closed_session ? (
                                <span className="badge badge-danger">Absent Latest Session</span>
                              ) : null}
                              {student.reasons.includes("overdue_incomplete_assignment") ||
                              (student.overdue_assignment_count ?? 0) > 0 ? (
                                <span
                                  className="badge badge-danger"
                                  data-testid={`attention-overdue-badge-${student.username}`}
                                >
                                  Overdue Assignments ({student.overdue_assignment_count ?? 1})
                                </span>
                              ) : null}
                              {student.recent_submissions_7d === 0 ? (
                                <span className="badge badge-warning">0 Submissions (7d)</span>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <div className="section-stack">
              <section className="card" data-testid="teach-problem-queue-card">
                <div className="card-header-row">
                  <h2 className="section-heading" style={{ marginBottom: 0 }}>
                    Problem Authoring Queue
                  </h2>
                  <Link href="/teach/problems" className="btn btn-sm">
                    Manage Problems
                  </Link>
                </div>

                {current.problem_queue.items.length === 0 ? (
                  <p className="muted-note">No draft or data-missing problems in your queue.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Code</th>
                          <th>Title</th>
                          <th>State</th>
                        </tr>
                      </thead>
                      <tbody>
                        {current.problem_queue.items.map((prob) => (
                          <tr key={prob.id}>
                            <td className="mono">
                              <Link href={`/problems/${prob.problem_code}`} className="text-link">
                                {prob.problem_code}
                              </Link>
                            </td>
                            <td>{prob.title}</td>
                            <td>
                              <div className="pill-list">
                                <span className="badge badge-warning">{prob.status}</span>
                                {!prob.has_test_bundle ? (
                                  <span className="badge badge-danger">No Test Bundle</span>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <section className="card">
                <div className="card-header-row">
                  <h2 className="section-heading" style={{ marginBottom: 0 }}>
                    Recent Attendance Sessions
                  </h2>
                  <Link href="/teach/attendance" className="btn btn-sm">
                    Attendance Console
                  </Link>
                </div>

                {current.today_attendance.recent_sessions.length === 0 ? (
                  <p className="muted-note">No attendance sessions recorded yet.</p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Class</th>
                          <th>Opened</th>
                          <th>Status</th>
                          <th>Present / Total</th>
                        </tr>
                      </thead>
                      <tbody>
                        {current.today_attendance.recent_sessions.map((sess) => (
                          <tr key={sess.id}>
                            <td>
                              <strong>{sess.class_name}</strong>
                              {sess.title ? (
                                <div className="muted-note">{sess.title}</div>
                              ) : null}
                            </td>
                            <td className="mono" style={{ fontSize: 12 }}>
                              {formatUtcTimestamp(sess.opens_at, current.organization.timezone)}
                            </td>
                            <td>
                              <span
                                className={attendanceSessionBadgeClass(
                                  sess.status,
                                  sess.is_active_window,
                                )}
                              >
                                {attendanceSessionStatusLabel(sess.status, sess.is_active_window)}
                              </span>
                            </td>
                            <td className="mono">
                              {sess.present_count + sess.late_count}/{sess.total_students}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>
          </div>
        </>
      ) : (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching overview...
        </section>
      )}
    </div>
  );
}
