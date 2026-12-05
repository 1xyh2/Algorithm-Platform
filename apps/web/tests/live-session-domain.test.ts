import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_GRID_SUBSCRIBE_IDS,
  WS_CLOSE_FORBIDDEN,
  buildPreviewLines,
  computeEffectiveFocusedStudentId,
  computeGridScale,
  computeGridSubscribeStudentIds,
  computeReconnectDelayMs,
  computeTakeoverRemainingSeconds,
  createDefaultStage,
  createInitialLiveSessionState,
  filterAndPaginateRoster,
  formatStageDisplayLabel,
  getVisibleStageFileName,
  indexClampedAnnotations,
  isExamModeApiError,
  isTakeoverHeldBySelf,
  mapLiveAnnotationsToRemote,
  parseServerEnvelope,
  reduceLiveSessionState,
  resolveShareFileKey,
  shouldApplyTakeoverEdit,
  shouldSendFocusSet,
  shouldStopSharingOnFileChange,
  tokenizeCodePreviewLine,
  type LiveAnnotation,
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
    last_code_at: null,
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

test("file-switch consent stops sharing/takeover and blocks takeover.edit on mismatched files", () => {
  assert.equal(resolveShareFileKey("file:10", "a.cpp"), "file:10");
  assert.equal(resolveShareFileKey(null, "a.cpp"), "a.cpp");
  assert.equal(resolveShareFileKey(null, null), null);

  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file:10" });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: { v: 1, type: "share.started", seq: 1, ts: null, payload: { student_id: 9, revision: 1 } },
  });
  assert.equal(state.studentSelf.sharing, true);
  assert.equal(state.studentSelf.shared_file_key, "file:10");

  assert.deepEqual(
    shouldStopSharingOnFileChange(state.studentSelf, "file:10", "file:10"),
    { stop: false, viaTakeoverReclaim: false },
  );
  assert.deepEqual(
    shouldStopSharingOnFileChange(state.studentSelf, "file:20", "file:10"),
    { stop: true, viaTakeoverReclaim: false },
  );
  assert.deepEqual(
    shouldStopSharingOnFileChange(state.studentSelf, null, "file:10"),
    { stop: true, viaTakeoverReclaim: false },
  );

  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "session.state_sync",
      seq: 2,
      ts: null,
      payload: {
        role_in_session: "student",
        stage: { mode: "idle", stage_version: 0 },
        whiteboard: { active_page_id: "page-1", pages: [], elements: [], files: {}, page_version: 0 },
        self_state: {
          sharing: true,
          share_status: "active",
          under_takeover: true,
          takeover: {
            student_id: 9,
            teacher_id: 5,
            teacher_name: "Coach",
            revision: 1,
            expires_at: "2026-12-05T09:00:00.000Z",
          },
          annotations: [],
        },
      },
    },
  });
  assert.equal(state.studentSelf.shared_file_key, "file:10");
  assert.deepEqual(
    shouldStopSharingOnFileChange(state.studentSelf, "file:20", "file:10"),
    { stop: true, viaTakeoverReclaim: true },
  );

  assert.equal(
    shouldApplyTakeoverEdit({
      sharing: true,
      underTakeover: true,
      sharedFileKey: "file:10",
      activeFileKey: "file:10",
      editRevision: 2,
      lastAppliedRevision: 0,
    }),
    true,
  );
  assert.equal(
    shouldApplyTakeoverEdit({
      sharing: true,
      underTakeover: true,
      sharedFileKey: "file:10",
      activeFileKey: "file:20",
      editRevision: 2,
      lastAppliedRevision: 0,
    }),
    false,
    "must never overwrite a different active file",
  );
  assert.equal(
    shouldApplyTakeoverEdit({
      sharing: true,
      underTakeover: true,
      sharedFileKey: null,
      activeFileKey: "file:20",
      editRevision: 2,
      lastAppliedRevision: 0,
    }),
    false,
    "must require non-null consented sharedFileKey",
  );

  state = reduceLiveSessionState(state, { kind: "local.share_stopped" });
  assert.equal(state.studentSelf.sharing, false);
  assert.equal(state.studentSelf.shared_file_key, null);
  assert.equal(state.studentSelf.under_takeover, false);
  assert.equal(state.lastRemoteEditRevision, 0);
});

