import assert from "node:assert/strict";
import test from "node:test";

import {
  formatSubmissionMemoryKb,
  formatSubmissionStageLabel,
  submissionEventsUrl,
  verdictToneClass,
} from "../src/lib/submission-domain.ts";

test("submissionEventsUrl builds single-origin SSE endpoint", () => {
  assert.equal(submissionEventsUrl(42), "/api/v1/submissions/42/events");
});

test("formatSubmissionMemoryKb formats KiB and MiB cleanly", () => {
  assert.equal(formatSubmissionMemoryKb(null), "-");
  assert.equal(formatSubmissionMemoryKb(512), "512 KiB");
  assert.equal(formatSubmissionMemoryKb(2048), "2.00 MiB");
  assert.equal(formatSubmissionMemoryKb(16384), "16.0 MiB");
});

test("verdictToneClass maps every verdict cleanly", () => {
  assert.equal(verdictToneClass("AC"), "ac");
  assert.equal(verdictToneClass("PA"), "pa");
  assert.equal(verdictToneClass("CE"), "ce");
  assert.equal(verdictToneClass("TLE"), "limit");
  assert.equal(verdictToneClass("MLE"), "limit");
  assert.equal(verdictToneClass("OLE"), "limit");
  assert.equal(verdictToneClass("WA"), "err");
  assert.equal(verdictToneClass("RE"), "err");
  assert.equal(verdictToneClass("SE"), "err");
  assert.equal(verdictToneClass(null), "pending");
});

test("formatSubmissionStageLabel displays live grading progression", () => {
  assert.equal(formatSubmissionStageLabel("pending", 0, 5), "Pending");
  assert.equal(formatSubmissionStageLabel("compiling", 0, 5), "Compiling");
  assert.equal(formatSubmissionStageLabel("judging", 2, 5), "Judging (2/5)");
  assert.equal(formatSubmissionStageLabel("judging", 0, 0), "Judging");
  assert.equal(formatSubmissionStageLabel("finished", 5, 5), "Finished");
});
