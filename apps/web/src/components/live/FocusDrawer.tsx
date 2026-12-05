"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  customRunEventsUrl,
  fetchCustomRunStatus,
  isTerminalCustomRunStatus,
  type CustomRunResult,
} from "@/lib/custom-run-api";
import { triggerLiveCustomRun } from "@/lib/live-session-api";
import {
  FOCUSED_SHARE_CADENCE_MS,
  TAKEOVER_EDIT_THROTTLE_MS,
  computeTakeoverRemainingSeconds,
  isTakeoverHeldBySelf,
  mapLiveAnnotationsToRemote,
  type LiveAnnotation,
  type LiveBroadcastStage,
  type LiveCodeSnapshot,
  type LiveRosterShare,
  type StageMode,
} from "@/lib/live-session-domain";
import type { LiveSessionWsClient } from "@/lib/live-ws-client";
import { normalizeWorkspaceLanguage } from "@/lib/workspace-domain";
import {
  ANNOTATION_COLORS,
  type AnnotationColor,
  type LiveShareAdapter,
} from "@/lib/workspace-seams";

export interface FocusDrawerProps {
  sessionPublicId: string;
  student: LiveRosterShare;
  snapshot: LiveCodeSnapshot | null;
  annotations: readonly LiveAnnotation[];
  stage: LiveBroadcastStage;
  myConnId: string | null;
  myUserId: number;
  actingOrgId?: number | null;
  wsClient: LiveSessionWsClient | null;
  inline?: boolean;
  roster?: readonly LiveRosterShare[];
  onSwitchStudent?: (studentId: number) => void;
  onClose?: () => void;
  onPromoteStage: (
    mode: StageMode,
    options: { studentId: number; anonymous: boolean },
  ) => void;
  onEnterSplitMode?: () => void;
}

const COLOR_HEX: Record<AnnotationColor, string> = {
  amber: "#f59e0b",
  red: "#ef4444",
  blue: "#3b82f6",
  green: "#22c55e",
  purple: "#a855f7",
  rose: "#f43f5e",
  sky: "#0ea5e9",
  emerald: "#10b981",
};

type TeacherRunPhase =
  | { kind: "idle" }
  | { kind: "running"; jobId: string | null; status: string }
  | { kind: "done"; result: CustomRunResult }
  | { kind: "error"; message: string };