test("focus.state avoids roster churn and focus.set does not loop on ack or roster updates", () => {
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
        stage: { mode: "idle", stage_version: 0 },
        whiteboard: { active_page_id: "page-1", pages: [], elements: [], files: {}, page_version: 0 },
        self_state: { conn_id: "conn-1", focused_student_id: null, grid_subscribed_ids: [] },
        roster_shares: [
          {
            student_id: 42,
            username: "stu42",
            display_name: "Student 42",
            status: "active",
            hand_raised: false,
            language: "cpp20",
            file_name: "main.cpp",
            revision: 1,
            takeover: null,
          },
        ],
      },
    },
  });
  assert.equal(state.stateSyncGeneration, 1);

  const keyInitial = { publicId: "pub-1", stateSyncGeneration: 1, studentId: null };
  assert.equal(shouldSendFocusSet(null, keyInitial), false);

  const keyFocused = { publicId: "pub-1", stateSyncGeneration: 1, studentId: 42 };
  assert.equal(shouldSendFocusSet(keyInitial, keyFocused), true);
  assert.equal(shouldSendFocusSet(keyFocused, keyFocused), false, "must not re-send on focus.state ack");

  const rosterBefore = state.rosterByStudentId;
  const focusFrame = {
    v: 1,
    type: "focus.state",
    seq: 2,
    ts: "2026-12-05T08:00:01.000Z",
    payload: {
      student_id: 42,
      code_snapshot: { code: "int main(){}", language: "cpp20", revision: 1 },
      annotations: [],
      takeover: null,
    },
  };
  state = reduceLiveSessionState(state, { kind: "server.frame", frame: focusFrame });
  assert.equal(state.rosterByStudentId, rosterBefore, "unchanged takeover keeps roster reference");
  assert.equal(state.teacherSelf.focused_student_id, 42);

  const stateAfterFirstFocus = state;
  state = reduceLiveSessionState(state, { kind: "server.frame", frame: focusFrame });
  assert.equal(state, stateAfterFirstFocus, "identical focus.state is a complete no-op");

  const keyRehydrated = { publicId: "pub-1", stateSyncGeneration: 2, studentId: 42 };
  assert.equal(shouldSendFocusSet(keyFocused, keyRehydrated), true, "reconnect re-hydrates focus");

  const keyCleared = { publicId: "pub-1", stateSyncGeneration: 2, studentId: null };
  assert.equal(shouldSendFocusSet(keyRehydrated, keyCleared), true, "closing drawer clears focus");
  assert.equal(shouldSendFocusSet(keyCleared, keyCleared), false);

  assert.equal(
    computeEffectiveFocusedStudentId({
      workspaceMode: "whiteboard",
      focusedStudentId: 42,
      stageStudentId: 42,
      rosterByStudentId: state.rosterByStudentId,
    }),
    null,
  );
  assert.equal(
    computeEffectiveFocusedStudentId({
      workspaceMode: "split",
      focusedStudentId: null,
      stageStudentId: null,
      rosterByStudentId: state.rosterByStudentId,
    }),
    42,
  );
});

