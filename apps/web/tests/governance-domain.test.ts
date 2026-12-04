import assert from "node:assert/strict";
import test from "node:test";

import {
  DATA_ISSUE_REASON_LABELS,
  EDIT_PROPOSAL_TYPE_LABELS,
  dataIssueStatusBadgeClass,
  editProposalStatusBadgeClass,
  formatPatchSummaryLines,
  promotionStatusBadgeClass,
} from "../src/lib/governance-domain.ts";

test("governance status badge helpers map every workflow state cleanly", () => {
  assert.equal(promotionStatusBadgeClass("pending"), "badge-warning");
  assert.equal(promotionStatusBadgeClass("approved"), "badge-success");
  assert.equal(promotionStatusBadgeClass("rejected"), "badge-danger");
  assert.equal(promotionStatusBadgeClass("withdrawn"), "");

  assert.equal(editProposalStatusBadgeClass("pending"), "badge-warning");
  assert.equal(editProposalStatusBadgeClass("applied"), "badge-success");
  assert.equal(editProposalStatusBadgeClass("rejected"), "badge-danger");
  assert.equal(editProposalStatusBadgeClass("withdrawn"), "");

  assert.equal(dataIssueStatusBadgeClass("open"), "badge-warning");
  assert.equal(dataIssueStatusBadgeClass("downgraded"), "badge-danger");
  assert.equal(dataIssueStatusBadgeClass("resolved"), "badge-success");
  assert.equal(dataIssueStatusBadgeClass("dismissed"), "");
});

test("governance domain labels and patch summary formatting cover all keys", () => {
  assert.equal(DATA_ISSUE_REASON_LABELS.wrong_output, "Wrong Expected Output");
  assert.equal(EDIT_PROPOSAL_TYPE_LABELS.statement, "Statement Fix");
  const lines = formatPatchSummaryLines({
    lang: "zh",
    time_limit_ms: 2000,
    description_md: "a".repeat(200),
  });
  assert.equal(lines.length, 3);
  assert.equal(lines[0], "lang: zh");
  assert.equal(lines[1], "time_limit_ms: 2000");
  assert.ok(lines[2].endsWith("..."));
});
