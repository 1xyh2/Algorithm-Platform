"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchStudentContests } from "@/lib/contest-api";
import {
  CONTEST_STATUS_META,
  ENROLLMENT_MODE_META,
  SCORING_MODE_META,
  formatContestCountdown,
  formatContestTimestamp,
  parseUtcIsoMs,
  type StudentContestSummary,
} from "@/lib/contest-domain";
import "./assignments.css";
import "./contests.css";

export function StudentContestsView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [contests, setContests] = useState<StudentContestSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadContests = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const resp = await fetchStudentContests(targetOrgId, controller.signal);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      setContests(resp.items);
      if (resp.items.length > 0) {
        const srv = parseUtcIsoMs(resp.items[0].server_time_utc);
        if (!Number.isNaN(srv)) {
          setClockOffsetMs(srv - Date.now());
          setNowMs(srv);
        }
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load contests");
      setLoading(false);
    }
  }, [targetOrgId]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }
    void loadContests();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, loadContests]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  if (needsActingOrg) {
    return (
      <div className="app-main" data-testid="student-contests-view">
        <ActingOrgRequiredCard scopeLabel="Contests" />
      </div>
    );
  }

  return (
    <div className="app-main" data-testid="student-contests-view">
      <div className="asgn-header-row">
        <div>
          <h1 className="page-title">Contests</h1>
          <p className="page-subtitle">
            Timed CF, ICPC, OI, and IOI contests scoped to your organization.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => void loadContests()}
          disabled={loading}
        >
          Refresh
        </button>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      {loading ? (
        <div className="card">
          <p className="muted-note">Loading contests...</p>
        </div>
      ) : contests.length === 0 ? (
        <div className="card" data-testid="student-contests-empty">
          <p className="muted-note">No contests are currently available for your account.</p>
        </div>
      ) : (
        <div className="asgn-card-grid" data-testid="student-contests-list">
          {contests.map((contest) => {
            const statusMeta = CONTEST_STATUS_META[contest.effective_status];
            const modeMeta = SCORING_MODE_META[contest.scoring_mode];
            const enrollMeta = ENROLLMENT_MODE_META[contest.enrollment_mode];
            const countdownLabel =
              contest.effective_status === "scheduled"
                ? `Starts in ${formatContestCountdown(contest.start_at, nowMs)}`
                : contest.effective_status === "running"
                  ? `Ends in ${formatContestCountdown(contest.end_at, nowMs)}`
                  : null;

            return (
              <article
                key={contest.id}
                className="card"
                data-testid={`student-contest-card-${contest.id}`}
              >
                <div className="asgn-header-row" style={{ marginBottom: 8 }}>
                  <div>
                    <h2 className="section-heading" style={{ margin: "0 0 6px" }}>
                      {contest.title}
                    </h2>
                    <div className="contest-badge-row">
                      <span className={`contest-status-badge ${statusMeta.badgeClass}`}>
                        {statusMeta.label}
                      </span>
                      <span className="contest-mode-pill">{modeMeta.shortLabel}</span>
                      <span className="contest-mode-pill">{enrollMeta.label}</span>
                      {contest.is_exam_mode ? (
                        <span className="contest-exam-pill">Exam Mode</span>
                      ) : null}
                      {contest.is_enrolled ? (
                        <span className="contest-pin-chip">Enrolled</span>
                      ) : (
                        <span className="contest-mode-pill">
                          {contest.requires_access_code ? "Code Required" : "Open Registration"}
                        </span>
                      )}
                    </div>
                  </div>
                  {countdownLabel ? (
                    <span className="contest-countdown-chip">{countdownLabel}</span>
                  ) : null}
                </div>

                {contest.description ? (
                  <p className="muted-note" style={{ marginBottom: 10 }}>
                    {contest.description}
                  </p>
                ) : null}

                <div className="row-actions" style={{ justifyContent: "space-between" }}>
                  <span className="muted-note mono">
                    {formatContestTimestamp(contest.start_at, tz)} →{" "}
                    {formatContestTimestamp(contest.end_at, tz)} ({contest.problem_count} problems)
                  </span>
                  <Link
                    href={`/contests/${contest.id}`}
                    className="btn btn-primary btn-sm"
                    data-testid={`student-open-contest-${contest.id}`}
                  >
                    {contest.is_enrolled ? "Enter Contest" : "View & Register"}
                  </Link>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
