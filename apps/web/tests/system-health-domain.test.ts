import assert from "node:assert/strict";
import test from "node:test";

import {
  describeBackupFreshness,
  formatBytesCompact,
  progressBarTone,
  sortSystemAlerts,
} from "../src/lib/system-health-domain.ts";
import type { SystemAlertItem } from "../src/lib/types.ts";

test("sortSystemAlerts orders firing critical first, then firing warn, then ok rules", () => {
  const base = {
    title: "Rule",
    summary: "Summary",
    value: "0",
    threshold: "t",
    last_evaluated_at: "2026-12-04T00:00:00Z",
    last_fired_at: null,
    cooldown_active: false,
    cooldown_until: null,
  };
  const items: SystemAlertItem[] = [
    { ...base, rule: "z_ok_warn", severity: "warn", status: "ok" },
    { ...base, rule: "b_firing_warn", severity: "warn", status: "firing" },
    { ...base, rule: "a_ok_critical", severity: "critical", status: "ok" },
    { ...base, rule: "c_firing_critical", severity: "critical", status: "firing" },
  ];

  const sorted = sortSystemAlerts(items);
  assert.deepEqual(
    sorted.map((item) => item.rule),
    ["c_firing_critical", "b_firing_warn", "a_ok_critical", "z_ok_warn"],
  );
});

test("describeBackupFreshness handles missing, stale, invalid, and ok backups", () => {
  const missingDisabled = describeBackupFreshness({
    exists: false,
    alert_enabled: false,
    max_age_hours: 26,
    status: "missing",
    last_success_at: null,
    age_hours: null,
    snapshot_id: null,
    error: null,
  });
  assert.equal(missingDisabled.label, "NOT YET RUN");
  assert.equal(missingDisabled.headline, "Not yet run");

  const staleEnabled = describeBackupFreshness({
    exists: true,
    alert_enabled: true,
    max_age_hours: 26,
    status: "stale",
    last_success_at: "2026-12-01T00:00:00Z",
    age_hours: 48.5,
    snapshot_id: "snap_01",
    error: null,
  });
  assert.equal(staleEnabled.label, "STALE");
  assert.equal(staleEnabled.badgeClass, "badge-danger");
  assert.match(staleEnabled.headline, /48\.5h old/);
});

test("formatBytesCompact and progressBarTone produce expected display values", () => {
  assert.equal(formatBytesCompact(0), "0 B");
  assert.equal(formatBytesCompact(1536), "1.50 KiB");
  assert.equal(formatBytesCompact(null), "—");
  assert.equal(progressBarTone(80, 85, 92), "");
  assert.equal(progressBarTone(88, 85, 92), "warning");
  assert.equal(progressBarTone(95, 85, 92), "danger");
});