test("reclaim & stop sharing clears sharing state and resets takeover revision for new shares", () => {
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "session.state_sync",
      seq: 1,
      ts: null,
      payload: {
        role_in_session: "student",
        stage: { mode: "idle", stage_version: 0 },
        whiteboard: { active_page_id: "page-1", pages: [], elements: [], files: {}, page_version: 0 },
        self_state: { sharing: false },
      },
    },
  });

  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file:1" });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: { v: 1, type: "share.started", seq: 2, ts: null, payload: { student_id: 7, revision: 1 } },
  });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.acquired",
      seq: 3,
      ts: null,
      payload: {
        student_id: 7,
        teacher_id: 2,
        teacher_name: "Coach",
        revision: 8,
        expires_at: "2026-12-05T09:00:00.000Z",
      },
    },
  });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.edit",
      seq: 4,
      ts: null,
      payload: { student_id: 7, teacher_id: 2, teacher_name: "Coach", code: "// rev9", revision: 9 },
    },
  });
  assert.equal(state.lastRemoteEditRevision, 9);
  assert.equal(state.lastTakeoverEdit?.code, "// rev9");

  // Reclaim with stop_sharing=true immediately clears sharing, shared_file_key, and revision.
  const genBeforeStop = state.shareGeneration;
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.reclaimed",
      seq: 5,
      ts: null,
      payload: { student_id: 7, read_only: false, stop_sharing: true },
    },
  });
  assert.equal(state.studentSelf.sharing, false);
  assert.equal(state.studentSelf.shared_file_key, null);
  assert.equal(state.studentSelf.under_takeover, false);
  assert.equal(state.lastRemoteEditRevision, 0);
  assert.equal(state.lastTakeoverEdit, null);
  assert.ok(state.shareGeneration > genBeforeStop);

  // New share starts fresh at server revision 1; teacher takeover edit rev 2 MUST apply.
  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file:1" });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: { v: 1, type: "share.started", seq: 6, ts: null, payload: { student_id: 7, revision: 1 } },
  });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.acquired",
      seq: 7,
      ts: null,
      payload: {
        student_id: 7,
        teacher_id: 2,
        teacher_name: "Coach",
        revision: 1,
        expires_at: "2026-12-05T09:05:00.000Z",
      },
    },
  });
  state = reduceLiveSessionState(state, {
    kind: "server.frame",
    frame: {
      v: 1,
      type: "takeover.edit",
      seq: 8,
      ts: null,
      payload: { student_id: 7, teacher_id: 2, teacher_name: "Coach", code: "// new share rev2", revision: 2 },
    },
  });
  assert.equal(state.lastRemoteEditRevision, 2);
  assert.equal(state.lastTakeoverEdit?.code, "// new share rev2");
});

test("anonymous showcase hides file_name while named showcase displays it", () => {
  const baseStage = {
    ...createDefaultStage(),
    mode: "showcase_code" as const,
    student_display_label: "Student #1",
    code_snapshot: {
      student_id: null,
      code: "int main() {}",
      language: "cpp20",
      file_name: "alice_real_name.cpp",
      problem_code: "P1001",
      cursor: null,
      revision: 1,
      updated_at: null,
    },
  };
  assert.equal(getVisibleStageFileName({ ...baseStage, anonymous: true }), null);
  assert.equal(getVisibleStageFileName({ ...baseStage, anonymous: false }), "alice_real_name.cpp");
});

