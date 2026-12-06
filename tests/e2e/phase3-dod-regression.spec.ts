import { expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { publishProblemDiscussion, test } from "./phase3-fixtures";

test("an assigned solution and its problem discussion reach the organization export", async ({
  teacher, page: student, admin, problemCode,
}) => {
  test.setTimeout(180_000);
  const title = `Class practice ${randomUUID()}`;
  await teacher.goto("/teach/assignments");
  await teacher.getByTestId("assignment-create-toggle-btn").click();
  await teacher.getByTestId("assignment-title-input").fill(title);
  const classroom = teacher.getByRole("checkbox", { name: /OI Live Class A/ });
  await classroom.check();
  const classId = (await classroom.getAttribute("data-testid"))!.replace("create-target-class-", "");
  const username = `practice_${randomUUID().slice(0, 8)}`;
  const enrolled = await teacher.request.post(`/api/v1/teach/classes/${classId}/students`, {
    data: { username, display_name: "Practice Student" },
  });
  await expect(enrolled).toBeOK();
  const { temporary_password } = (await enrolled.json()).credential_receipt;
  await teacher.getByTestId(`create-add-problem-${problemCode}`).click();
  await teacher.getByTestId("assignment-create-submit-btn").click();
  await teacher.getByTestId("assignment-publish-btn").click();
  await expect(teacher.getByTestId("assignment-status-badge")).toHaveText("Published");
  const assignmentId = Number(new URL(teacher.url()).pathname.split("/").pop());

  await student.goto("/login");
  await student.getByLabel("用户名").fill(username);
  await student.getByLabel("密码", { exact: true }).fill(temporary_password);
  await student.getByRole("button", { name: "登录" }).click();
  await student.getByLabel("当前密码").fill(temporary_password);
  await student.getByLabel("新密码", { exact: true }).fill("E2ePractice#2026");
  await student.getByLabel("确认新密码").fill("E2ePractice#2026");
  await student.getByRole("button", { name: "更新密码" }).click();
  await expect(student).toHaveURL(/\/dashboard$/);
  await student.goto("/assignments");
  await student.getByTestId(`student-open-assignment-${assignmentId}`).click();
  await expect(student.getByTestId(`student-assignment-problem-${problemCode}`)).toHaveAttribute("data-cell-status", "not_started");
  await student.getByTestId(`student-solve-problem-${problemCode}`).click();
  await expect(student.getByTestId("problem-statement-panel")).toContainText("Live Class Practice Sum");
  const source = [
    "#include <iostream>",
    "int main() { int a, b; std::cin >> a >> b; std::cout << a + b; }",
  ].join("\n");
  await student.getByTestId("workspace-language-select").selectOption("cpp20");
  await student.locator('[data-monaco-ready="true"] .view-lines').click();
  await student.keyboard.press("Control+a");
  await student.keyboard.insertText(source);
  await student.getByTestId("problem-submit-btn").click();
  await expect(student.getByTestId("submission-verdict-badge")).toHaveText("AC", { timeout: 60_000 });
  const submissionId = Number((await student.getByTestId("submission-active-id").innerText()).replace("#", ""));
  await teacher.getByTestId("matrix-refresh-btn").click();
  const cell = teacher.getByTestId(`matrix-cell-${username}-${problemCode}`);
  await expect(cell).toHaveAttribute("data-cell-status", "on_time_ac");
  await cell.click();
  await expect(teacher.getByTestId("cell-drawer-source-code")).toContainText("std::cout << a + b");

  await student.getByTestId("problem-tab-discussion").click();
  await student.getByTestId("problem-discussion-new-btn").click();
  await student.getByTestId("problem-disc-title-input").fill(title);
  const explanation = "Adding the two input values passes the sample.";
  await student.getByTestId("problem-disc-editor-textarea").fill(explanation);
  const threadId = await publishProblemDiscussion(student);
  await expect(student.getByTestId("detail-content")).toContainText(explanation);

  await admin.goto("/org/settings");
  const queued = admin.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/api/v1/org/exports"));
  await admin.getByTestId("org-export-create-btn").click();
  const response = await queued;
  expect(response.status()).toBe(201);
  const button = admin.getByTestId(`org-export-download-${(await response.json()).public_id}`);
  await expect(button).toBeVisible({ timeout: 60_000 });
  const download = admin.waitForEvent("download");
  await button.click();
  const archive = await (await download).path();
  expect(archive).toBeTruthy();
  function records(member: string): unknown[] {
    return JSON.parse(execFileSync("python3", ["-c",
      "import sys, zipfile; sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read(sys.argv[2]))",
      archive!, member], { encoding: "utf8" }));
  }
  expect(records("assignments.json")).toContainEqual(expect.objectContaining({ id: assignmentId, title }));
  expect(records("submissions/submissions.json")).toContainEqual(expect.objectContaining({
    id: submissionId, username, problem_code: problemCode, verdict: "AC",
  }));
  expect(records("discussions.json")).toContainEqual(expect.objectContaining({
    id: threadId, title, content: explanation, scope_type: "problem",
  }));
});

test("students check in to a live class from their dashboard", async ({ teacher, student, admin, otherAdmin }) => {
  test.setTimeout(90_000);
  const title = `Roll call ${randomUUID()}`;
  await teacher.goto("/teach/board");
  const select = teacher.getByTestId("teach-board-class-select");
  const classroom = select.getByRole("option", { name: /^OI Live Class A / });
  await select.selectOption({ label: await classroom.innerText() });
  await teacher.getByTestId("live-session-title-input").fill(title);
  await teacher.getByTestId("start-live-session-btn").click();
  await expect(teacher.getByTestId("tb-ws-status")).toHaveText("connected");
  const session = await teacher.getByTestId("tb-session-public-id").innerText();
  try {
    await teacher.getByTestId("open-attendance-modal-btn").click();
    await teacher.getByTestId("attendance-title-input").fill(title);
    await teacher.getByTestId("create-linked-attendance-submit").click();
    const code = await teacher.getByTestId("linked-attendance-code").innerText();
    await admin.reload();
    await expect(admin.getByRole("link", { name: `进入 OI Live Class A · ${title}` })).toBeVisible();
    await otherAdmin.reload();
    await expect(otherAdmin.getByRole("heading", { name: "直播课堂" })).toBeVisible();
    await expect(otherAdmin.getByRole("link", { name: `进入 OI Live Class A · ${title}` })).toHaveCount(0);
    await student.goto("/dashboard");
    const attendance = student.getByTestId(/^active-attendance-session-/).filter({ hasText: title });
    await attendance.getByRole("textbox").fill(code.trim());
    await attendance.getByRole("button", { name: "立即签到" }).click();
    await expect(attendance.getByTestId(/^active-attendance-status-/)).toHaveText("已出勤");
    await student.getByRole("link", { name: `进入 OI Live Class A · ${title}` }).click();
    await expect(student).toHaveURL(new RegExp(`/live/${session}$`));
    await expect(student.getByTestId("student-live-view")).toHaveAttribute("data-ws-status", "connected");
    await teacher.getByTestId("linked-attendance-modal").getByRole("button", { name: "Close" }).click();
    await teacher.getByTestId("end-live-session-btn").click();
    await expect(student.getByTestId("student-session-ended")).toBeVisible();
  } catch (error) {
    await teacher.request.post(`/api/v1/live-sessions/${session}/end`);
    throw error;
  }
});

test("role homepages expose classroom and community activity within the organization", async ({
  teacher, student, admin, otherAdmin, examStudent,
}) => {
  const title = `Class notes ${randomUUID()}`;
  const discussion = await teacher.request.post("/api/v1/discussions", {
    data: { scope_type: "org_forum", category: "qa", title, content: "Review the class notes." },
  });
  await expect(discussion).toBeOK();
  const tags = await teacher.request.get("/api/v1/topic-tags");
  await expect(tags).toBeOK();
  const templateTitle = `Class template ${randomUUID()}`;
  const template = await teacher.request.post("/api/v1/templates", {
    data: {
      title: templateTitle, visibility: "org_shared", language: "cpp20", code: "int main() {}",
      topic_tag_ids: [(await tags.json())[0].id],
    },
  });
  await expect(template).toBeOK();

  for (const [page, home] of [[student, "/dashboard"], [teacher, "/teach"], [admin, "/org"]] as const) {
    await page.goto(home);
    const primary = page.getByRole("navigation", { name: "主导航" });
    if (home === "/dashboard") {
      await expect(primary.getByRole("link", { name: "代码模板" })).toHaveAttribute("href", "/templates");
      await expect(primary.getByRole("link", { name: "讨论区" })).toHaveAttribute("href", "/discussions");
    } else if (home === "/teach") {
      await expect(page.getByTestId("role-space-btn-study")).toBeVisible();
      await expect(page.getByTestId("role-space-btn-teach")).toBeVisible();
    } else {
      await expect(page.getByTestId("role-space-btn-org")).toBeVisible();
      await expect(page.getByTestId("role-space-btn-teach")).toBeVisible();
      await expect(page.getByTestId("role-space-btn-study")).toHaveCount(0);
    }
    await expect(page.getByRole("heading", { name: "直播课堂" })).toBeVisible();
    await expect(page.getByRole("link", { name: title, exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: templateTitle, exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "社区概览" })).toHaveCount(home === "/org" ? 1 : 0);
  }
  await teacher.getByRole("navigation", { name: "主导航" }).getByRole("link", { name: "教学看板" }).click();
  await expect(teacher).toHaveURL(/\/teach\/board$/);

  await otherAdmin.reload();
  await expect(otherAdmin.getByRole("heading", { name: "社区概览" })).toBeVisible();
  await expect(otherAdmin.getByRole("link", { name: title, exact: true })).toHaveCount(0);
  await expect(otherAdmin.getByRole("link", { name: templateTitle, exact: true })).toHaveCount(0);

  const activity = examStudent.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/home/activity");
  await examStudent.reload();
  const denied = await activity;
  expect(denied.status()).toBe(403);
  expect((await denied.json()).code).toBe("EXAM_MODE_ACTIVE");
  for (const name of ["直播课堂", "讨论区动态", "共享代码模板"]) {
    await expect(examStudent.getByRole("heading", { name })).toHaveCount(0);
  }
});
