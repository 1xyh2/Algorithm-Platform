"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { ApiClientError, fetchTeachClasses, isAbortError } from "@/lib/api-client";
import {
  closeTeachAttendanceSession,
  createTeachAttendanceSession,
  downloadTeachClassAttendanceCsv,
  extendTeachAttendanceSession,
  fetchTeachAttendanceAuditLogs,
  fetchTeachAttendanceSessionDetail,
  fetchTeachClassAttendanceSessions,
  fetchTeachClassAttendanceSummary,
  overrideTeachAttendanceRecord,
  refreshTeachAttendanceCode,
} from "@/lib/attendance-api";
import {
  attendanceSessionBadgeClass,
  attendanceSessionStatusLabel,
  attendanceStatusBadgeClass,
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceAuditLogItem,
  type AttendanceRecordStatus,
  type AttendanceSessionDetail,
  type AttendanceSessionSummary,
  type ClassAttendanceSummary,
} from "@/lib/attendance-types";
import type { ClassDetail } from "@/lib/types";
import "./attendance-home.css";

interface OverrideDraft {
  status: AttendanceRecordStatus;
  note: string;
}

export function TeachAttendanceView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [classesLoadedScope, setClassesLoadedScope] = useState<string | null>(null);
  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);

  const [sessions, setSessions] = useState<AttendanceSessionSummary[]>([]);
  const [summary, setSummary] = useState<ClassAttendanceSummary | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<number | null>(null);
  const [sessionDetail, setSessionDetail] = useState<AttendanceSessionDetail | null>(null);
  const [auditLogs, setAuditLogs] = useState<AttendanceAuditLogItem[]>([]);
  const [overrideDrafts, setOverrideDrafts] = useState<Record<number, OverrideDraft>>({});

  const [titleInput, setTitleInput] = useState("");
  const [durationInput, setDurationInput] = useState("10");
  const [graceInput, setGraceInput] = useState("0");

  const [loadingClasses, setLoadingClasses] = useState(true);
  const [loadingClassData, setLoadingClassData] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const scopeEpochRef = useRef(0);
  const classesReqRef = useRef(0);
  const classDataReqRef = useRef(0);
  const sessionReqRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;
  const tz = summary?.timezone ?? actingOrg?.timezone ?? "Asia/Shanghai";

  const syncDraftsFromDetail = useCallback((detail: AttendanceSessionDetail) => {
    const next: Record<number, OverrideDraft> = {};
    for (const rec of detail.records) {
      next[rec.student_id] = {
        status: rec.status,
        note: rec.note ?? "",
      };
    }
    setOverrideDrafts(next);
  }, []);

  useEffect(() => {
    scopeEpochRef.current += 1;
    const epoch = scopeEpochRef.current;
    const reqId = ++classesReqRef.current;

    setClasses([]);
    setClassesLoadedScope(null);
    setSelectedClassId(null);
    setSessions([]);
    setSummary(null);
    setSelectedSessionId(null);
    setSessionDetail(null);
    setAuditLogs([]);
    setError(null);
    setFeedback(null);

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoadingClasses(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    setLoadingClasses(true);

    fetchTeachClasses(targetOrgId, controller.signal)
      .then((list) => {
        if (
          controller.signal.aborted ||
          reqId !== classesReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setClasses(list);
        setClassesLoadedScope(scopeKey);
        const defaultCls = list.find((c) => c.status === "active") ?? list[0] ?? null;
        setSelectedClassId(defaultCls ? defaultCls.id : null);
        setLoadingClasses(false);
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          reqId !== classesReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load classes");
        setLoadingClasses(false);
      });

    return () => {
      scopeEpochRef.current += 1;
      controller.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey]);

  const loadClassAttendance = useCallback(
    async (classId: number, preferredSessionId?: number | null, signal?: AbortSignal) => {
      const epoch = scopeEpochRef.current;
      const reqId = ++classDataReqRef.current;
      setLoadingClassData(true);
      try {
        const [sessionList, summaryData] = await Promise.all([
          fetchTeachClassAttendanceSessions(classId, targetOrgId, signal),
          fetchTeachClassAttendanceSummary(classId, targetOrgId, signal),
        ]);
        if (
          signal?.aborted ||
          reqId !== classDataReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setSessions(sessionList);
        setSummary(summaryData);
        setSelectedSessionId((currentId) => {
          const desired = preferredSessionId ?? currentId;
          if (desired && sessionList.some((s) => s.id === desired)) {
            return desired;
          }
          return sessionList[0]?.id ?? null;
        });
      } catch (err: unknown) {
        if (
          signal?.aborted ||
          reqId !== classDataReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load class attendance");
      } finally {
        if (!signal?.aborted && reqId === classDataReqRef.current && epoch === scopeEpochRef.current) {
          setLoadingClassData(false);
        }
      }
    },
    [targetOrgId],
  );

  useEffect(() => {
    setSessions([]);
    setSummary(null);
    setSelectedSessionId(null);
    setSessionDetail(null);
    setAuditLogs([]);
    if (selectedClassId === null || classesLoadedScope !== scopeKey) {
      return;
    }
    const controller = new AbortController();
    void loadClassAttendance(selectedClassId, null, controller.signal);
    return () => controller.abort();
  }, [selectedClassId, classesLoadedScope, scopeKey, loadClassAttendance]);

  const loadSessionDetail = useCallback(
    async (sessionId: number, signal?: AbortSignal) => {
      const epoch = scopeEpochRef.current;
      const reqId = ++sessionReqRef.current;
      try {
        const [detail, logs] = await Promise.all([
          fetchTeachAttendanceSessionDetail(sessionId, targetOrgId, signal),
          fetchTeachAttendanceAuditLogs(sessionId, targetOrgId, signal),
        ]);
        if (
          signal?.aborted ||
          reqId !== sessionReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setSessionDetail(detail);
        setAuditLogs(logs);
        syncDraftsFromDetail(detail);
      } catch (err: unknown) {
        if (
          signal?.aborted ||
          reqId !== sessionReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load session detail");
      }
    },
    [targetOrgId, syncDraftsFromDetail],
  );

  useEffect(() => {
    if (selectedSessionId === null) {
      setSessionDetail(null);
      setAuditLogs([]);
      return;
    }
    const controller = new AbortController();
    void loadSessionDetail(selectedSessionId, controller.signal);
    return () => controller.abort();
  }, [selectedSessionId, loadSessionDetail]);

  const handleCreateSession = async (event: FormEvent) => {
    event.preventDefault();
    if (selectedClassId === null) {
      return;
    }
    const duration = Number.parseInt(durationInput, 10);
    const grace = Number.parseInt(graceInput, 10);
    if (!Number.isInteger(duration) || duration < 1 || duration > 240) {
      setError("Duration must be between 1 and 240 minutes.");
      return;
    }
    if (!Number.isInteger(grace) || grace < 0 || grace > 120) {
      setError("Late grace window must be between 0 and 120 minutes.");
      return;
    }

    const epoch = scopeEpochRef.current;
    const scopedClassId = selectedClassId;
    const scopedOrgId = targetOrgId;
    setBusyAction("create");
    setError(null);
    setFeedback(null);
    try {
      const created = await createTeachAttendanceSession(
        scopedClassId,
        {
          title: titleInput.trim() || null,
          duration_minutes: duration,
          late_grace_minutes: grace,
        },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setTitleInput("");
      setSessionDetail(created);
      syncDraftsFromDetail(created);
      setSelectedSessionId(created.id);
      setAuditLogs([]);
      setFeedback(
        `Started Attendance Session #${created.id} with code ${created.checkin_code} (${created.counts.total_students} snapshotted students).`,
      );
      await loadClassAttendance(scopedClassId, created.id);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to start attendance session");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setBusyAction(null);
      }
    }
  };

  const handleSessionMutation = async (
    actionKey: string,
    fn: () => Promise<AttendanceSessionDetail>,
    successMsg: (updated: AttendanceSessionDetail) => string,
  ) => {
    if (selectedClassId === null || selectedSessionId === null) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedClassId = selectedClassId;
    setBusyAction(actionKey);
    setError(null);
    setFeedback(null);
    try {
      const updated = await fn();
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setSessionDetail(updated);
      syncDraftsFromDetail(updated);
      setFeedback(successMsg(updated));
      await loadClassAttendance(scopedClassId, updated.id);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Attendance update failed");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setBusyAction(null);
      }
    }
  };

  const handleOverrideSave = async (studentId: number, username: string) => {
    if (selectedClassId === null || selectedSessionId === null) {
      return;
    }
    const draft = overrideDrafts[studentId];
    if (!draft) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedClassId = selectedClassId;
    const scopedSessionId = selectedSessionId;
    const scopedOrgId = targetOrgId;
    setBusyAction(`override-${studentId}`);
    setError(null);
    setFeedback(null);
    try {
      await overrideTeachAttendanceRecord(
        scopedSessionId,
        studentId,
        { status: draft.status, note: draft.note.trim() || null },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(`Updated attendance for ${username} to ${draft.status} (audit logged).`);
      await Promise.all([
        loadSessionDetail(scopedSessionId),
        loadClassAttendance(scopedClassId, scopedSessionId),
      ]);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to override attendance");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setBusyAction(null);
      }
    }
  };

  const handleExportCsv = async () => {
    if (selectedClassId === null) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedClassId = selectedClassId;
    const scopedOrgId = targetOrgId;
    setBusyAction("export");
    setError(null);
    setFeedback(null);
    try {
      const { filename } = await downloadTeachClassAttendanceCsv(scopedClassId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(`Exported attendance matrix CSV (${filename}).`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to export attendance CSV");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setBusyAction(null);
      }
    }
  };

  const currentClass = classes.find((c) => c.id === selectedClassId) ?? null;

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Teaching · Attendance</h1>
          <p className="page-subtitle">
            Start timed class roll calls with snapshotted rosters, audited overrides, and CSV
            exports.
          </p>
        </div>

        {classes.length > 0 && selectedClassId !== null ? (
          <div className="row-actions">
            <select
              aria-label="Select class"
              data-testid="attendance-class-select"
              className="select"
              style={{ width: "auto", minWidth: 220 }}
              disabled={busyAction !== null}
              value={String(selectedClassId)}
              onChange={(e) => setSelectedClassId(Number.parseInt(e.target.value, 10))}
            >
              {classes.map((cls) => (
                <option key={cls.id} value={String(cls.id)}>
                  {cls.name} ({cls.student_count} students)
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn"
              disabled={busyAction !== null}
              data-testid="attendance-export-csv-btn"
              onClick={() => void handleExportCsv()}
            >
              {busyAction === "export" ? "Exporting..." : "Export Attendance CSV"}
            </button>
          </div>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg || loadingClasses ? (
        <section className="card" data-testid="attendance-loading">
          Loading attendance workspace...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="attendance management" />
      ) : (
        <>
          {error ? (
            <div className="alert alert-danger" role="alert">
              {error}
            </div>
          ) : null}
          {feedback ? (
            <div className="alert alert-success" role="status" data-testid="attendance-feedback">
              {feedback}
            </div>
          ) : null}

          {classes.length === 0 ? (
            <section className="card">
              <p style={{ margin: 0, color: "var(--text-secondary)" }}>
                No classes assigned yet. Assign or create a class before starting an attendance
                session.
              </p>
            </section>
          ) : (
            <>
              <section className="card" data-testid="start-session-form">
                <h2 className="section-heading">
                  Start New Attendance Session{currentClass ? ` · ${currentClass.name}` : ""}
                </h2>
                <form className="form-grid" onSubmit={(e) => void handleCreateSession(e)}>
                  <div className="field">
                    <label htmlFor="att-title">Session Title (Optional)</label>
                    <input
                      id="att-title"
                      className="input"
                      data-testid="attendance-title-input"
                      placeholder="e.g. Week 5 DP Lecture"
                      maxLength={128}
                      value={titleInput}
                      onChange={(e) => setTitleInput(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="att-duration">Duration (minutes)</label>
                    <input
                      id="att-duration"
                      type="number"
                      min={1}
                      max={240}
                      className="input"
                      data-testid="attendance-duration-input"
                      value={durationInput}
                      onChange={(e) => setDurationInput(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="att-grace">Late Grace Window (minutes)</label>
                    <input
                      id="att-grace"
                      type="number"
                      min={0}
                      max={120}
                      className="input"
                      data-testid="attendance-grace-input"
                      value={graceInput}
                      onChange={(e) => setGraceInput(e.target.value)}
                    />
                  </div>
                  <div className="field" style={{ justifyContent: "flex-end" }}>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={busyAction !== null || currentClass?.status === "archived"}
                      data-testid="start-attendance-session-btn"
                    >
                      {busyAction === "create" ? "Starting..." : "Start Attendance Session"}
                    </button>
                  </div>
                </form>
              </section>

              <div className="split-layout">
                <section className="card">
                  <div className="card-header-row">
                    <h2 className="section-heading" style={{ marginBottom: 0 }}>
                      Sessions ({sessions.length})
                    </h2>
                    {loadingClassData ? <span className="badge">Syncing...</span> : null}
                  </div>
                  {sessions.length === 0 ? (
                    <p className="muted-note">No attendance sessions started for this class.</p>
                  ) : (
                    <div className="section-stack" style={{ gap: 8 }}>
                      {sessions.map((sess) => (
                        <button
                          key={sess.id}
                          type="button"
                          className={`class-list-item${selectedSessionId === sess.id ? " active" : ""}`}
                          data-testid={`session-list-item-${sess.id}`}
                          onClick={() => setSelectedSessionId(sess.id)}
                        >
                          <div className="card-header-row" style={{ marginBottom: 0 }}>
                            <strong>#{sess.id}{sess.title ? ` · ${sess.title}` : ""}</strong>
                            <span
                              className={attendanceSessionBadgeClass(
                                sess.status,
                                sess.is_active_window,
                              )}
                            >
                              {attendanceSessionStatusLabel(sess.status, sess.is_active_window)}
                            </span>
                          </div>
                          <div className="muted-note">
                            {formatUtcTimestamp(sess.opens_at, tz)}
                          </div>
                          <div className="muted-note mono">
                            P:{sess.counts.present} L:{sess.counts.late} E:{sess.counts.excused} A:
                            {sess.counts.absent} · {formatAttendanceRate(sess.counts.attendance_rate)}
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </section>

                <div className="section-stack">
                  {sessionDetail ? (
                    <>
                      <section className="card" data-testid="attendance-session-detail">
                        <div className="card-header-row">
                          <div>
                            <h2 className="section-heading" style={{ marginBottom: 2 }}>
                              Session #{sessionDetail.id}
                              {sessionDetail.title ? ` · ${sessionDetail.title}` : ""}
                            </h2>
                            <p className="muted-note">
                              Opens {formatUtcTimestamp(sessionDetail.opens_at, tz)} · Closes{" "}
                              {formatUtcTimestamp(sessionDetail.closes_at, tz)} · Late until{" "}
                              {formatUtcTimestamp(sessionDetail.late_until, tz)}
                            </p>
                          </div>
                          <span
                            className={attendanceSessionBadgeClass(
                              sessionDetail.status,
                              sessionDetail.is_active_window,
                            )}
                            data-testid="attendance-session-status"
                          >
                            {attendanceSessionStatusLabel(
                              sessionDetail.status,
                              sessionDetail.is_active_window,
                            )}
                          </span>
                        </div>

                        <div
                          className="row-actions"
                          style={{ justifyContent: "space-between", marginBottom: 16 }}
                        >
                          <div className="row-actions">
                            <span className="stat-label">Check-in Code</span>
                            <div
                              className="checkin-code-display"
                              data-testid="attendance-checkin-code"
                            >
                              {sessionDetail.checkin_code}
                            </div>
                          </div>
                          <div className="row-actions">
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={
                                busyAction !== null || sessionDetail.status === "closed"
                              }
                              data-testid="attendance-refresh-code-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  "refresh-code",
                                  () =>
                                    refreshTeachAttendanceCode(sessionDetail.id, targetOrgId),
                                  (u) => `Refreshed check-in code to ${u.checkin_code}.`,
                                )
                              }
                            >
                              Refresh Code
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={
                                busyAction !== null || sessionDetail.status === "closed"
                              }
                              data-testid="attendance-extend-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  "extend",
                                  () =>
                                    extendTeachAttendanceSession(
                                      sessionDetail.id,
                                      { extend_minutes: 5 },
                                      targetOrgId,
                                    ),
                                  () => "Extended check-in window by 5 minutes.",
                                )
                              }
                            >
                              Extend +5m
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={
                                busyAction !== null || sessionDetail.status === "closed"
                              }
                              data-testid="attendance-close-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  "close",
                                  () =>
                                    closeTeachAttendanceSession(sessionDetail.id, targetOrgId),
                                  () => `Closed Attendance Session #${sessionDetail.id}.`,
                                )
                              }
                            >
                              Close Session
                            </button>
                          </div>
                        </div>

                        <div className="card-grid" style={{ marginBottom: 16 }}>
                          <div className="limit-chip">
                            <span className="stat-label">Present</span>
                            <strong>{sessionDetail.counts.present}</strong>
                          </div>
                          <div className="limit-chip">
                            <span className="stat-label">Late</span>
                            <strong>{sessionDetail.counts.late}</strong>
                          </div>
                          <div className="limit-chip">
                            <span className="stat-label">Excused</span>
                            <strong>{sessionDetail.counts.excused}</strong>
                          </div>
                          <div className="limit-chip">
                            <span className="stat-label">Absent</span>
                            <strong>{sessionDetail.counts.absent}</strong>
                          </div>
                          <div className="limit-chip">
                            <span className="stat-label">Rate</span>
                            <strong>
                              {formatAttendanceRate(sessionDetail.counts.attendance_rate)}
                            </strong>
                          </div>
                        </div>

                        <h3 className="section-heading" style={{ fontSize: 14 }}>
                          Snapshotted Roster ({sessionDetail.records.length})
                        </h3>
                        {sessionDetail.records.length === 0 ? (
                          <p className="muted-note">
                            No active students were enrolled when this session started.
                          </p>
                        ) : (
                          <div className="table-wrap">
                            <table
                              className="data-table"
                              data-testid="attendance-records-table"
                            >
                              <thead>
                                <tr>
                                  <th>Student</th>
                                  <th>Status</th>
                                  <th>Checked In</th>
                                  <th>Manual Override</th>
                                </tr>
                              </thead>
                              <tbody>
                                {sessionDetail.records.map((rec) => {
                                  const draft = overrideDrafts[rec.student_id] ?? {
                                    status: rec.status,
                                    note: rec.note ?? "",
                                  };
                                  return (
                                    <tr
                                      key={rec.student_id}
                                      data-testid={`attendance-record-row-${rec.username}`}
                                    >
                                      <td>
                                        <strong>{rec.display_name}</strong>
                                        <div className="mono muted-note">{rec.username}</div>
                                      </td>
                                      <td>
                                        <span className={attendanceStatusBadgeClass(rec.status)}>
                                          {rec.status}
                                        </span>
                                        {rec.note ? (
                                          <div className="muted-note">{rec.note}</div>
                                        ) : null}
                                      </td>
                                      <td className="mono" style={{ fontSize: 12 }}>
                                        {formatUtcTimestamp(rec.checked_in_at, tz)}
                                      </td>
                                      <td>
                                        <div className="row-actions">
                                          <select
                                            aria-label={`Override status for ${rec.username}`}
                                            data-testid={`override-status-${rec.username}`}
                                            className="inline-input"
                                            value={draft.status}
                                            onChange={(e) =>
                                              setOverrideDrafts((prev) => ({
                                                ...prev,
                                                [rec.student_id]: {
                                                  ...draft,
                                                  status: e.target.value as AttendanceRecordStatus,
                                                },
                                              }))
                                            }
                                          >
                                            <option value="present">present</option>
                                            <option value="late">late</option>
                                            <option value="excused">excused</option>
                                            <option value="absent">absent</option>
                                          </select>
                                          <input
                                            type="text"
                                            className="inline-input"
                                            style={{ width: 150 }}
                                            placeholder="Optional note"
                                            aria-label={`Override note for ${rec.username}`}
                                            data-testid={`override-note-${rec.username}`}
                                            value={draft.note}
                                            onChange={(e) =>
                                              setOverrideDrafts((prev) => ({
                                                ...prev,
                                                [rec.student_id]: {
                                                  ...draft,
                                                  note: e.target.value,
                                                },
                                              }))
                                            }
                                          />
                                          <button
                                            type="button"
                                            className="btn btn-sm btn-primary"
                                            disabled={busyAction !== null}
                                            data-testid={`override-save-${rec.username}`}
                                            onClick={() =>
                                              void handleOverrideSave(
                                                rec.student_id,
                                                rec.username,
                                              )
                                            }
                                          >
                                            Save
                                          </button>
                                        </div>
                                      </td>
                                    </tr>
                                  );
                                })}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </section>

                      <section className="card" data-testid="attendance-audit-logs">
                        <h3 className="section-heading" style={{ fontSize: 15 }}>
                          Manual Override Audit Log ({auditLogs.length})
                        </h3>
                        {auditLogs.length === 0 ? (
                          <p className="muted-note">No manual overrides recorded for this session.</p>
                        ) : (
                          <div className="table-wrap">
                            <table className="data-table">
                              <thead>
                                <tr>
                                  <th>Time</th>
                                  <th>Actor</th>
                                  <th>Student</th>
                                  <th>Change</th>
                                  <th>Note</th>
                                </tr>
                              </thead>
                              <tbody>
                                {auditLogs.map((log) => (
                                  <tr key={log.id} data-testid={`audit-log-row-${log.id}`}>
                                    <td className="mono" style={{ fontSize: 12 }}>
                                      {formatUtcTimestamp(log.created_at, tz)}
                                    </td>
                                    <td className="mono">{log.actor_username}</td>
                                    <td>
                                      {log.student_display_name}{" "}
                                      <span className="mono muted-note">
                                        ({log.student_username})
                                      </span>
                                    </td>
                                    <td className="mono">
                                      {log.from_status} → {log.to_status}
                                    </td>
                                    <td>{log.note ?? "—"}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </section>
                    </>
                  ) : (
                    <section className="card">
                      <p className="muted-note">
                        Select an attendance session on the left or start a new session above.
                      </p>
                    </section>
                  )}
                </div>
              </div>

              {summary ? (
                <section className="card" data-testid="attendance-summary-table">
                  <div className="card-header-row">
                    <div>
                      <h2 className="section-heading" style={{ marginBottom: 2 }}>
                        Class Attendance Summary · {summary.class_name}
                      </h2>
                      <p className="muted-note">
                        Formula: (present + late) / (total_sessions - excused). Displays — when all
                        sessions are excused or no sessions exist.
                      </p>
                    </div>
                    <span className="badge badge-accent">
                      Overall Rate: {formatAttendanceRate(summary.attendance_rate)}
                    </span>
                  </div>

                  {summary.students.length === 0 ? (
                    <p className="muted-note">No student attendance records yet.</p>
                  ) : (
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Student</th>
                            <th>Present</th>
                            <th>Late</th>
                            <th>Excused</th>
                            <th>Absent</th>
                            <th>Total</th>
                            <th>Rate</th>
                          </tr>
                        </thead>
                        <tbody>
                          {summary.students.map((st) => (
                            <tr
                              key={st.student_id}
                              data-testid={`attendance-summary-row-${st.username}`}
                            >
                              <td>
                                <strong>{st.display_name}</strong>{" "}
                                <span className="mono muted-note">({st.username})</span>
                                {!st.is_currently_enrolled ? (
                                  <span className="badge" style={{ marginLeft: 6 }}>
                                    Historical
                                  </span>
                                ) : null}
                              </td>
                              <td className="mono">{st.present}</td>
                              <td className="mono">{st.late}</td>
                              <td className="mono">{st.excused}</td>
                              <td className="mono">{st.absent}</td>
                              <td className="mono">{st.total_sessions}</td>
                              <td
                                className="mono"
                                data-testid={`attendance-rate-${st.username}`}
                              >
                                {formatAttendanceRate(st.attendance_rate)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              ) : null}
            </>
          )}
        </>
      )}
    </div>
  );
}
