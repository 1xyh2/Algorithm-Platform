"use client";

import {
  ExternalLink,
  Hand,
  MessageSquare,
  Radio,
  Share2,
  ShieldAlert,
  Square,
  UserCheck,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import { LiveBadge } from "@/components/live/LiveBadge";
import {
  LIVE_BANNER_TONE_CLASSES,
  LIVE_DANGER_SOFT_BUTTON_CLASS,
  formatForceStopReasonZh,
  formatStageModeShortZh,
  formatWsStatusZh,
} from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  buildLiveSessionWsUrl,
  fetchActiveLiveSessions,
  type LiveSessionSummary,
} from "@/lib/live-session-api";
import {
  DEFAULT_SHARE_CADENCE_MS,
  createInitialLiveSessionState,
  isExamModeApiError,
  mapLiveAnnotationsToRemote,
  reduceLiveSessionState,
  resolveShareFileKey,
  shouldApplyTakeoverEdit,
  shouldStopSharingOnFileChange,
  type LiveCursorPosition,
  type LiveSessionAction,
  type LiveSessionClientState,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";
import type { UserRole } from "@/lib/types";
import type { LiveShareAdapter } from "@/lib/workspace-seams";

export interface WorkspaceLiveBarProps {
  userRole: UserRole;
  examLocked?: boolean;
  liveShareBridge: LiveShareAdapter | null;
  activeFileKey: string | null;
  activeFileName: string | null;
  activeLanguage: string;
  activeProblemCode?: string | null;
  fallbackCode?: string;
}

function reducer(
  state: LiveSessionClientState,
  action: LiveSessionAction,
): LiveSessionClientState {
  return reduceLiveSessionState(state, action, Date.now());
}

export function WorkspaceLiveBar({
  userRole,
  examLocked = false,
  liveShareBridge,
  activeFileKey,
  activeFileName,
  activeLanguage,
  activeProblemCode = null,
  fallbackCode = "",
}: WorkspaceLiveBarProps) {
  const isStudent = userRole === "student";
  const [sessions, setSessions] = useState<LiveSessionSummary[]>([]);
  const [selectedPublicId, setSelectedPublicId] = useState<string | null>(null);
  const [examSuppressed, setExamSuppressed] = useState(false);

  const [liveState, dispatch] = useReducer(reducer, undefined, createInitialLiveSessionState);
  const wsClientRef = useRef<LiveSessionWsClient | null>(null);

  const currentFileKey = resolveShareFileKey(activeFileKey, activeFileName);

  const cursorRef = useRef<LiveCursorPosition | null>({ line: 1, column: 1 });
  const latestCodeRef = useRef<string>(fallbackCode);
  const activeFileKeyRef = useRef<string | null>(currentFileKey);
  const activeFileNameRef = useRef<string | null>(activeFileName);
  const activeLanguageRef = useRef<string>(activeLanguage);
  const activeProblemCodeRef = useRef<string | null>(activeProblemCode);
  const liveShareBridgeRef = useRef<LiveShareAdapter | null>(liveShareBridge);
  const sharingRef = useRef<boolean>(false);
  const sharedFileKeyRef = useRef<string | null>(null);
  const pendingShareFileKeyRef = useRef<string | null>(null);
  const pendingStopOnReconnectRef = useRef<boolean>(false);
  const pendingStopViaReclaimRef = useRef<boolean>(false);
  const underTakeoverRef = useRef<boolean>(false);
  const cadenceMsRef = useRef<number>(DEFAULT_SHARE_CADENCE_MS);
  const applyingRemoteEditRef = useRef<boolean>(false);
  const lastAppliedTakeoverRevRef = useRef<number>(0);
  const lastAppliedShareGenRef = useRef<number>(0);
  const lastCodeSentAtRef = useRef<number>(0);
  const codeThrottleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingCodeRef = useRef<string | null>(null);

  activeFileKeyRef.current = currentFileKey;
  activeFileNameRef.current = activeFileName;
  activeLanguageRef.current = activeLanguage;
  activeProblemCodeRef.current = activeProblemCode;
  liveShareBridgeRef.current = liveShareBridge;
  sharingRef.current = liveState.studentSelf.sharing;
  sharedFileKeyRef.current = liveState.studentSelf.shared_file_key;
  pendingShareFileKeyRef.current = liveState.studentSelf.pending_share_file_key;
  pendingStopOnReconnectRef.current = liveState.studentSelf.pending_stop_on_reconnect;
  pendingStopViaReclaimRef.current = liveState.studentSelf.pending_stop_via_reclaim;
  underTakeoverRef.current = liveState.studentSelf.under_takeover;
  cadenceMsRef.current = liveState.studentSelf.cadence_ms;

  const clearPendingCodeUpdate = useCallback(() => {
    if (codeThrottleTimerRef.current !== null) {
      clearTimeout(codeThrottleTimerRef.current);
      codeThrottleTimerRef.current = null;
    }
    pendingCodeRef.current = null;
  }, []);

  const suppressed = !isStudent || examLocked || examSuppressed || liveState.examModeBlocked;

  useEffect(() => {
    if (!isStudent || examLocked) {
      setSessions([]);
      setSelectedPublicId(null);
      return;
    }

    let disposed = false;
    let activeController: AbortController | null = null;

    const pollSessions = async () => {
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      try {
        const list = await fetchActiveLiveSessions(undefined, controller.signal);
        if (disposed || controller.signal.aborted) {
          return;
        }
        setExamSuppressed(false);
        setSessions(list);
        setSelectedPublicId((prev) => {
          if (prev && list.some((s) => s.public_id === prev)) {
            return prev;
          }
          return list[0]?.public_id ?? null;
        });
      } catch (err: unknown) {
        if (disposed || isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError && isExamModeApiError(err.status, err.code)) {
          setExamSuppressed(true);
          setSessions([]);
          setSelectedPublicId(null);
        }
      }
    };

    void pollSessions();
    const intervalId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void pollSessions();
      }
    }, 10_000);
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        void pollSessions();
      }
    };
    window.addEventListener("focus", onVisible);
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      disposed = true;
      window.clearInterval(intervalId);
      window.removeEventListener("focus", onVisible);
      document.removeEventListener("visibilitychange", onVisible);
      activeController?.abort();
    };
  }, [examLocked, isStudent]);

  useEffect(() => {
    wsClientRef.current?.disconnect();
    wsClientRef.current = null;
    dispatch({ kind: "local.reset" });
    lastAppliedTakeoverRevRef.current = 0;
    lastAppliedShareGenRef.current = 0;
    sharingRef.current = false;
    sharedFileKeyRef.current = null;
    pendingShareFileKeyRef.current = null;
    pendingStopOnReconnectRef.current = false;
    pendingStopViaReclaimRef.current = false;
    underTakeoverRef.current = false;
    clearPendingCodeUpdate();

    if (suppressed || !selectedPublicId) {
      return;
    }

    const client = new LiveSessionWsClient({
      url: buildLiveSessionWsUrl(selectedPublicId, null),
      onAction: (action) => {
        if (action.kind === "server.frame") {
          const { type, payload } = action.frame;
          const forceStopOrEnd = type === "share.force_stopped" || type === "session.ended";
          const softStopAck =
            type === "share.stopped" ||
            (type === "takeover.reclaimed" && Boolean(payload.stop_sharing));
          const selfRec =
            type === "session.state_sync" &&
            payload.role_in_session === "student" &&
            typeof payload.self_state === "object" &&
            payload.self_state !== null
              ? (payload.self_state as Record<string, unknown>)
              : null;
          const stateSyncSharing = selfRec !== null && Boolean(selfRec.sharing);
          const stateSyncNotSharing = selfRec !== null && !stateSyncSharing;
          const stateSyncMustStop =
            stateSyncSharing &&
            (pendingStopOnReconnectRef.current ||
              sharedFileKeyRef.current === null ||
              sharedFileKeyRef.current !== activeFileKeyRef.current);

          if (stateSyncMustStop) {
            clearPendingCodeUpdate();
            const useReclaim =
              Boolean(selfRec?.under_takeover) || pendingStopViaReclaimRef.current;
            const flushed = useReclaim
              ? client.sendTakeoverReclaim(true)
              : client.sendShareStop();
            pendingStopOnReconnectRef.current = !flushed;
            pendingStopViaReclaimRef.current = !flushed && useReclaim;
            sharingRef.current = false;
            underTakeoverRef.current = false;
            sharedFileKeyRef.current = null;
            pendingShareFileKeyRef.current = null;
            lastAppliedTakeoverRevRef.current = 0;
            liveShareBridgeRef.current?.setRemoteEditLock(false);
            liveShareBridgeRef.current?.applyRemoteAnnotations([]);
            dispatch(action);
            dispatch({
              kind: "local.share_stopped",
              pendingStopOnReconnect: !flushed,
              viaTakeoverReclaim: !flushed && useReclaim,
            });
            return;
          }

          if (forceStopOrEnd || stateSyncNotSharing) {
            clearPendingCodeUpdate();
            sharingRef.current = false;
            underTakeoverRef.current = false;
            sharedFileKeyRef.current = null;
            pendingShareFileKeyRef.current = null;
            pendingStopOnReconnectRef.current = false;
            pendingStopViaReclaimRef.current = false;
            lastAppliedTakeoverRevRef.current = 0;
            liveShareBridgeRef.current?.setRemoteEditLock(false);
            liveShareBridgeRef.current?.applyRemoteAnnotations([]);
          } else if (softStopAck) {
            clearPendingCodeUpdate();
            sharingRef.current = false;
            underTakeoverRef.current = false;
            if (pendingShareFileKeyRef.current === null) {
              sharedFileKeyRef.current = null;
            }
            lastAppliedTakeoverRevRef.current = 0;
            liveShareBridgeRef.current?.setRemoteEditLock(false);
            liveShareBridgeRef.current?.applyRemoteAnnotations([]);
          } else if (type === "share.started") {
            if (pendingShareFileKeyRef.current !== null) {
              sharedFileKeyRef.current = pendingShareFileKeyRef.current;
              pendingShareFileKeyRef.current = null;
            }
            pendingStopOnReconnectRef.current = false;
            pendingStopViaReclaimRef.current = false;
            lastAppliedTakeoverRevRef.current = 0;
          }
        }
        dispatch(action);
      },
    });
    wsClientRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      if (wsClientRef.current === client) {
        wsClientRef.current = null;
      }
      clearPendingCodeUpdate();
    };
  }, [clearPendingCodeUpdate, selectedPublicId, suppressed]);

  useEffect(() => {
    if (liveState.ended && selectedPublicId) {
      setSessions((prev) => prev.filter((s) => s.public_id !== selectedPublicId));
      setSelectedPublicId((prev) => (prev === selectedPublicId ? null : prev));
    }
  }, [liveState.ended, selectedPublicId]);

  const flushCodeUpdate = useCallback((codeToSend: string) => {
    if (
      !sharingRef.current ||
      underTakeoverRef.current ||
      sharedFileKeyRef.current === null ||
      activeFileKeyRef.current !== sharedFileKeyRef.current
    ) {
      return;
    }
    lastCodeSentAtRef.current = Date.now();
    pendingCodeRef.current = null;
    wsClientRef.current?.sendShareCodeUpdate({
      code: codeToSend,
      language: activeLanguageRef.current,
      file_name: activeFileNameRef.current,
      problem_code: activeProblemCodeRef.current,
      cursor: cursorRef.current,
    });
  }, []);

  const scheduleCodeUpdate = useCallback(
    (nextCode: string) => {
      latestCodeRef.current = nextCode;
      if (
        !sharingRef.current ||
        underTakeoverRef.current ||
        applyingRemoteEditRef.current ||
        sharedFileKeyRef.current === null ||
        activeFileKeyRef.current !== sharedFileKeyRef.current
      ) {
        return;
      }
      const cadence = cadenceMsRef.current;
      const elapsed = Date.now() - lastCodeSentAtRef.current;
      if (elapsed >= cadence) {
        if (codeThrottleTimerRef.current !== null) {
          clearTimeout(codeThrottleTimerRef.current);
          codeThrottleTimerRef.current = null;
        }
        flushCodeUpdate(nextCode);
        return;
      }
      pendingCodeRef.current = nextCode;
      if (codeThrottleTimerRef.current === null) {
        codeThrottleTimerRef.current = setTimeout(() => {
          codeThrottleTimerRef.current = null;
          if (pendingCodeRef.current !== null) {
            flushCodeUpdate(pendingCodeRef.current);
          }
        }, cadence - elapsed);
      }
    },
    [flushCodeUpdate],
  );

  useEffect(() => {
    if (!liveShareBridge) {
      return;
    }
    latestCodeRef.current = liveShareBridge.getValue?.() ?? fallbackCode;
    const offContent = liveShareBridge.onContentChange((nextValue) => {
      scheduleCodeUpdate(nextValue);
    });
    const offCursor = liveShareBridge.onCursorChange((line, column) => {
      cursorRef.current = { line, column };
    });
    return () => {
      offContent();
      offCursor();
    };
  }, [fallbackCode, liveShareBridge, scheduleCodeUpdate]);

  const sharingMatchesActiveFile =
    liveState.studentSelf.sharing &&
    liveState.studentSelf.shared_file_key !== null &&
    currentFileKey !== null &&
    liveState.studentSelf.shared_file_key === currentFileKey;

  useEffect(() => {
    if (!liveState.studentSelf.sharing) {
      clearPendingCodeUpdate();
    }
  }, [clearPendingCodeUpdate, liveState.studentSelf.sharing]);

  useEffect(() => {
    if (!liveShareBridge) {
      return;
    }
    if (suppressed || !sharingMatchesActiveFile) {
      liveShareBridge.applyRemoteAnnotations([]);
      return;
    }
    liveShareBridge.applyRemoteAnnotations(
      mapLiveAnnotationsToRemote(liveState.studentSelf.annotations),
    );
  }, [
    liveShareBridge,
    liveState.studentSelf.annotations,
    sharingMatchesActiveFile,
    suppressed,
  ]);

  useEffect(() => {
    if (!liveShareBridge) {
      return;
    }
    if (
      !suppressed &&
      sharingMatchesActiveFile &&
      liveState.studentSelf.under_takeover &&
      liveState.studentSelf.takeover
    ) {
      liveShareBridge.setRemoteEditLock(
        true,
        `${liveState.studentSelf.takeover.teacher_name} 正在接管编辑（只读 · 可随时点击「收回控制权」）`,
      );
      return;
    }
    liveShareBridge.setRemoteEditLock(false);
  }, [
    liveShareBridge,
    liveState.studentSelf.takeover,
    liveState.studentSelf.under_takeover,
    sharingMatchesActiveFile,
    suppressed,
  ]);

  useEffect(() => {
    return () => {
      liveShareBridge?.setRemoteEditLock(false);
      liveShareBridge?.applyRemoteAnnotations([]);
    };
  }, [liveShareBridge]);

  useEffect(() => {
    if (lastAppliedShareGenRef.current !== liveState.shareGeneration) {
      lastAppliedShareGenRef.current = liveState.shareGeneration;
      lastAppliedTakeoverRevRef.current = 0;
    }
    const edit = liveState.lastTakeoverEdit;
    if (!edit || !liveShareBridge || suppressed) {
      return;
    }
    if (
      !shouldApplyTakeoverEdit({
        sharing: liveState.studentSelf.sharing,
        underTakeover: liveState.studentSelf.under_takeover,
        sharedFileKey: liveState.studentSelf.shared_file_key,
        activeFileKey: currentFileKey,
        editRevision: edit.revision,
        lastAppliedRevision: lastAppliedTakeoverRevRef.current,
      })
    ) {
      return;
    }
    lastAppliedTakeoverRevRef.current = edit.revision;
    applyingRemoteEditRef.current = true;
    try {
      liveShareBridge.applyFullDocumentRemoteEdit?.(edit.code);
      latestCodeRef.current = edit.code;
    } finally {
      applyingRemoteEditRef.current = false;
    }
  }, [
    currentFileKey,
    liveShareBridge,
    liveState.lastTakeoverEdit,
    liveState.shareGeneration,
    liveState.studentSelf.shared_file_key,
    liveState.studentSelf.sharing,
    liveState.studentSelf.under_takeover,
    suppressed,
  ]);

  const prevFileKeyRef = useRef<string | null>(currentFileKey);
  useEffect(() => {
    const decision = shouldStopSharingOnFileChange(
      {
        sharing: liveState.studentSelf.sharing,
        under_takeover: liveState.studentSelf.under_takeover,
        shared_file_key: liveState.studentSelf.shared_file_key,
      },
      currentFileKey,
      prevFileKeyRef.current,
    );
    prevFileKeyRef.current = currentFileKey;
    if (!decision.stop) {
      return;
    }
    clearPendingCodeUpdate();
    const useReclaim = decision.viaTakeoverReclaim || underTakeoverRef.current;
    const sent = useReclaim
      ? Boolean(wsClientRef.current?.sendTakeoverReclaim(true))
      : Boolean(wsClientRef.current?.sendShareStop());
    liveShareBridge?.setRemoteEditLock(false);
    liveShareBridge?.applyRemoteAnnotations([]);
    sharingRef.current = false;
    underTakeoverRef.current = false;
    sharedFileKeyRef.current = null;
    pendingShareFileKeyRef.current = null;
    pendingStopOnReconnectRef.current = !sent;
    pendingStopViaReclaimRef.current = !sent && useReclaim;
    lastAppliedTakeoverRevRef.current = 0;
    dispatch({
      kind: "local.share_stopped",
      pendingStopOnReconnect: !sent,
      viaTakeoverReclaim: !sent && useReclaim,
    });
  }, [
    clearPendingCodeUpdate,
    currentFileKey,
    liveShareBridge,
    liveState.studentSelf.shared_file_key,
    liveState.studentSelf.sharing,
    liveState.studentSelf.under_takeover,
  ]);

  const activeSession = useMemo(
    () => sessions.find((s) => s.public_id === selectedPublicId) ?? null,
    [selectedPublicId, sessions],
  );

  if (suppressed || !activeSession) {
    return null;
  }

  const { studentSelf } = liveState;
  const canShare =
    liveState.connectionStatus === "connected" && activeFileKey !== null && currentFileKey !== null;

  const handleStartSharing = () => {
    if (!canShare || currentFileKey === null) {
      return;
    }
    clearPendingCodeUpdate();
    const currentCode = liveShareBridge?.getValue?.() ?? latestCodeRef.current ?? fallbackCode;
    latestCodeRef.current = currentCode;
    lastCodeSentAtRef.current = Date.now();
    sharedFileKeyRef.current = currentFileKey;
    pendingShareFileKeyRef.current = currentFileKey;
    pendingStopOnReconnectRef.current = false;
    pendingStopViaReclaimRef.current = false;
    lastAppliedTakeoverRevRef.current = 0;
    dispatch({ kind: "local.share_start", fileKey: currentFileKey });
    wsClientRef.current?.sendShareStart({
      code: currentCode,
      language: activeLanguage,
      file_name: activeFileName,
      problem_code: activeProblemCode,
      cursor: cursorRef.current,
    });
  };

  const handleStopSharing = () => {
    clearPendingCodeUpdate();
    const sent = Boolean(wsClientRef.current?.sendShareStop());
    sharingRef.current = false;
    underTakeoverRef.current = false;
    sharedFileKeyRef.current = null;
    pendingShareFileKeyRef.current = null;
    pendingStopOnReconnectRef.current = !sent;
    pendingStopViaReclaimRef.current = false;
    lastAppliedTakeoverRevRef.current = 0;
    liveShareBridge?.setRemoteEditLock(false);
    liveShareBridge?.applyRemoteAnnotations([]);
    dispatch({ kind: "local.share_stopped", pendingStopOnReconnect: !sent });
  };

  const handleToggleRaiseHand = () => {
    const next = !studentSelf.hand_raised;
    dispatch({ kind: "local.set_hand_raised", raised: next });
    wsClientRef.current?.sendRaiseHand(next);
  };

  const handleReclaim = (stopSharing: boolean) => {
    const sent = Boolean(wsClientRef.current?.sendTakeoverReclaim(stopSharing));
    liveShareBridge?.setRemoteEditLock(false);
    underTakeoverRef.current = false;
    if (stopSharing) {
      clearPendingCodeUpdate();
      sharingRef.current = false;
      sharedFileKeyRef.current = null;
      pendingShareFileKeyRef.current = null;
      pendingStopOnReconnectRef.current = !sent;
      pendingStopViaReclaimRef.current = !sent;
      lastAppliedTakeoverRevRef.current = 0;
      liveShareBridge?.applyRemoteAnnotations([]);
      dispatch({
        kind: "local.share_stopped",
        pendingStopOnReconnect: !sent,
        viaTakeoverReclaim: !sent,
      });
    } else {
      dispatch({ kind: "local.takeover_reclaimed", stopSharing: false });
    }
    liveShareBridge?.focus?.();
  };

  const barToneClass = studentSelf.under_takeover
    ? "border-b border-[var(--apple-orange)]/30 bg-[var(--apple-orange-soft)] text-[var(--apple-ink)]"
    : studentSelf.sharing
      ? "border-b border-[var(--apple-green)]/30 bg-[var(--apple-green-soft)] text-[var(--apple-ink)]"
      : "border-b border-[var(--apple-blue)]/20 bg-[var(--apple-blue-soft)] text-[var(--apple-ink)]";

  return (
    <div data-testid="workspace-live-bar" className="shrink-0">
      <div
        className={`flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 text-[13px] backdrop-blur-xl ${barToneClass}`}
      >
        <div className="flex min-w-0 flex-1 basis-[310px] flex-wrap items-center gap-2">
          <span
            aria-hidden="true"
            className={`h-2 w-2 shrink-0 rounded-full ${
              studentSelf.under_takeover
                ? "bg-[var(--apple-orange)]"
                : studentSelf.sharing
                  ? "bg-[var(--apple-green)] shadow-[0_0_0_2px_rgba(36,138,61,0.28)]"
                  : "bg-[var(--apple-blue)]"
            }`}
          />
          <strong className="shrink-0 font-semibold text-[var(--apple-ink)]">直播课堂</strong>

          {sessions.length > 1 ? (
            <select
              aria-label="选择进行中的直播课堂"
              value={activeSession.public_id}
              onChange={(event) => setSelectedPublicId(event.target.value)}
              className="h-7 min-w-0 max-w-[220px] cursor-pointer rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            >
              {sessions.map((sess) => (
                <option key={sess.public_id} value={sess.public_id}>
                  {sess.class_name}
                  {sess.title ? ` — ${sess.title}` : ""}
                </option>
              ))}
            </select>
          ) : (
            <span
              title={`${activeSession.class_name}${activeSession.title ? ` · ${activeSession.title}` : ""}`}
              className="min-w-0 flex-1 basis-[110px] truncate font-medium text-[var(--apple-ink)]"
            >
              {activeSession.class_name}
              {activeSession.title ? ` · ${activeSession.title}` : ""}
            </span>
          )}

          <LiveBadge
            tone={
              studentSelf.under_takeover
                ? "orange"
                : studentSelf.sharing
                  ? "green"
                  : "neutral"
            }
            className="max-w-full whitespace-normal! [overflow-wrap:anywhere]"
            data-testid="live-bar-status"
          >
            {studentSelf.under_takeover
              ? "教师接管编辑中"
              : studentSelf.sharing
                ? sharingMatchesActiveFile
                  ? `正在共享 ${activeFileName ?? "当前文件"}（${studentSelf.cadence_ms} ms）`
                  : `正在共享其他文件（${studentSelf.cadence_ms} ms）`
                : liveState.connectionStatus === "connected"
                  ? "已连接 · 未共享"
                  : formatWsStatusZh(liveState.connectionStatus)}
          </LiveBadge>

          {liveState.stage.mode !== "idle" ? (
            <LiveBadge tone="onair" data-testid="live-bar-stage-pill">
              <Radio className="h-3 w-3" strokeWidth={2} />
              <span>广播中：{formatStageModeShortZh(liveState.stage.mode)}</span>
            </LiveBadge>
          ) : null}
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          {!studentSelf.sharing ? (
            <AppleButton
              type="button"
              variant="primary"
              size="sm"
              data-testid="live-start-sharing-btn"
              disabled={!canShare}
              onClick={handleStartSharing}
            >
              <Share2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>开始共享</span>
            </AppleButton>
          ) : (
            <AppleButton
              type="button"
              variant="danger"
              size="sm"
              data-testid="live-stop-sharing-btn"
              onClick={handleStopSharing}
              className="!bg-[#c81e1e] !text-white hover:!bg-[#9b1c1c]"
            >
              <Square className="h-3 w-3" strokeWidth={2} />
              <span>停止共享</span>
            </AppleButton>
          )}

          <AppleButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="live-raise-hand-btn"
            disabled={liveState.connectionStatus !== "connected"}
            onClick={handleToggleRaiseHand}
            className={studentSelf.hand_raised ? LIVE_DANGER_SOFT_BUTTON_CLASS : ""}
          >
            <Hand className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>{studentSelf.hand_raised ? "取消举手" : "举手提问"}</span>
          </AppleButton>

          <Link
            href={`/live/${encodeURIComponent(activeSession.public_id)}`}
            data-testid="live-open-broadcast-link"
            className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <ExternalLink className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>打开广播舞台</span>
          </Link>
        </div>
      </div>

      {studentSelf.under_takeover && studentSelf.takeover ? (
        <div
          role="alert"
          data-testid="live-takeover-lock-banner"
          className={`flex flex-wrap items-center justify-between gap-2.5 border-b px-4 py-2.5 text-[13px] font-medium ${LIVE_BANNER_TONE_CLASSES.orange}`}
        >
          <span className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 shrink-0" strokeWidth={1.8} />
            <span>
              <strong>教师接管编辑中：</strong>
              {studentSelf.takeover.teacher_name} 正在修改当前代码，编辑器暂时锁定只读；收回控制权后可在编辑器中撤销远程修改。
            </span>
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <AppleButton
              type="button"
              variant="danger"
              size="sm"
              data-testid="live-reclaim-control-btn"
              onClick={() => handleReclaim(false)}
              className="!bg-[#c81e1e] !text-white hover:!bg-[#9b1c1c]"
            >
              收回控制权
            </AppleButton>
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              data-testid="live-reclaim-stop-btn"
              onClick={() => handleReclaim(true)}
            >
              收回并停止共享
            </AppleButton>
          </div>
        </div>
      ) : null}

      {studentSelf.pending_invite && !studentSelf.sharing ? (
        <div
          role="status"
          data-testid="live-share-invite-banner"
          className="flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-blue)]/25 bg-[var(--apple-surface)] px-4 py-2 text-[13px] text-[var(--apple-ink)]"
        >
          <span className="flex items-center gap-2">
            <UserCheck className="h-4 w-4 shrink-0 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>
              <strong>{studentSelf.pending_invite.teacher_name}</strong> 邀请你共享当前代码
              {studentSelf.pending_invite.message
                ? `：「${studentSelf.pending_invite.message}」`
                : "。"}
            </span>
          </span>
          <div className="flex items-center gap-2">
            <AppleButton
              type="button"
              variant="primary"
              size="sm"
              data-testid="live-accept-invite-btn"
              disabled={!canShare}
              onClick={handleStartSharing}
            >
              接受并共享
            </AppleButton>
            <AppleButton
              type="button"
              variant="ghost"
              size="sm"
              data-testid="live-dismiss-invite-btn"
              onClick={() => dispatch({ kind: "local.dismiss_invite" })}
            >
              <X className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>忽略</span>
            </AppleButton>
          </div>
        </div>
      ) : null}

      {studentSelf.last_force_stop && !studentSelf.sharing ? (
        <div
          role="status"
          data-testid="live-force-stop-banner"
          className={`flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-[12.5px] font-medium ${LIVE_BANNER_TONE_CLASSES.red}`}
        >
          <span>
            共享已由 <strong>{studentSelf.last_force_stop.teacher_name}</strong> 停止（
            {formatForceStopReasonZh(studentSelf.last_force_stop.reason)}）。
          </span>
        </div>
      ) : null}

      {studentSelf.sharing && studentSelf.annotations.length > 0 ? (
        <div
          data-testid="live-bar-annotations"
          className="flex flex-wrap items-center gap-2 border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 py-2 text-[12px]"
        >
          <span className="inline-flex items-center gap-1 font-semibold text-[#0055b3] dark:text-[#93c5fd]">
            <MessageSquare className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>教师批注（{studentSelf.annotations.length}）</span>
          </span>
          {studentSelf.annotations.map((ann) => (
            <span
              key={ann.id}
              data-testid={`live-bar-annotation-${ann.id}`}
              className="rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 py-0.5 font-mono text-[11.5px] text-[var(--apple-ink)]"
            >
              第 {ann.line}
              {ann.end_line > ann.line ? `–${ann.end_line}` : ""} 行：{ann.message}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
