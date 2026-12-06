import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const TEACHER_USERNAME = process.env.E2E_ASGN_TEACHER_USERNAME || "e2e_asgn_teacher";
const STUDENT_USERNAME = process.env.E2E_ASGN_STUDENT_USERNAME || "e2e_asgn_student";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const CLASS_ID = process.env.E2E_ASGN_CLASS_ID || "";
const PROB1_CODE = process.env.E2E_ASGN_PROB1_CODE || "";
const PROB2_CODE = process.env.E2E_ASGN_PROB2_CODE || "";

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
  ).toBeVisible({ timeout: 20000 });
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

test("Teacher creates & publishes Assignment -> Student solves via Problem Bank -> Teacher inspects matrix cell & code -> exports CSV", async ({
  browser,
}) => {
  test.setTimeout(90_000);
  expect(CLASS_ID).toBeTruthy();
  expect(PROB1_CODE).toBeTruthy();
  expect(PROB2_CODE).toBeTruthy();

  const assignmentTitle = `E2E Sprint Assignment ${Date.now().toString(36).slice(-5)}`;

  const teacherCtx = await browser.newContext({ acceptDownloads: true });
  const teacherPage = await teacherCtx.newPage();

  const studentCtx = await browser.newContext();
  const studentPage = await studentCtx.newPage();

  try {
    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/);

    const teacherNav = teacherPage.getByRole("navigation", { name: "主导航" });
    await expect(teacherNav.locator('a[href="/teach/assignments"]')).toBeVisible();

    await teacherPage.goto("/teach/assignments");
    await expect(teacherPage.getByTestId("teach-assignments-view")).toBeVisible();

    await teacherPage.getByTestId("assignment-create-toggle-btn").click();
    await teacherPage.getByTestId("assignment-title-input").fill(assignmentTitle);
    await teacherPage.getByTestId("assignment-description-input").fill("Solve A+B problems");
    await teacherPage.getByTestId(`create-target-class-${CLASS_ID}`).check();
    await teacherPage.getByTestId(`create-add-problem-${PROB2_CODE}`).click();
    await teacherPage.getByTestId(`create-add-problem-${PROB1_CODE}`).click();
    await teacherPage.getByTestId("assignment-create-submit-btn").click();

    await expect(teacherPage).toHaveURL(/\/teach\/assignments\/\d+$/, { timeout: 15000 });
    await expect(teacherPage.getByTestId("teach-assignment-detail-view")).toBeVisible();
    const assignmentUrl = teacherPage.url();
    const assignmentId = assignmentUrl.split("/").pop()!;

    await teacherPage.getByTestId(`order-up-${PROB1_CODE}`).click();
    await teacherPage.getByTestId("save-assignment-problems-btn").click();
    await expect(teacherPage.getByTestId("assignment-detail-feedback")).toContainText("saved", {
      timeout: 15000,
    });

    await teacherPage.getByTestId("assignment-publish-btn").click();
    await expect(teacherPage.getByTestId("assignment-status-badge")).toHaveText("Published", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("assignment-matrix-table")).toBeVisible({
      timeout: 15000,
    });
    await expect(
      teacherPage.getByTestId(`matrix-cell-${STUDENT_USERNAME}-${PROB1_CODE}`),
    ).toHaveAttribute("data-cell-status", "not_started");

    await loginViaUi(studentPage, STUDENT_USERNAME, DEFAULT_PASSWORD);
    await expect(studentPage).toHaveURL(/\/dashboard$/);
    const studentNav = studentPage.getByRole("navigation", { name: "主导航" });
    for (const href of ["/assignments", "/contests", "/templates", "/discussions"]) {
      await expect(studentNav.locator(`a[href="${href}"]`)).toBeVisible();
    }

    await studentPage.goto("/assignments");
    await expect(studentPage.getByRole("heading", { name: "我的作业" })).toBeVisible();
    const assignmentCard = studentPage.getByTestId(`student-assignment-card-${assignmentId}`);
    await expect(assignmentCard).toBeVisible({ timeout: 15000 });
    await expect(assignmentCard).toContainText("软截止");
    await studentPage.getByTestId(`student-open-assignment-${assignmentId}`).click();
    await expect(studentPage).toHaveURL(new RegExp(`/assignments/${assignmentId}$`));
    await expect(
      studentPage.getByTestId(`student-assignment-problem-${PROB1_CODE}`),
    ).toHaveAttribute("data-cell-status", "not_started");
    await expect(studentPage.getByTestId(`student-solve-problem-${PROB1_CODE}`)).toContainText(
      "去解题",
    );

    await studentPage.goto(`/problems/${PROB1_CODE}`);
    await expect(studentPage.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
    await setMonacoSource(studentPage, AC_CPP_SOURCE);
    await studentPage.getByTestId("problem-submit-btn").click();
    await expect(studentPage.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    await studentPage.goto(`/assignments/${assignmentId}`);
    const solvedRow = studentPage.getByTestId(`student-assignment-problem-${PROB1_CODE}`);
    await expect(solvedRow).toHaveAttribute("data-cell-status", "on_time_ac", { timeout: 15000 });
    await expect(solvedRow).toContainText("按时 AC");
    await expect(studentPage.getByTestId("student-assignment-progress")).toContainText("1/2");

    await teacherPage.getByTestId("matrix-refresh-btn").click();
    const acCell = teacherPage.getByTestId(`matrix-cell-${STUDENT_USERNAME}-${PROB1_CODE}`);
    await expect(acCell).toHaveAttribute("data-cell-status", "on_time_ac", { timeout: 15000 });

    await acCell.click();
    await expect(teacherPage.getByTestId("assignment-cell-drawer")).toBeVisible();
    await expect(teacherPage.getByTestId("cell-drawer-source-code")).toContainText(
      "std::cout << (a + b)",
      { timeout: 15000 },
    );
    await teacherPage.getByTestId("assignment-cell-drawer-close").click();

    const csvResponsePromise = teacherPage.waitForResponse(
      (resp) =>
        resp.url().includes(`/api/v1/teach/assignments/${assignmentId}/matrix/export.csv`) &&
        resp.status() === 200,
    );
    const downloadPromise = teacherPage.waitForEvent("download");
    await teacherPage.getByTestId("assignment-export-csv-btn").click();
    const [, download] = await Promise.all([csvResponsePromise, downloadPromise]);
    expect(download.suggestedFilename()).toBe(`assignment-${assignmentId}-matrix.csv`);
    const downloadPath = await download.path();
    expect(downloadPath).toBeTruthy();
    const csvBuf = fs.readFileSync(downloadPath!);
    expect(csvBuf.subarray(0, 3).equals(Buffer.from([0xef, 0xbb, 0xbf]))).toBe(true);
    const csvText = csvBuf.toString("utf-8");
    expect(csvText).toContain(STUDENT_USERNAME);
    expect(csvText).toContain("on_time_ac");
    expect(csvText).toContain("50.0%");
  } finally {
    await studentCtx.close();
    await teacherCtx.close();
  }
});