test("typing filter uses roster last_code_at without grid patches and grid.subscribe empties outside grid mode", () => {
  const nowMs = Date.parse("2026-12-05T08:00:10.000Z");
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(
    state,
    {
      kind: "server.frame",
      frame: {
        v: 1,
        type: "share.roster_updated",
        seq: 1,
        ts: "2026-12-05T08:00:08.000Z",
        payload: {
          student_id: 11,
          username: "stu11",
          display_name: "Student 11",
          status: "active",
          language: "cpp20",
          last_code_at: "2026-12-05T08:00:08.000Z",
          revision: 2,
        },
      },
    },
    Date.parse("2026-12-05T08:00:08.000Z"),
  );
  state = reduceLiveSessionState(
    state,
    {
      kind: "server.frame",
      frame: {
        v: 1,
        type: "share.roster_updated",
        seq: 2,
        ts: "2026-12-05T08:00:08.000Z",
        payload: {
          student_id: 12,
          username: "stu12",
          display_name: "Student 12",
          status: "active",
          language: "cpp20",
          last_code_at: "2026-12-05T07:59:50.000Z",
          revision: 1,
        },
      },
    },
    Date.parse("2026-12-05T07:59:50.000Z"),
  );

  const typingView = filterAndPaginateRoster(Object.values(state.rosterByStudentId), {
    filter: "typing",
    page: 1,
    lastTypingAtByStudentId: state.lastTypingAtByStudentId,
    nowMs,
  });
  assert.deepEqual(typingView.visibleStudentIds, [11]);
  assert.equal(typingView.counts.typing, 1);

  // Even without local lastTypingAtByStudentId (e.g. fresh state_sync), roster last_code_at populates Typing.
  const fromRosterOnly = filterAndPaginateRoster(
    [
      makeShare(21, { last_code_at: "2026-12-05T08:00:07.000Z" }),
      makeShare(22, { last_code_at: "2026-12-05T07:59:00.000Z" }),
      makeShare(23, { status: "reconnecting", last_code_at: "2026-12-05T08:00:09.000Z" }),
    ],
    { filter: "typing", page: 1, nowMs },
  );
  assert.deepEqual(fromRosterOnly.visibleStudentIds, [21]);
  assert.equal(fromRosterOnly.counts.typing, 1);

  assert.deepEqual(computeGridSubscribeStudentIds("grid", [11, 12]), [11, 12]);
  assert.deepEqual(computeGridSubscribeStudentIds("whiteboard", [11, 12]), []);
  assert.deepEqual(computeGridSubscribeStudentIds("split", [11, 12]), []);
});

test("out-of-range annotations clamp strictly to [1, lineCount] without huge map allocation", () => {
  const hugeAnn: LiveAnnotation = {
    id: "huge",
    line: 2,
    end_line: 100_000_000,
    column: null,
    end_column: null,
    message: "Huge range",
    color: "red",
    author_id: 1,
    author_name: "Coach",
    updated_at: null,
  };
  const beyondEndAnn: LiveAnnotation = {
    id: "beyond",
    line: 50,
    end_line: 60,
    column: null,
    end_column: null,
    message: "Out of bounds",
    color: "amber",
    author_id: 1,
    author_name: "Coach",
    updated_at: null,
  };
  const belowStartAnn: LiveAnnotation = {
    id: "below",
    line: -5,
    end_line: 0,
    column: null,
    end_column: null,
    message: "Zero line",
    color: "blue",
    author_id: 1,
    author_name: "Coach",
    updated_at: null,
  };

  const indexed = indexClampedAnnotations([hugeAnn, beyondEndAnn, belowStartAnn], 5);
  assert.deepEqual(Array.from(indexed.annotationsByLine.keys()), [2, 3, 4, 5]);
  assert.equal(indexed.annotationsByLine.size, 4);
  assert.deepEqual(Array.from(indexed.annotationsEndingAt.keys()), [5]);
  assert.equal(indexed.annotationsEndingAt.get(5)?.[0]?.id, "huge");

  const emptyIndexed = indexClampedAnnotations([hugeAnn], 0);
  assert.equal(emptyIndexed.annotationsByLine.size, 0);
  assert.equal(emptyIndexed.annotationsEndingAt.size, 0);
});

