"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchContestStandings, unfreezeTeachContest } from "@/lib/contest-api";
import {
  CONTEST_STATUS_META,
  SCORING_MODE_META,
  formatContestTimestamp,
  formatStandingsCellDisplay,
  formatStandingsCountdown,
  parseUtcIsoMs,
  type ContestStandingsResponse,
} from "@/lib/contest-domain";
import "./assignments.css";
import "./contests.css";

interface ContestStandingsViewProps {
  contestId: number;
}

const STANDINGS_POLL_INTERVAL_MS = 5000;

export function ContestStandingsView({ contestId }: ContestStandingsViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isStaff =
    user.role === "teacher" || user.role === "org_admin" || user.role === "super_admin";
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const [staffView, setStaffView] = useState<"live" | "frozen">("live");
  const [standings, setStandings] = useState<ContestStandingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [unfreezing, setUnfreezing] = useState(false);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [lastPollStatus, setLastPollStatus] = useState<"idle" | "updated" | "unchanged">("idle");

  const etagRef = useRef<string | null>(null);
  const inflightRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  const reqSeqRef = useRef(0);

  const pollStandings = useCallback(
    async (opts: { forceFresh?: boolean; initialLoad?: boolean } = {}) => {
      if (inflightRef.current && !opts.forceFresh) {
        return;
      }
      if (opts.forceFresh) {
        controllerRef.current?.abort();
        etagRef.current = null;
      }
      const controller = new AbortController();
      controllerRef.current = controller;
      const reqId = ++reqSeqRef.current;
      inflightRef.current = true;
      if (opts.initialLoad) {
        setLoading(true);
      }

      try {
        const res = await fetchContestStandings(contestId, {
          view: isStaff ? staffView : null,
          etag: opts.forceFresh ? null : etagRef.current,
          actingOrgId: targetOrgId,
          signal: controller.signal,
        });
        if (controller.signal.aborted || reqId !== reqSeqRef.current) {
          return;
        }
        setError(null);
        setErrorCode(null);
        if (res.etag) {
          etagRef.current = res.etag;
        }
        if (res.notModified) {
          setLastPollStatus("unchanged");
        } else if (res.data) {
          setStandings(res.data);
          setLastPollStatus("updated");
          const srv = parseUtcIsoMs(res.data.server_time_utc);
          if (!Number.isNaN(srv)) {
            setClockOffsetMs(srv - Date.now());
            setNowMs(srv);
          }
        }
        setLoading(false);
      } catch (err: unknown) {
        if (controller.signal.aborted || reqId !== reqSeqRef.current || isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError) {
          setErrorCode(err.code);
          setError(err.message);
        } else {
          setErrorCode(null);
          setError(err instanceof Error ? err.message : "Failed to load contest standings");
        }
        setLoading(false);
      } finally {
        if (reqId === reqSeqRef.current) {
          inflightRef.current = false;
        }
      }
    },
    [contestId, isStaff, staffView, targetOrgId],
  );

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg) {
      return;
    }
    etagRef.current = null;
    void pollStandings({ forceFresh: true, initialLoad: true });

    const intervalId = window.setInterval(() => {
      void pollStandings({ forceFresh: false, initialLoad: false });
    }, STANDINGS_POLL_INTERVAL_MS);

    return () => {
      window.clearInterval(intervalId);
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, pollStandings]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const handleManualUnfreeze = async () => {
    setUnfreezing(true);
    setError(null);
    setFeedback(null);
    try {
      await unfreezeTeachContest(contestId, targetOrgId);
      setStaffView("live");
      setFeedback("Standings unfrozen. All participants can now see live rankings.");
      await pollStandings({ forceFresh: true, initialLoad: false });
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to unfreeze standings");
    } finally {
      setUnfreezing(false);
    }
  };

  if (loading && !standings) {
    return (
      <div className="app-main" data-testid="contest-standings-view">
        <div className="card">
          <p className="muted-note">Loading contest standings...</p>
        </div>
      </div>
    );
  }

  if (!standings) {
    return (
      <div className="app-main" data-testid="contest-standings-view">
        <div className="card error-card" data-testid="standings-unavailable-card">
          <h1 className="page-title">
            {errorCode === "EXAM_STANDINGS_HIDDEN"
              ? "Standings Hidden"
              : "Standings Unavailable"}
          </h1>
          <p className="muted-note">{error ?? "Unable to load standings for this contest."}</p>
          <div className="row-actions">
            <Link href={`/contests/${contestId}`} className="btn btn-primary btn-sm">
              Back to Contest
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const statusMeta = CONTEST_STATUS_META[standings.effective_status];
  const modeMeta = SCORING_MODE_META[standings.scoring_mode];
  const countdownText = formatStandingsCountdown(standings, nowMs);
  const canUnfreeze =
    isStaff &&
    standings.freeze_minutes_before_end > 0 &&
    !standings.unfrozen_at &&
    standings.status !== "draft";

  return (
    <div className="app-main section-stack" data-testid="contest-standings-view">
      <div className="asgn-header-row">
        <div>
          <div className="row-actions" style={{ marginBottom: 6 }}>
            <Link href={`/contests/${contestId}`} className="text-link">
              ← Back to Contest
            </Link>
            {isStaff ? (
              <Link href={`/teach/contests/${contestId}`} className="text-link">
                Teacher Console
              </Link>
            ) : null}
          </div>
          <h1 className="page-title">{standings.contest_title} — Standings</h1>
          <div className="contest-badge-row" style={{ marginTop: 6 }}>
            <span
              className={`contest-status-badge ${statusMeta.badgeClass}`}
              data-testid="standings-status-badge"
            >
              {statusMeta.label}
            </span>
            <span className="contest-mode-pill">{modeMeta.label}</span>
            <span className="contest-mode-pill mono" data-testid="standings-view-scope">
              View: {standings.view_scope}
            </span>
            <span className="contest-mode-pill mono" data-testid="standings-version-badge">
              v{standings.standings_version}
            </span>
            <span className="muted-note mono" data-testid="standings-poll-indicator">
              5s ETag · {lastPollStatus === "unchanged" ? "304 synced" : "live"}
            </span>
          </div>
        </div>

        <div className="row-actions">
          <span className="contest-countdown-chip" data-testid="standings-countdown">
            {countdownText}
          </span>
          {isStaff ? (
            <div className="row-actions" role="group" aria-label="Teacher standings view toggle">
              <button
                type="button"
                className={`btn btn-sm ${staffView === "live" ? "btn-primary" : ""}`}
                onClick={() => setStaffView("live")}
                data-testid="standings-view-live-btn"
              >
                Live View
              </button>
              <button
                type="button"
                className={`btn btn-sm ${staffView === "frozen" ? "btn-primary" : ""}`}
                onClick={() => setStaffView("frozen")}
                data-testid="standings-view-frozen-btn"
              >
                Frozen Preview
              </button>
            </div>
          ) : null}
          {canUnfreeze ? (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={unfreezing}
              onClick={() => void handleManualUnfreeze()}
              data-testid="standings-unfreeze-btn"
            >
              {unfreezing ? "Unfreezing..." : "Unfreeze Now"}
            </button>
          ) : null}
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void pollStandings({ forceFresh: true, initialLoad: false })}
            data-testid="standings-refresh-btn"
          >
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

      {standings.view_scope === "frozen" ? (
        <div className="contest-freeze-banner" data-testid="standings-freeze-banner">
          <strong>Scoreboard Freeze Active:</strong> Submissions at or after{" "}
          <span className="mono">{formatContestTimestamp(standings.freeze_at, tz)}</span> appear as{" "}
          <span className="mono">?</span> without changing frozen rankings until unfreeze.
        </div>
      ) : null}

      {standings.blind_masked ? (
        <div className="contest-warning-box" data-testid="standings-oi-blind-banner">
          <strong>OI Blind Mode:</strong> Live scores and rankings remain hidden until{" "}
          <span className="mono">{formatContestTimestamp(standings.end_at, tz)}</span>.
        </div>
      ) : null}

      <section className="card" data-testid="standings-table-card">
        <div className="asgn-header-row" style={{ marginBottom: 10 }}>
          <span className="muted-note mono" data-testid="standings-participant-count">
            Active Participants: {standings.total_participants}
            {standings.is_finalized && standings.finalized_at
              ? ` · Finalized ${formatContestTimestamp(standings.finalized_at, tz)}`
              : ""}
          </span>
          {standings.unfrozen_at ? (
            <span className="muted-note mono" data-testid="standings-unfrozen-note">
              Unfrozen {formatContestTimestamp(standings.unfrozen_at, tz)}
            </span>
          ) : null}
        </div>

        {standings.rows.length === 0 ? (
          <p className="muted-note">No participants recorded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table standings-table" data-testid="standings-table">
              <thead>
                <tr>
                  <th>Rank</th>
                  <th>Participant</th>
                  <th>{standings.scoring_mode === "icpc" ? "Solved" : "Score"}</th>
                  {standings.scoring_mode === "icpc" ? <th>Penalty</th> : null}
                  {standings.problems.map((col) => (
                    <th key={col.label} className="mono" style={{ textAlign: "center" }}>
                      {col.label}
                      {standings.scoring_mode !== "icpc" ? (
                        <div className="muted-note" style={{ fontSize: 11, fontWeight: 400 }}>
                          {col.max_score}
                        </div>
                      ) : null}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {standings.rows.map((row) => {
                  const isAbsent = row.participation_status === "absent";
                  return (
                    <tr
                      key={row.user_id}
                      className={isAbsent ? "standings-row-absent" : undefined}
                      data-testid={`standings-row-${row.user_id}`}
                    >
                      <td className="mono" data-testid={`standings-rank-${row.user_id}`}>
                        {row.rank !== null ? row.rank : "—"}
                      </td>
                      <td>
                        <div style={{ fontWeight: 600 }}>
                          {row.display_name}{" "}
                          {isAbsent ? (
                            <span className="contest-absent-pill">Absent</span>
                          ) : null}
                        </div>
                        <div className="muted-note mono" style={{ fontSize: 12 }}>
                          {row.username}
                        </div>
                      </td>
                      <td className="mono" style={{ fontWeight: 700 }} data-testid={`standings-total-${row.user_id}`}>
                        {row.blind_masked
                          ? "Hidden"
                          : standings.scoring_mode === "icpc"
                            ? row.solved_count ?? 0
                            : row.score ?? 0}
                      </td>
                      {standings.scoring_mode === "icpc" ? (
                        <td className="mono" data-testid={`standings-penalty-${row.user_id}`}>
                          {row.blind_masked ? "Hidden" : row.penalty ?? 0}
                        </td>
                      ) : null}
                      {standings.problems.map((col) => {
                        const cell = row.problems[col.label];
                        const display = formatStandingsCellDisplay(
                          cell,
                          standings.scoring_mode,
                          standings.start_at,
                        );
                        return (
                          <td
                            key={col.label}
                            className={`standings-cell standings-cell-${display.tone} mono`}
                            data-testid={`standings-cell-${row.user_id}-${col.label}`}
                          >
                            <div className="standings-cell-primary">{display.primary}</div>
                            {display.secondary ? (
                              <div className="standings-cell-secondary">{display.secondary}</div>
                            ) : null}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
