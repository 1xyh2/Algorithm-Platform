import assert from "node:assert/strict";
import test from "node:test";

import { formatDateTime } from "../src/lib/console-format.ts";

test("console timestamps without an offset represent UTC and explicit offsets are respected", () => {
  const expected = new Date("2026-12-12T08:00:00Z").toLocaleString("zh-CN");
  assert.equal(formatDateTime("2026-12-12T08:00:00"), expected);
  assert.equal(formatDateTime("2026-12-12T08:00:00Z"), expected);
  assert.equal(formatDateTime("2026-12-12T16:00:00+08:00"), expected);
  assert.equal(formatDateTime("2026-12-12T03:00:00-05:00"), expected);
});

test("console timestamps show missing values and preserve invalid input", () => {
  assert.equal(formatDateTime(null), "—");
  assert.equal(formatDateTime(""), "—");
  assert.equal(formatDateTime("invalid timestamp"), "invalid timestamp");
});
