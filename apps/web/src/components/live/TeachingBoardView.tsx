"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { BroadcastStageController } from "@/components/live/BroadcastStageController";
import { FocusDrawer } from "@/components/live/FocusDrawer";
import { LinkedAttendanceModal } from "@/components/live/LinkedAttendanceModal";
import { LiveGridPanel } from "@/components/live/LiveGridPanel";
import { WhiteboardStageSlot } from "@/components/live/WhiteboardStageSlot";
import { ApiClientError, fetchTeachClasses, isAbortError } from "@/lib/api-client";
import type { AttendanceSessionDetail } from "@/lib/attendance-types";
import {
  buildLiveSessionWsUrl,
  createLiveSession,
  createManualWhiteboardSnapshot,
  endLiveSession,
  fetchActiveLiveSessions,
  fetchClassWhiteboardSnapshots,
  type LiveSessionSummary,
  type WhiteboardSnapshotSummary,
} from "@/lib/live-session-api";
import {
  computeEffectiveFocusedStudentId,
  computeGridSubscribeStudentIds,
  createInitialLiveSessionState,
  filterAndPaginateRoster,
  formatStageDisplayLabel,
  reduceLiveSessionState,
  shouldSendFocusSet,
  type BoardWorkspaceMode,
  type FocusSyncKey,
  type GridFilterMode,
  type LiveSessionAction,
  type LiveSessionClientState,
  type StageMode,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";
import type { ClassDetail } from "@/lib/types";

import "./live.css";

function sessionReducer(
  state: LiveSessionClientState,
  action: LiveSessionAction,
): LiveSessionClientState {
  return reduceLiveSessionState(state, action, Date.now());
}

export function TeachingBoardView({ initialClassId }: { initialClassId?: number }) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;

  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [activeSessions, setActiveSessions] = useState<LiveSessionSummary[]>([]);
  const [snapshots, setSnapshots] = useState<WhiteboardSnapshotSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [pageError, setPageError] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);

  const [startTitle, setStartTitle] = useState("");
  const [resumeSnapshotId, setResumeSnapshotId] = useState<string>("");
  const [startWithAttendance, setStartWithAttendance] = useState(false);
  const [startAttendanceDuration, setStartAttendanceDuration] = useState("10");
  const [startAttendanceGrace, setStartAttendanceGrace] = useState("2");
  const [startingSession, setStartingSession] = useState(false);
  const [endingSession, setEndingSession] = useState(false);

  const [linkedAttendanceOpen, setLinkedAttendanceOpen] = useState(false);
  const [linkedAttendanceDetail, setLinkedAttendanceDetail] =
    useState<AttendanceSessionDetail | null>(null);
  const [linkedAttendanceIdOverride, setLinkedAttendanceIdOverride] = useState<number | null>(null);

  const [workspaceMode, setWorkspaceMode] = useState<BoardWorkspaceMode>("grid");
  const [gridFilter, setGridFilter] = useState<GridFilterMode>("all");
  const [gridPage, setGridPage] = useState(1);
  const [focusedStudentId, setFocusedStudentId] = useState<number | null>(null);
  const [typingTickMs, setTypingTickMs] = useState(() => Date.now());

  const [liveState, dispatch] = useReducer(sessionReducer, undefined, createInitialLiveSessionState);
  const wsClientRef = useRef<LiveSessionWsClient | null>(null);
  const lastSentFocusRef = useRef<FocusSyncKey | null>(null);
  const lastSentGridSubRef = useRef<{
    publicId: string;
    stateSyncGeneration: number;
    idsKey: string;
  } | null>(null);

  const loadClassesAndSessions = useCallback(
    async (signal?: AbortSignal) => {
      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setClasses([]);
        setActiveSessions([]);
        setLoading(!needsActingOrg);
        return;
      }
      setLoading(true);
      setPageError(null);
      try {
        const [classList, activeList] = await Promise.all([
          fetchTeachClasses(targetOrgId, signal),
          fetchActiveLiveSessions(targetOrgId, signal),
        ]);
        if (signal?.aborted) {
          return;
        }
        const activeClasses = classList.filter((cls) => cls.status === "active");
        setClasses(activeClasses);
        setActiveSessions(activeList);
        setSelectedClassId((prev) => {
          const preferred = prev ?? initialClassId;
          if (preferred !== undefined) {
            return activeClasses.some((c) => c.id === preferred) ? preferred : null;
          }
          if (activeList.length > 0 && activeClasses.some((c) => c.id === activeList[0].class_id)) {
            return activeList[0].class_id;
          }
          return activeClasses[0]?.id ?? null;
        });
        setLoading(false);
      } catch (err: unknown) {
        if (signal?.aborted || isAbortError(err)) {
          return;
        }
        setPageError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load teaching classes and live sessions",
        );
        setLoading(false);
      }
    },
    [initialClassId, needsActingOrg, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadClassesAndSessions(controller.signal);
    return () => controller.abort();
  }, [loadClassesAndSessions]);

  const selectedClass = useMemo(
    () => classes.find((cls) => cls.id === selectedClassId) ?? null,
    [classes, selectedClassId],
  );

  const activeSession = useMemo(
    () =>
      selectedClassId !== null
        ? (activeSessions.find(
            (sess) => sess.class_id === selectedClassId && sess.status === "active",
          ) ?? null)
        : null,
    [activeSessions, selectedClassId],
  );

  useEffect(() => {
    if (selectedClassId === null || activeSession !== null) {
      setSnapshots([]);
      return;
    }
    const controller = new AbortController();
    fetchClassWhiteboardSnapshots(selectedClassId, targetOrgId, controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) {
          setSnapshots(list);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setSnapshots([]);
        }
      });
    return () => controller.abort();
  }, [activeSession, selectedClassId, targetOrgId]);

  const activePublicId = activeSession?.public_id ?? null;
  useEffect(() => {
    wsClientRef.current?.disconnect();
    wsClientRef.current = null;
    lastSentFocusRef.current = null;
    lastSentGridSubRef.current = null;
    dispatch({ kind: "local.reset" });
    setFocusedStudentId(null);
    setGridPage(1);
    setGridFilter("all");
    setWorkspaceMode("grid");
    setLinkedAttendanceDetail(null);
    setLinkedAttendanceIdOverride(null);

    if (!activePublicId) {
      return;
    }

    const client = new LiveSessionWsClient({
      url: buildLiveSessionWsUrl(activePublicId, targetOrgId),
      onAction: (action) => dispatch(action),
    });
    wsClientRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      if (wsClientRef.current === client) {
        wsClientRef.current = null;
      }
    };
  }, [activePublicId, targetOrgId]);

  useEffect(() => {
    if (liveState.ended && activePublicId) {
      setActiveSessions((prev) => prev.filter((s) => s.public_id !== activePublicId));
      setStatusNotice(`Live session ended (${liveState.endReason ?? "manual"}).`);
    }
  }, [activePublicId, liveState.endReason, liveState.ended]);

  const rosterList = useMemo(
    () => Object.values(liveState.rosterByStudentId),
    [liveState.rosterByStudentId],
  );

  const hasTypingSignals = useMemo(
    () =>
      Object.keys(liveState.lastTypingAtByStudentId).length > 0 ||
      rosterList.some((item) => item.last_code_at !== null),
    [liveState.lastTypingAtByStudentId, rosterList],
  );

  useEffect(() => {
    if (!activePublicId || workspaceMode !== "grid" || !hasTypingSignals) {
      return;
    }
    const timer = window.setInterval(() => {
      setTypingTickMs(Date.now());
    }, 2000);
    return () => window.clearInterval(timer);
  }, [activePublicId, hasTypingSignals, workspaceMode]);

  const gridView = useMemo(
    () =>
      filterAndPaginateRoster(rosterList, {
        filter: gridFilter,
        page: gridPage,
        lastTypingAtByStudentId: liveState.lastTypingAtByStudentId,
        nowMs: Math.max(Date.now(), typingTickMs),
      }),
    [gridFilter, gridPage, liveState.lastTypingAtByStudentId, rosterList, typingTickMs],
  );

  useEffect(() => {
    if (gridPage !== gridView.page) {
      setGridPage(gridView.page);
    }
  }, [gridPage, gridView.page]);

  const desiredGridSubscribeIds = useMemo(
    () => computeGridSubscribeStudentIds(workspaceMode, gridView.visibleStudentIds),
    [gridView.visibleStudentIds, workspaceMode],
  );
  const subscribedIdsKey = desiredGridSubscribeIds.join(",");
  useEffect(() => {
    if (
      !activePublicId ||
      liveState.connectionStatus !== "connected" ||
      liveState.stateSyncGeneration <= 0
    ) {
      return;
    }
    const prev = lastSentGridSubRef.current;
    if (
      prev &&
      prev.publicId === activePublicId &&
      prev.stateSyncGeneration === liveState.stateSyncGeneration &&
      prev.idsKey === subscribedIdsKey
    ) {
      return;
    }
    lastSentGridSubRef.current = {
      publicId: activePublicId,
      stateSyncGeneration: liveState.stateSyncGeneration,
      idsKey: subscribedIdsKey,
    };
    wsClientRef.current?.sendGridSubscribe(desiredGridSubscribeIds);
  }, [
    activePublicId,
    desiredGridSubscribeIds,
    liveState.connectionStatus,
    liveState.stateSyncGeneration,
    subscribedIdsKey,
  ]);

  const focusedStudentInRoster =
    focusedStudentId !== null && Boolean(liveState.rosterByStudentId[focusedStudentId]);

  useEffect(() => {
    if (focusedStudentId !== null && !focusedStudentInRoster) {
      setFocusedStudentId(null);
    }
  }, [focusedStudentId, focusedStudentInRoster]);

  const effectiveFocusedStudentId = computeEffectiveFocusedStudentId({
    workspaceMode,
    focusedStudentId,
    stageStudentId: liveState.stage.student_id,
    rosterByStudentId: liveState.rosterByStudentId,
  });

  useEffect(() => {
    if (
      !activePublicId ||
      liveState.connectionStatus !== "connected" ||
      liveState.stateSyncGeneration <= 0
    ) {
      return;
    }
    const nextKey: FocusSyncKey = {
      publicId: activePublicId,
      stateSyncGeneration: liveState.stateSyncGeneration,
      studentId: effectiveFocusedStudentId,
    };
    const shouldSend = shouldSendFocusSet(lastSentFocusRef.current, nextKey);
    lastSentFocusRef.current = nextKey;
    if (shouldSend) {
      wsClientRef.current?.sendFocusSet(effectiveFocusedStudentId);
    }
  }, [
    activePublicId,
    effectiveFocusedStudentId,
    liveState.connectionStatus,
    liveState.stateSyncGeneration,
  ]);

  const handleStartSession = async () => {
    if (selectedClassId === null) {
      return;
    }
    setStartingSession(true);
    setPageError(null);
    setStatusNotice(null);
    try {
      const parsedSnapshotId = resumeSnapshotId ? Number.parseInt(resumeSnapshotId, 10) : null;
      const created = await createLiveSession(
        {
          class_id: selectedClassId,
          title: startTitle.trim() || null,
          resume_snapshot_id:
            parsedSnapshotId && Number.isInteger(parsedSnapshotId) ? parsedSnapshotId : null,
          create_attendance_session: startWithAttendance
            ? {
                title: startTitle.trim() || null,
                duration_minutes: Math.min(
                  240,
                  Math.max(1, Number.parseInt(startAttendanceDuration, 10) || 10),
                ),
                late_grace_minutes: Math.min(
                  120,
                  Math.max(0, Number.parseInt(startAttendanceGrace, 10) || 0),
                ),
              }
            : null,
        },
        targetOrgId,
      );
      setActiveSessions((prev) => [
        created,
        ...prev.filter((s) => s.public_id !== created.public_id && s.class_id !== created.class_id),
      ]);
      if (created.attendance_session) {
        setLinkedAttendanceDetail(created.attendance_session);
        setLinkedAttendanceIdOverride(created.attendance_session.id);
      }
      setStartTitle("");
      setResumeSnapshotId("");
      setStatusNotice(`Live session started for ${created.class_name}.`);
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.code === "LIVE_SESSION_ALREADY_ACTIVE") {
        await loadClassesAndSessions();
        setStatusNotice("Joined existing active live session for this class.");
      } else {
        setPageError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to start live session",
        );
      }
    } finally {
      setStartingSession(false);
    }
  };

  const handleEndSession = async () => {
    if (!activeSession) {
      return;
    }
    setEndingSession(true);
    setPageError(null);
    try {
      await endLiveSession(activeSession.public_id, targetOrgId);
      setActiveSessions((prev) => prev.filter((s) => s.public_id !== activeSession.public_id));
      setStatusNotice("Live session ended cleanly.");
    } catch (err: unknown) {
      setPageError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to end live session",
      );
    } finally {
      setEndingSession(false);
    }
  };

  const handleSaveSnapshot = async (label?: string, preview?: string) => {
    if (!activeSession) {
      return;
    }
    setPageError(null);
    try {
      const snap = await createManualWhiteboardSnapshot(
        activeSession.public_id,
        { label: label ?? null, preview_asset_id: preview },
        targetOrgId,
      );
      setStatusNotice(`Saved whiteboard snapshot #${snap.id} (${snap.page_count} page(s)).`);
    } catch (err: unknown) {
      setPageError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to save whiteboard snapshot",
      );
      throw err;
    }
  };

  const handleSetStage = useCallback(
    (mode: StageMode, options?: { studentId?: number | null; anonymous?: boolean }) => {
      wsClientRef.current?.sendStageSet(mode, options);
    },
    [],
  );

  if (needsActingOrg) {
    return (
      <div className="app-main">
        <ActingOrgRequiredCard scopeLabel="Teaching Board" />
      </div>
    );
  }

  if (loading) {
    return (
      <div className="app-main" data-testid="teaching-board-view">
        <div className="card">
          <p className="muted-note">Loading Teaching Board...</p>
        </div>
      </div>
    );
  }

  const effectiveLinkedAttendanceId =
    linkedAttendanceIdOverride ?? activeSession?.attendance_session_id ?? null;

  const focusedStudent =
    focusedStudentId !== null ? (liveState.rosterByStudentId[focusedStudentId] ?? null) : null;
  const splitTargetStudent =
    focusedStudent ??
    (liveState.stage.student_id !== null
      ? (liveState.rosterByStudentId[liveState.stage.student_id] ?? null)
      : null) ??
    rosterList[0] ??
    null;

  return (
    <div className="tb-root" data-testid="teaching-board-view">
      {activeSession ? (
        <div className="tb-state-ribbon" data-testid="teaching-board-state-ribbon">
          <div className="tb-ribbon-group">
            <span className="tb-kv">
              <span className="tb-kv-k">ws:</span>
              <span className="tb-kv-v" data-testid="tb-ws-status">
                {liveState.connectionStatus}
              </span>
            </span>
            <span className="tb-kv">
              <span className="tb-kv-k">local_view:</span>
              <span className="tb-kv-v" data-testid="tb-local-view">
                {workspaceMode}
                {focusedStudent ? ` · focus:${focusedStudent.username}` : ""}
              </span>
            </span>
            <span className="tb-kv">
              <span className="tb-kv-k">broadcast_stage:</span>
              <span
                className={`tb-kv-v${liveState.stage.mode !== "idle" ? " onair" : ""}`}
                data-testid="tb-broadcast-state"
              >
                {liveState.stage.mode}
                {liveState.stage.mode === "showcase_code" || liveState.stage.mode === "split"
                  ? ` (${formatStageDisplayLabel(liveState.stage)}${liveState.stage.anonymous ? ", anon" : ""})`
                  : ""}
              </span>
            </span>
            <span className="tb-kv">
              <span className="tb-kv-k">sharing:</span>
              <span className="tb-kv-v" data-testid="tb-sharing-count">
                {rosterList.length}
              </span>
            </span>
          </div>
          <div className="tb-ribbon-group">
            <span className="tb-kv">
              <span className="tb-kv-k">session:</span>
              <span className="tb-kv-v" data-testid="tb-session-public-id">
                {activeSession.public_id}
              </span>
            </span>
          </div>
        </div>
      ) : null}

      <div className="tb-topbar">
        <div className="tb-topbar-group">
          <span
            className={`tb-dot ${activeSession ? "tb-dot-live" : "tb-dot-warn"}`}
            aria-hidden="true"
          />
          <select
            aria-label="Select teaching class"
            className="select"
            data-testid="teach-board-class-select"
            value={selectedClassId !== null ? String(selectedClassId) : ""}
            onChange={(event) => {
              const nextId = Number.parseInt(event.target.value, 10);
              if (Number.isInteger(nextId) && nextId > 0) {
                setSelectedClassId(nextId);
              }
            }}
          >
            {selectedClassId === null && classes.length > 0 && <option value="" disabled>Select a class</option>}
            {classes.length === 0 ? (
              <option value="">No active classes</option>
            ) : (
              classes.map((cls) => {
                const isLive = activeSessions.some(
                  (s) => s.class_id === cls.id && s.status === "active",
                );
                return (
                  <option key={cls.id} value={String(cls.id)}>
                    {cls.name} ({cls.student_count} students){isLive ? " · LIVE" : ""}
                  </option>
                );
              })
            )}
          </select>
          <span className="tb-route-pill">/teach/board</span>
        </div>

        {activeSession ? (
          <div className="tb-topbar-group">
            <div className="tb-segmented" role="tablist" aria-label="Teaching board workspace mode">
              <button
                type="button"
                role="tab"
                aria-selected={workspaceMode === "grid"}
                className={workspaceMode === "grid" ? "active" : ""}
                data-testid="board-mode-grid"
                onClick={() => setWorkspaceMode("grid")}
              >
                Grid ({rosterList.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={workspaceMode === "whiteboard"}
                className={workspaceMode === "whiteboard" ? "active" : ""}
                data-testid="board-mode-whiteboard"
                onClick={() => setWorkspaceMode("whiteboard")}
              >
                Whiteboard
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={workspaceMode === "split"}
                className={workspaceMode === "split" ? "active" : ""}
                data-testid="board-mode-split"
                onClick={() => setWorkspaceMode("split")}
              >
                Split
              </button>
            </div>
          </div>
        ) : null}

        <div className="tb-topbar-group">
          {activeSession ? (
            <>
              <button
                type="button"
                className="tb-btn"
                data-testid="open-attendance-modal-btn"
                onClick={() => setLinkedAttendanceOpen(true)}
              >
                {effectiveLinkedAttendanceId !== null
                  ? `Attendance #${effectiveLinkedAttendanceId}`
                  : "Start Attendance"}
              </button>
              <button
                type="button"
                className="tb-btn tb-btn-danger-soft"
                data-testid="end-live-session-btn"
                disabled={endingSession}
                onClick={() => void handleEndSession()}
              >
                {endingSession ? "Ending..." : "End Session"}
              </button>
              <BroadcastStageController
                stage={liveState.stage}
                roster={rosterList}
                focusedStudentId={focusedStudentId}
                onSetStage={handleSetStage}
              />
            </>
          ) : (
            <button
              type="button"
              className="tb-btn"
              onClick={() => void loadClassesAndSessions()}
            >
              Refresh
            </button>
          )}
        </div>
      </div>

      {pageError ? (
        <div
          className="alert alert-danger"
          role="alert"
          style={{ margin: "10px 14px 0" }}
          data-testid="teaching-board-error"
        >
          {pageError}
        </div>
      ) : null}

      {liveState.lastError ? (
        <div
          className="alert alert-danger"
          role="alert"
          style={{
            margin: "10px 14px 0",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
          data-testid="teaching-board-ws-error"
        >
          <span>
            <strong>{liveState.lastError.code}:</strong> {liveState.lastError.message}
          </span>
          <button
            type="button"
            className="tb-btn tb-btn-xs"
            onClick={() => dispatch({ kind: "local.clear_error" })}
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {statusNotice ? (
        <div
          className="alert alert-success"
          role="status"
          style={{
            margin: "10px 14px 0",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
          data-testid="teaching-board-notice"
        >
          <span>{statusNotice}</span>
          <button
            type="button"
            className="tb-btn tb-btn-xs"
            onClick={() => setStatusNotice(null)}
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {!activeSession ? (
        <div className="tb-launch-wrap">
          <div className="tb-launch-card" data-testid="start-live-session-panel">
            <div>
              <h1 style={{ margin: "0 0 4px", fontSize: 19 }}>Start Live Teaching Session</h1>
              <p className="muted-note" style={{ margin: 0 }}>
                Monitor 1–60 opt-in students, inspect and annotate code privately, run teacher
                Custom Run diagnostics, and publish a decoupled Broadcast Stage to{" "}
                <span className="mono">/live/[sessionId]</span>.
              </p>
            </div>

            {selectedClass ? (
              <>
                <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                  <span>Session Title (optional)</span>
                  <input
                    type="text"
                    className="input"
                    data-testid="live-session-title-input"
                    placeholder={`e.g. ${selectedClass.name} Live Lab`}
                    value={startTitle}
                    onChange={(event) => setStartTitle(event.target.value)}
                  />
                </label>

                <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                  <span>Resume Whiteboard Snapshot (optional, last 30 days)</span>
                  <select
                    className="select"
                    data-testid="live-session-resume-snapshot-select"
                    value={resumeSnapshotId}
                    onChange={(event) => setResumeSnapshotId(event.target.value)}
                  >
                    <option value="">Start with a blank whiteboard</option>
                    {snapshots.map((snap) => (
                      <option key={snap.id} value={String(snap.id)}>
                        #{snap.id} · {snap.label || snap.snapshot_type} ({snap.page_count}p ·{" "}
                        {new Date(snap.created_at).toLocaleString()})
                      </option>
                    ))}
                  </select>
                </label>
                {selectedClassId && snapshots.length > 0 && <Link href={`/classes/${selectedClassId}/whiteboard-snapshots`}>Review whiteboard snapshots</Link>}

                <div
                  style={{
                    border: "1px solid var(--border)",
                    borderRadius: 8,
                    padding: 12,
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 8,
                  }}
                >
                  <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                    <input
                      type="checkbox"
                      data-testid="start-with-attendance-checkbox"
                      checked={startWithAttendance}
                      onChange={(event) => setStartWithAttendance(event.target.checked)}
                    />
                    <strong>Also start linked Attendance Session</strong>
                  </label>
                  {startWithAttendance ? (
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                        <span>Duration (minutes)</span>
                        <input
                          type="number"
                          className="input"
                          min={1}
                          max={240}
                          value={startAttendanceDuration}
                          onChange={(event) => setStartAttendanceDuration(event.target.value)}
                        />
                      </label>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                        <span>Late grace (minutes)</span>
                        <input
                          type="number"
                          className="input"
                          min={0}
                          max={120}
                          value={startAttendanceGrace}
                          onChange={(event) => setStartAttendanceGrace(event.target.value)}
                        />
                      </label>
                    </div>
                  ) : null}
                </div>

                <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                  <button
                    type="button"
                    className="tb-btn tb-btn-primary"
                    data-testid="start-live-session-btn"
                    disabled={startingSession}
                    onClick={() => void handleStartSession()}
                  >
                    {startingSession ? "Starting..." : `Start Live Session for ${selectedClass.name}`}
                  </button>
                </div>
              </>
            ) : (
              <p className="muted-note">
                {initialClassId !== undefined
                  ? "The requested class is unavailable."
                  : "You are not assigned to any active class yet. Create or assign a class first."}
              </p>
            )}
          </div>
        </div>
      ) : workspaceMode === "whiteboard" ? (
        <div className="tb-workspace-body">
          <WhiteboardStageSlot key={liveState.stateSyncGeneration}
            session={
              liveState.session ?? {
                id: activeSession.id,
                public_id: activeSession.public_id,
                org_id: activeSession.org_id,
                class_id: activeSession.class_id,
                class_name: activeSession.class_name,
                title: activeSession.title,
                status: activeSession.status,
                started_at: activeSession.started_at,
              }
            }
            wsClient={wsClientRef.current}
            whiteboard={liveState.whiteboard}
            mode="whiteboard"
            isOnAir={
              liveState.stage.mode === "whiteboard" || liveState.stage.mode === "split"
            }
            onSaveSnapshot={handleSaveSnapshot}
            onToggleBroadcastWhiteboard={() =>
              handleSetStage(liveState.stage.mode === "whiteboard" ? "idle" : "whiteboard")
            }
          />
        </div>
      ) : workspaceMode === "split" ? (
        <div className="tb-split-panes" data-testid="board-split-view">
          {splitTargetStudent ? (
            <FocusDrawer
              inline
              sessionPublicId={activeSession.public_id}
              student={splitTargetStudent}
              snapshot={liveState.codeByStudentId[splitTargetStudent.student_id] ?? null}
              annotations={liveState.annotationsByStudentId[splitTargetStudent.student_id] ?? []}
              stage={liveState.stage}
              myConnId={liveState.teacherSelf.conn_id}
              myUserId={user.id}
              actingOrgId={targetOrgId}
              wsClient={wsClientRef.current}
              roster={rosterList}
              onSwitchStudent={(sid) => setFocusedStudentId(sid)}
              onPromoteStage={(mode, opts) => handleSetStage(mode, opts)}
            />
          ) : (
            <div className="tb-wb-canvas-placeholder">
              <strong>No sharing student selected</strong>
              <p style={{ margin: 0, fontSize: 13 }}>
                Once a student opts in to share code, their Focus Editor appears here side-by-side
                with the Live Whiteboard.
              </p>
            </div>
          )}
          <WhiteboardStageSlot key={liveState.stateSyncGeneration}
            session={
              liveState.session ?? {
                id: activeSession.id,
                public_id: activeSession.public_id,
                org_id: activeSession.org_id,
                class_id: activeSession.class_id,
                class_name: activeSession.class_name,
                title: activeSession.title,
                status: activeSession.status,
                started_at: activeSession.started_at,
              }
            }
            wsClient={wsClientRef.current}
            whiteboard={liveState.whiteboard}
            mode="split"
            isOnAir={
              liveState.stage.mode === "whiteboard" || liveState.stage.mode === "split"
            }
            onSaveSnapshot={handleSaveSnapshot}
            onToggleBroadcastWhiteboard={() =>
              handleSetStage(liveState.stage.mode === "whiteboard" ? "idle" : "whiteboard")
            }
          />
        </div>
      ) : (
        <div className="tb-workspace-body">
          <LiveGridPanel
            gridView={gridView}
            filter={gridFilter}
            focusedStudentId={focusedStudentId}
            stage={liveState.stage}
            codeByStudentId={liveState.codeByStudentId}
            annotationsByStudentId={liveState.annotationsByStudentId}
            classStudents={selectedClass?.students ?? []}
            onFilterChange={(next) => {
              setGridFilter(next);
              setGridPage(1);
            }}
            onPageChange={(nextPage) => setGridPage(nextPage)}
            onFocusStudent={(sid) => setFocusedStudentId(sid)}
            onShowcaseStudent={(sid, anon) =>
              handleSetStage("showcase_code", { studentId: sid, anonymous: anon })
            }
            onForceStopStudent={(sid) => wsClientRef.current?.sendShareForceStop(sid)}
            onInviteStudent={(sid, msg) => wsClientRef.current?.sendShareInvite(sid, msg)}
          />

          {focusedStudent ? (
            <FocusDrawer
              sessionPublicId={activeSession.public_id}
              student={focusedStudent}
              snapshot={liveState.codeByStudentId[focusedStudent.student_id] ?? null}
              annotations={liveState.annotationsByStudentId[focusedStudent.student_id] ?? []}
              stage={liveState.stage}
              myConnId={liveState.teacherSelf.conn_id}
              myUserId={user.id}
              actingOrgId={targetOrgId}
              wsClient={wsClientRef.current}
              onClose={() => setFocusedStudentId(null)}
              onPromoteStage={(mode, opts) => handleSetStage(mode, opts)}
              onEnterSplitMode={() => setWorkspaceMode("split")}
            />
          ) : null}
        </div>
      )}

      {activeSession ? (
        <LinkedAttendanceModal
          open={linkedAttendanceOpen}
          liveSessionPublicId={activeSession.public_id}
          liveSessionTitle={activeSession.title}
          linkedAttendanceId={effectiveLinkedAttendanceId}
          initialAttendance={linkedAttendanceDetail}
          actingOrgId={targetOrgId}
          onClose={() => setLinkedAttendanceOpen(false)}
          onAttendanceCreated={(detail) => {
            setLinkedAttendanceDetail(detail);
            setLinkedAttendanceIdOverride(detail.id);
            setActiveSessions((prev) =>
              prev.map((sess) =>
                sess.public_id === activeSession.public_id
                  ? { ...sess, attendance_session_id: detail.id }
                  : sess,
              ),
            );
            setStatusNotice(`Linked attendance session #${detail.id} started (code: ${detail.checkin_code}).`);
          }}
        />
      ) : null}
    </div>
  );
}
