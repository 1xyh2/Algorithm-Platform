import assert from "node:assert/strict";
import test from "node:test";

import { PLATFORM_FEATURE_FLAGS } from "../src/lib/feature-flags.ts";
import { getVisibleSubNavItems, getVisibleTopNavItems } from "../src/lib/navigation.ts";

test("all Phase 1B feature flags are enabled while Phase 2/3 flags stay false", () => {
  assert.equal(PLATFORM_FEATURE_FLAGS.importApiTokens, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.aiTestcaseGenerator, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.aiBilingualTranslation, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.orgLifecycleExports, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.problemGovernance, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.systemAlertingOps, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.assignmentsAndContests, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.teachingBoardLive, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.communityAndTemplates, false);
});

test("Admin and Org sub-navigation expose shipped routes while keeping unshipped routes hidden", () => {
  const adminHrefs = getVisibleSubNavItems("admin", "super_admin").map((item) => item.href);
  assert.ok(adminHrefs.includes("/admin/import-tokens"));
  assert.ok(adminHrefs.includes("/admin/governance"));
  assert.ok(adminHrefs.includes("/admin/audit"));
  assert.ok(adminHrefs.includes("/admin/system"));

  const orgHrefs = getVisibleSubNavItems("org", "org_admin").map((item) => item.href);
  assert.ok(orgHrefs.includes("/org/import-tokens"));
  assert.ok(orgHrefs.includes("/org/settings"));

  const studentTopHrefs = getVisibleTopNavItems("student").map((item) => item.href);
  assert.ok(!studentTopHrefs.includes("/assignments"));
  assert.ok(!studentTopHrefs.includes("/contests"));
  assert.ok(!studentTopHrefs.includes("/templates"));
  assert.ok(!studentTopHrefs.includes("/discussions"));
});
