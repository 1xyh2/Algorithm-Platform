"use client";

import { AnimatePresence } from "motion/react";
import {
  ArrowUpRight,
  ClipboardCheck,
  Columns2,
  LayoutGrid,
  Monitor,
  PenTool,
  Play,
  Power,
  Radio,
  RefreshCw,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { BroadcastStageController } from "@/components/live/BroadcastStageController";
import { FocusDrawer } from "@/components/live/FocusDrawer";
import { LinkedAttendanceModal } from "@/components/live/LinkedAttendanceModal";
import { LiveBadge } from "@/components/live/LiveBadge";
import { LiveGridPanel } from "@/components/live/LiveGridPanel";
import { WhiteboardStageSlot } from "@/components/live/WhiteboardStageSlot";
import {
  LIVE_BANNER_TONE_CLASSES,
  LIVE_DANGER_SOFT_BUTTON_CLASS,
  formatEndReasonZh,
  formatSnapshotTypeZh,
  formatStageAuthorLabelZh,
  formatStageModeShortZh,
  formatWorkspaceModeZh,
  formatWsStatusZh,
} from "@/components/live/live-labels";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import {
  ApiClientError,
  fetchTeachClasses,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import type { AttendanceSessionDetail } from "@/lib/attendance-types";
import { localizeApiError } from "@/lib/error-messages-zh";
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
  reduceLiveSessionState,
  shouldSendFocusSet,
  type BoardWorkspaceMode,
  type FocusSyncKey,
  type GridFilterMode,
  type LiveSessionAction,
  type LiveSessionClientState,
  type StageMode,
  type WhiteboardPageCommand,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";
import type { ClassDetail } from "@/lib/types";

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
        setPageError(getLocalizedApiError(err, "加载授课班级与直播课堂失败"));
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
      setStatusNotice(`直播课堂已结束（${formatEndReasonZh(liveState.endReason)}）。`);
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

  function sendPageCommand(command: WhiteboardPageCommand) {
    const client = wsClientRef.current;
    if (!client) return false;
    let sent: boolean;
    switch (command.kind) {
      case "create":
        sent = client.sendWbPageCreate();
        break;
      case "select":
        sent = client.sendWbPageSelect(command.pageId);
        break;
      case "delete":
        sent = client.sendWbPageDelete(command.pageId);
        break;
    }
    if (sent) dispatch({ kind: "local.wb_page_sent", command });
    return sent;
  }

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
      setStatusNotice(`已为 ${created.class_name} 开启直播课堂。`);
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.code === "LIVE_SESSION_ALREADY_ACTIVE") {
        await loadClassesAndSessions();
        setStatusNotice("已接入该班级当前进行中的直播课堂。");
      } else {
        setPageError(getLocalizedApiError(err, "开启直播课堂失败"));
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
      setStatusNotice("直播课堂已结束。");
    } catch (err: unknown) {
      setPageError(getLocalizedApiError(err, "结束直播课堂失败"));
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
      setStatusNotice(`已保存白板快照 #${snap.id}（共 ${snap.page_count} 页）。`);
    } catch (err: unknown) {
      setPageError(getLocalizedApiError(err, "保存白板快照失败"));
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
      <div className="mx-auto w-full max-w-[1280px] px-4 py-8 sm:px-7">
        <ActingOrgRequiredCard scopeLabel="教学看板" />
      </div>
    );
  }

  if (loading) {
    return (
      <div
        className="flex flex-1 items-center justify-center p-6"
        data-testid="teaching-board-view"
      >
        <AppleCard variant="glass" className="w-full max-w-[400px] text-center">
          <div className="text-[14px] font-medium text-[var(--apple-ink-secondary)]">
            正在加载教学看板...
          </div>
        </AppleCard>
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
    <div
      className="relative flex flex-1 flex-col bg-[var(--apple-canvas)] text-[var(--apple-ink)] lg:min-h-0 lg:overflow-hidden"
      data-testid="teaching-board-view"
      data-ws-status={liveState.connectionStatus}
    >
      {activeSession ? (
        <div
          data-testid="teaching-board-state-ribbon"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-4 py-2 text-[13px]"
        >
          <div className="flex flex-wrap items-center gap-3">
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-2 w-2 rounded-full ${
                  liveState.connectionStatus === "connected"
                    ? "bg-[var(--apple-green)] shadow-[0_0_0_2px_rgba(36,138,61,0.22)]"
                    : "bg-[var(--apple-orange)]"
                }`}
              />
              <span className="text-[var(--apple-ink-secondary)]">连接</span>
              <strong
                data-testid="tb-ws-status"
                data-ws-status={liveState.connectionStatus}
                className="font-semibold text-[var(--apple-ink)]"
              >
                {formatWsStatusZh(liveState.connectionStatus)}
              </strong>
            </span>

            <span className="inline-flex items-center gap-1.5">
              <span className="text-[var(--apple-ink-secondary)]">本地视图</span>
              <strong
                data-testid="tb-local-view"
                data-workspace-mode={workspaceMode}
                className="font-semibold text-[var(--apple-ink)]"
              >
                {formatWorkspaceModeZh(workspaceMode)}
                {focusedStudent ? ` · 巡视：${focusedStudent.display_name}` : ""}
              </strong>
            </span>

            <span className="inline-flex items-center gap-1.5">
              <span className="text-[var(--apple-ink-secondary)]">广播舞台</span>
              <strong
                data-testid="tb-broadcast-state"
                className={`font-semibold ${
                  liveState.stage.mode !== "idle"
                    ? "text-[#be123c] dark:text-[#fda4af]"
                    : "text-[var(--apple-ink)]"
                }`}
              >
                {formatStageModeShortZh(liveState.stage.mode)}
                {liveState.stage.mode === "showcase_code" || liveState.stage.mode === "split"
                  ? `（${formatStageAuthorLabelZh(liveState.stage)}${liveState.stage.anonymous ? "，匿名" : ""}）`
                  : ""}
              </strong>
            </span>

            <span className="inline-flex items-center gap-1.5">
              <span className="text-[var(--apple-ink-secondary)]">共享人数</span>
              <strong
                data-testid="tb-sharing-count"
                className="apple-tabular font-semibold text-[var(--apple-ink)]"
              >
                {rosterList.length}
              </strong>
            </span>
          </div>

          <div className="inline-flex min-w-0 max-w-full items-center gap-1.5">
            <span className="shrink-0 text-[var(--apple-ink-secondary)]">课堂 ID</span>
            <code
              data-testid="tb-session-public-id"
              className="truncate rounded-md bg-[var(--apple-surface)] px-1.5 py-0.5 font-mono text-[12px] text-[var(--apple-ink)]"
            >
              {activeSession.public_id}
            </code>
          </div>
        </div>
      ) : null}

      <div className="apple-glass-thick relative z-20 flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-3.5 py-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <span
            aria-hidden="true"
            className={`h-2.5 w-2.5 shrink-0 rounded-full ${
              activeSession
                ? "bg-[var(--apple-green)] shadow-[0_0_0_3px_rgba(36,138,61,0.2)]"
                : "bg-[var(--apple-orange)]"
            }`}
          />
          <select
            aria-label="选择授课班级"
            data-testid="teach-board-class-select"
            value={selectedClassId !== null ? String(selectedClassId) : ""}
            onChange={(event) => {
              const nextId = Number.parseInt(event.target.value, 10);
              if (Number.isInteger(nextId) && nextId > 0) {
                setSelectedClassId(nextId);
              }
            }}
            className="h-9 min-w-0 max-w-[min(360px,80vw)] cursor-pointer truncate rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] outline-none focus:border-[var(--apple-blue)]"
          >
            {selectedClassId === null && classes.length > 0 ? (
              <option value="" disabled>
                请选择班级
              </option>
            ) : null}
            {classes.length === 0 ? (
              <option value="">暂无可用班级</option>
            ) : (
              classes.map((cls) => {
                const isLive = activeSessions.some(
                  (s) => s.class_id === cls.id && s.status === "active",
                );
                return (
                  <option key={cls.id} value={String(cls.id)}>
                    {cls.name} ({cls.student_count} 名学生){isLive ? " · 直播中" : ""}
                  </option>
                );
              })
            )}
          </select>
        </div>

        {activeSession ? (
          <div
            role="tablist"
            aria-label="教学看板视图模式"
            className="inline-flex max-w-full items-center gap-0.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5 max-sm:[&>button]:px-2"
          >
            <button
              type="button"
              role="tab"
              aria-selected={workspaceMode === "grid"}
              data-testid="board-mode-grid"
              onClick={() => setWorkspaceMode("grid")}
              className={`apple-tabular inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                workspaceMode === "grid"
                  ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              <LayoutGrid className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>代码网格（{rosterList.length}）</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={workspaceMode === "whiteboard"}
              data-testid="board-mode-whiteboard"
              onClick={() => setWorkspaceMode("whiteboard")}
              className={`inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                workspaceMode === "whiteboard"
                  ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              <PenTool className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>互动白板</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={workspaceMode === "split"}
              data-testid="board-mode-split"
              onClick={() => setWorkspaceMode("split")}
              className={`inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                workspaceMode === "split"
                  ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              <Columns2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>分屏</span>
            </button>
          </div>
        ) : null}

        <div className="flex flex-wrap items-center gap-2">
          {activeSession ? (
            <>
              <AppleButton
                type="button"
                variant="secondary"
                size="sm"
                data-testid="open-attendance-modal-btn"
                onClick={() => setLinkedAttendanceOpen(true)}
              >
                <ClipboardCheck className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>
                  {effectiveLinkedAttendanceId !== null
                    ? `课堂点名 #${effectiveLinkedAttendanceId}`
                    : "发起点名"}
                </span>
              </AppleButton>
              <AppleButton
                type="button"
                variant="danger"
                size="sm"
                data-testid="end-live-session-btn"
                disabled={endingSession}
                onClick={() => void handleEndSession()}
                className={LIVE_DANGER_SOFT_BUTTON_CLASS}
              >
                <Power className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{endingSession ? "正在结束..." : "结束课堂"}</span>
              </AppleButton>
              <BroadcastStageController
                stage={liveState.stage}
                roster={rosterList}
                focusedStudentId={focusedStudentId}
                onSetStage={handleSetStage}
              />
            </>
          ) : (
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void loadClassesAndSessions()}
            >
              <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>刷新</span>
            </AppleButton>
          )}
        </div>
      </div>

      {pageError ? (
        <div
          role="alert"
          data-testid="teaching-board-error"
          className={`mx-4 mt-2 shrink-0 rounded-2xl border px-4 py-2 text-[13px] font-medium ${LIVE_BANNER_TONE_CLASSES.red}`}
        >
          {pageError}
        </div>
      ) : null}

      {liveState.lastError ? (
        <div
          role="alert"
          data-testid="teaching-board-ws-error"
          className={`mx-4 mt-2 flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-2xl border px-4 py-2 text-[13px] font-medium ${LIVE_BANNER_TONE_CLASSES.red}`}
        >
          <span>
            {localizeApiError(liveState.lastError.message, "实时同步出现异常", liveState.lastError.code)}
          </span>
          <AppleButton
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => dispatch({ kind: "local.clear_error" })}
            className="!h-7 !px-2.5 !text-[#b31412] dark:!text-[#fca5a5]"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>
      ) : null}

      {statusNotice ? (
        <div
          role="status"
          data-testid="teaching-board-notice"
          className={`mx-4 mt-2 flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-2xl border px-4 py-2 text-[13px] font-medium ${LIVE_BANNER_TONE_CLASSES.green}`}
        >
          <span>{statusNotice}</span>
          <AppleButton
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setStatusNotice(null)}
            className="!h-7 !px-2.5 !text-[#146c2e] dark:!text-[#6ee7b7]"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>
      ) : null}

      {!activeSession ? (
        <div className="flex flex-1 items-start justify-center overflow-y-auto px-4 py-8 sm:py-12">
          <AppleCard
            variant="glass"
            data-testid="start-live-session-panel"
            className="flex w-full max-w-[580px] flex-col gap-5 !rounded-[26px] !p-6 sm:!p-8"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                <span className="inline-flex h-11 w-11 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                  <Radio className="h-5 w-5" strokeWidth={1.8} />
                </span>
                <h1 className="apple-display text-[22px] font-semibold text-[var(--apple-ink)]">
                  开启直播课堂
                </h1>
              </div>
              {selectedClass ? (
                <LiveBadge tone="blue">{selectedClass.student_count} 名学生</LiveBadge>
              ) : null}
            </div>

            {selectedClass ? (
              <div className="flex flex-col gap-4">
                <label className="flex flex-col gap-1.5 text-[13px]">
                  <span className="font-medium text-[var(--apple-ink-secondary)]">
                    课堂标题（可选）
                  </span>
                  <input
                    type="text"
                    data-testid="live-session-title-input"
                    placeholder={`例如：${selectedClass.name} 算法实训课`}
                    value={startTitle}
                    onChange={(event) => setStartTitle(event.target.value)}
                    className="h-11 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                  />
                </label>

                <div className="flex flex-col gap-2">
                  <label className="flex flex-col gap-1.5 text-[13px]">
                    <span className="font-medium text-[var(--apple-ink-secondary)]">
                      恢复白板快照（近 30 天，可选）
                    </span>
                    <select
                      data-testid="live-session-resume-snapshot-select"
                      value={resumeSnapshotId}
                      onChange={(event) => setResumeSnapshotId(event.target.value)}
                      className="h-11 w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                    >
                      <option value="">从空白白板开始</option>
                      {snapshots.map((snap) => (
                        <option key={snap.id} value={String(snap.id)}>
                          #{snap.id} · {snap.label || formatSnapshotTypeZh(snap.snapshot_type).label}（
                          {snap.page_count} 页 · {new Date(snap.created_at).toLocaleString("zh-CN")}）
                        </option>
                      ))}
                    </select>
                  </label>

                  {selectedClassId && snapshots.length > 0 ? (
                    <div>
                      <Link
                        href={`/classes/${selectedClassId}/whiteboard-snapshots`}
                        className="inline-flex items-center gap-1 text-[13px] font-medium text-[#0055b3] hover:underline dark:text-[#60a5fa]"
                      >
                        <span>查看班级白板快照（{snapshots.length}）</span>
                        <ArrowUpRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                      </Link>
                    </div>
                  ) : null}
                </div>

                <div className="flex flex-col gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4">
                  <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] font-semibold text-[var(--apple-ink)]">
                    <input
                      type="checkbox"
                      data-testid="start-with-attendance-checkbox"
                      checked={startWithAttendance}
                      onChange={(event) => setStartWithAttendance(event.target.checked)}
                      className="h-4 w-4 accent-[var(--apple-blue)]"
                    />
                    <span>同步发起课堂点名</span>
                  </label>

                  {startWithAttendance ? (
                    <div className="grid grid-cols-2 gap-3">
                      <label className="flex flex-col gap-1.5 text-[12.5px]">
                        <span className="font-medium text-[var(--apple-ink-secondary)]">
                          有效时长（分钟）
                        </span>
                        <input
                          type="number"
                          min={1}
                          max={240}
                          value={startAttendanceDuration}
                          onChange={(event) => setStartAttendanceDuration(event.target.value)}
                          className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                        />
                      </label>
                      <label className="flex flex-col gap-1.5 text-[12.5px]">
                        <span className="font-medium text-[var(--apple-ink-secondary)]">
                          迟到宽限（分钟）
                        </span>
                        <input
                          type="number"
                          min={0}
                          max={120}
                          value={startAttendanceGrace}
                          onChange={(event) => setStartAttendanceGrace(event.target.value)}
                          className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                        />
                      </label>
                    </div>
                  ) : null}
                </div>

                <div className="flex justify-end pt-1">
                  <AppleButton
                    type="button"
                    variant="primary"
                    size="lg"
                    data-testid="start-live-session-btn"
                    disabled={startingSession}
                    onClick={() => void handleStartSession()}
                  >
                    <Play className="h-4 w-4" strokeWidth={2} />
                    <span>
                      {startingSession ? "正在开启..." : `开启 ${selectedClass.name} 直播课堂`}
                    </span>
                  </AppleButton>
                </div>
              </div>
            ) : (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                {initialClassId !== undefined
                  ? "所选班级不可用"
                  : "当前尚未分配可用授课班级，请先创建或加入班级"}
              </div>
            )}
          </AppleCard>
        </div>
      ) : (
        <div
          className={
            workspaceMode === "split"
              ? "grid flex-1 grid-cols-1 lg:h-full lg:min-h-0 lg:grid-cols-2 lg:grid-rows-[minmax(0,1fr)] lg:overflow-hidden"
              : "relative flex flex-1 flex-col lg:h-full lg:min-h-0 lg:overflow-hidden"
          }
          data-testid={workspaceMode === "split" ? "board-split-view" : undefined}
        >
          {workspaceMode === "split" ? (
            <div className="flex min-h-[360px] min-w-0 flex-col border-b border-[var(--apple-glass-border)] lg:h-full lg:min-h-0 lg:overflow-hidden lg:border-r lg:border-b-0">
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
                <div
                  data-ui-state="empty"
                  className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center"
                >
                  <span className="inline-flex h-11 w-11 items-center justify-center rounded-2xl bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]">
                    <Monitor className="h-5 w-5" strokeWidth={1.8} />
                  </span>
                  <strong className="text-[15px] font-semibold text-[var(--apple-ink)]">
                    暂无共享代码的学生
                  </strong>
                </div>
              )}
            </div>
          ) : null}

          <WhiteboardStageSlot
            key={`${activeSession.public_id}:${liveState.stateSyncGeneration}`}
            sessionPublicId={activeSession.public_id}
            wsClient={wsClientRef.current}
            whiteboard={liveState.whiteboard}
            pendingCommand={liveState.pendingPageCommand}
            sendPageCommand={sendPageCommand}
            mode={workspaceMode}
            isOnAir={
              liveState.stage.mode === "whiteboard" || liveState.stage.mode === "split"
            }
            onSaveSnapshot={handleSaveSnapshot}
            onToggleBroadcastWhiteboard={() =>
              handleSetStage(liveState.stage.mode === "whiteboard" ? "idle" : "whiteboard")
            }
          />

          {workspaceMode === "grid" ? (
            <>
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

              <AnimatePresence>
                {focusedStudent ? (
                  <FocusDrawer
                    key={focusedStudent.student_id}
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
              </AnimatePresence>
            </>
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
            setStatusNotice(`已开启课堂点名 #${detail.id}（签到码：${detail.checkin_code}）。`);
          }}
        />
      ) : null}
    </div>
  );
}
