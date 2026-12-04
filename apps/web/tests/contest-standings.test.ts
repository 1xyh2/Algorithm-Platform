import assert from "node:assert/strict";
import test from "node:test";

import {
  formatStandingsCellDisplay,
  formatStandingsCountdown,
  isUpsolvingActive,
  type ContestStandingsCell,
} from "../src/lib/contest-domain.ts";

const START_ISO = "2026-12-05T10:00:00Z";
const END_ISO = "2026-12-05T12:00:00Z";

function makeCell(overrides: Partial<ContestStandingsCell> = {}): ContestStandingsCell {
  return {
    problem_id: 1,
    label: "A",
    attempts: 0,
    wrong_before_ac: 0,
    solved: false,
    score: 0,
    max_score: 100,
    penalty: 0,
    first_ac_at: null,
    effective_submission_id: null,
    effective_at: null,
    last_verdict: null,
    pending_after_freeze: 0,
    blind_masked: false,
    ...overrides,
  };
}

test("formatStandingsCellDisplay renders solved, frozen pending ?, attempted, and blind states", () => {
  const icpcSolved = formatStandingsCellDisplay(
    makeCell({
      attempts: 3,
      wrong_before_ac: 2,
      solved: true,
      score: 1,
      effective_at: "2026-12-05T10:25:10Z",
      last_verdict: "AC",
    }),
    "icpc",
    START_ISO,
  );
  assert.equal(icpcSolved.tone, "solved");
  assert.equal(icpcSolved.primary, "+2");
  assert.equal(icpcSolved.secondary, "25m");

  const cfSolved = formatStandingsCellDisplay(
    makeCell({
      attempts: 1,
      wrong_before_ac: 0,
      solved: true,
      score: 820,
      max_score: 1000,
      effective_at: "2026-12-05T10:40:00Z",
      last_verdict: "AC",
    }),
    "cf",
    START_ISO,
  );
  assert.equal(cfSolved.tone, "solved");
  assert.equal(cfSolved.primary, "820");
  assert.equal(cfSolved.secondary, "40m");

  const frozenPending = formatStandingsCellDisplay(
    makeCell({
      attempts: 1,
      wrong_before_ac: 1,
      solved: false,
      pending_after_freeze: 2,
    }),
    "icpc",
    START_ISO,
  );
  assert.equal(frozenPending.tone, "pending");
  assert.equal(frozenPending.primary, "?");
  assert.ok(frozenPending.secondary?.includes("2?"));

  const oiBlind = formatStandingsCellDisplay(
    makeCell({
      attempts: 2,
      wrong_before_ac: null,
      solved: null,
      score: null,
      blind_masked: true,
    }),
    "oi",
    START_ISO,
  );
  assert.equal(oiBlind.tone, "blind");
  assert.equal(oiBlind.primary, "?");
  assert.equal(oiBlind.secondary, "2 sub");

  const emptyCell = formatStandingsCellDisplay(makeCell(), "icpc", START_ISO);
  assert.equal(emptyCell.tone, "empty");
  assert.equal(emptyCell.primary, "—");
});

test("isUpsolvingActive only unlocks on ended or finalized contests when enabled", () => {
  assert.equal(isUpsolvingActive("running", true), false);
  assert.equal(isUpsolvingActive("scheduled", true), false);
  assert.equal(isUpsolvingActive("ended", false), false);
  assert.equal(isUpsolvingActive("ended", true), true);
  assert.equal(isUpsolvingActive("finalized", true), true);
});

test("formatStandingsCountdown reflects scheduled, running, frozen, ended, and finalized states", () => {
  const runningNow = Date.parse("2026-12-05T11:00:00Z");
  assert.equal(
    formatStandingsCountdown(
      {
        effective_status: "running",
        start_at: START_ISO,
        end_at: END_ISO,
        is_frozen: false,
        is_finalized: false,
      },
      runningNow,
    ),
    "Ends in 01:00:00",
  );
  assert.equal(
    formatStandingsCountdown(
      {
        effective_status: "running",
        start_at: START_ISO,
        end_at: END_ISO,
        is_frozen: true,
        is_finalized: false,
      },
      runningNow,
    ),
    "Frozen · Ends in 01:00:00",
  );
  assert.equal(
    formatStandingsCountdown(
      {
        effective_status: "finalized",
        start_at: START_ISO,
        end_at: END_ISO,
        is_frozen: false,
        is_finalized: true,
      },
      runningNow,
    ),
    "Finalized",
  );
});
