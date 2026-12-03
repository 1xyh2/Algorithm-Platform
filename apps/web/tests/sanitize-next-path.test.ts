import assert from "node:assert/strict";
import test from "node:test";

import { sanitizeNextPath } from "../src/lib/types.ts";

test("sanitizeNextPath rejects external, protocol-relative, backslash, and control-char inputs", () => {
  const rejected = [
    null,
    undefined,
    "",
    "   ",
    "/\\evil.com",
    "//evil.com",
    "///evil.com",
    "https://evil.com",
    "http://localhost.local/dashboard",
    "/\t/evil.com",
    "/\n/evil.com",
    "/\r/evil.com",
    "/\\t/evil.com",
    "/dashboard\u0000",
    "/dashboard\u001f",
    "/dashboard\u007f",
    "\t/dashboard",
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "/foo/..//evil.com",
    "/foo\\bar",
    "dashboard",
    "/",
    "/login",
    "/login/",
    "/login?next=/dashboard",
    "/login#section",
    "/change-password",
    "/change-password?next=/org",
    "/403",
    "/403?from=/admin",
    "/dashboard/..",
  ];

  for (const input of rejected) {
    assert.equal(sanitizeNextPath(input), null, `expected ${JSON.stringify(input)} to be rejected`);
  }
});

test("sanitizeNextPath normalizes and preserves safe same-origin paths with query and hash", () => {
  assert.equal(sanitizeNextPath("/dashboard?tab=1#top"), "/dashboard?tab=1#top");
  assert.equal(sanitizeNextPath("/teach/classes"), "/teach/classes");
  assert.equal(sanitizeNextPath("  /org/students?page=2#roster  "), "/org/students?page=2#roster");
  assert.equal(sanitizeNextPath("/teach/../org?tab=members"), "/org?tab=members");
});
