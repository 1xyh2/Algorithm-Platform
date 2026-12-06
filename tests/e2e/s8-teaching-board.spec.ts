import { expect, test, type Page } from "@playwright/test";

const TEACHER1_USERNAME = process.env.E2E_LIVE_TEACHER1_USERNAME || "e2e_live_teacher1";
const TEACHER2_USERNAME = process.env.E2E_LIVE_TEACHER2_USERNAME || "e2e_live_teacher2";
const STU1_USERNAME = process.env.E2E_LIVE_STU1_USERNAME || "e2e_live_stu1";
const STU1_DISPLAY_NAME = process.env.E2E_LIVE_STU1_DISPLAY_NAME || "Live Student One";
const STU2_USERNAME = process.env.E2E_LIVE_STU2_USERNAME || "e2e_live_stu2";
const EXAM_STU_USERNAME = process.env.E2E_LIVE_EXAM_STU_USERNAME || "e2e_live_exam_stu";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const STU1_ID = process.env.E2E_LIVE_STU1_ID || "";
const PROBLEM_CODE = process.env.E2E_LIVE_PROBLEM_CODE || "";

const INITIAL_CPP = [
  "#include <iostream>",
  "int main() {",
  "    long long a = 0, b = 0;",
  "    if (std::cin >> a >> b) {",
  '        std::cout << (a + b) << "\\n";',
  "    }",
  "    return 0;",
  "}",
  "",
].join("\n");

const TEACHER_EDITED_CPP = [
  "#include <iostream>",
  "// teacher takeover edit marker",
  "int main() {",
  "    long long a = 0, b = 0;",
  "    if (std::cin >> a >> b) {",
  '        std::cout << (a + b + 100) << "\\n";',
  "    }",
  "    return 0;",
  "}",
  "",
].join("\n");

const SECOND_TAKEOVER_CPP = [
  "#include <iostream>",
  "// second takeover edit after reshare",
  "int main() {",
  "    long long a = 0, b = 0;",
  "    if (std::cin >> a >> b) {",
  '        std::cout << (a + b + 200) << "\\n";',
  "    }",
  "    return 0;",
  "}",
  "",
].join("\n");

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]').last(),
  ).toBeVisible({ timeout: 25_000 });
}

async function getMonacoValue(page: Page): Promise<string> {
  return page.evaluate(() => {
    const monacoGlobal = (window as unknown as {
      monaco?: {
        editor?: {
          getEditors?: () => Array<{ getValue: () => string }>;
          getModels?: () => Array<{ getValue: () => string }>;
        };
      };
    }).monaco;
    const editors = monacoGlobal?.editor?.getEditors?.() ?? [];
    if (editors.length > 0) {
      return editors[editors.length - 1].getValue();
    }
    const models = monacoGlobal?.editor?.getModels?.() ?? [];
    return models.length > 0 ? models[models.length - 1].getValue() : "";
  });
}

async function editMonacoViaExecuteEdits(page: Page, nextCode: string): Promise<void> {
  await waitForMonacoReady(page);
  await page.evaluate((code) => {
    const monacoGlobal = (window as unknown as {
      monaco?: {
        editor?: {
          getEditors?: () => Array<{
            getModel: () => { getFullModelRange: () => unknown; getValue: () => string } | null;
            pushUndoStop: () => void;
            executeEdits: (
              source: string,
              edits: Array<{ range: unknown; text: string; forceMoveMarkers?: boolean }>,
            ) => boolean;
          }>;
        };
      };
    }).monaco;
    const editors = monacoGlobal?.editor?.getEditors?.() ?? [];
    const editor = editors[editors.length - 1];
    const model = editor?.getModel();
    if (!editor || !model) {
      throw new Error("Monaco editor or model not mounted");
    }
    editor.pushUndoStop();
    const ok = editor.executeEdits("e2e-user-edit", [
      { range: model.getFullModelRange(), text: code, forceMoveMarkers: true },
    ]);
    editor.pushUndoStop();
    if (!ok) {
      throw new Error("Monaco executeEdits returned false (editor may be readOnly)");
    }
  }, nextCode);
}

