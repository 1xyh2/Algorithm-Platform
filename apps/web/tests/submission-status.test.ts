import assert from "node:assert/strict";
import test from "node:test";

import {
  formatSubmissionStatusZh,
  getSubmissionBadgeTone,
} from "../src/lib/submission-status.ts";

test("formatSubmissionStatusZh preserves canonical OI verdict tokens", () => {
  for (const verdict of ["AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "PE", "SE", "PA"]) {
    assert.equal(formatSubmissionStatusZh(verdict, "finished"), verdict);
    assert.equal(formatSubmissionStatusZh(verdict.toLowerCase(), "finished"), verdict);
  }
});

test("formatSubmissionStatusZh maps non-verdict lifecycle statuses to Chinese", () => {
  assert.equal(formatSubmissionStatusZh(null, "pending"), "排队中");
  assert.equal(formatSubmissionStatusZh(null, "queued"), "排队中");
  assert.equal(formatSubmissionStatusZh(null, "waiting"), "排队中");
  assert.equal(formatSubmissionStatusZh(null, "compiling"), "编译中");
  assert.equal(formatSubmissionStatusZh(null, "running"), "评测中");
  assert.equal(formatSubmissionStatusZh(null, "judging"), "评测中");
  assert.equal(formatSubmissionStatusZh(null, "finished"), "已完成");
  assert.equal(formatSubmissionStatusZh(null, "done"), "已完成");
  assert.equal(formatSubmissionStatusZh(null, "completed"), "已完成");
  assert.equal(formatSubmissionStatusZh(null, "failed"), "评测异常");
  assert.equal(formatSubmissionStatusZh(null, "error"), "评测异常");
  assert.equal(formatSubmissionStatusZh(null, "system_error"), "评测异常");
  assert.equal(formatSubmissionStatusZh(null, "cancelled"), "已取消");
  assert.equal(formatSubmissionStatusZh(null, "PENDING"), "排队中");
  assert.equal(formatSubmissionStatusZh("", "judging"), "评测中");
  assert.equal(formatSubmissionStatusZh("pending", "pending"), "排队中");
});

test("formatSubmissionStatusZh never leaks raw English on unknown/empty status", () => {
  assert.equal(formatSubmissionStatusZh(null, null), "排队中");
  assert.equal(formatSubmissionStatusZh(undefined, ""), "排队中");
  assert.equal(formatSubmissionStatusZh(null, "some_raw_status"), "处理中");
  assert.equal(formatSubmissionStatusZh("unknown_verdict", "finished"), "处理中");
  assert.equal(formatSubmissionStatusZh("自定义状态", "finished"), "自定义状态");
});

test("getSubmissionBadgeTone assigns semantic tones across verdicts and lifecycle states", () => {
  assert.equal(getSubmissionBadgeTone("AC", "finished"), "green");
  assert.equal(getSubmissionBadgeTone("WA", "finished"), "red");
  assert.equal(getSubmissionBadgeTone("RE", "finished"), "red");
  assert.equal(getSubmissionBadgeTone("SE", "finished"), "red");
  assert.equal(getSubmissionBadgeTone(null, "failed"), "red");
  assert.equal(getSubmissionBadgeTone(null, "system_error"), "red");
  assert.equal(getSubmissionBadgeTone("TLE", "finished"), "orange");
  assert.equal(getSubmissionBadgeTone("MLE", "finished"), "orange");
  assert.equal(getSubmissionBadgeTone("CE", "finished"), "orange");
  assert.equal(getSubmissionBadgeTone("PA", "finished"), "orange");
  assert.equal(getSubmissionBadgeTone(null, "pending"), "blue");
  assert.equal(getSubmissionBadgeTone(null, "queued"), "blue");
  assert.equal(getSubmissionBadgeTone(null, "compiling"), "blue");
  assert.equal(getSubmissionBadgeTone(null, "judging"), "blue");
  assert.equal(getSubmissionBadgeTone(null, "running"), "blue");
  assert.equal(getSubmissionBadgeTone(null, "finished"), "neutral");
});
