import assert from "node:assert/strict";
import test from "node:test";

import {
  formatCustomRunPhaseStatusZh,
  formatCustomRunStatusZh,
  getCustomRunBadgeTone,
} from "../src/components/live/live-labels.ts";

test("formatCustomRunStatusZh localizes lifecycle statuses and preserves OK/OI verdicts", () => {
  assert.equal(formatCustomRunStatusZh("OK"), "OK");
  assert.equal(formatCustomRunStatusZh("ok"), "OK");
  assert.equal(formatCustomRunStatusZh("queued"), "排队中");
  assert.equal(formatCustomRunStatusZh("pending"), "排队中");
  assert.equal(formatCustomRunStatusZh("waiting"), "排队中");
  assert.equal(formatCustomRunStatusZh("compiling"), "编译中");
  assert.equal(formatCustomRunStatusZh("running"), "评测中");
  assert.equal(formatCustomRunStatusZh("judging"), "评测中");
  assert.equal(formatCustomRunStatusZh("completed"), "已完成");
  assert.equal(formatCustomRunStatusZh("finished"), "已完成");
  assert.equal(formatCustomRunStatusZh("failed"), "评测异常");
  assert.equal(formatCustomRunStatusZh("error"), "评测异常");
  assert.equal(formatCustomRunStatusZh("CE"), "CE");
  assert.equal(formatCustomRunStatusZh("TLE"), "TLE");
  assert.equal(formatCustomRunStatusZh("RE"), "RE");
  assert.equal(formatCustomRunStatusZh("unknown_state"), "处理中");
  assert.equal(formatCustomRunPhaseStatusZh("queued"), "排队中");
  assert.equal(formatCustomRunPhaseStatusZh("judging"), "评测中");
});

test("getCustomRunBadgeTone maps custom run statuses to semantic badge tones", () => {
  assert.equal(getCustomRunBadgeTone("OK"), "green");
  assert.equal(getCustomRunBadgeTone("queued"), "blue");
  assert.equal(getCustomRunBadgeTone("running"), "blue");
  assert.equal(getCustomRunBadgeTone("TLE"), "orange");
  assert.equal(getCustomRunBadgeTone("CE"), "orange");
  assert.equal(getCustomRunBadgeTone("RE"), "red");
  assert.equal(getCustomRunBadgeTone("failed"), "red");
  assert.equal(getCustomRunBadgeTone("completed"), "neutral");
});
