import assert from "node:assert/strict";
import test from "node:test";

import {
  buildPercentileTrendChartModel,
  computeProgressBarPercent,
  formatContestPercentile,
  type ProfilePercentileTrendPoint,
} from "../src/lib/profile-domain.ts";

test("formatContestPercentile renders hidden exam badge text and Top X% labels", () => {
  assert.equal(formatContestPercentile(12.5, false), "Top 12.5%");
  assert.equal(formatContestPercentile(100, false), "Top 100.0%");
  assert.equal(formatContestPercentile(null, false), "—");
  assert.equal(formatContestPercentile(12.5, true), "Hidden (Exam Mode)");
  assert.equal(formatContestPercentile(null, true), "Hidden (Exam Mode)");
});

test("buildPercentileTrendChartModel maps lower Top % higher on Y-axis and handles 0/1/N points", () => {
  const empty = buildPercentileTrendChartModel([]);
  assert.equal(empty.dots.length, 0);
  assert.equal(empty.polylinePoints, "");
  assert.equal(empty.gridLines.length, 5);

  const single: ProfilePercentileTrendPoint[] = [
    {
      contest_id: 1,
      title: "Solo Round",
      start_at: "2026-12-01T10:00:00Z",
      final_rank: 1,
      total_participants: 4,
      percentile: 25.0,
    },
  ];
  const singleModel = buildPercentileTrendChartModel(single, 600, 180);
  assert.equal(singleModel.dots.length, 1);
  assert.ok(singleModel.dots[0].x > singleModel.padLeft);
  assert.ok(singleModel.dots[0].x < singleModel.width - singleModel.padRight);

  const multi: ProfilePercentileTrendPoint[] = [
    {
      contest_id: 1,
      title: "Round 1",
      start_at: "2026-12-01T10:00:00Z",
      final_rank: 4,
      total_participants: 5,
      percentile: 80.0,
    },
    {
      contest_id: 2,
      title: "Round 2",
      start_at: "2026-12-03T10:00:00Z",
      final_rank: 1,
      total_participants: 10,
      percentile: 10.0,
    },
  ];
  const multiModel = buildPercentileTrendChartModel(multi, 640, 176);
  assert.equal(multiModel.dots.length, 2);
  assert.ok(multiModel.dots[0].x < multiModel.dots[1].x);
  assert.ok(multiModel.dots[1].y < multiModel.dots[0].y);
  assert.equal(multiModel.polylinePoints.split(" ").length, 2);
});

test("computeProgressBarPercent clamps progress rates to [0, 100]", () => {
  assert.equal(computeProgressBarPercent(0), 0);
  assert.equal(computeProgressBarPercent(0.5), 50);
  assert.equal(computeProgressBarPercent(1), 100);
  assert.equal(computeProgressBarPercent(1.4), 100);
  assert.equal(computeProgressBarPercent(-0.2), 0);
  assert.equal(computeProgressBarPercent(Number.NaN), 0);
});
