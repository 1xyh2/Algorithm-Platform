import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_GRID_SUBSCRIBE_IDS,
  WS_CLOSE_FORBIDDEN,
  buildPreviewLines,
  computeGridScale,
  computeReconnectDelayMs,
  computeTakeoverRemainingSeconds,
  createInitialLiveSessionState,
  filterAndPaginateRoster,
  formatStageDisplayLabel,
  isExamModeApiError,
  isTakeoverHeldBySelf,
  mapLiveAnnotationsToRemote,
  parseServerEnvelope,
  reduceLiveSessionState,
  tokenizeCodePreviewLine,
  type LiveRosterShare,
} from "../src/lib/live-session-domain.ts";

function makeShare(
  studentId: number,
  overrides: Partial<LiveRosterShare> = {},
): LiveRosterShare {
  return {
    student_id: studentId,
    username: `stu_${studentId}`,
    display_name: `Student ${String(studentId).padStart(2, "0")}`,
    status: "active",
    hand_raised: false,
    hand_raised_at: null,
    language: "cpp20",
    file_name: `main_${studentId}.cpp`,
    problem_code: "P1001",
    latest_verdict: null,
    revision: 1,
    started_at: "2026-12-05T08:00:00.000Z",
    updated_at: "2026-12-05T08:00:00.000Z",
    disconnected_at: null,
    takeover: null,
    ...overrides,
  };
}

test("adaptive grid layout handles 0, 1, 6, and 60 sharing students with max-12 pagination", () => {
  assert.equal(computeGridScale(0), "empty");
  assert.equal(computeGridScale(1), "single");
  assert.equal(computeGridScale(2), "grid_3x2");
  assert.equal(computeGridScale(6), "grid_3x2");
  assert.equal(computeGridScale(7), "grid_4x3");
  assert.equal(computeGridScale(60), "grid_4x3");

  const one = filterAndPaginateRoster([makeShare(1)], { filter: "all", page: 1 });
  assert.equal(one.scaleMode, "single");
  assert.equal(one.visibleItems.length, 1);
  assert.deepEqual(one.visibleStudentIds, [1]);

  const six = filterAndPaginateRoster(
    Array.from({ length: 6 }, (_, i) => makeShare(i + 1)),
    { filter: "all", page: 1 },
  );
  assert.equal(six.scaleMode, "grid_3x2");
  assert.equal(six.totalPages, 1);
  assert.equal(six.visibleItems.length, 6);

  const sixty = filterAndPaginateRoster(
    Array.from({ length: 60 }, (_, i) => makeShare(i + 1)),
    { filter: "all", page: 2 },
  );
  assert.equal(sixty.scaleMode, "grid_4x3");
  assert.equal(sixty.totalPages, 5);
  assert.equal(sixty.page, 2);
  assert.equal(sixty.visibleItems.length, MAX_GRID_SUBSCRIBE_IDS);
  assert.equal(sixty.visibleStudentIds.length, 12);

  const clamped = filterAndPaginateRoster(
    Array.from({ length: 60 }, (_, i) => makeShare(i + 1)),
    { filter: "all", page: 99 },
  );
  assert.equal(clamped.page, 5);
  assert.equal(clamped.visibleItems.length, 12);
});

test("grid filters support all, hand_raised, not_ac, and typing with priority ordering", () => {
  const now = 1_700_000_010_000;
  const roster: LiveRosterShare[] = [
    makeShare(1, { display_name: "Alice", latest_verdict: "AC" }),
    makeShare(2, { display_name: "Bob", hand_raised: true, latest_verdict: "WA" }),
    makeShare(3, { display_name: "Carol", status: "reconnecting", latest_verdict: "TLE" }),
    makeShare(4, { display_name: "Dave", latest_verdict: null }),
  ];
  const typingAt: Record<number, number> = {
    1: now - 1500,
    3: now - 500,
    4: now - 25_000,
  };

  const allRes = filterAndPaginateRoster(roster, {
    filter: "all",
    page: 1,
    lastTypingAtByStudentId: typingAt,
    nowMs: now,
  });
  assert.deepEqual(
    allRes.visibleStudentIds,
    [2, 1, 4, 3],
    "hand_raised first, then active alphabetical, then reconnecting",
  );
  assert.deepEqual(allRes.counts, { all: 4, hand_raised: 1, not_ac: 3, typing: 1 });

  const raised = filterAndPaginateRoster(roster, {
    filter: "hand_raised",
    page: 1,
    lastTypingAtByStudentId: typingAt,
    nowMs: now,
  });
  assert.deepEqual(raised.visibleStudentIds, [2]);

  const notAc = filterAndPaginateRoster(roster, {
    filter: "not_ac",
    page: 1,
    lastTypingAtByStudentId: typingAt,
    nowMs: now,
  });
  assert.deepEqual(notAc.visibleStudentIds, [2, 4, 3]);

  const typing = filterAndPaginateRoster(roster, {
    filter: "typing",
    page: 1,
    lastTypingAtByStudentId: typingAt,
    nowMs: now,
  });
  assert.deepEqual(typing.visibleStudentIds, [1]);
});

