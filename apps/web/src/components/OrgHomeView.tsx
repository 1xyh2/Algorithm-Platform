"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { ApiClientError, fetchOrgMembers, isAbortError } from "@/lib/api-client";
import { fetchOrgHome } from "@/lib/attendance-api";
import {
  attendanceSessionBadgeClass,
  attendanceSessionStatusLabel,
  formatAttendanceRate,
  formatUtcTimestamp,
  type OrgHomeResponse,
} from "@/lib/attendance-types";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { ROLE_LABELS, type UserSummary } from "@/lib/types";
import "./attendance-home.css";

interface LoadedOrgHomeState {
  scopeKey: string;
  home: OrgHomeResponse;
  members: UserSummary[];
}

export function OrgHomeView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedOrgHomeState | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    const epoch = scopeEpochRef.current;
    const requestId = ++requestIdRef.current;

    setLoaded(null);
    setError(null);

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    const targetOrgId = isSuperAdmin ? actingOrgId : undefined;

    setLoading(true);

    Promise.all([
      fetchOrgHome(targetOrgId, controller.signal),
      fetchOrgMembers(targetOrgId, controller.signal),
    ])
      .then(([homeRes, memberList]) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, home: homeRes, members: memberList });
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
        setError(
          err instanceof ApiClientError ? err.message : "Failed to load organization overview",
        );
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
      scopeEpochRef.current += 1;
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [isSuperAdmin, actingOrgId, waitingForInitialOrg, switchingOrg, needsActingOrg, scopeKey]);

  const currentData =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Organization Admin · Overview</h1>
          <p className="page-subtitle">
            Organization-wide classes, teacher and student rosters, and attendance overview.
          </p>
        </div>
        <div className="row-actions">
          <Link href="/teach" className="btn btn-primary btn-sm" data-testid="org-switch-teach-btn">
            Switch to Teaching
          </Link>
          <Link href="/org/classes" className="btn btn-sm">
            Manage Classes
          </Link>
          <Link href="/org/teachers" className="btn btn-sm">
            Teachers
          </Link>
          <Link href="/org/students" className="btn btn-sm">
            Students
          </Link>
        </div>
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="org-context-loading">
          Loading organization overview...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="organization administration" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : currentData ? (
        <>
          <HomeActivityCards key={scopeKey} orgOverview />
          <div className="card-grid" style={{ marginBottom: 0 }}>
            <section className="card">
              <div className="stat-label">Organization</div>
              <div className="stat-value" style={{ fontSize: 20 }}>
                {currentData.home.organization.name}
              </div>
              <div className="stat-meta">
                ID: <span className="mono">{currentData.home.organization.id}</span> ·{" "}
                <span className="mono">{currentData.home.organization.slug}</span> ·{" "}
                {currentData.home.organization.timezone}
              </div>
            </section>

            <section className="card" data-testid="org-classes-stat">
              <div className="stat-label">Classes</div>
              <div className="stat-value">{currentData.home.active_class_count}</div>
              <div className="stat-meta">
                {currentData.home.total_class_count} total classes in organization
              </div>
            </section>

            <section className="card" data-testid="org-roster-stat">
              <div className="stat-label">Teachers &amp; Students</div>
              <div className="stat-value">
                {currentData.home.active_teacher_count} / {currentData.home.active_student_count}
              </div>
              <div className="stat-meta">
                Active teachers / active students ({currentData.home.member_count} total members)
              </div>
            </section>

            <section className="card" data-testid="org-attendance-stat">
              <div className="stat-label">Attendance Rate</div>
              <div className="stat-value">
                {formatAttendanceRate(currentData.home.attendance_summary.attendance_rate)}
              </div>
              <div className="stat-meta">
                {currentData.home.attendance_summary.total_sessions} sessions ·{" "}
                {currentData.home.attendance_summary.sessions_today} today ·{" "}
                {currentData.home.attendance_summary.open_sessions} open
              </div>
            </section>
          </div>

          {isFeatureEnabled("assignmentsAndContests") ? (
            <section className="card" data-testid="org-phase2-summary-card">
              <div className="card-header-row">
                <div>
                  <h2 className="section-heading" style={{ marginBottom: 2 }}>
                    Assignments &amp; Contests Summary
                  </h2>
                  <p className="muted-note">
                    Organization-wide published assignments and contest lifecycle counters.
                  </p>
                </div>
                <Link href="/teach/assignments" className="btn btn-sm">
                  Open Assignments &amp; Contests
                </Link>
              </div>
              <div className="card-grid" style={{ marginBottom: 0 }}>
                <div className="limit-chip">
                  <span className="stat-label">Published Assignments</span>
                  <strong data-testid="org-active-assignments-count">
                    {currentData.home.active_assignments_count ?? 0}
                  </strong>
                </div>
                <div className="limit-chip">
                  <span className="stat-label">Active / Upcoming Contests</span>
                  <strong data-testid="org-active-contests-count">
                    {currentData.home.active_contests_count ?? 0}
                  </strong>
                </div>
                <div className="limit-chip">
                  <span className="stat-label">Running Contests</span>
                  <strong data-testid="org-running-contests-count">
                    {currentData.home.running_contests_count ?? 0}
                  </strong>
                </div>
                <div className="limit-chip">
                  <span className="stat-label">Finalized Contests</span>
                  <strong data-testid="org-finalized-contests-count">
                    {currentData.home.finalized_contests_count ?? 0}
                  </strong>
                </div>
              </div>
            </section>
          ) : null}

          <section className="card" data-testid="org-recent-attendance-card">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ marginBottom: 0 }}>
                Recent Organization Attendance Sessions
              </h2>
              <Link href="/teach/attendance" className="btn btn-sm">
                Open Attendance Console
              </Link>
            </div>
            {currentData.home.attendance_summary.recent_sessions.length === 0 ? (
              <p className="muted-note">No attendance sessions recorded in this organization yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Class</th>
                      <th>Opened</th>
                      <th>Status</th>
                      <th>P / L / E / A</th>
                    </tr>
                  </thead>
                  <tbody>
                    {currentData.home.attendance_summary.recent_sessions.map((sess) => (
                      <tr key={sess.id}>
                        <td>
                          <strong>{sess.class_name}</strong>
                          {sess.title ? <div className="muted-note">{sess.title}</div> : null}
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {formatUtcTimestamp(sess.opens_at, currentData.home.organization.timezone)}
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
                          {sess.present_count} / {sess.late_count} / {sess.excused_count} /{" "}
                          {sess.absent_count}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <h2 className="section-heading">Organization Members ({currentData.members.length})</h2>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Username</th>
                    <th>Display Name</th>
                    <th>Role</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {currentData.members.map((member) => (
                    <tr key={member.id}>
                      <td className="mono">{member.id}</td>
                      <td className="mono">{member.username}</td>
                      <td>{member.display_name}</td>
                      <td>
                        <span className="badge badge-accent">{ROLE_LABELS[member.role]}</span>
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            member.status === "active" ? "badge-success" : "badge-danger"
                          }`}
                        >
                          {member.status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : (
        <section className="card" data-testid="org-context-loading">
          Loading organization overview...
        </section>
      )}
    </div>
  );
}