test("S8.2 Option A Teaching Board, multi-teacher sync, Focus Drawer, Takeover + Ctrl+Z reclaim, Teacher Custom Run, Anonymous Stage, and Exam Mode suppression", async ({
  browser,
}) => {
  test.setTimeout(180_000);
  expect(STU1_ID).toBeTruthy();
  expect(PROBLEM_CODE).toBeTruthy();

  const teacher1Ctx = await browser.newContext();
  const teacher2Ctx = await browser.newContext();
  const student1Ctx = await browser.newContext();
  const student2Ctx = await browser.newContext();
  const examStudentCtx = await browser.newContext();

  const teacher1Page = await teacher1Ctx.newPage();
  const teacher2Page = await teacher2Ctx.newPage();
  const student1Page = await student1Ctx.newPage();
  const student2Page = await student2Ctx.newPage();
  const examStudentPage = await examStudentCtx.newPage();

  let teacher1FocusSetFrames = 0;
  teacher1Page.on("websocket", (ws) => {
    ws.on("framesent", (evt) => {
      if (typeof evt.payload === "string" && evt.payload.includes('"type":"focus.set"')) {
        teacher1FocusSetFrames += 1;
      }
    });
  });

  try {
    await loginViaUi(teacher1Page, TEACHER1_USERNAME, DEFAULT_PASSWORD);
    await expect(teacher1Page).toHaveURL(/\/teach$/, { timeout: 15_000 });
    await teacher1Page.goto("/teach/board");
    await expect(teacher1Page.getByTestId("start-live-session-panel")).toBeVisible({
      timeout: 15_000,
    });

    await teacher1Page.getByTestId("live-session-title-input").fill("S8.2 Option A Live Lab");
    await teacher1Page.getByTestId("start-live-session-btn").click();

    await expect(teacher1Page.getByTestId("tb-ws-status")).toHaveText("已连接", {
      timeout: 15_000,
    });
    const sessionPublicId = (
      await teacher1Page.getByTestId("tb-session-public-id").innerText()
    ).trim();
    expect(sessionPublicId.length).toBeGreaterThan(10);

    await teacher1Page.getByTestId("open-attendance-modal-btn").click();
    await expect(teacher1Page.getByTestId("linked-attendance-modal")).toBeVisible();
    await teacher1Page.getByTestId("create-linked-attendance-submit").click();
    await expect(teacher1Page.getByTestId("linked-attendance-code")).toBeVisible({
      timeout: 10_000,
    });
    const checkinCode = (
      await teacher1Page.getByTestId("linked-attendance-code").innerText()
    ).trim();
    expect(checkinCode).toMatch(/^[A-Z0-9]{4,12}$/);
    await teacher1Page.getByTestId("linked-attendance-modal").getByRole("button", { name: "关闭" }).click();

    await loginViaUi(teacher2Page, TEACHER2_USERNAME, DEFAULT_PASSWORD);
    await expect(teacher2Page).toHaveURL(/\/teach$/, { timeout: 15_000 });
    await teacher2Page.goto("/teach/board");
    await expect(teacher2Page.getByTestId("tb-ws-status")).toHaveText("已连接", {
      timeout: 15_000,
    });
    await expect(teacher2Page.getByTestId("tb-session-public-id")).toHaveText(sessionPublicId);

    await teacher2Page.getByTestId("board-mode-whiteboard").click();
    await expect(teacher2Page.getByTestId("whiteboard-stage-slot")).toBeVisible();
    await expect(teacher2Page.getByTestId("tb-local-view")).toContainText("互动白板");
    await expect(teacher1Page.getByTestId("tb-local-view")).toContainText("代码网格");
    await expect(teacher1Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-mode",
      "idle",
    );

    await loginViaUi(student1Page, STU1_USERNAME, DEFAULT_PASSWORD);
    await expect(student1Page).toHaveURL(/\/dashboard$/, { timeout: 15_000 });
    await student1Page.goto("/workspace");
    await expect(student1Page.getByTestId("workspace-live-bar")).toBeVisible({ timeout: 15_000 });
    await expect(student1Page.getByTestId("live-bar-status")).toContainText("未共享");

    await student1Page.getByTestId("workspace-new-file-btn").click();
    await student1Page.getByTestId("ws-modal-name-input").fill("live_sum.cpp");
    await student1Page.getByTestId("ws-modal-confirm-btn").click();
    await waitForMonacoReady(student1Page);
    await editMonacoViaExecuteEdits(student1Page, INITIAL_CPP);

    await student1Page.getByTestId("live-start-sharing-btn").click();
    await expect(student1Page.getByTestId("live-stop-sharing-btn")).toBeVisible({
      timeout: 10_000,
    });
    await student1Page.getByTestId("live-raise-hand-btn").click();

    const studentCard = teacher1Page.getByTestId(`live-grid-card-${STU1_ID}`);
    await expect(studentCard).toBeVisible({ timeout: 15_000 });
    await expect(studentCard).toHaveAttribute("data-hand-raised", "true");
    await expect(teacher1Page.locator('[data-testid="live-student-grid"] .monaco-editor')).toHaveCount(0);

    await studentCard.click();
    await expect(teacher1Page.getByTestId("focus-drawer")).toBeVisible({ timeout: 10_000 });
    await waitForMonacoReady(teacher1Page);
    await expect(teacher1Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-mode",
      "idle",
    );

    await teacher1Page.getByTestId("focus-annotation-start-line").fill("5");
    await teacher1Page.getByTestId("focus-annotation-end-line").fill("5");
    await teacher1Page.getByTestId("focus-annotation-color-red").click();
    await teacher1Page.getByTestId("focus-annotation-message").fill("Check long long sum output");
    await teacher1Page.getByTestId("focus-annotation-submit").click();

    await expect(student1Page.getByTestId("live-bar-annotations")).toContainText(
      "Check long long sum output",
      { timeout: 10_000 },
    );
    await expect(
      student1Page.locator(".ws-remote-annotation-line-red").first(),
    ).toBeAttached({ timeout: 10_000 });

    await teacher1Page.getByTestId("focus-takeover-acquire-btn").click();
    await expect(teacher1Page.getByTestId("focus-takeover-banner")).toContainText(
      "你已获得控制权",
      { timeout: 10_000 },
    );
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toBeVisible({
      timeout: 10_000,
    });

    await teacher2Page.getByTestId("board-mode-grid").click();
    await teacher2Page.getByTestId(`live-grid-card-${STU1_ID}`).click();
    await expect(teacher2Page.getByTestId("focus-takeover-banner")).toContainText(
      "接管编辑中",
      { timeout: 10_000 },
    );
    await expect(teacher2Page.getByTestId("focus-takeover-banner")).not.toContainText(
      "你已获得控制权",
    );
    await expect(teacher2Page.getByTestId("focus-takeover-acquire-btn")).toBeDisabled();
    await teacher2Page.getByTestId("focus-drawer-close-btn").click();

    await editMonacoViaExecuteEdits(teacher1Page, TEACHER_EDITED_CPP);
    await expect
      .poll(() => getMonacoValue(student1Page), { timeout: 10_000 })
      .toContain("teacher takeover edit marker");

    await student1Page.getByTestId("live-reclaim-control-btn").click();
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toHaveCount(0, {
      timeout: 10_000,
    });
    await expect(teacher1Page.getByTestId("focus-takeover-acquire-btn")).toBeVisible({
      timeout: 10_000,
    });

    await student1Page.locator('[data-testid="monaco-code-editor"] .view-lines').click();
    await student1Page.keyboard.press("Control+z");
    await expect
      .poll(() => getMonacoValue(student1Page), { timeout: 10_000 })
      .not.toContain("teacher takeover edit marker");
    const restoredCode = await getMonacoValue(student1Page);
    expect(restoredCode).toContain("std::cout << (a + b)");

    await expect
      .poll(() => getMonacoValue(teacher1Page), { timeout: 10_000 })
      .not.toContain("teacher takeover edit marker");

    await teacher1Page.getByTestId("focus-showcase-anon-btn").click();
    await expect(teacher1Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-mode",
      "showcase_code",
      { timeout: 10_000 },
    );
    await expect(teacher1Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-anonymous",
      "true",
    );
    await expect(teacher2Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-mode",
      "showcase_code",
      { timeout: 10_000 },
    );
    await expect(teacher2Page.getByTestId("broadcast-stage-pill")).toHaveAttribute(
      "data-stage-anonymous",
      "true",
    );

    await teacher1Page.getByTestId("focus-custom-run-toggle").click();
    await teacher1Page.getByTestId("focus-custom-run-stdin").fill("17 25\n");
    await teacher1Page.getByTestId("focus-custom-run-broadcast-toggle").check();
    await teacher1Page.getByTestId("focus-custom-run-btn").click();
    await expect(teacher1Page.getByTestId("focus-custom-run-status")).toContainText("OK", {
      timeout: 30_000,
    });
    await expect(teacher1Page.getByTestId("focus-custom-run-output")).toContainText("42");

    await loginViaUi(student2Page, STU2_USERNAME, DEFAULT_PASSWORD);
    await expect(student2Page).toHaveURL(/\/dashboard$/, { timeout: 15_000 });
    await student2Page.goto(`/live/${sessionPublicId}`);
    await expect(student2Page.getByTestId("student-stage-showcase-code")).toBeVisible({
      timeout: 15_000,
    });

    const authorLabel = (
      await student2Page.getByTestId("student-stage-author-label").innerText()
    ).trim();
    expect(authorLabel).toMatch(/^匿名学生 #\d+$/);
    const liveViewerBody = await student2Page.locator("body").innerText();
    expect(liveViewerBody).not.toContain(STU1_USERNAME);
    expect(liveViewerBody).not.toContain(STU1_DISPLAY_NAME);
    expect(liveViewerBody).not.toContain("live_sum.cpp");
    await expect(student2Page.getByTestId("student-stage-file-name")).toHaveCount(0);
    await expect(student2Page.getByTestId("student-stage-code-body")).toContainText(
      "Check long long sum output",
    );
    await expect(student2Page.getByTestId("student-stage-custom-run-output")).toContainText("42", {
      timeout: 10_000,
    });

    await teacher1Page.getByTestId("focus-split-stage-btn").click();
    await expect(teacher1Page.getByTestId("board-split-view")).toBeVisible({ timeout: 10_000 });
    await expect(student2Page.getByTestId("student-stage-split")).toBeVisible({ timeout: 10_000 });
    await expect(student2Page.getByTestId("student-stage-showcase-code")).toBeVisible();
    await expect(
      student2Page.locator('[data-testid="whiteboard-viewer-slot"][data-layout="split"]'),
    ).toBeVisible();
    expect(await student2Page.locator("body").innerText()).not.toContain("live_sum.cpp");

    await student2Page.setViewportSize({ width: 390, height: 500 });
    const mobileScroll = await student2Page.evaluate(() => {
      window.scrollTo(0, 240);
      return {
        scrollHeight: document.documentElement.scrollHeight,
        scrollY: window.scrollY,
      };
    });
    expect(mobileScroll.scrollHeight).toBeGreaterThan(500);
    expect(mobileScroll.scrollY).toBeGreaterThan(0);
    await student2Page.setViewportSize({ width: 1280, height: 720 });

    await teacher1Page.getByTestId("focus-takeover-acquire-btn").click();
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toBeVisible({
      timeout: 10_000,
    });
    await student1Page.getByTestId("live-reclaim-stop-btn").click();
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toHaveCount(0, {
      timeout: 10_000,
    });
    await expect(student1Page.getByTestId("live-start-sharing-btn")).toBeVisible({
      timeout: 10_000,
    });
    await expect(student1Page.getByTestId("live-bar-status")).toContainText("未共享");
    await expect(student2Page.getByTestId("student-stage-mode-badge")).toContainText("互动白板", {
      timeout: 10_000,
    });

    await student1Page.getByTestId("live-start-sharing-btn").click();
    await expect(student1Page.getByTestId("live-stop-sharing-btn")).toBeVisible({
      timeout: 10_000,
    });

    await teacher1Page.getByTestId("board-mode-grid").click();
    await expect(studentCard).toBeVisible({ timeout: 15_000 });
    await studentCard.click();
    await expect(teacher1Page.getByTestId("focus-drawer")).toBeVisible({ timeout: 10_000 });
    await waitForMonacoReady(teacher1Page);
    await teacher1Page.getByTestId("focus-takeover-acquire-btn").click();
    await expect(teacher1Page.getByTestId("focus-takeover-banner")).toContainText(
      "你已获得控制权",
      { timeout: 10_000 },
    );
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toBeVisible({
      timeout: 10_000,
    });
    await editMonacoViaExecuteEdits(teacher1Page, SECOND_TAKEOVER_CPP);
    await expect
      .poll(() => getMonacoValue(student1Page), { timeout: 10_000 })
      .toContain("second takeover edit after reshare");

    await student1Page.getByTestId("workspace-new-file-btn").click();
    await student1Page.getByTestId("ws-modal-name-input").fill("private_notes.cpp");
    await student1Page.getByTestId("ws-modal-confirm-btn").click();
    await expect(student1Page.getByTestId("live-takeover-lock-banner")).toHaveCount(0, {
      timeout: 10_000,
    });
    await expect(student1Page.getByTestId("live-start-sharing-btn")).toBeVisible({
      timeout: 10_000,
    });
    await expect(student1Page.getByTestId("live-bar-status")).toContainText("未共享");
    await expect(studentCard).toHaveCount(0, { timeout: 10_000 });
    await expect(teacher1Page.getByTestId("focus-drawer")).toHaveCount(0, { timeout: 10_000 });
    expect(teacher1FocusSetFrames).toBeGreaterThanOrEqual(2);
    expect(teacher1FocusSetFrames).toBeLessThanOrEqual(12);

    await student1Page.goto(`/problems/${PROBLEM_CODE}`);
    await expect(student1Page.getByTestId("workspace-live-bar")).toBeVisible({ timeout: 15_000 });

    await loginViaUi(examStudentPage, EXAM_STU_USERNAME, DEFAULT_PASSWORD);
    await expect(examStudentPage).toHaveURL(/\/dashboard$/, { timeout: 15_000 });
    await examStudentPage.goto("/workspace");
    await expect(examStudentPage.getByTestId("workspace-exam-lock-banner")).toBeVisible({
      timeout: 15_000,
    });
    await expect(examStudentPage.getByTestId("workspace-live-bar")).toHaveCount(0);

    await examStudentPage.goto(`/live/${sessionPublicId}`);
    await expect(examStudentPage.getByTestId("student-live-exam-blocked")).toBeVisible({
      timeout: 15_000,
    });

    await teacher1Page.getByTestId("end-live-session-btn").click();
    await expect(teacher1Page.getByTestId("start-live-session-panel")).toBeVisible({
      timeout: 15_000,
    });
    await expect(student2Page.getByTestId("student-session-ended")).toBeVisible({
      timeout: 15_000,
    });
  } finally {
    await teacher1Ctx.close();
    await teacher2Ctx.close();
    await student1Ctx.close();
    await student2Ctx.close();
    await examStudentCtx.close();
  }
});
