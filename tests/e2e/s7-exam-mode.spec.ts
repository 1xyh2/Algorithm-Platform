import { expect, test, type Page } from "@playwright/test";

const TEACHER_USERNAME = process.env.E2E_EXAM_TEACHER_USERNAME || "e2e_exam_teacher";
const STU1_USERNAME = process.env.E2E_EXAM_STU1_USERNAME || "e2e_exam_stu1";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const EXAM_CONTEST_ID = process.env.E2E_EXAM_CONTEST_ID || "";
const STU1_ID = process.env.E2E_EXAM_STU1_ID || "";

const AC_CPP_SOURCE = [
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

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]'),
  ).toBeVisible({ timeout: 25000 });
}

async function setMonacoSource(page: Page, code: string): Promise<void> {
  await waitForMonacoReady(page);
  await page.evaluate((nextCode) => {
    const monacoGlobal = (window as unknown as {
      monaco?: {
        editor?: {
          getEditors?: () => Array<{ setValue: (val: string) => void }>;
          getModels?: () => Array<{ setValue: (val: string) => void }>;
        };
      };
    }).monaco;
    const editors = monacoGlobal?.editor?.getEditors?.() ?? [];
    if (editors.length > 0) {
      editors[editors.length - 1].setValue(nextCode);
      return;
    }
    const models = monacoGlobal?.editor?.getModels?.() ?? [];
    if (models.length === 0) {
      throw new Error("Monaco model not mounted");
    }
    models[models.length - 1].setValue(nextCode);
  }, code);
}