export function FocusDrawer({
  sessionPublicId,
  student,
  snapshot,
  annotations,
  stage,
  myConnId,
  myUserId,
  actingOrgId,
  wsClient,
  inline = false,
  roster = [],
  onSwitchStudent,
  onClose,
  onPromoteStage,
  onEnterSplitMode,
}: FocusDrawerProps) {
  const [bridge, setBridge] = useState<LiveShareAdapter | null>(null);
  const [cursorLine, setCursorLine] = useState(1);
  const [cursorColumn, setCursorColumn] = useState(1);

  const [annoStartLine, setAnnoStartLine] = useState("1");
  const [annoEndLine, setAnnoEndLine] = useState("1");
  const [annoColor, setAnnoColor] = useState<AnnotationColor>("amber");
  const [annoMessage, setAnnoMessage] = useState("");

  const [draftCode, setDraftCode] = useState(snapshot?.code ?? "");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [reclaimNotice, setReclaimNotice] = useState<string | null>(null);

  const [customRunOpen, setCustomRunOpen] = useState(false);
  const [customStdin, setCustomStdin] = useState("");
  const [broadcastRunOutput, setBroadcastRunOutput] = useState(false);
  const [runPhase, setRunPhase] = useState<TeacherRunPhase>({ kind: "idle" });

  const isMyTakeover = isTakeoverHeldBySelf(student.takeover, myConnId, myUserId);
  const isOtherTakeover = student.takeover !== null && !isMyTakeover;
  const remainingSeconds = computeTakeoverRemainingSeconds(student.takeover, nowMs);

  const wasMyTakeoverRef = useRef(false);
  const draftCodeRef = useRef(draftCode);
  const languageRef = useRef(snapshot?.language ?? student.language);
  const cursorRef = useRef({ line: cursorLine, column: cursorColumn });
  const editThrottleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastEditSentAtRef = useRef(0);
  const pendingEditCodeRef = useRef<string | null>(null);

  const runEventSourceRef = useRef<EventSource | null>(null);
  const runPollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const broadcastRunOutputRef = useRef(broadcastRunOutput);
  broadcastRunOutputRef.current = broadcastRunOutput;

  draftCodeRef.current = draftCode;
  languageRef.current = snapshot?.language ?? student.language;
  cursorRef.current = { line: cursorLine, column: cursorColumn };

  const serverCode = snapshot?.code ?? "";
  const editorLanguage = normalizeWorkspaceLanguage(snapshot?.language ?? student.language);

  useEffect(() => {
    if (!isMyTakeover) {
      setDraftCode(serverCode);
    }
  }, [isMyTakeover, serverCode, student.student_id]);

  useEffect(() => {
    if (isMyTakeover && !wasMyTakeoverRef.current) {
      setDraftCode(serverCode);
      setReclaimNotice(null);
      wsClient?.startTakeoverHeartbeat(student.student_id);
    } else if (!isMyTakeover && wasMyTakeoverRef.current) {
      wsClient?.stopTakeoverHeartbeat(student.student_id);
      if (editThrottleTimerRef.current !== null) {
        clearTimeout(editThrottleTimerRef.current);
        editThrottleTimerRef.current = null;
      }
      pendingEditCodeRef.current = null;
      if (student.takeover === null) {
        setReclaimNotice("Floor control ended or reclaimed by student.");
      }
    }
    wasMyTakeoverRef.current = isMyTakeover;
  }, [isMyTakeover, serverCode, student.student_id, student.takeover, wsClient]);

  useEffect(() => {
    return () => {
      if (editThrottleTimerRef.current !== null) {
        clearTimeout(editThrottleTimerRef.current);
        editThrottleTimerRef.current = null;
      }
      wsClient?.stopTakeoverHeartbeat(student.student_id);
    };
  }, [student.student_id, wsClient]);

  useEffect(() => {
    if (!student.takeover) {
      return;
    }
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [student.takeover]);

  useEffect(() => {
    if (!bridge) {
      return;
    }
    bridge.applyRemoteAnnotations(mapLiveAnnotationsToRemote([...annotations]));
  }, [annotations, bridge]);

  useEffect(() => {
    if (!bridge) {
      return;
    }
    const dispose = bridge.onCursorChange((line, column) => {
      setCursorLine(line);
      setCursorColumn(column);
      setAnnoStartLine(String(line));
      setAnnoEndLine((prev) => {
        const parsed = Number.parseInt(prev, 10);
        return !Number.isInteger(parsed) || parsed < line ? String(line) : prev;
      });
    });
    return () => dispose();
  }, [bridge]);

  const cleanupCustomRunWatchers = useCallback(() => {
    runEventSourceRef.current?.close();
    runEventSourceRef.current = null;
    if (runPollTimerRef.current !== null) {
      clearTimeout(runPollTimerRef.current);
      runPollTimerRef.current = null;
    }
    runAbortRef.current?.abort();
    runAbortRef.current = null;
  }, []);

  useEffect(() => {
    return () => cleanupCustomRunWatchers();
  }, [cleanupCustomRunWatchers]);

  const flushTakeoverEdit = useCallback(
    (codeToSend: string) => {
      lastEditSentAtRef.current = Date.now();
      pendingEditCodeRef.current = null;
      wsClient?.sendTakeoverEdit(student.student_id, {
        code: codeToSend,
        language: languageRef.current,
        cursor: cursorRef.current,
      });
    },
    [student.student_id, wsClient],
  );

  const handleMonacoChange = useCallback(
    (nextValue: string) => {
      if (!isMyTakeover) {
        return;
      }
      setDraftCode(nextValue);
      const elapsed = Date.now() - lastEditSentAtRef.current;
      if (elapsed >= TAKEOVER_EDIT_THROTTLE_MS) {
        if (editThrottleTimerRef.current !== null) {
          clearTimeout(editThrottleTimerRef.current);
          editThrottleTimerRef.current = null;
        }
        flushTakeoverEdit(nextValue);
        return;
      }
      pendingEditCodeRef.current = nextValue;
      if (editThrottleTimerRef.current === null) {
        editThrottleTimerRef.current = setTimeout(() => {
          editThrottleTimerRef.current = null;
          if (pendingEditCodeRef.current !== null) {
            flushTakeoverEdit(pendingEditCodeRef.current);
          }
        }, TAKEOVER_EDIT_THROTTLE_MS - elapsed);
      }
    },
    [flushTakeoverEdit, isMyTakeover],
  );

  const handleAddAnnotation = () => {
    const trimmed = annoMessage.trim();
    if (!trimmed) {
      return;
    }
    const startLine = Math.max(1, Number.parseInt(annoStartLine, 10) || cursorLine);
    const parsedEnd = Number.parseInt(annoEndLine, 10);
    const endLine = Number.isInteger(parsedEnd) && parsedEnd >= startLine ? parsedEnd : startLine;
    wsClient?.sendAnnotationUpsert(student.student_id, {
      line: startLine,
      end_line: endLine,
      message: trimmed,
      color: annoColor,
    });
    setAnnoMessage("");
  };

  const broadcastTerminalResult = useCallback(
    (result: CustomRunResult) => {
      wsClient?.sendStageCustomRun({
        job_id: result.job_id,
        status: result.status,
        language: result.language,
        stdout: result.stdout,
        stderr: result.stderr,
        compile_output: result.compile_output,
        time_ms: result.time_ms,
        memory_kb: result.memory_kb,
        exit_code: result.exit_code,
      });
    },
    [wsClient],
  );

  const handleTriggerTeacherCustomRun = async () => {
    cleanupCustomRunWatchers();
    setCustomRunOpen(true);
    setRunPhase({ kind: "running", jobId: null, status: "queued" });

    const abortController = new AbortController();
    runAbortRef.current = abortController;

    try {
      const queued = await triggerLiveCustomRun(
        sessionPublicId,
        {
          student_id: student.student_id,
          source_code: isMyTakeover ? draftCodeRef.current : undefined,
          language: languageRef.current,
          stdin: customStdin,
          problem_code: student.problem_code,
          broadcast_to_stage: broadcastRunOutputRef.current,
        },
        actingOrgId,
        abortController.signal,
      );
      if (abortController.signal.aborted) {
        return;
      }
      setRunPhase({ kind: "running", jobId: queued.job_id, status: queued.status });

      let settled = false;
      const finishWithResult = (result: CustomRunResult) => {
        if (settled || abortController.signal.aborted) {
          return;
        }
        settled = true;
        cleanupCustomRunWatchers();
        setRunPhase({ kind: "done", result });
        if (broadcastRunOutputRef.current) {
          broadcastTerminalResult(result);
        }
      };

      const startPolling = (startedAt: number) => {
        const pollOnce = async () => {
          if (settled || abortController.signal.aborted) {
            return;
          }
          if (Date.now() - startedAt > 60_000) {
            settled = true;
            cleanupCustomRunWatchers();
            setRunPhase({ kind: "error", message: "Custom run timed out waiting for result." });
            return;
          }
          try {
            const status = await fetchCustomRunStatus(queued.job_id, abortController.signal);
            if (isTerminalCustomRunStatus(status.status)) {
              finishWithResult(status);
              return;
            }
            setRunPhase({ kind: "running", jobId: queued.job_id, status: status.status });
          } catch (err: unknown) {
            if (isAbortError(err)) {
              return;
            }
          }
          if (!settled && !abortController.signal.aborted) {
            runPollTimerRef.current = setTimeout(() => void pollOnce(), 400);
          }
        };
        void pollOnce();
      };

      if (typeof EventSource !== "undefined") {
        const es = new EventSource(customRunEventsUrl(queued.job_id));
        runEventSourceRef.current = es;
        const handleData = (raw: string) => {
          try {
            const parsed = JSON.parse(raw) as CustomRunResult;
            if (parsed && typeof parsed.status === "string") {
              if (isTerminalCustomRunStatus(parsed.status)) {
                finishWithResult(parsed);
              } else {
                setRunPhase({ kind: "running", jobId: queued.job_id, status: parsed.status });
              }
            }
          } catch {
          }
        };
        es.addEventListener("status", (evt) => handleData((evt as MessageEvent).data));
        es.addEventListener("result", (evt) => handleData((evt as MessageEvent).data));
        es.onmessage = (evt) => handleData(evt.data);
        es.onerror = () => {
          es.close();
          if (runEventSourceRef.current === es) {
            runEventSourceRef.current = null;
          }
          if (!settled && !abortController.signal.aborted) {
            startPolling(Date.now());
          }
        };
      } else {
        startPolling(Date.now());
      }
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      setRunPhase({
        kind: "error",
        message:
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Teacher custom run failed",
      });
    }
  };

  const isOnAir =
    (stage.mode === "showcase_code" || stage.mode === "split") &&
    stage.student_id === student.student_id;

  const modelPath = useMemo(
    () => `live-focus/${sessionPublicId}/${student.student_id}/${student.file_name ?? "solution"}`,
    [sessionPublicId, student.file_name, student.student_id],
  );

  const inspectorBody = (
    <div className="tb-inspector" data-testid={inline ? "split-focus-inspector" : "focus-drawer-inner"}>
      <div className="tb-inspector-head">
        <div className="tb-topbar-group">
          <span className="tb-badge tb-badge-local">Private Inspection</span>
          <strong style={{ fontSize: 13.5 }} data-testid="focus-student-name">
            {student.display_name}
          </strong>
          <span className="tb-route-pill">
            {student.username} · {student.file_name ?? editorLanguage}
          </span>
          {student.problem_code ? <span className="tb-route-pill">{student.problem_code}</span> : null}
          <span className="tb-route-pill" title="Focused student reports every 150ms">
            {FOCUSED_SHARE_CADENCE_MS}ms
          </span>
          {isOnAir ? (
            <span className="tb-badge tb-badge-onair">
              ON AIR{stage.anonymous ? " (Anon)" : ""}
            </span>
          ) : null}
        </div>
        <div className="tb-topbar-group">
          {inline && onSwitchStudent && roster.length > 1 ? (
            <select
              aria-label="Switch focused student"
              className="select"
              style={{ fontSize: 12, padding: "3px 7px" }}
              value={String(student.student_id)}
              onChange={(event) => {
                const nextId = Number.parseInt(event.target.value, 10);
                if (Number.isInteger(nextId) && nextId > 0) {
                  onSwitchStudent(nextId);
                }
              }}
            >
              {roster.map((item) => (
                <option key={item.student_id} value={String(item.student_id)}>
                  {item.display_name} ({item.username})
                </option>
              ))}
            </select>
          ) : null}
          {onClose ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              data-testid="focus-drawer-close-btn"
              onClick={onClose}
            >
              Close Drawer
            </button>
          ) : null}
        </div>
      </div>

      <div className="tb-inspector-actions">
        <div className="tb-topbar-group">
          {isMyTakeover ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs tb-btn-takeover"
              data-testid="focus-takeover-release-btn"
              onClick={() => wsClient?.sendTakeoverRelease(student.student_id)}
            >
              Release Control
            </button>
          ) : (
            <button
              type="button"
              className="tb-btn tb-btn-xs tb-btn-takeover-soft"
              data-testid="focus-takeover-acquire-btn"
              disabled={isOtherTakeover}
              onClick={() => {
                setReclaimNotice(null);
                wsClient?.sendTakeoverAcquire(student.student_id);
              }}
            >
              {isOtherTakeover
                ? `Locked by ${student.takeover?.teacher_name}`
                : "Take Over (60s Lease)"}
            </button>
          )}
          <button
            type="button"
            className="tb-btn tb-btn-xs"
            data-testid="focus-custom-run-toggle"
            onClick={() => setCustomRunOpen((prev) => !prev)}
          >
            {customRunOpen ? "Hide Custom Run" : "Teacher Custom Run"}
          </button>
        </div>

        <div className="tb-topbar-group">
          <button
            type="button"
            className={`tb-btn tb-btn-xs ${
              isOnAir && stage.mode === "showcase_code" && stage.anonymous
                ? "tb-btn-broadcast"
                : "tb-btn-broadcast-soft"
            }`}
            data-testid="focus-showcase-anon-btn"
            onClick={() =>
              onPromoteStage("showcase_code", {
                studentId: student.student_id,
                anonymous: true,
              })
            }
          >
            Showcase on Stage (Anon)
          </button>
          <button
            type="button"
            className={`tb-btn tb-btn-xs ${
              isOnAir && stage.mode === "showcase_code" && !stage.anonymous
                ? "tb-btn-broadcast"
                : ""
            }`}
            data-testid="focus-showcase-named-btn"
            onClick={() =>
              onPromoteStage("showcase_code", {
                studentId: student.student_id,
                anonymous: false,
              })
            }
          >
            Showcase Named
          </button>
          <button
            type="button"
            className={`tb-btn tb-btn-xs ${
              isOnAir && stage.mode === "split" ? "tb-btn-broadcast" : ""
            }`}
            data-testid="focus-split-stage-btn"
            onClick={() => {
              onPromoteStage("split", {
                studentId: student.student_id,
                anonymous: true,
              });
              onEnterSplitMode?.();
            }}
          >
            Split with Whiteboard
          </button>
        </div>
      </div>

      {student.takeover ? (
        <div
          className="tb-takeover-banner"
          role="status"
          data-testid="focus-takeover-banner"
        >
          <span>
            <strong>
              {isMyTakeover
                ? "Floor Control Active (You)"
                : `Floor Control Held by ${student.takeover.teacher_name}`}
            </strong>{" "}
            · rev #{student.takeover.revision} · lease{" "}
            <strong className="mono" data-testid="focus-takeover-countdown">
              {remainingSeconds}s
            </strong>{" "}
            {isMyTakeover ? "(auto-heartbeat 15s · student read-only)" : "(read-only)"}
          </span>
          {isMyTakeover ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs tb-btn-takeover"
              onClick={() => wsClient?.sendTakeoverRelease(student.student_id)}
            >
              Release Now
            </button>
          ) : null}
        </div>
      ) : reclaimNotice ? (
        <div
          className="tb-takeover-banner"
          style={{ background: "#eff6ff", borderBottomColor: "#bfdbfe", color: "#1e3a8a" }}
          role="status"
          data-testid="focus-takeover-reclaim-notice"
        >
          <span>{reclaimNotice}</span>
          <button
            type="button"
            className="tb-btn tb-btn-xs"
            onClick={() => setReclaimNotice(null)}
          >
            Dismiss
          </button>
        </div>
      ) : null}

      <div className="tb-monaco-wrap">
        <MonacoCodeEditor
          value={isMyTakeover ? draftCode : serverCode}
          language={editorLanguage}
          modelPath={modelPath}
          readOnly={!isMyTakeover}
          onChange={handleMonacoChange}
          onLiveShareReady={setBridge}
        />
      </div>

      <div className="tb-annotation-bar" data-testid="focus-annotations-panel">
        <div className="tb-annotation-form">
          <strong style={{ fontSize: 12 }}>Annotate</strong>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12 }}>
            <span>L</span>
            <input
              type="number"
              min={1}
              className="input"
              style={{ width: 56, padding: "3px 6px", fontSize: 12 }}
              data-testid="focus-annotation-start-line"
              value={annoStartLine}
              onChange={(event) => setAnnoStartLine(event.target.value)}
            />
          </label>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12 }}>
            <span>to</span>
            <input
              type="number"
              min={1}
              className="input"
              style={{ width: 56, padding: "3px 6px", fontSize: 12 }}
              data-testid="focus-annotation-end-line"
              value={annoEndLine}
              onChange={(event) => setAnnoEndLine(event.target.value)}
            />
          </label>
          <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            {ANNOTATION_COLORS.map((color) => (
              <button
                key={color}
                type="button"
                aria-label={`Annotation color ${color}`}
                data-testid={`focus-annotation-color-${color}`}
                className={`tb-color-swatch${annoColor === color ? " selected" : ""}`}
                style={{ background: COLOR_HEX[color] }}
                onClick={() => setAnnoColor(color)}
              />
            ))}
          </div>
          <input
            type="text"
            className="input"
            style={{ flex: 1, minWidth: 160, padding: "4px 8px", fontSize: 12 }}
            placeholder="Write a line/range note..."
            data-testid="focus-annotation-message"
            value={annoMessage}
            onChange={(event) => setAnnoMessage(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                handleAddAnnotation();
              }
            }}
          />
          <button
            type="button"
            className="tb-btn tb-btn-xs tb-btn-primary"
            data-testid="focus-annotation-submit"
            disabled={!annoMessage.trim()}
            onClick={handleAddAnnotation}
          >
            Add Note
          </button>
          {annotations.length > 0 ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs tb-btn-danger-soft"
              data-testid="focus-annotation-clear-btn"
              onClick={() => wsClient?.sendAnnotationClear(student.student_id)}
            >
              Clear ({annotations.length})
            </button>
          ) : null}
        </div>

        {annotations.length > 0 ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            {annotations.map((ann) => (
              <div
                key={ann.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  padding: "4px 8px",
                  borderRadius: 6,
                  background: "var(--bg-surface)",
                  border: "1px solid var(--border)",
                  borderLeft: `4px solid ${COLOR_HEX[ann.color]}`,
                  fontSize: 12,
                }}
                data-testid={`focus-annotation-item-${ann.id}`}
              >
                <span>
                  <strong className="mono">
                    L{ann.line}
                    {ann.end_line > ann.line ? `–${ann.end_line}` : ""}
                  </strong>{" "}
                  ({ann.color}): {ann.message}
                </span>
                <button
                  type="button"
                  className="tb-btn tb-btn-xs"
                  data-testid={`focus-annotation-delete-${ann.id}`}
                  onClick={() => wsClient?.sendAnnotationDelete(student.student_id, ann.id)}
                >
                  Delete
                </button>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      {customRunOpen ? (
        <div className="tb-custom-run-panel" data-testid="focus-custom-run-panel">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
            <div className="tb-topbar-group">
              <strong style={{ fontSize: 12.5 }}>Teacher Custom Run</strong>
              <span className="tb-route-pill">judge:jobs:high · billed to teacher</span>
              {runPhase.kind === "running" ? (
                <span className="tb-badge tb-badge-local">{runPhase.status}...</span>
              ) : runPhase.kind === "done" ? (
                <span
                  className={`tb-badge ${runPhase.result.status === "OK" ? "tb-badge-ac" : "tb-badge-err"}`}
                  data-testid="focus-custom-run-status"
                >
                  {runPhase.result.status}
                  {runPhase.result.time_ms !== null ? ` · ${runPhase.result.time_ms}ms` : ""}
                  {runPhase.result.memory_kb !== null ? ` · ${runPhase.result.memory_kb}KB` : ""}
                </span>
              ) : null}
            </div>
            <div className="tb-topbar-group">
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12 }}>
                <input
                  type="checkbox"
                  data-testid="focus-custom-run-broadcast-toggle"
                  checked={broadcastRunOutput}
                  onChange={(event) => setBroadcastRunOutput(event.target.checked)}
                />
                <span>Broadcast Output to Stage</span>
              </label>
              <button
                type="button"
                className="tb-btn tb-btn-xs tb-btn-primary"
                data-testid="focus-custom-run-btn"
                disabled={runPhase.kind === "running"}
                onClick={() => void handleTriggerTeacherCustomRun()}
              >
                {runPhase.kind === "running" ? "Running..." : "Run Code"}
              </button>
            </div>
          </div>

          {runPhase.kind === "error" ? (
            <div className="alert alert-danger" role="alert" style={{ padding: "6px 10px", fontSize: 12 }}>
              {runPhase.message}
            </div>
          ) : null}

          <div className="tb-custom-run-grid">
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11.5 }}>
              <span style={{ color: "var(--text-secondary)" }}>Custom stdin</span>
              <textarea
                rows={3}
                className="input mono"
                style={{ fontSize: 12, padding: 6 }}
                data-testid="focus-custom-run-stdin"
                placeholder="Enter test input..."
                value={customStdin}
                onChange={(event) => setCustomStdin(event.target.value)}
              />
            </label>

            <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11.5 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-secondary)" }}>Output (stdout / stderr)</span>
                {runPhase.kind === "done" ? (
                  <button
                    type="button"
                    className="tb-btn tb-btn-xs tb-btn-broadcast-soft"
                    data-testid="focus-custom-run-broadcast-now-btn"
                    onClick={() => broadcastTerminalResult(runPhase.result)}
                  >
                    Broadcast Output
                  </button>
                ) : null}
              </div>
              <pre className="tb-io-pre" data-testid="focus-custom-run-output">
                {runPhase.kind === "done"
                  ? [
                      runPhase.result.compile_output
                        ? `[compile]\n${runPhase.result.compile_output}`
                        : null,
                      runPhase.result.stdout ? runPhase.result.stdout : "(empty stdout)",
                      runPhase.result.stderr ? `[stderr]\n${runPhase.result.stderr}` : null,
                    ]
                      .filter(Boolean)
                      .join("\n")
                  : runPhase.kind === "running"
                    ? "Executing in sandbox..."
                    : "Click Run Code to execute against student's snapshot."}
              </pre>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );

  if (inline) {
    return inspectorBody;
  }

  return (
    <div
      className="tb-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`Focus Drawer for ${student.display_name}`}
      data-testid="focus-drawer"
      onClick={onClose}
    >
      <div className="tb-drawer" onClick={(event) => event.stopPropagation()}>
        {inspectorBody}
      </div>
    </div>
  );
}
