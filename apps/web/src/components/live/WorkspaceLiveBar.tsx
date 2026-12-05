"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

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
  type LiveCursorPosition,
  type LiveSessionAction,
  type LiveSessionClientState,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";
import type { UserRole } from "@/lib/types";
import type { LiveShareAdapter } from "@/lib/workspace-seams";

import "./live.css";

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

  const cursorRef = useRef<LiveCursorPosition | null>({ line: 1, column: 1 });
  const latestCodeRef = useRef<string>(fallbackCode);
  const activeFileNameRef = useRef<string | null>(activeFileName);
  const activeLanguageRef = useRef<string>(activeLanguage);
  const activeProblemCodeRef = useRef<string | null>(activeProblemCode);
  const sharingRef = useRef<boolean>(false);
  const underTakeoverRef = useRef<boolean>(false);
  const cadenceMsRef = useRef<number>(DEFAULT_SHARE_CADENCE_MS);
  const applyingRemoteEditRef = useRef<boolean>(false);
  const lastAppliedTakeoverRevRef = useRef<number>(-1);
  const lastCodeSentAtRef = useRef<number>(0);
  const codeThrottleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingCodeRef = useRef<string | null>(null);

  activeFileNameRef.current = activeFileName;
  activeLanguageRef.current = activeLanguage;
  activeProblemCodeRef.current = activeProblemCode;
  sharingRef.current = liveState.studentSelf.sharing;
  underTakeoverRef.current = liveState.studentSelf.under_takeover;
  cadenceMsRef.current = liveState.studentSelf.cadence_ms;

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
    lastAppliedTakeoverRevRef.current = -1;
    if (codeThrottleTimerRef.current !== null) {
      clearTimeout(codeThrottleTimerRef.current);
      codeThrottleTimerRef.current = null;
    }
    pendingCodeRef.current = null;

    if (suppressed || !selectedPublicId) {
      return;
    }

    const client = new LiveSessionWsClient({
      url: buildLiveSessionWsUrl(selectedPublicId, null),
      onAction: (action) => dispatch(action),
    });
    wsClientRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      if (wsClientRef.current === client) {
        wsClientRef.current = null;
      }
      if (codeThrottleTimerRef.current !== null) {
        clearTimeout(codeThrottleTimerRef.current);
        codeThrottleTimerRef.current = null;
      }
    };
  }, [selectedPublicId, suppressed]);

  useEffect(() => {
    if (liveState.ended && selectedPublicId) {
      setSessions((prev) => prev.filter((s) => s.public_id !== selectedPublicId));
      setSelectedPublicId((prev) => (prev === selectedPublicId ? null : prev));
    }
  }, [liveState.ended, selectedPublicId]);

  const flushCodeUpdate = useCallback((codeToSend: string) => {
    if (!sharingRef.current || underTakeoverRef.current) {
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
      if (!sharingRef.current || underTakeoverRef.current || applyingRemoteEditRef.current) {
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

  useEffect(() => {
    if (!liveShareBridge) {
      return;
    }
    if (suppressed || !liveState.studentSelf.sharing) {
      liveShareBridge.applyRemoteAnnotations([]);
      return;
    }
    liveShareBridge.applyRemoteAnnotations(
      mapLiveAnnotationsToRemote(liveState.studentSelf.annotations),
    );
  }, [liveShareBridge, liveState.studentSelf.annotations, liveState.studentSelf.sharing, suppressed]);

  useEffect(() => {
    if (!liveShareBridge) {
      return;
    }
    if (!suppressed && liveState.studentSelf.under_takeover && liveState.studentSelf.takeover) {
      liveShareBridge.setRemoteEditLock(
        true,
        `${liveState.studentSelf.takeover.teacher_name} has Floor Control (read-only · click Reclaim Control anytime)`,
      );
      return;
    }
    liveShareBridge.setRemoteEditLock(false);
  }, [
    liveShareBridge,
    liveState.studentSelf.takeover,
    liveState.studentSelf.under_takeover,
    suppressed,
  ]);

  useEffect(() => {
    return () => {
      liveShareBridge?.setRemoteEditLock(false);
      liveShareBridge?.applyRemoteAnnotations([]);
    };
  }, [liveShareBridge]);

  useEffect(() => {
    const edit = liveState.lastTakeoverEdit;
    if (!edit || !liveShareBridge || suppressed) {
      return;
    }
    if (edit.revision <= lastAppliedTakeoverRevRef.current) {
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
  }, [liveShareBridge, liveState.lastTakeoverEdit, suppressed]);

  const prevFileKeyRef = useRef<string | null>(activeFileKey);
  useEffect(() => {
    if (prevFileKeyRef.current === activeFileKey) {
      return;
    }
    prevFileKeyRef.current = activeFileKey;
    if (!sharingRef.current || underTakeoverRef.current) {
      return;
    }
    if (activeFileKey === null) {
      wsClientRef.current?.sendShareStop();
      return;
    }
    const nextCode = liveShareBridge?.getValue?.() ?? fallbackCode;
    flushCodeUpdate(nextCode);
  }, [activeFileKey, fallbackCode, flushCodeUpdate, liveShareBridge]);

  const activeSession = useMemo(
    () => sessions.find((s) => s.public_id === selectedPublicId) ?? null,
    [selectedPublicId, sessions],
  );

  if (suppressed || !activeSession) {
    return null;
  }

  const { studentSelf } = liveState;
  const canShare = liveState.connectionStatus === "connected" && activeFileKey !== null;

  const handleStartSharing = () => {
    if (!canShare) {
      return;
    }
    const currentCode = liveShareBridge?.getValue?.() ?? latestCodeRef.current ?? fallbackCode;
    latestCodeRef.current = currentCode;
    lastCodeSentAtRef.current = Date.now();
    wsClientRef.current?.sendShareStart({
      code: currentCode,
      language: activeLanguage,
      file_name: activeFileName,
      problem_code: activeProblemCode,
      cursor: cursorRef.current,
    });
  };

  const handleStopSharing = () => {
    if (codeThrottleTimerRef.current !== null) {
      clearTimeout(codeThrottleTimerRef.current);
      codeThrottleTimerRef.current = null;
    }
    pendingCodeRef.current = null;
    wsClientRef.current?.sendShareStop();
  };

  const handleToggleRaiseHand = () => {
    const next = !studentSelf.hand_raised;
    dispatch({ kind: "local.set_hand_raised", raised: next });
    wsClientRef.current?.sendRaiseHand(next);
  };

  const handleReclaim = (stopSharing: boolean) => {
    wsClientRef.current?.sendTakeoverReclaim(stopSharing);
    liveShareBridge?.setRemoteEditLock(false);
    liveShareBridge?.focus?.();
  };

  const barClass = studentSelf.under_takeover
    ? "lb-bar takeover"
    : studentSelf.sharing
      ? "lb-bar sharing"
      : "lb-bar";

  return (
    <div data-testid="workspace-live-bar">
      <div className={barClass}>
        <div className="lb-group">
          <span className="tb-dot tb-dot-live" aria-hidden="true" />
          <strong>Live Class:</strong>
          {sessions.length > 1 ? (
            <select
              aria-label="Select active live class"
              className="ws-select"
              value={activeSession.public_id}
              onChange={(event) => setSelectedPublicId(event.target.value)}
            >
              {sessions.map((sess) => (
                <option key={sess.public_id} value={sess.public_id}>
                  {sess.class_name}
                  {sess.title ? ` — ${sess.title}` : ""}
                </option>
              ))}
            </select>
          ) : (
            <span>
              {activeSession.class_name}
              {activeSession.title ? ` · ${activeSession.title}` : ""}
            </span>
          )}
          <span
            className="ws-quota-pill"
            style={{ color: "#e2e8f0" }}
            data-testid="live-bar-status"
          >
            {studentSelf.under_takeover
              ? "Teacher Editing"
              : studentSelf.sharing
                ? `Sharing ${activeFileName ?? "active file"} (${studentSelf.cadence_ms}ms)`
                : liveState.connectionStatus === "connected"
                  ? "Connected · Private (not sharing)"
                  : liveState.connectionStatus}
          </span>
          {liveState.stage.mode !== "idle" ? (
            <span className="tb-badge tb-badge-onair" data-testid="live-bar-stage-pill">
              Stage: {liveState.stage.mode}
            </span>
          ) : null}
        </div>

        <div className="lb-group">
          {!studentSelf.sharing ? (
            <button
              type="button"
              className="lb-btn lb-btn-primary"
              data-testid="live-start-sharing-btn"
              disabled={!canShare}
              title={
                activeFileKey === null
                  ? "Open a source file first to share it"
                  : "Opt in to share your current active file with your teacher"
              }
              onClick={handleStartSharing}
            >
              Start Sharing
            </button>
          ) : (
            <button
              type="button"
              className="lb-btn lb-btn-danger"
              data-testid="live-stop-sharing-btn"
              onClick={handleStopSharing}
            >
              Stop Sharing
            </button>
          )}

          <button
            type="button"
            className="lb-btn"
            data-testid="live-raise-hand-btn"
            disabled={liveState.connectionStatus !== "connected"}
            onClick={handleToggleRaiseHand}
          >
            {studentSelf.hand_raised ? "Lower Hand" : "Raise Hand"}
          </button>

          <Link
            href={`/live/${encodeURIComponent(activeSession.public_id)}`}
            className="lb-btn"
            data-testid="live-open-broadcast-link"
          >
            Open Broadcast Stage
          </Link>
        </div>
      </div>

      {studentSelf.under_takeover && studentSelf.takeover ? (
        <div
          className="lb-takeover-alert"
          role="alert"
          data-testid="live-takeover-lock-banner"
        >
          <span>
            <strong>Floor Control Active:</strong> {studentSelf.takeover.teacher_name} is editing
            your file. Your editor is locked read-only; press <strong>Ctrl+Z</strong> after
            reclaiming to undo remote edits.
          </span>
          <div className="lb-group">
            <button
              type="button"
              className="lb-btn lb-btn-danger"
              data-testid="live-reclaim-control-btn"
              onClick={() => handleReclaim(false)}
            >
              Reclaim Control
            </button>
            <button
              type="button"
              className="lb-btn"
              style={{ background: "#92400e", borderColor: "#78350f" }}
              data-testid="live-reclaim-stop-btn"
              onClick={() => handleReclaim(true)}
            >
              Reclaim &amp; Stop Sharing
            </button>
          </div>
        </div>
      ) : null}

      {studentSelf.pending_invite && !studentSelf.sharing ? (
        <div
          className="lb-invite-banner"
          role="status"
          data-testid="live-share-invite-banner"
        >
          <span>
            <strong>{studentSelf.pending_invite.teacher_name}</strong> invited you to share your
            current file
            {studentSelf.pending_invite.message
              ? `: "${studentSelf.pending_invite.message}"`
              : "."}{" "}
            (Opt-in required; nothing is shared automatically.)
          </span>
          <div className="lb-group">
            <button
              type="button"
              className="tb-btn tb-btn-xs tb-btn-primary"
              data-testid="live-accept-invite-btn"
              disabled={!canShare}
              onClick={handleStartSharing}
            >
              Accept &amp; Share
            </button>
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              data-testid="live-dismiss-invite-btn"
              onClick={() => dispatch({ kind: "local.dismiss_invite" })}
            >
              Dismiss
            </button>
          </div>
        </div>
      ) : null}

      {studentSelf.last_force_stop && !studentSelf.sharing ? (
        <div
          className="lb-invite-banner"
          style={{ background: "#fef2f2", color: "#991b1b", borderBottomColor: "#fecaca" }}
          role="status"
          data-testid="live-force-stop-banner"
        >
          <span>
            Sharing was stopped by <strong>{studentSelf.last_force_stop.teacher_name}</strong> (
            {studentSelf.last_force_stop.reason}).
          </span>
        </div>
      ) : null}

      {studentSelf.sharing && studentSelf.annotations.length > 0 ? (
        <div className="lb-annotations-strip" data-testid="live-bar-annotations">
          <strong style={{ color: "#93c5fd" }}>
            Teacher Notes ({studentSelf.annotations.length}):
          </strong>
          {studentSelf.annotations.map((ann) => (
            <span
              key={ann.id}
              className="tb-route-pill"
              style={{ background: "#1e293b", color: "#f8fafc", borderColor: "#334155" }}
              data-testid={`live-bar-annotation-${ann.id}`}
            >
              L{ann.line}
              {ann.end_line > ann.line ? `–${ann.end_line}` : ""}: {ann.message}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
