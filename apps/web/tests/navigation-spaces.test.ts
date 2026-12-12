import assert from "node:assert/strict";
import test from "node:test";

import {
  ROLE_LABELS_ZH,
  getVisibleRoleSpaces,
  isNavItemActive,
  resolveActiveSpace,
} from "../src/lib/navigation-spaces.ts";

test("4-role navigation spaces enforce tightened space visibility order", () => {
  assert.deepEqual(
    getVisibleRoleSpaces("student").map((space) => space.id),
    ["study"],
  );
  assert.deepEqual(
    getVisibleRoleSpaces("teacher").map((space) => space.id),
    ["study", "teach"],
  );
  assert.deepEqual(
    getVisibleRoleSpaces("org_admin").map((space) => space.id),
    ["org", "teach"],
  );
  assert.deepEqual(
    getVisibleRoleSpaces("super_admin").map((space) => space.id),
    ["admin", "org", "teach"],
  );
});

test("Org Admin and Super Admin never see 学习空间", () => {
  for (const role of ["org_admin", "super_admin"] as const) {
    const spaces = getVisibleRoleSpaces(role);
    assert.equal(
      spaces.some((space) => space.id === "study" || space.label === "学习空间"),
      false,
    );
  }
});

test("Role spaces expose canonical Chinese labels and enabled routes", () => {
  assert.deepEqual(ROLE_LABELS_ZH, {
    student: "学生",
    teacher: "教师",
    org_admin: "机构管理员",
    super_admin: "超级管理员",
  });

  const studyItems = getVisibleRoleSpaces("student")[0].items.map((item) => item.label);
  assert.deepEqual(studyItems, [
    "首页",
    "题库",
    "在线编程",
    "作业",
    "比赛",
    "代码模板",
    "讨论区",
  ]);

  const teachItems = getVisibleRoleSpaces("teacher")[1].items.map((item) => item.label);
  assert.deepEqual(teachItems, [
    "教学总览",
    "班级",
    "题库管理",
    "课堂点名",
    "教学看板",
    "作业与比赛",
  ]);

  const orgItems = getVisibleRoleSpaces("org_admin")[0].items.map((item) => item.label);
  assert.deepEqual(orgItems, [
    "机构总览",
    "教师",
    "学生",
    "班级",
    "导入令牌",
    "设置与审计",
  ]);

  const adminItems = getVisibleRoleSpaces("super_admin")[0].items.map((item) => item.label);
  assert.deepEqual(adminItems, [
    "平台总览",
    "机构",
    "公共题库",
    "导入令牌",
    "公开审核",
    "审计日志",
    "系统健康",
  ]);
});

test("resolveActiveSpace maps pathnames within each role's allowed spaces", () => {
  assert.equal(resolveActiveSpace("/dashboard", "student"), "study");
  assert.equal(resolveActiveSpace("/problems/P1001", "student"), "study");
  assert.equal(resolveActiveSpace("/teach/classes", "student"), "study");

  assert.equal(resolveActiveSpace("/dashboard", "teacher"), "study");
  assert.equal(resolveActiveSpace("/teach", "teacher"), "teach");
  assert.equal(resolveActiveSpace("/teach/board", "teacher"), "teach");
  assert.equal(resolveActiveSpace("/profile/lin", "teacher"), "study");

  assert.equal(resolveActiveSpace("/org", "org_admin"), "org");
  assert.equal(resolveActiveSpace("/org/students", "org_admin"), "org");
  assert.equal(resolveActiveSpace("/teach/attendance", "org_admin"), "teach");
  assert.equal(resolveActiveSpace("/profile/zhou", "org_admin"), "org");
  assert.equal(resolveActiveSpace("/dashboard", "org_admin"), "org");

  assert.equal(resolveActiveSpace("/admin", "super_admin"), "admin");
  assert.equal(resolveActiveSpace("/admin/system", "super_admin"), "admin");
  assert.equal(resolveActiveSpace("/org/settings", "super_admin"), "org");
  assert.equal(resolveActiveSpace("/teach/problems", "super_admin"), "teach");
  assert.equal(resolveActiveSpace("/profile/admin", "super_admin"), "admin");
});

test("isNavItemActive handles exact and prefix matching without false positives", () => {
  const teachOverview = {
    href: "/teach",
    label: "教学总览",
    icon: "overview" as const,
    exact: true,
    matchPrefix: "/teach",
  };
  assert.equal(isNavItemActive("/teach", teachOverview), true);
  assert.equal(isNavItemActive("/teach/classes", teachOverview), false);

  const problems = {
    href: "/problems",
    label: "题库",
    icon: "problems" as const,
    matchPrefix: "/problems",
  };
  assert.equal(isNavItemActive("/problems", problems), true);
  assert.equal(isNavItemActive("/problems/P1001", problems), true);
  assert.equal(isNavItemActive("/problems-archive", problems), false);
});

test("teaching contest pages belong to the assignment and contest navigation item", () => {
  const item = getVisibleRoleSpaces("teacher")
    .find((space) => space.id === "teach")
    ?.items.find((entry) => entry.href === "/teach/assignments");
  assert.ok(item);
  assert.equal(isNavItemActive("/teach/assignments/1", item), true);
  assert.equal(isNavItemActive("/teach/contests/1", item), true);
  assert.equal(isNavItemActive("/contests/1", item), false);
  assert.equal(isNavItemActive("/teach/contests-archive", item), false);
});
