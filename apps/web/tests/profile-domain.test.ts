import assert from "node:assert/strict";
import test from "node:test";

import {
  buildAvatarInitials,
  buildHeatmapWeeks,
  computeDifficultySharePercent,
  heatmapLevelForCount,
  validateClientAvatarUrl,
  validateClientBio,
} from "../src/lib/profile-domain.ts";

test("validateClientAvatarUrl accepts safe URLs and rejects unsafe schemes", () => {
  assert.equal(validateClientAvatarUrl(""), null);
  assert.equal(validateClientAvatarUrl("https://cdn.example.com/u1.png"), null);
  assert.equal(validateClientAvatarUrl("http://assets.local/a.jpg"), null);
  assert.equal(validateClientAvatarUrl("/api/v1/assets/550e8400-e29b-41d4-a716-446655440000"), null);

  assert.notEqual(validateClientAvatarUrl("javascript:alert(1)"), null);
  assert.notEqual(validateClientAvatarUrl("data:image/png;base64,AAAA"), null);
  assert.notEqual(validateClientAvatarUrl("//evil.example/a.png"), null);
  assert.notEqual(validateClientAvatarUrl("/api/v1/assets/../etc/passwd"), null);
  assert.notEqual(validateClientAvatarUrl("https://user:pass@example.com/a.png"), null);
});

test("validateClientBio enforces 200 char max length", () => {
  assert.equal(validateClientBio(""), null);
  assert.equal(validateClientBio("a".repeat(200)), null);
  assert.notEqual(validateClientBio("a".repeat(201)), null);
  assert.notEqual(validateClientBio("bad\x00char"), null);
});

test("buildHeatmapWeeks generates continuous UTC date cells and levels", () => {
  const weeks = buildHeatmapWeeks("2026-12-01", "2026-12-03", {
    "2026-12-01": 1,
    "2026-12-02": 3,
    "2026-12-03": 8,
  });
  assert.equal(weeks.length, 1);
  const nonEmpty = weeks[0].days.filter((cell) => cell.date !== null);
  assert.deepEqual(nonEmpty, [
    { date: "2026-12-01", count: 1, level: 1 },
    { date: "2026-12-02", count: 3, level: 2 },
    { date: "2026-12-03", count: 8, level: 4 },
  ]);
  assert.equal(heatmapLevelForCount(0), 0);
  assert.equal(heatmapLevelForCount(5), 3);
});

test("difficulty percentage and initials helpers handle edge cases", () => {
  assert.equal(computeDifficultySharePercent(0, 0), 0);
  assert.equal(computeDifficultySharePercent(2, 4), 50);
  assert.equal(buildAvatarInitials("Alice Chen", "alice"), "AC");
  assert.equal(buildAvatarInitials("", "bob"), "BO");
});
