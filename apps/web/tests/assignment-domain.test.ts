import assert from "node:assert/strict";
import test from "node:test";

import {
  ASSIGNMENT_CELL_META,
  ASSIGNMENT_STATUS_META,
  formatCompletionPercent,
  fromDateTimeLocalValue,
  parseUtcIsoString,
  reorderProblemList,
  toDateTimeLocalValue,
  type AssignmentCellStatus,
} from "../src/lib/assignment-domain.ts";

test("ASSIGNMENT_CELL_META covers all 5 derived cell statuses with distinct labels and classes", () => {
  const states: AssignmentCellStatus[] = [
    "pre_assigned_ac",
    "on_time_ac",
    "late_ac",
    "attempted",
    "not_started",
  ];
  const labels = new Set<string>();
  const classes = new Set<string>();
  for (const state of states) {
    const meta = ASSIGNMENT_CELL_META[state];
    assert.ok(meta.label.length > 0);
    assert.ok(meta.shortLabel.length > 0);
    assert.ok(meta.badgeClass.length > 0);
    labels.add(meta.label);
    classes.add(meta.badgeClass);
  }
  assert.equal(labels.size, 5);
  assert.equal(classes.size, 5);
  assert.equal(ASSIGNMENT_STATUS_META.draft.label, "Draft");
  assert.equal(ASSIGNMENT_STATUS_META.published.label, "Published");
  assert.equal(ASSIGNMENT_STATUS_META.archived.label, "Archived");
});

test("reorderProblemList moves items immutably and guards out-of-range indices", () => {
  const input = [{ problem_id: 10 }, { problem_id: 20 }, { problem_id: 30 }];
  const movedDown = reorderProblemList(input, 0, 2);
  assert.deepEqual(
    movedDown.map((item) => item.problem_id),
    [20, 30, 10],
  );
  assert.deepEqual(
    input.map((item) => item.problem_id),
    [10, 20, 30],
  );

  const movedUp = reorderProblemList(movedDown, 2, 1);
  assert.deepEqual(
    movedUp.map((item) => item.problem_id),
    [20, 10, 30],
  );

  const outOfRange = reorderProblemList(input, -1, 2);
  assert.deepEqual(
    outOfRange.map((item) => item.problem_id),
    [10, 20, 30],
  );
});

test("formatCompletionPercent and timestamp helpers handle edge cases", () => {
  assert.equal(formatCompletionPercent(0), "0.0%");
  assert.equal(formatCompletionPercent(0.5), "50.0%");
  assert.equal(formatCompletionPercent(1), "100.0%");
  assert.equal(formatCompletionPercent(1.4), "100.0%");
  assert.equal(formatCompletionPercent(-0.2), "0.0%");

  const parsedNaive = parseUtcIsoString("2026-12-05T10:30:00");
  assert.ok(parsedNaive !== null);
  assert.equal(parsedNaive.toISOString(), "2026-12-05T10:30:00.000Z");

  assert.equal(parseUtcIsoString(null), null);
  assert.equal(fromDateTimeLocalValue(""), null);
  const localRoundTrip = toDateTimeLocalValue("2026-12-05T10:30:00Z");
  assert.match(localRoundTrip, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
  assert.ok(fromDateTimeLocalValue(localRoundTrip) !== null);
});