test("reducer hydrates session.state_sync, preserves teacher takeover state, and enforces stage monotonicity", () => {
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "session.state_sync",
      seq: 1,
      ts: "2026-12-05T08:00:00.000Z",
      payload: {
        role_in_session: "teacher",
        session: {
          id: 10,
          public_id: "sess-1",
          org_id: 2,
          class_id: 3,
          class_name: "OI Class A",
          title: "DP Review",
          status: "active",
          started_at: "2026-12-05T08:00:00.000Z",
        },
        stage: {
          mode: "showcase_code",
          student_id: 42,
          student_username: "alice",
          student_display_name: "Alice",
          anonymous: true,
          student_display_label: "Student #3",
          code_snapshot: {
            code: "int main() {}",
            language: "cpp20",
            file_name: "main.cpp",
            problem_code: "P1001",
            revision: 2,
          },
          annotations: [
            {
              id: "ann-1",
              line: 1,
              end_line: 1,
              message: "Watch overflow",
              color: "red",
              author_name: "Teacher Lin",
            },
          ],
          stage_version: 5,
        },
        whiteboard: {
          active_page_id: "page-1",
          pages: [{ id: "page-1", title: "Page 1", order: 0 }],
          elements: [],
          files: {},
          page_version: 0,
          viewport: { page_id: "page-1", scrollX: 0, scrollY: 0, zoom: 1 },
        },
        self_state: {
          conn_id: "conn-t1",
          focused_student_id: null,
          grid_subscribed_ids: [],
        },
        roster_shares: [
          {
            student_id: 42,
            username: "alice",
            display_name: "Alice",
            status: "active",
            hand_raised: false,
            language: "cpp20",
            file_name: "main.cpp",
            problem_code: "P1001",
            latest_verdict: "WA",
            revision: 2,
            takeover: {
              student_id: 42,
              teacher_id: 7,
              teacher_conn_id: "conn-t1",
              teacher_name: "Teacher Lin",
              revision: 2,
              expires_at: "2026-12-05T08:01:00.000Z",
            },
          },
        ],
      },
    },
  });

  assert.equal(state.connectionStatus, "connected");
  assert.equal(state.teacherSelf.conn_id, "conn-t1");
  assert.equal(formatStageDisplayLabel(state.stage), "Student #3");
  assert.equal(
    isTakeoverHeldBySelf(state.rosterByStudentId[42]?.takeover ?? null, state.teacherSelf.conn_id),
    true,
  );
  assert.equal(
    computeTakeoverRemainingSeconds(
      state.rosterByStudentId[42]?.takeover ?? null,
      Date.parse("2026-12-05T08:00:25.000Z"),
    ),
    35,
  );

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "share.roster_updated",
      seq: 2,
      ts: "2026-12-05T08:00:10.000Z",
      payload: {
        student_id: 42,
        username: "alice",
        display_name: "Alice",
        status: "active",
        hand_raised: true,
        language: "cpp20",
        revision: 3,
      },
    },
  });
  assert.equal(state.rosterByStudentId[42].hand_raised, true);
  assert.equal(state.rosterByStudentId[42].takeover?.teacher_conn_id, "conn-t1");

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "stage.updated",
      seq: 3,
      ts: "2026-12-05T08:00:12.000Z",
      payload: {
        mode: "idle",
        stage_version: 4,
      },
    },
  });
  assert.equal(state.stage.mode, "showcase_code");
  assert.equal(state.stage.stage_version, 5);

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "stage.updated",
      seq: 4,
      ts: "2026-12-05T08:00:15.000Z",
      payload: {
        mode: "split",
        student_id: 42,
        anonymous: true,
        student_display_label: "Student #3",
        stage_version: 6,
      },
    },
  });
  assert.equal(state.stage.mode, "split");
  assert.equal(state.stage.stage_version, 6);
});