test("offline stop suppresses restored share on reconnect until stop flushes", () => {
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file-a" }, 100);
  state = reduceLiveSessionState(
    state,
    { kind: "server.frame", frame: { v: 1, type: "share.started", seq: 1, ts: null, payload: {} } },
    110,
  );
  assert.equal(state.studentSelf.sharing, true);
  assert.equal(state.studentSelf.shared_file_key, "file-a");

  // Disconnected file switch fails to send share.stop, setting pendingStopOnReconnect.
  state = reduceLiveSessionState(
    state,
    { kind: "local.share_stopped", pendingStopOnReconnect: true, viaTakeoverReclaim: true },
    120,
  );
  assert.equal(state.studentSelf.sharing, false);
  assert.equal(state.studentSelf.pending_stop_on_reconnect, true);

  // Reconnect hydrates with server still reporting sharing + takeover inside 30s grace.
  state = reduceLiveSessionState(
    state,
    {
      kind: "server.frame",
      frame: {
        v: 1,
        type: "session.state_sync",
        seq: 2,
        ts: null,
        payload: {
          role_in_session: "student",
          session: { id: 1, public_id: "pub", org_id: 1, class_id: 1, class_name: "C", status: "active" },
          stage: { mode: "idle" },
          whiteboard: { active_page_id: "page-1", pages: [] },
          self_state: {
            sharing: true,
            share_status: "active",
            under_takeover: true,
            takeover: { student_id: 1, teacher_id: 2, teacher_conn_id: "c", teacher_name: "T", revision: 3 },
          },
        },
      },
    },
    130,
  );
  assert.equal(state.studentSelf.sharing, false);
  assert.equal(state.studentSelf.under_takeover, false);
  assert.equal(state.studentSelf.shared_file_key, null);
  assert.equal(state.studentSelf.pending_stop_on_reconnect, true);
});

test("stop followed immediately by reshare preserves new shared_file_key across old share.stopped ack", () => {
  let state = createInitialLiveSessionState();
  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file-a" }, 100);
  state = reduceLiveSessionState(
    state,
    { kind: "server.frame", frame: { v: 1, type: "share.started", seq: 1, ts: null, payload: {} } },
    110,
  );
  // Stop file A, then immediately start file B before server acks share.stopped.
  state = reduceLiveSessionState(state, { kind: "local.share_stopped" }, 120);
  state = reduceLiveSessionState(state, { kind: "local.share_start", fileKey: "file-b" }, 125);
  assert.equal(state.studentSelf.pending_share_file_key, "file-b");

  // Stale share.stopped for file A arrives after local.share_start(file-b).
  state = reduceLiveSessionState(
    state,
    { kind: "server.frame", frame: { v: 1, type: "share.stopped", seq: 2, ts: null, payload: {} } },
    130,
  );
  assert.equal(state.studentSelf.pending_share_file_key, "file-b");
  assert.equal(state.studentSelf.shared_file_key, "file-b");

  // share.started for file B arrives and must retain shared_file_key = file-b.
  state = reduceLiveSessionState(
    state,
    { kind: "server.frame", frame: { v: 1, type: "share.started", seq: 3, ts: null, payload: {} } },
    140,
  );
  assert.equal(state.studentSelf.sharing, true);
  assert.equal(state.studentSelf.shared_file_key, "file-b");
  assert.equal(state.studentSelf.pending_share_file_key, null);
});

test("manual page selection waits for its target or an authoritative session sync", () => {
  const selection = { kind: "select", pageId: "page-2" } as const;
  const pending = reduceLiveSessionState(createInitialLiveSessionState(), {
    kind: "local.wb_page_sent",
    command: selection,
  });
  const frame = (type: string, payload: Record<string, unknown>) => ({
    kind: "server.frame" as const,
    frame: { v: 1, seq: 1, ts: null, type, payload },
  });
  const otherPage = reduceLiveSessionState(pending, frame("wb.page_selected", {
    page_id: "page-3", active_page_id: "page-3",
  }));
  assert.deepEqual(otherPage.pendingPageCommand, selection);
  assert.equal(reduceLiveSessionState(otherPage, frame("wb.page_selected", {
    page_id: "page-2", active_page_id: "page-2",
  })).pendingPageCommand, null);

  const reconnecting = reduceLiveSessionState(pending, { kind: "ws.reconnecting" });
  assert.deepEqual(reconnecting.pendingPageCommand, selection);
  assert.equal(reduceLiveSessionState(reconnecting, frame("session.state_sync", {
    role_in_session: "teacher", whiteboard: pending.whiteboard,
  })).pendingPageCommand, null);
  assert.equal(reduceLiveSessionState(pending, { kind: "local.reset" }).pendingPageCommand, null);
});