test("Exam Mode workspace lock, in-contest Custom Run & OI submit, single-device Redis handover kickout, and teacher live proctor alert acknowledgment", async ({
  browser,
}) => {
  test.setTimeout(150_000);
  expect(EXAM_CONTEST_ID).toBeTruthy();
  expect(STU1_ID).toBeTruthy();

  const deviceACtx = await browser.newContext();
  const deviceAPage = await deviceACtx.newPage();

  const deviceBCtx = await browser.newContext();
  const deviceBPage = await deviceBCtx.newPage();

  const teacherCtx = await browser.newContext();
  const teacherPage = await teacherCtx.newPage();

  try {
    await loginViaUi(deviceAPage, STU1_USERNAME, DEFAULT_PASSWORD);
    await expect(deviceAPage).toHaveURL(/\/dashboard$/, { timeout: 15000 });

    await deviceAPage.goto(`/contests/${EXAM_CONTEST_ID}`);
    await expect(deviceAPage.getByTestId("student-exam-mode-banner")).toBeVisible({
      timeout: 15000,
    });
    await expect(deviceAPage.getByTestId("student-exam-mode-banner")).toContainText("考试模式进行中");
    await expect(deviceAPage.getByTestId("student-open-standings-btn")).toHaveCount(0);

    const hiddenStandings = await deviceAPage.request.get(
      `/api/v1/contests/${EXAM_CONTEST_ID}/standings`,
    );
    expect(hiddenStandings.status()).toBe(403);
    expect((await hiddenStandings.json()).code).toBe("EXAM_STANDINGS_HIDDEN");

    await deviceAPage.goto("/workspace");
    await expect(deviceAPage.getByTestId("workspace-exam-lock-banner")).toBeVisible({
      timeout: 15000,
    });
    await expect(deviceAPage.getByTestId("workspace-tree-locked-panel")).toBeVisible();
    await expect(deviceAPage.getByTestId("workspace-ide-view")).toHaveAttribute(
      "data-tree-locked",
      "true",
    );
    await expect(deviceAPage.getByTestId("monaco-code-editor")).toHaveAttribute(
      "data-tree-locked",
      "true",
    );

    const lockedTreeResp = await deviceAPage.request.get("/api/v1/workspace/tree");
    expect(lockedTreeResp.status()).toBe(403);
    expect((await lockedTreeResp.json()).code).toBe("EXAM_MODE_WORKSPACE_LOCKED");

    await deviceAPage.getByTestId("workspace-return-to-exam-link").click();
    await expect(deviceAPage).toHaveURL(new RegExp(`/contests/${EXAM_CONTEST_ID}$`), {
      timeout: 15000,
    });

    await deviceAPage.getByTestId("open-contest-problem-A").click();
    await expect(deviceAPage).toHaveURL(new RegExp(`/contests/${EXAM_CONTEST_ID}/problems/A$`), {
      timeout: 15000,
    });
    await expect(deviceAPage.getByTestId("contest-problem-exam-banner")).toBeVisible({
      timeout: 15000,
    });
    await expect(deviceAPage.getByTestId("contest-problem-exam-banner")).toContainText(
      "考试模式进行中",
    );
    await expect(deviceAPage.getByTestId("monaco-code-editor")).toHaveAttribute(
      "data-tree-locked",
      "true",
    );

    await deviceAPage.getByTestId("contest-language-select").selectOption("cpp17");
    await setMonacoSource(deviceAPage, AC_CPP_SOURCE);
    await deviceAPage.getByTestId("contest-custom-run-btn").click();
    await expect(deviceAPage.getByTestId("custom-run-status-badge")).toHaveAttribute(
      "data-status",
      "OK",
      { timeout: 45000 },
    );
    await expect(deviceAPage.getByTestId("custom-run-diff-badge")).toHaveAttribute(
      "data-diff-match",
      "true",
    );

    await deviceAPage.getByTestId("contest-submit-btn").click();
    await expect(deviceAPage.getByTestId("oi-blind-confirm-box")).toBeVisible({ timeout: 10000 });
    await expect(deviceAPage.getByTestId("oi-blind-confirm-box")).toContainText("确认 OI 赛制提交");
    await deviceAPage.getByTestId("oi-confirm-submit-btn").click();
    await expect(deviceAPage.getByTestId("submission-blind-badge")).toBeVisible({
      timeout: 45000,
    });

    await loginViaUi(deviceBPage, STU1_USERNAME, DEFAULT_PASSWORD);
    await expect(deviceBPage).toHaveURL(/\/dashboard$/, { timeout: 15000 });

    const devAMe = await deviceAPage.request.get("/api/v1/auth/me");
    expect(devAMe.status()).toBe(401);

    await deviceAPage.bringToFront();
    await expect(deviceAPage).toHaveURL(/\/login/, { timeout: 15000 });

    await deviceBPage.goto(`/contests/${EXAM_CONTEST_ID}`);
    await expect(deviceBPage.getByTestId("student-exam-mode-banner")).toBeVisible({
      timeout: 15000,
    });

    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/, { timeout: 15000 });

    await teacherPage.goto(`/teach/contests/${EXAM_CONTEST_ID}`);
    await expect(teacherPage.getByTestId("teach-contest-proctor-panel")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId(`proctor-verdict-${STU1_ID}-A`)).toContainText("AC", {
      timeout: 20000,
    });
    await expect(teacherPage.getByTestId("proctor-unacknowledged-count")).toContainText(
      "1 Unacknowledged Alert",
    );
    await expect(teacherPage.getByTestId(`proctor-alert-badge-${STU1_ID}`)).toContainText(
      "1 Handover Alert",
    );
    await expect(teacherPage.getByTestId(`proctor-alert-item-${STU1_ID}-0`)).toContainText("->");

    await teacherPage.getByTestId(`proctor-ack-btn-${STU1_ID}`).click();
    await expect(teacherPage.getByTestId("proctor-unacknowledged-count")).toContainText(
      "0 Unacknowledged Alerts",
      { timeout: 15000 },
    );
    await expect(teacherPage.getByTestId(`proctor-alert-badge-${STU1_ID}`)).toContainText(
      "Acknowledged",
    );
    await expect(teacherPage.getByTestId(`proctor-ack-btn-${STU1_ID}`)).toHaveCount(0);
  } finally {
    await teacherCtx.close();
    await deviceBCtx.close();
    await deviceACtx.close();
  }
});