test("student reducer tracks invite, takeover lock, monotonic edits, reclaim, and exam mode block", () => {
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "session.state_sync",
      seq: 1,
      ts: "2026-12-05T08:00:00.000Z",
      payload: {
        role_in_session: "student",
        session: {
          id: 1,
          public_id: "sess-s",
          org_id: 1,
          class_id: 1,
          class_name: "Class 1",
          title: null,
          status: "active",
          started_at: "2026-12-05T08:00:00.000Z",
        },
        stage: { mode: "idle", stage_version: 0 },
        whiteboard: { active_page_id: "page-1", pages: [], elements: [], files: {}, page_version: 0 },
        self_state: {
          sharing: false,
          share_status: null,
          hand_raised: false,
          cadence_ms: 500,
          under_takeover: false,
          takeover: null,
          annotations: [],
        },
      },
    },
  });

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "share.invite",
      seq: 2,
      ts: "2026-12-05T08:00:01.000Z",
      payload: { teacher_id: 5, teacher_name: "Coach Wang", message: "Please share your DP loop" },
    },
  });
  assert.equal(state.studentSelf.sharing, false, "invite never auto-shares");
  assert.equal(state.studentSelf.pending_invite?.teacher_name, "Coach Wang");

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.acquired",
      seq: 3,
      ts: "2026-12-05T08:00:02.000Z",
      payload: {
        student_id: 99,
        teacher_id: 5,
        teacher_name: "Coach Wang",
        revision: 4,
        expires_at: "2026-12-05T08:01:02.000Z",
      },
    },
  });
  assert.equal(state.studentSelf.under_takeover, true);

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.edit",
      seq: 4,
      ts: "2026-12-05T08:00:03.000Z",
      payload: {
        student_id: 99,
        teacher_id: 5,
        teacher_name: "Coach Wang",
        code: "// fixed\n",
        language: "cpp20",
        revision: 5,
      },
    },
  });
  assert.equal(state.lastTakeoverEdit?.code, "// fixed\n");

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.edit",
      seq: 5,
      ts: "2026-12-05T08:00:04.000Z",
      payload: {
        student_id: 99,
        teacher_id: 5,
        teacher_name: "Coach Wang",
        code: "// stale\n",
        language: "cpp20",
        revision: 4,
      },
    },
  });
  assert.equal(state.lastTakeoverEdit?.code, "// fixed\n");

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.reclaimed",
      seq: 6,
      ts: "2026-12-05T08:00:05.000Z",
      payload: { student_id: 99, read_only: false },
    },
  });
  assert.equal(state.studentSelf.under_takeover, false);
  assert.equal(state.studentSelf.takeover, null);

  state = reduceLiveSessionState(state, {
    kind: "ws.closed",
    closeCode: WS_CLOSE_FORBIDDEN,
    closeReason: "EXAM_MODE_ACTIVE",
  });
  assert.equal(state.examModeBlocked, true);
  assert.equal(isExamModeApiError(403, "EXAM_MODE_ACTIVE"), true);
  assert.equal(isExamModeApiError(403, "FORBIDDEN"), false);
});

test("reconnect backoff schedule, envelope parser, annotation mapper, and lightweight highlighter", () => {
  assert.equal(computeReconnectDelayMs(0, 0), 1000);
  assert.equal(computeReconnectDelayMs(1, 0), 2000);
  assert.equal(computeReconnectDelayMs(2, 0), 4000);
  assert.equal(computeReconnectDelayMs(3, 0), 8000);
  assert.equal(computeReconnectDelayMs(10, 1), 10000);

  assert.equal(parseServerEnvelope("not json"), null);
  assert.equal(parseServerEnvelope(JSON.stringify({ v: 2, type: "ping", seq: 1, payload: {} })), null);
  const valid = parseServerEnvelope(
    JSON.stringify({ v: 1, type: "ping", seq: 7, ts: "2026-12-05T08:00:00.000Z", payload: {} }),
  );
  assert.equal(valid?.type, "ping");
  assert.equal(valid?.seq, 7);

  const remoteAnns = mapLiveAnnotationsToRemote([
    {
      id: "a1",
      line: 3,
      end_line: 5,
      column: null,
      end_column: null,
      message: "Check base case",
      color: "purple",
      author_id: 2,
      author_name: "Coach",
      updated_at: null,
    },
  ]);
  assert.deepEqual(remoteAnns, [
    {
      id: "a1",
      startLineNumber: 3,
      endLineNumber: 5,
      message: "Check base case",
      authorName: "Coach",
      color: "purple",
    },
  ]);

  assert.equal(buildPreviewLines("a\nb\nc\nd", 2).length, 2);
  const cppTokens = tokenizeCodePreviewLine('int sum = solve(42); // ok', "cpp20");
  assert.ok(cppTokens.some((t) => t.kind === "type" && t.text === "int"));
  assert.ok(cppTokens.some((t) => t.kind === "fn" && t.text === "solve"));
  assert.ok(cppTokens.some((t) => t.kind === "num" && t.text === "42"));
  assert.ok(cppTokens.some((t) => t.kind === "com" && t.text.includes("// ok")));

  const pyTokens = tokenizeCodePreviewLine('def run(): return "hi" # note', "python3");
  assert.ok(pyTokens.some((t) => t.kind === "kw" && t.text === "def"));
  assert.ok(pyTokens.some((t) => t.kind === "str" && t.text === '"hi"'));
  assert.ok(pyTokens.some((t) => t.kind === "com" && t.text.includes("# note")));
});
