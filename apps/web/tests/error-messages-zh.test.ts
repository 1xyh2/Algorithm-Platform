import assert from "node:assert/strict";
import test from "node:test";

import { localizeApiError } from "../src/lib/error-messages-zh.ts";

test("localizeApiError maps exact English backend error messages to Chinese", () => {
  assert.equal(localizeApiError("Invalid username or password"), "用户名或密码错误");
  assert.equal(localizeApiError("Account is disabled"), "账号已被停用，请联系管理员");
  assert.equal(localizeApiError("Organization is not active"), "所属机构已停用或暂停服务");
  assert.equal(localizeApiError("Organization is suspended"), "所属机构已暂停服务");
  assert.equal(localizeApiError("Organization is archived"), "所属机构已归档");
  assert.equal(localizeApiError("Current password is incorrect"), "当前密码不正确");
  assert.equal(
    localizeApiError("New password must differ from the current password"),
    "新密码不能与当前密码相同",
  );
  assert.equal(localizeApiError("Invalid check-in code"), "签到码不正确");
  assert.equal(localizeApiError("Attendance session is closed"), "当前点名已结束");
  assert.equal(localizeApiError("Attendance check-in window has expired"), "签到时间已截止");
  assert.equal(localizeApiError("Authentication required"), "请先登录");
  assert.equal(localizeApiError("Session expired or invalid"), "登录状态已过期，请重新登录");
});

test("localizeApiError matches keyword patterns and API error codes", () => {
  assert.equal(localizeApiError("Invalid credentials supplied"), "用户名或密码错误");
  assert.equal(localizeApiError("Password must be at least 8 characters long"), "新密码长度不符合要求");
  assert.equal(localizeApiError("TypeError: Failed to fetch"), "网络连接异常，请检查网络后重试");
  assert.equal(localizeApiError("Unknown English error", "默认兜底", "ORG_INACTIVE"), "所属机构已停用或暂停服务");
  assert.equal(localizeApiError("Unmapped", "默认兜底", "INVALID_CHECKIN_CODE"), "签到码不正确");
});

test("localizeApiError preserves Chinese strings and falls back cleanly on unknown English or empty input", () => {
  assert.equal(localizeApiError("自定义中文错误提示"), "自定义中文错误提示");
  assert.equal(localizeApiError("Unhandled server exception", "操作失败，请稍后重试"), "操作失败，请稍后重试");
  assert.equal(localizeApiError(null, "请重试"), "请重试");
  assert.equal(localizeApiError("   ", "请重试"), "请重试");
});
