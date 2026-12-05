import assert from "node:assert/strict";
import test from "node:test";

import {
  WS_CLOSE_FORBIDDEN,
  WS_CLOSE_SLOW_CONSUMER,
  type LiveSessionAction,
} from "../src/lib/live-session-domain.ts";
import {
  LiveSessionWsClient,
  WS_READY_STATE_OPEN,
  type LiveWsTimerScheduler,
  type WebSocketLike,
} from "../src/lib/live-ws-client.ts";

class FakeSocket implements WebSocketLike {
  readyState = 0;
  onopen: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null = null;
  sent: Array<Record<string, unknown>> = [];
  closedWith: Array<{ code?: number; reason?: string }> = [];

  open(): void {
    this.readyState = WS_READY_STATE_OPEN;
    this.onopen?.({});
  }

  receive(frame: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }

  close(code?: number, reason?: string): void {
    this.readyState = 3;
    this.closedWith.push({ code, reason });
  }

  triggerClose(code: number, reason = ""): void {
    this.readyState = 3;
    this.onclose?.({ code, reason });
  }
}

function createFakeTimers() {
  let nextId = 1;
  const timeouts = new Map<number, { fn: () => void; ms: number }>();
  const intervals = new Map<number, { fn: () => void; ms: number }>();

  const scheduler: LiveWsTimerScheduler = {
    setTimeout(fn, ms) {
      const id = nextId++;
      timeouts.set(id, { fn, ms });
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    clearTimeout(id) {
      timeouts.delete(id as unknown as number);
    },
    setInterval(fn, ms) {
      const id = nextId++;
      intervals.set(id, { fn, ms });
      return id as unknown as ReturnType<typeof setInterval>;
    },
    clearInterval(id) {
      intervals.delete(id as unknown as number);
    },
  };

  return {
    scheduler,
    timeouts,
    intervals,
    runNextTimeout() {
      const first = timeouts.entries().next();
      if (first.done) {
        return null;
      }
      const [id, entry] = first.value;
      timeouts.delete(id);
      entry.fn();
      return entry.ms;
    },
    runAllIntervals() {
      for (const entry of Array.from(intervals.values())) {
        entry.fn();
      }
    },
  };
}

test("LiveSessionWsClient auto-responds to ping, caps grid.subscribe at 12, and manages takeover heartbeat", () => {
  const sockets: FakeSocket[] = [];
  const actions: LiveSessionAction[] = [];
  const fakeTimers = createFakeTimers();

  const client = new LiveSessionWsClient({
    url: "ws://127.0.0.1/api/v1/live-sessions/pub-1/ws",
    onAction: (action) => actions.push(action),
    createSocket: () => {
      const sock = new FakeSocket();
      sockets.push(sock);
      return sock;
    },
    timers: fakeTimers.scheduler,
    random: () => 0,
    heartbeatIntervalMs: 15_000,
  });

  client.connect();
  assert.equal(sockets.length, 1);
  sockets[0].open();

  sockets[0].receive({ v: 1, type: "ping", seq: 1, ts: "2026-12-05T08:00:00.000Z", payload: {} });
  assert.equal(sockets[0].sent.length, 1);
  assert.equal(sockets[0].sent[0].type, "pong");

  const twentyIds = Array.from({ length: 20 }, (_, i) => i + 1);
  twentyIds.push(1, 2);
  client.sendGridSubscribe(twentyIds);
  const subFrame = sockets[0].sent[1] as { type: string; payload: { student_ids: number[] } };
  assert.equal(subFrame.type, "grid.subscribe");
  assert.equal(subFrame.payload.student_ids.length, 12);
  assert.deepEqual(subFrame.payload.student_ids, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);

  client.startTakeoverHeartbeat(42);
  assert.equal(fakeTimers.intervals.size, 1);
  fakeTimers.runAllIntervals();
  const hbFrame = sockets[0].sent[2] as { type: string; payload: { student_id: number } };
  assert.equal(hbFrame.type, "takeover.heartbeat");
  assert.equal(hbFrame.payload.student_id, 42);

  sockets[0].receive({
    v: 1,
    type: "takeover.reclaimed",
    seq: 2,
    ts: "2026-12-05T08:00:20.000Z",
    payload: { student_id: 42, read_only: false },
  });
  assert.equal(fakeTimers.intervals.size, 0);
  assert.ok(actions.some((a) => a.kind === "server.frame" && a.frame.type === "takeover.reclaimed"));

  client.disconnect();
});

test("LiveSessionWsClient reconnects with exponential backoff on 4408/1006 and stops on terminal codes", () => {
  const sockets: FakeSocket[] = [];
  const actions: LiveSessionAction[] = [];
  const fakeTimers = createFakeTimers();

  const client = new LiveSessionWsClient({
    url: "ws://127.0.0.1/api/v1/live-sessions/pub-2/ws",
    onAction: (action) => actions.push(action),
    createSocket: () => {
      const sock = new FakeSocket();
      sockets.push(sock);
      return sock;
    },
    timers: fakeTimers.scheduler,
    random: () => 0,
  });

  client.connect();
  sockets[0].open();
  sockets[0].triggerClose(WS_CLOSE_SLOW_CONSUMER, "SLOW_CONSUMER");
  assert.equal(fakeTimers.timeouts.size, 1);
  assert.equal(fakeTimers.runNextTimeout(), 1000);
  assert.equal(sockets.length, 2);

  sockets[1].triggerClose(1006, "");
  assert.equal(fakeTimers.runNextTimeout(), 2000);
  assert.equal(sockets.length, 3);

  sockets[2].triggerClose(1006, "");
  assert.equal(fakeTimers.runNextTimeout(), 4000);
  assert.equal(sockets.length, 4);

  sockets[3].open();
  sockets[3].triggerClose(WS_CLOSE_FORBIDDEN, "EXAM_MODE_ACTIVE");
  assert.equal(fakeTimers.timeouts.size, 0, "4403 must not reconnect");
  const lastAction = actions[actions.length - 1];
  assert.deepEqual(lastAction, {
    kind: "ws.closed",
    closeCode: WS_CLOSE_FORBIDDEN,
    closeReason: "EXAM_MODE_ACTIVE",
  });
});

test("LiveSessionWsClient does not reconnect after session.ended frame", () => {
  const sockets: FakeSocket[] = [];
  const fakeTimers = createFakeTimers();

  const client = new LiveSessionWsClient({
    url: "ws://127.0.0.1/api/v1/live-sessions/pub-3/ws",
    onAction: () => {},
    createSocket: () => {
      const sock = new FakeSocket();
      sockets.push(sock);
      return sock;
    },
    timers: fakeTimers.scheduler,
    random: () => 0,
  });

  client.connect();
  sockets[0].open();
  sockets[0].receive({
    v: 1,
    type: "session.ended",
    seq: 1,
    ts: "2026-12-05T08:10:00.000Z",
    payload: { public_id: "pub-3", end_reason: "manual" },
  });
  sockets[0].triggerClose(1006, "");
  assert.equal(fakeTimers.timeouts.size, 0);
});

test("LiveSessionWsClient supports empty grid.subscribe (whiteboard/split) and reclaim stop_sharing", () => {
  const sockets: FakeSocket[] = [];
  const fakeTimers = createFakeTimers();

  const client = new LiveSessionWsClient({
    url: "ws://127.0.0.1/api/v1/live-sessions/pub-4/ws",
    onAction: () => {},
    createSocket: () => {
      const sock = new FakeSocket();
      sockets.push(sock);
      return sock;
    },
    timers: fakeTimers.scheduler,
    random: () => 0,
  });

  client.connect();
  sockets[0].open();

  client.sendGridSubscribe([]);
  client.sendTakeoverReclaim(true);

  const gridFrame = sockets[0].sent[0] as { type: string; payload: { student_ids: number[] } };
  assert.equal(gridFrame.type, "grid.subscribe");
  assert.deepEqual(gridFrame.payload.student_ids, []);

  const reclaimFrame = sockets[0].sent[1] as { type: string; payload: { stop_sharing: boolean } };
  assert.equal(reclaimFrame.type, "takeover.reclaim");
  assert.equal(reclaimFrame.payload.stop_sharing, true);

  client.disconnect();
});

test("whiteboard frames accept asset URLs and reject nested inline image data", () => {
  const socket = new FakeSocket();
  const client = new LiveSessionWsClient({
    url: "ws://class.test",
    createSocket: () => socket,
    onAction: () => {},
    timers: createFakeTimers().scheduler,
  });
  client.connect();
  socket.open();
  const before = socket.sent.length;
  assert.equal(client.sendWbElementsDelta({ elements: [], files: { f: { dataURL: "data:image/png;base64,AA==" } } }), false);
  assert.equal(socket.sent.length, before);
  assert.equal(client.sendWbElementsDelta({ elements: [], files: { f: { url: "/api/v1/assets/20ab2b70-9876-451e-a450-123456789abc" } } }), true);
  assert.equal(socket.sent.length, before + 1);
  client.disconnect();
});
