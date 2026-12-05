import {
  LIVE_WS_PROTOCOL_VERSION,
  MAX_GRID_SUBSCRIBE_IDS,
  TAKEOVER_HEARTBEAT_INTERVAL_MS,
  computeReconnectDelayMs,
  isTerminalLiveCloseCode,
  parseServerEnvelope,
  type LiveCursorPosition,
  type LiveServerEnvelope,
  type LiveSessionAction,
  type StageMode,
} from "./live-session-domain.ts";
import type { AnnotationColor } from "./workspace-seams.ts";

export interface WebSocketLike {
  readonly readyState: number;
  onopen: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onerror: ((event: unknown) => void) | null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null;
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

export const WS_READY_STATE_OPEN = 1;

export interface LiveWsTimerScheduler {
  setTimeout(fn: () => void, ms: number): ReturnType<typeof setTimeout>;
  clearTimeout(id: ReturnType<typeof setTimeout>): void;
  setInterval(fn: () => void, ms: number): ReturnType<typeof setInterval>;
  clearInterval(id: ReturnType<typeof setInterval>): void;
}

export interface LiveWsClientOptions {
  url: string;
  onAction: (action: LiveSessionAction) => void;
  createSocket?: (url: string) => WebSocketLike;
  timers?: LiveWsTimerScheduler;
  random?: () => number;
  heartbeatIntervalMs?: number;
}

const DEFAULT_TIMERS: LiveWsTimerScheduler = {
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (id) => globalThis.clearTimeout(id),
  setInterval: (fn, ms) => globalThis.setInterval(fn, ms),
  clearInterval: (id) => globalThis.clearInterval(id),
};

function defaultSocketFactory(url: string): WebSocketLike {
  return new WebSocket(url) as unknown as WebSocketLike;
}

export class LiveSessionWsClient {
  private readonly url: string;
  private readonly onAction: (action: LiveSessionAction) => void;
  private readonly createSocket: (url: string) => WebSocketLike;
  private readonly timers: LiveWsTimerScheduler;
  private readonly random: () => number;
  private readonly heartbeatIntervalMs: number;

  private socket: WebSocketLike | null = null;
  private seq = 0;
  private disposed = false;
  private sessionEnded = false;
  private reconnectAttempt = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private heartbeatTimers = new Map<number, ReturnType<typeof setInterval>>();

  constructor(options: LiveWsClientOptions) {
    this.url = options.url;
    this.onAction = options.onAction;
    this.createSocket = options.createSocket ?? defaultSocketFactory;
    this.timers = options.timers ?? DEFAULT_TIMERS;
    this.random = options.random ?? (() => Math.random());
    this.heartbeatIntervalMs =
      options.heartbeatIntervalMs ?? TAKEOVER_HEARTBEAT_INTERVAL_MS;
  }

  connect(): void {
    if (this.disposed) {
      return;
    }
    this.clearReconnectTimer();
    this.onAction({ kind: "ws.connecting" });
    this.openSocket();
  }

  disconnect(): void {
    this.disposed = true;
    this.clearReconnectTimer();
    this.stopAllTakeoverHeartbeats();
    const sock = this.socket;
    this.socket = null;
    if (sock) {
      sock.onopen = null;
      sock.onmessage = null;
      sock.onerror = null;
      sock.onclose = null;
      try {
        sock.close(1000, "CLIENT_DISCONNECT");
      } catch {
      }
    }
    this.onAction({ kind: "ws.closed", closeCode: 1000, closeReason: "CLIENT_DISCONNECT" });
  }

  isOpen(): boolean {
    return this.socket !== null && this.socket.readyState === WS_READY_STATE_OPEN;
  }

