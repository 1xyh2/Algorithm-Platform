import assert from "node:assert/strict";
import test from "node:test";

import {
  computeTierBreakdown,
  isActiveTestcaseGenStatus,
  testcaseGenStatusBadgeClass,
} from "../src/lib/testcase-gen-domain.ts";

test("computeTierBreakdown matches 5 small + 5 edge + 10 large for default 20 cases and sums accurately for 1..50", () => {
  assert.deepEqual(computeTierBreakdown(20), { small: 5, edge: 5, large: 10 });
  for (let n = 1; n <= 50; n += 1) {
    const b = computeTierBreakdown(n);
    assert.equal(b.small + b.edge + b.large, n);
    assert.ok(b.small >= 1);
  }
});

test("status classification distinguishes active vs terminal generation states", () => {
  assert.equal(isActiveTestcaseGenStatus("queued"), true);
  assert.equal(isActiveTestcaseGenStatus("analyzing"), true);
  assert.equal(isActiveTestcaseGenStatus("verifying_samples"), true);
  assert.equal(isActiveTestcaseGenStatus("cross_checking"), true);
  assert.equal(isActiveTestcaseGenStatus("materializing"), true);

  assert.equal(isActiveTestcaseGenStatus("succeeded"), false);
  assert.equal(isActiveTestcaseGenStatus("halted_spj_required"), false);
  assert.equal(isActiveTestcaseGenStatus("failed"), false);
  assert.equal(isActiveTestcaseGenStatus("cancelled"), false);

  assert.equal(testcaseGenStatusBadgeClass("succeeded"), "badge badge-success");
  assert.equal(testcaseGenStatusBadgeClass("failed"), "badge badge-danger");
  assert.equal(testcaseGenStatusBadgeClass("halted_spj_required"), "badge badge-warning");
});
