import assert from "node:assert/strict";
import test from "node:test";

import { PLATFORM_FEATURE_FLAGS } from "../src/lib/feature-flags.ts";
import { getVisibleSubNavItems, getVisibleTopNavItems } from "../src/lib/navigation.ts";

test("only importApiTokens, aiTestcaseGenerator, and aiBilingualTranslation feature flags are enabled in Ticket #63", () => {
  assert.equal(PLATFORM_FEATURE_FLAGS.importApiTokens, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.aiTestcaseGenerator, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.aiBilingualTranslation, true);
  assert.equal(PLATFORM_FEATURE_FLAGS.problemGovernance, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.orgLifecycleExports, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.systemAlertingOps, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.assignmentsAndContests, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.teachingBoardLive, false);
  assert.equal(PLATFORM_FEATURE_FLAGS.communityAndTemplates, false);
});

test("Admin and Org sub-navigation expose Import API Tokens while keeping unshipped routes hidden", () => {
  const adminHrefs = getVisibleSubNavItems("admin", "super_admin").map((item) => item.href);
  assert.ok(adminHrefs.includes("/admin/import-tokens"));
  assert.ok(!adminHrefs.includes("/admin/governance"));
  assert.ok(!adminHrefs.includes("/admin/system"));

  const orgHrefs = getVisibleSubNavItems("org", "org_admin").map((item) => item.href);
  assert.ok(orgHrefs.includes("/org/import-tokens"));
  assert.ok(!orgHrefs.includes("/org/settings"));

  const studentTopHrefs = getVisibleTopNavItems("student").map((item) => item.href);
  assert.ok(!studentTopHrefs.includes("/assignments"));
  assert.ok(!studentTopHrefs.includes("/contests"));
  assert.ok(!studentTopHrefs.includes("/templates"));
  assert.ok(!studentTopHrefs.includes("/discussions"));
});
