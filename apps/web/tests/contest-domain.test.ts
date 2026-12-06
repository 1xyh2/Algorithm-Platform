import assert from "node:assert/strict";
import test from "node:test";

import {
  SCORING_MODE_META,
  buildNonPrivateContestWarnings,
  defaultContestLabel,
  defaultWrongPenaltyForMode,
  formatContestCountdown,
  formatContestCountdownZh,
  validateContestWindowClient,
} from "../src/lib/contest-domain.ts";

test("default contest labels and scoring mode penalties match domain rules", () => {
  assert.equal(defaultContestLabel(0), "A");
  assert.equal(defaultContestLabel(25), "Z");
  assert.equal(defaultContestLabel(26), "AA");
  assert.equal(defaultWrongPenaltyForMode("cf"), 50);
  assert.equal(defaultWrongPenaltyForMode("icpc"), 20);
  assert.equal(defaultWrongPenaltyForMode("oi"), 0);
  assert.equal(defaultWrongPenaltyForMode("ioi"), 0);
  assert.equal(SCORING_MODE_META.oi.shortLabel, "OI");
});

test("contest window and freeze validation catches invalid configurations", () => {
  assert.equal(
    validateContestWindowClient("2026-12-05T10:00:00Z", "2026-12-05T12:00:00Z", 30),
    null,
  );
  assert.ok(
    validateContestWindowClient("2026-12-05T12:00:00Z", "2026-12-05T10:00:00Z", 0),
  );
  assert.ok(
    validateContestWindowClient("2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z", 60),
  );
});

test("countdown formatting handles hours, days, and elapsed targets", () => {
  const base = Date.parse("2026-12-05T10:00:00Z");
  assert.equal(formatContestCountdown("2026-12-05T11:30:05Z", base), "01:30:05");
  assert.equal(formatContestCountdown("2026-12-07T11:00:00Z", base), "2d 01:00:00");
  assert.equal(formatContestCountdown("2026-12-05T09:00:00Z", base), "00:00:00");
  assert.equal(formatContestCountdownZh("2026-12-05T11:30:05Z", base), "01:30:05");
  assert.equal(formatContestCountdownZh("2026-12-07T10:10:00Z", base), "2天 00:10:00");
  assert.equal(formatContestCountdownZh("2026-12-05T09:00:00Z", base), "00:00:00");
  assert.equal(formatContestCountdownZh("invalid", base), "-");
});

test("non-private contest problem warnings flag platform_public and org_only while sparing private", () => {
  const warnings = buildNonPrivateContestWarnings(
    [
      { problem_code: "P1001", label: "A", visibility: "private" },
      { problem_code: "P1002", label: "B", visibility: "org_only" },
      { problem_code: "P1003", label: "C", visibility: "platform_public" },
    ],
    true,
  );
  assert.equal(warnings.length, 2);
  assert.ok(warnings[0].includes("P1002"));
  assert.ok(warnings[0].includes("exam"));
  assert.ok(warnings[1].includes("P1003"));
});
