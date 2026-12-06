"use client";

import { motion } from "motion/react";
import {
  Columns2,
  EyeOff,
  Hand,
  MessageSquarePlus,
  Play,
  Radio,
  ShieldCheck,
  Terminal,
  Trash2,
  Unlock,
  UserCheck,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { LiveBadge } from "@/components/live/LiveBadge";
import {
  ANNOTATION_COLOR_HEX,
  ANNOTATION_COLOR_LABELS_ZH,
  LIVE_BANNER_TONE_CLASSES,
  LIVE_DANGER_SOFT_BUTTON_CLASS,
  LIVE_ORANGE_SOFT_BUTTON_CLASS,
  formatCustomRunPhaseStatusZh,
  formatCustomRunStatusZh,
  getCustomRunBadgeTone,
} from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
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
        setReclaimNotice("控制权已释放或已被学生收回。");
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

  useEffect(() => {
    if (inline || !onClose) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.key === "Escape" &&
        !(event.target instanceof HTMLElement && event.target.closest(".monaco-editor"))
      ) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [inline, onClose]);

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
            setRunPhase({ kind: "error", message: "自测运行等待超时，请重试。" });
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
        message: getLocalizedApiError(err, "自测运行启动失败"),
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
    <div
      className="flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--apple-surface)] text-[var(--apple-ink)]"
      data-testid={inline ? "split-focus-inspector" : "focus-drawer-inner"}
    >
      <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <LiveBadge tone="blue">私密巡视</LiveBadge>
          <strong className="text-[14px] font-semibold text-[var(--apple-ink)]" data-testid="focus-student-name">
            {student.display_name}
          </strong>
          <span className="rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2 py-0.5 font-mono text-[11.5px] text-[var(--apple-ink-secondary)]">
            {student.username} · {student.file_name ?? editorLanguage}
          </span>
          {student.problem_code ? (
            <LiveBadge tone="purple">{student.problem_code}</LiveBadge>
          ) : null}
          <LiveBadge tone="neutral">{FOCUSED_SHARE_CADENCE_MS} ms</LiveBadge>
          {isOnAir ? (
            <LiveBadge tone="onair">
              <Radio className="h-3 w-3" strokeWidth={2} />
              <span>广播中{stage.anonymous ? "（匿名）" : ""}</span>
            </LiveBadge>
          ) : null}
        </div>

        <div className="flex items-center gap-2">
          {inline && onSwitchStudent && roster.length > 1 ? (
            <select
              aria-label="切换巡视学生"
              value={String(student.student_id)}
              onChange={(event) => {
                const nextId = Number.parseInt(event.target.value, 10);
                if (Number.isInteger(nextId) && nextId > 0) {
                  onSwitchStudent(nextId);
                }
              }}
              className="h-8 cursor-pointer rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            >
              {roster.map((item) => (
                <option key={item.student_id} value={String(item.student_id)}>
                  {item.display_name} ({item.username})
                </option>
              ))}
            </select>
          ) : null}
          {onClose ? (
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              data-testid="focus-drawer-close-btn"
              onClick={onClose}
            >
              <X className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>关闭</span>
            </AppleButton>
          ) : null}
        </div>
      </div>

      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/65 px-3.5 py-1.5">
        <div className="flex flex-wrap items-center gap-2">
          {isMyTakeover ? (
            <AppleButton
              type="button"
              variant="primary"
              size="sm"
              data-testid="focus-takeover-release-btn"
              onClick={() => wsClient?.sendTakeoverRelease(student.student_id)}
              className="!bg-[#b45309] !text-white hover:!bg-[#92400e] shadow-[0_2px_8px_rgba(180,83,9,0.28)]"
            >
              <Unlock className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>释放控制权</span>
            </AppleButton>
          ) : (
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              data-testid="focus-takeover-acquire-btn"
              disabled={isOtherTakeover}
              onClick={() => {
                setReclaimNotice(null);
                wsClient?.sendTakeoverAcquire(student.student_id);
              }}
              className={LIVE_ORANGE_SOFT_BUTTON_CLASS}
            >
              <Hand className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>
                {isOtherTakeover
                  ? `${student.takeover?.teacher_name} 接管中`
                  : "接管编辑（60秒）"}
              </span>
            </AppleButton>
          )}
          <AppleButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="focus-custom-run-toggle"
            onClick={() => setCustomRunOpen((prev) => !prev)}
          >
            <Terminal className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>{customRunOpen ? "收起自测" : "自测运行"}</span>
          </AppleButton>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <AppleButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="focus-showcase-anon-btn"
            onClick={() =>
              onPromoteStage("showcase_code", {
                studentId: student.student_id,
                anonymous: true,
              })
            }
            className={
              isOnAir && stage.mode === "showcase_code" && stage.anonymous
                ? "!border-transparent !bg-[#be123c] !text-white hover:!bg-[#9f1239] shadow-[0_2px_8px_rgba(190,18,60,0.28)]"
                : LIVE_DANGER_SOFT_BUTTON_CLASS
            }
          >
            <EyeOff className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>匿名上台</span>
          </AppleButton>
          <AppleButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="focus-showcase-named-btn"
            onClick={() =>
              onPromoteStage("showcase_code", {
                studentId: student.student_id,
                anonymous: false,
              })
            }
            className={
              isOnAir && stage.mode === "showcase_code" && !stage.anonymous
                ? "!border-transparent !bg-[#be123c] !text-white hover:!bg-[#9f1239] shadow-[0_2px_8px_rgba(190,18,60,0.28)]"
                : ""
            }
          >
            <UserCheck className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>实名上台</span>
          </AppleButton>
          <AppleButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="focus-split-stage-btn"
            onClick={() => {
              onPromoteStage("split", {
                studentId: student.student_id,
                anonymous: true,
              });
              onEnterSplitMode?.();
            }}
            className={
              isOnAir && stage.mode === "split"
                ? "!border-transparent !bg-[#be123c] !text-white hover:!bg-[#9f1239] shadow-[0_2px_8px_rgba(190,18,60,0.28)]"
                : ""
            }
          >
            <Columns2 className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>分屏白板</span>
          </AppleButton>
        </div>
      </div>

      {student.takeover ? (
        <div
          role="status"
          data-testid="focus-takeover-banner"
          className={`flex shrink-0 flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-[12.5px] font-medium ${LIVE_BANNER_TONE_CLASSES.orange}`}
        >
          <span className="flex flex-wrap items-center gap-1.5">
            <ShieldCheck className="h-4 w-4 shrink-0" strokeWidth={1.8} />
            <strong>
              {isMyTakeover
                ? "接管编辑中（你已获得控制权）"
                : `由 ${student.takeover.teacher_name} 接管编辑中`}
            </strong>
            <span>· 版本 #{student.takeover.revision} · 剩余</span>
            <strong className="apple-tabular font-mono" data-testid="focus-takeover-countdown">
              {remainingSeconds} 秒
            </strong>
            <span>{isMyTakeover ? "（学生端只读）" : "（只读）"}</span>
          </span>
          {isMyTakeover ? (
            <AppleButton
              type="button"
              variant="primary"
              size="sm"
              onClick={() => wsClient?.sendTakeoverRelease(student.student_id)}
              className="!h-7 !bg-[#b45309] !text-white hover:!bg-[#92400e]"
            >
              立即释放
            </AppleButton>
          ) : null}
        </div>
      ) : reclaimNotice ? (
        <div
          role="status"
          data-testid="focus-takeover-reclaim-notice"
          className={`flex shrink-0 flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-[12.5px] font-medium ${LIVE_BANNER_TONE_CLASSES.blue}`}
        >
          <span>{reclaimNotice}</span>
          <AppleButton
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setReclaimNotice(null)}
            className="!h-7 !px-2.5 !text-[#0055b3] dark:!text-[#93c5fd]"
          >
            知道了
          </AppleButton>
        </div>
      ) : null}

      <div className="flex min-h-[220px] flex-1 flex-col overflow-hidden bg-[#15171c] lg:min-h-0">
        <MonacoCodeEditor
          value={isMyTakeover ? draftCode : serverCode}
          language={editorLanguage}
          modelPath={modelPath}
          readOnly={!isMyTakeover}
          onChange={handleMonacoChange}
          onLiveShareReady={setBridge}
        />
      </div>

      <div
        data-testid="focus-annotations-panel"
        className="flex max-h-[188px] shrink-0 flex-col gap-2 overflow-y-auto border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/55 px-4 py-2.5"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[var(--apple-ink)]">
            <MessageSquarePlus className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>批注</span>
          </span>
          <label className="inline-flex items-center gap-1 text-[12px] text-[var(--apple-ink-secondary)]">
            <span>第</span>
            <input
              type="number"
              min={1}
              data-testid="focus-annotation-start-line"
              value={annoStartLine}
              onChange={(event) => setAnnoStartLine(event.target.value)}
              className="apple-tabular h-7 w-14 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 text-[12px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            />
          </label>
          <label className="inline-flex items-center gap-1 text-[12px] text-[var(--apple-ink-secondary)]">
            <span>至</span>
            <input
              type="number"
              min={1}
              data-testid="focus-annotation-end-line"
              value={annoEndLine}
              onChange={(event) => setAnnoEndLine(event.target.value)}
              className="apple-tabular h-7 w-14 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 text-[12px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            />
            <span>行</span>
          </label>
          <div className="inline-flex items-center gap-1">
            {ANNOTATION_COLORS.map((color) => (
              <button
                key={color}
                type="button"
                aria-label={`批注颜色：${ANNOTATION_COLOR_LABELS_ZH[color]}`}
                data-testid={`focus-annotation-color-${color}`}
                style={{ backgroundColor: ANNOTATION_COLOR_HEX[color] }}
                onClick={() => setAnnoColor(color)}
                className={`h-[18px] w-[18px] cursor-pointer rounded-full border-2 transition-transform ${
                  annoColor === color
                    ? "scale-110 border-[var(--apple-ink)] shadow-[0_0_0_1px_var(--apple-surface)_inset]"
                    : "border-transparent hover:scale-105"
                }`}
              />
            ))}
          </div>
          <input
            type="text"
            placeholder="输入行内批注内容..."
            data-testid="focus-annotation-message"
            value={annoMessage}
            onChange={(event) => setAnnoMessage(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                handleAddAnnotation();
              }
            }}
            className="h-8 min-w-[160px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[12.5px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)]"
          />
          <AppleButton
            type="button"
            variant="primary"
            size="sm"
            data-testid="focus-annotation-submit"
            disabled={!annoMessage.trim()}
            onClick={handleAddAnnotation}
          >
            添加批注
          </AppleButton>
          {annotations.length > 0 ? (
            <AppleButton
              type="button"
              variant="danger"
              size="sm"
              data-testid="focus-annotation-clear-btn"
              onClick={() => wsClient?.sendAnnotationClear(student.student_id)}
              className={LIVE_DANGER_SOFT_BUTTON_CLASS}
            >
              清空（{annotations.length}）
            </AppleButton>
          ) : null}
        </div>

        {annotations.length > 0 ? (
          <div className="flex flex-col gap-1.5">
            {annotations.map((ann) => (
              <div
                key={ann.id}
                style={{ borderLeftColor: ANNOTATION_COLOR_HEX[ann.color] }}
                data-testid={`focus-annotation-item-${ann.id}`}
                className="flex items-center justify-between gap-2 rounded-xl border border-[var(--apple-glass-border)] border-l-4 bg-[var(--apple-surface)] px-3 py-1.5 text-[12.5px]"
              >
                <span className="min-w-0 truncate">
                  <strong className="apple-tabular font-mono font-semibold">
                    第 {ann.line}
                    {ann.end_line > ann.line ? `–${ann.end_line}` : ""} 行
                  </strong>{" "}
                  （{ANNOTATION_COLOR_LABELS_ZH[ann.color]}）：{ann.message}
                </span>
                <AppleButton
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid={`focus-annotation-delete-${ann.id}`}
                  onClick={() => wsClient?.sendAnnotationDelete(student.student_id, ann.id)}
                  className="!h-7 !px-2 text-[var(--apple-ink-secondary)] hover:text-[var(--apple-red)]"
                >
                  <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>删除</span>
                </AppleButton>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      {customRunOpen ? (
        <div
          data-testid="focus-custom-run-panel"
          className="flex max-h-[260px] shrink-0 flex-col gap-2.5 overflow-y-auto border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 py-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="text-[13px] font-semibold text-[var(--apple-ink)]">
                教师自测运行
              </strong>
              <LiveBadge tone="neutral">高优队列</LiveBadge>
              {runPhase.kind === "running" ? (
                <LiveBadge tone="blue">
                  {formatCustomRunPhaseStatusZh(runPhase.status)}...
                </LiveBadge>
              ) : runPhase.kind === "done" ? (
                <LiveBadge
                  tone={getCustomRunBadgeTone(runPhase.result.status)}
                  data-testid="focus-custom-run-status"
                >
                  {formatCustomRunStatusZh(runPhase.result.status)}
                  {runPhase.result.time_ms !== null ? ` · ${runPhase.result.time_ms} ms` : ""}
                  {runPhase.result.memory_kb !== null ? ` · ${runPhase.result.memory_kb} KB` : ""}
                </LiveBadge>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                <input
                  type="checkbox"
                  data-testid="focus-custom-run-broadcast-toggle"
                  checked={broadcastRunOutput}
                  onChange={(event) => setBroadcastRunOutput(event.target.checked)}
                  className="h-3.5 w-3.5 accent-[var(--apple-blue)]"
                />
                <span>广播输出到舞台</span>
              </label>
              <AppleButton
                type="button"
                variant="primary"
                size="sm"
                data-testid="focus-custom-run-btn"
                disabled={runPhase.kind === "running"}
                onClick={() => void handleTriggerTeacherCustomRun()}
              >
                <Play className="h-3.5 w-3.5" strokeWidth={2} />
                <span>{runPhase.kind === "running" ? "运行中..." : "运行代码"}</span>
              </AppleButton>
            </div>
          </div>

          {runPhase.kind === "error" ? (
            <div
              role="alert"
              className={`rounded-xl border px-3 py-2 text-[12.5px] font-medium ${LIVE_BANNER_TONE_CLASSES.red}`}
            >
              {runPhase.message}
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5 text-[12px]">
              <span className="font-medium text-[var(--apple-ink-secondary)]">自定义输入</span>
              <textarea
                rows={3}
                data-testid="focus-custom-run-stdin"
                placeholder="输入测试数据..."
                value={customStdin}
                onChange={(event) => setCustomStdin(event.target.value)}
                className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-2.5 font-mono text-[12px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              />
            </label>

            <div className="flex flex-col gap-1.5 text-[12px]">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-[var(--apple-ink-secondary)]">运行输出</span>
                {runPhase.kind === "done" ? (
                  <AppleButton
                    type="button"
                    variant="secondary"
                    size="sm"
                    data-testid="focus-custom-run-broadcast-now-btn"
                    onClick={() => broadcastTerminalResult(runPhase.result)}
                    className={`!h-6 !px-2.5 !text-[11.5px] ${LIVE_DANGER_SOFT_BUTTON_CLASS}`}
                  >
                    推送到舞台
                  </AppleButton>
                ) : null}
              </div>
              <pre
                data-testid="focus-custom-run-output"
                className="m-0 max-h-[116px] min-h-[72px] overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[#15171c] p-2.5 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-slate-200"
              >
                {runPhase.kind === "done"
                  ? [
                      runPhase.result.compile_output
                        ? `[编译输出]\n${runPhase.result.compile_output}`
                        : null,
                      runPhase.result.stdout ? runPhase.result.stdout : "（无标准输出）",
                      runPhase.result.stderr ? `[错误输出]\n${runPhase.result.stderr}` : null,
                    ]
                      .filter(Boolean)
                      .join("\n")
                  : runPhase.kind === "running"
                    ? "沙箱运行中..."
                    : "点击「运行代码」对当前代码快照执行自测。"}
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
    <motion.div
      key="focus-drawer-backdrop"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      role="dialog"
      aria-modal="true"
      aria-label={`巡视学生：${student.display_name}`}
      data-testid="focus-drawer"
      onClick={onClose}
      className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-sm lg:absolute lg:inset-0 lg:z-30"
    >
      <motion.div
        initial={{ x: "100%" }}
        animate={{ x: 0 }}
        exit={{ x: "100%" }}
        transition={APPLE_SPRING_DEFAULT}
        onClick={(event) => event.stopPropagation()}
        className="flex h-full w-full max-w-[940px] flex-col overflow-hidden border-l border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-float)] md:w-[min(72%,940px)] md:min-w-[460px]"
      >
        {inspectorBody}
      </motion.div>
    </motion.div>
  );
}
