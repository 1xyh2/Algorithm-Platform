import assert from "node:assert/strict";
import test from "node:test";

import {
  applyExamModePreset,
  canStudentViewContestStandings,
  countUnacknowledgedProctorAlerts,
  extractExamWorkspaceLockFromPayload,
  formatProctorAlertIpTransition,
  type ExamModePresetState,
  type ProctorAlert,
} from "../src/lib/contest-domain.ts";

function makePresetState(overrides: Partial<ExamModePresetState> = {}): ExamModePresetState {
  return {
    isExamMode: false,
    enrollmentMode: "org_open",
    accessCode: "OPEN123",
    hideStandingsFromStudents: false,
    lockWorkspaceTree: false,
    singleDeviceLock: false,
    discloseExamRankToStudents: false,
    ...overrides,
  };
}

function makeAlert(overrides: Partial<ProctorAlert> = {}): ProctorAlert {
  return {
    switched_at: "2026-12-05T10:15:00Z",
    old_ip: "203.0.113.10",
    new_ip: "198.51.100.25",
    old_session_prefix: "aaaa1111",
    new_session_prefix: "bbbb2222",
    acknowledged_by: null,
    acknowledged_at: null,
    ...overrides,
  };
}

test("applyExamModePreset switches org_open to classes, hides standings, and defaults workspace lock", () => {
  const enabled = applyExamModePreset(makePresetState(), true);
  assert.equal(enabled.isExamMode, true);
  assert.equal(enabled.enrollmentMode, "classes");
  assert.equal(enabled.accessCode, "");
  assert.equal(enabled.hideStandingsFromStudents, true);
  assert.equal(enabled.lockWorkspaceTree, true);

  const whitelistEnabled = applyExamModePreset(
    makePresetState({ enrollmentMode: "whitelist", accessCode: "" }),
    true,
  );
  assert.equal(whitelistEnabled.enrollmentMode, "whitelist");
  assert.equal(whitelistEnabled.lockWorkspaceTree, true);

  const keptManualUnlock = applyExamModePreset(
    { ...enabled, lockWorkspaceTree: false, singleDeviceLock: true },
    true,
  );
  assert.equal(keptManualUnlock.lockWorkspaceTree, false);
  assert.equal(keptManualUnlock.singleDeviceLock, true);

  const disabled = applyExamModePreset(
    {
      ...enabled,
      singleDeviceLock: true,
      discloseExamRankToStudents: true,
    },
    false,
  );
  assert.equal(disabled.isExamMode, false);
  assert.equal(disabled.lockWorkspaceTree, false);
  assert.equal(disabled.singleDeviceLock, false);
  assert.equal(disabled.discloseExamRankToStudents, false);
});

test("canStudentViewContestStandings enforces exam hiding and post-exam disclosure rules", () => {
  assert.equal(
    canStudentViewContestStandings(
      {
        is_exam_mode: true,
        hide_standings_from_students: true,
        disclose_exam_rank_to_students: false,
        effective_status: "running",
      },
      "teacher",
    ),
    true,
  );
  assert.equal(
    canStudentViewContestStandings(
      {
        is_exam_mode: true,
        hide_standings_from_students: true,
        disclose_exam_rank_to_students: true,
        effective_status: "running",
      },
      "student",
    ),
    false,
  );
  assert.equal(
    canStudentViewContestStandings(
      {
        is_exam_mode: true,
        hide_standings_from_students: true,
        disclose_exam_rank_to_students: false,
        effective_status: "finalized",
      },
      "student",
    ),
    false,
  );
  assert.equal(
    canStudentViewContestStandings(
      {
        is_exam_mode: true,
        hide_standings_from_students: true,
        disclose_exam_rank_to_students: true,
        effective_status: "ended",
      },
      "student",
    ),
    true,
  );
  assert.equal(
    canStudentViewContestStandings(
      {
        is_exam_mode: false,
        hide_standings_from_students: false,
        effective_status: "running",
      },
      "student",
    ),
    true,
  );
});

test("proctor alert helpers count unacknowledged items and format IP transitions", () => {
  const alerts = [
    makeAlert(),
    makeAlert({
      switched_at: "2026-12-05T10:30:00Z",
      acknowledged_by: 7,
      acknowledged_at: "2026-12-05T10:31:00Z",
    }),
  ];
  assert.equal(countUnacknowledgedProctorAlerts(alerts), 1);
  assert.equal(countUnacknowledgedProctorAlerts([]), 0);
  assert.equal(countUnacknowledgedProctorAlerts(null), 0);

  assert.equal(formatProctorAlertIpTransition(alerts[0]), "203.0.113.10 -> 198.51.100.25");
  assert.equal(
    formatProctorAlertIpTransition(makeAlert({ old_ip: null, new_ip: "" })),
    "unknown -> unknown",
  );
});

test("extractExamWorkspaceLockFromPayload parses EXAM_MODE_WORKSPACE_LOCKED metadata", () => {
  assert.equal(extractExamWorkspaceLockFromPayload("FORBIDDEN", { contest_id: 9 }), null);
  const parsed = extractExamWorkspaceLockFromPayload("EXAM_MODE_WORKSPACE_LOCKED", {
    contest_id: 42,
    contest_title: "Midterm Exam",
    end_at: "2026-12-05T12:00:00Z",
  });
  assert.deepEqual(parsed, {
    contestId: 42,
    contestTitle: "Midterm Exam",
    endAt: "2026-12-05T12:00:00Z",
  });
});