  sendFrame(type: string, payload: Record<string, unknown> = {}): boolean {
    if (!this.isOpen() || !this.socket) {
      return false;
    }
    this.seq += 1;
    const envelope = {
      v: LIVE_WS_PROTOCOL_VERSION,
      type,
      seq: this.seq,
      ts: new Date().toISOString(),
      payload,
    };
    try {
      const frame = JSON.stringify(envelope);
      if (type.startsWith("wb.") && /data:image\//i.test(frame)) return false;
      this.socket.send(frame);
      return true;
    } catch {
      return false;
    }
  }

  sendShareStart(payload: {
    code: string;
    language: string;
    file_name?: string | null;
    problem_code?: string | null;
    cursor?: LiveCursorPosition | null;
  }): boolean {
    return this.sendFrame("share.start", payload);
  }

  sendShareStop(): boolean {
    return this.sendFrame("share.stop", {});
  }

  sendShareCodeUpdate(payload: {
    code: string;
    language: string;
    file_name?: string | null;
    problem_code?: string | null;
    cursor?: LiveCursorPosition | null;
  }): boolean {
    return this.sendFrame("share.code_update", payload);
  }

  sendRaiseHand(raised: boolean): boolean {
    return this.sendFrame("share.raise_hand", { raised });
  }

  sendShareInvite(studentId: number, message?: string | null): boolean {
    return this.sendFrame("share.invite", {
      student_id: studentId,
      message: message ?? null,
    });
  }

  sendShareForceStop(studentId: number, reason?: string | null): boolean {
    return this.sendFrame("share.force_stop", {
      student_id: studentId,
      reason: reason ?? null,
    });
  }

  sendGridSubscribe(studentIds: readonly number[]): boolean {
    const deduped: number[] = [];
    const seen = new Set<number>();
    for (const sid of studentIds) {
      if (Number.isInteger(sid) && sid > 0 && !seen.has(sid)) {
        seen.add(sid);
        deduped.push(sid);
        if (deduped.length >= MAX_GRID_SUBSCRIBE_IDS) {
          break;
        }
      }
    }
    return this.sendFrame("grid.subscribe", { student_ids: deduped });
  }

  sendFocusSet(studentId: number | null): boolean {
    return this.sendFrame("focus.set", { student_id: studentId });
  }

  sendAnnotationUpsert(
    studentId: number,
    annotation: {
      id?: string;
      line: number;
      end_line?: number;
      column?: number | null;
      end_column?: number | null;
      message: string;
      color?: AnnotationColor;
    },
  ): boolean {
    return this.sendFrame("annotation.upsert", {
      student_id: studentId,
      annotation,
    });
  }

  sendAnnotationDelete(studentId: number, annotationId: string): boolean {
    return this.sendFrame("annotation.delete", {
      student_id: studentId,
      annotation_id: annotationId,
    });
  }

  sendAnnotationClear(studentId: number): boolean {
    return this.sendFrame("annotation.clear", { student_id: studentId });
  }

  sendTakeoverAcquire(studentId: number): boolean {
    return this.sendFrame("takeover.acquire", { student_id: studentId });
  }

  sendTakeoverHeartbeat(studentId: number): boolean {
    return this.sendFrame("takeover.heartbeat", { student_id: studentId });
  }

  sendTakeoverEdit(
    studentId: number,
    payload: { code: string; language?: string; cursor?: LiveCursorPosition | null },
  ): boolean {
    return this.sendFrame("takeover.edit", {
      student_id: studentId,
      ...payload,
    });
  }

  sendTakeoverRelease(studentId: number): boolean {
    this.stopTakeoverHeartbeat(studentId);
    return this.sendFrame("takeover.release", { student_id: studentId });
  }

  sendTakeoverReclaim(stopSharing = false): boolean {
    return this.sendFrame("takeover.reclaim", { stop_sharing: stopSharing });
  }

  startTakeoverHeartbeat(studentId: number): void {
    if (this.heartbeatTimers.has(studentId) || this.disposed) {
      return;
    }
    const timer = this.timers.setInterval(() => {
      if (!this.disposed && this.isOpen()) {
        this.sendTakeoverHeartbeat(studentId);
      }
    }, this.heartbeatIntervalMs);
    this.heartbeatTimers.set(studentId, timer);
  }

  stopTakeoverHeartbeat(studentId: number): void {
    const existing = this.heartbeatTimers.get(studentId);
    if (existing !== undefined) {
      this.timers.clearInterval(existing);
      this.heartbeatTimers.delete(studentId);
    }
  }

  stopAllTakeoverHeartbeats(): void {
    for (const timer of this.heartbeatTimers.values()) {
      this.timers.clearInterval(timer);
    }
    this.heartbeatTimers.clear();
  }

  sendStageSet(
    mode: StageMode,
    options?: { studentId?: number | null; anonymous?: boolean },
  ): boolean {
    const payload: Record<string, unknown> = { mode };
    if (mode === "showcase_code" || mode === "split") {
      payload.student_id = options?.studentId ?? null;
      payload.anonymous = Boolean(options?.anonymous);
    }
    return this.sendFrame("stage.set", payload);
  }

  sendStageCustomRun(payload: {
    job_id: string;
    status: string;
    language: string;
    stdout: string;
    stderr: string;
    compile_output: string;
    time_ms: number | null;
    memory_kb: number | null;
    exit_code: number | null;
  }): boolean {
    return this.sendFrame("stage.custom_run", payload);
  }

  sendWbPageCreate(title?: string, select = true): boolean {
    return this.sendFrame("wb.page_create", {
      ...(title ? { title } : {}),
      select,
    });
  }

  sendWbPageSelect(pageId: string): boolean {
    return this.sendFrame("wb.page_select", { page_id: pageId });
  }

  sendWbPageDelete(pageId: string): boolean {
    return this.sendFrame("wb.page_delete", { page_id: pageId });
  }

  sendWbElementsDelta(payload: {
    page_id?: string;
    elements: Record<string, unknown>[];
    files?: Record<string, unknown>;
  }): boolean {
    return this.sendFrame("wb.elements_delta", payload);
  }

  sendWbPointer(payload: {
    page_id?: string;
    x: number;
    y: number;
    button?: string;
    visible?: boolean;
  }): boolean {
    return this.sendFrame("wb.pointer", payload);
  }

  sendWbViewport(payload: {
    page_id?: string;
    scrollX: number;
    scrollY: number;
    zoom: number;
  }): boolean {
    return this.sendFrame("wb.viewport", payload);
  }

  private openSocket(): void {
    if (this.disposed) {
      return;
    }
    const sock = this.createSocket(this.url);
    this.socket = sock;

    sock.onopen = () => {
      if (this.disposed || this.socket !== sock) {
        return;
      }
      this.reconnectAttempt = 0;
      this.onAction({ kind: "ws.open" });
    };

    sock.onmessage = (event) => {
      if (this.disposed || this.socket !== sock) {
        return;
      }
      if (typeof event.data !== "string") {
        return;
      }
      const frame = parseServerEnvelope(event.data);
      if (!frame) {
        return;
      }
      this.handleIncomingFrame(frame);
    };

    sock.onerror = () => {};

    sock.onclose = (event) => {
      if (this.socket !== sock) {
        return;
      }
      this.socket = null;
      this.stopAllTakeoverHeartbeats();
      if (this.disposed) {
        return;
      }
      const closeCode = typeof event.code === "number" ? event.code : null;
      const closeReason = typeof event.reason === "string" && event.reason ? event.reason : null;
      if (this.sessionEnded || isTerminalLiveCloseCode(closeCode)) {
        this.onAction({ kind: "ws.closed", closeCode, closeReason });
        return;
      }
      this.onAction({ kind: "ws.reconnecting", closeCode, closeReason });
      const delayMs = computeReconnectDelayMs(this.reconnectAttempt, this.random());
      this.reconnectAttempt += 1;
      this.clearReconnectTimer();
      this.reconnectTimer = this.timers.setTimeout(() => {
        this.reconnectTimer = null;
        this.openSocket();
      }, delayMs);
    };
  }

  private handleIncomingFrame(frame: LiveServerEnvelope): void {
    if (frame.type === "ping") {
      this.sendFrame("pong", {});
      return;
    }
    if (frame.type === "session.ended") {
      this.sessionEnded = true;
      this.stopAllTakeoverHeartbeats();
    }
    if (frame.type === "takeover.released" || frame.type === "takeover.reclaimed") {
      const sid = frame.payload.student_id;
      if (typeof sid === "number" && Number.isInteger(sid) && sid > 0) {
        this.stopTakeoverHeartbeat(sid);
      }
    }
    this.onAction({ kind: "server.frame", frame });
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      this.timers.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }
}
