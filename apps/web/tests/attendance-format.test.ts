import assert from "node:assert/strict";
import test from "node:test";

import {
  attendanceSessionBadgeClass,
  attendanceSessionStatusLabel,
  attendanceStatusBadgeClass,
  formatAttendanceRate,
  formatUtcTimestamp,
} from "../src/lib/attendance-types.ts";

test("formatAttendanceRate renders em dash when null or non-finite", () => {
  assert.equal(formatAttendanceRate(null), "—");
  assert.equal(formatAttendanceRate(Number.NaN), "—");
  assert.equal(formatAttendanceRate(0), "0.0%");
  assert.equal(formatAttendanceRate(0.75), "75.0%");
  assert.equal(formatAttendanceRate(1), "100.0%");
});

test("formatUtcTimestamp handles null and valid UTC ISO strings", () => {
  assert.equal(formatUtcTimestamp(null), "—");
  const formatted = formatUtcTimestamp("2026-12-03T16:30:00", "Asia/Shanghai");
  assert.match(formatted, /2026\/12\/04/);
});

test("attendanceStatusBadgeClass maps all four attendance statuses", () => {
  assert.equal(attendanceStatusBadgeClass("present"), "badge badge-success");
  assert.equal(attendanceStatusBadgeClass("late"), "badge badge-warning");
  assert.equal(attendanceStatusBadgeClass("excused"), "badge badge-accent");
  assert.equal(attendanceStatusBadgeClass("absent"), "badge badge-danger");
});

test("attendanceSessionStatusLabel and badge distinguish open, expired, and closed windows", () => {
  assert.equal(attendanceSessionStatusLabel("open", true), "open");
  assert.equal(attendanceSessionBadgeClass("open", true), "badge badge-success");
  assert.equal(attendanceSessionStatusLabel("open", false), "expired");
  assert.equal(attendanceSessionBadgeClass("open", false), "badge badge-warning");
  assert.equal(attendanceSessionStatusLabel("closed", false), "closed");
  assert.equal(attendanceSessionBadgeClass("closed", false), "badge");
});
