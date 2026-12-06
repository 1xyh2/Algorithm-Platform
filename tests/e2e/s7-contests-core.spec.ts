import { expect, test, type Page } from "@playwright/test";

const TEACHER_USERNAME = process.env.E2E_CNT_TEACHER_USERNAME || "e2e_cnt_teacher";
const STUDENT_USERNAME = process.env.E2E_CNT_STUDENT_USERNAME || "e2e_cnt_student";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const CLASS_ID = process.env.E2E_CNT_CLASS_ID || "";
const PRIV_PROB_CODE = process.env.E2E_CNT_PRIV_PROB_CODE || "";
const PRIV_PROB_TITLE = process.env.E2E_CNT_PRIV_PROB_TITLE || "E2E Secret Contest Sum";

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

function formatLocalDateTimeInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

test("a teacher publishes a private contest problem and a student submits an accepted solution", async ({
  browser,
}) => {
  test.setTimeout(90_000);
  expect(CLASS_ID).toBeTruthy();
  expect(PRIV_PROB_CODE).toBeTruthy();

  const contestTitle = `E2E Private Contest ${Date.now().toString(36).slice(-5)}`;

  const teacherCtx = await browser.newContext();
  const teacherPage = await teacherCtx.newPage();

  const studentCtx = await browser.newContext();
  const studentPage = await studentCtx.newPage();

  try {
    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/);

    const teacherNav = teacherPage.getByRole("navigation", { name: "主导航" });
    await expect(teacherNav.locator('a[href="/teach/board"]')).toBeVisible();
    await teacherNav.locator('a[href="/teach/assignments"]').click();
    await expect(teacherPage.getByTestId("teach-assignments-view")).toBeVisible();
    await teacherPage.getByTestId("teach-tab-contests").click();
    await expect(teacherPage.getByTestId("teach-contests-panel")).toBeVisible();

    await teacherPage.getByTestId("contest-create-toggle-btn").click();
    await teacherPage.getByTestId("contest-title-input").fill(contestTitle);
    await teacherPage.getByTestId("contest-scoring-mode-select").selectOption("icpc");
    await teacherPage.getByTestId("contest-enrollment-mode-select").selectOption("classes");

    const now = new Date();
    const startDate = new Date(now.getTime() - 2 * 60 * 1000);
    const endDate = new Date(now.getTime() + 90 * 60 * 1000);
    await teacherPage.getByTestId("contest-start-at-input").fill(formatLocalDateTimeInput(startDate));
    await teacherPage.getByTestId("contest-end-at-input").fill(formatLocalDateTimeInput(endDate));

    await teacherPage.getByTestId(`contest-target-class-${CLASS_ID}`).check();
    await teacherPage.getByTestId(`contest-add-problem-${PRIV_PROB_CODE}`).click();
    await teacherPage.getByTestId("contest-create-submit-btn").click();

    await expect(teacherPage).toHaveURL(/\/teach\/contests\/\d+$/, { timeout: 15000 });
    await expect(teacherPage.getByTestId("teach-contest-detail-view")).toBeVisible();
    const contestId = teacherPage.url().split("/").pop()!;

    await teacherPage.getByTestId("contest-publish-btn").click();
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Running", {
      timeout: 15000,
    });

    // Student logs in and verifies nav links
    await loginViaUi(studentPage, STUDENT_USERNAME, DEFAULT_PASSWORD);
    await expect(studentPage).toHaveURL(/\/dashboard$/);
    const studentNav = studentPage.getByRole("navigation", { name: "主导航" });
    for (const href of ["/assignments", "/contests", "/templates", "/discussions"]) {
      await expect(studentNav.locator(`a[href="${href}"]`)).toBeVisible();
    }

    // Private problem MUST remain 404 on /api/v1/problems/*
    const bankProbeBefore = await studentPage.request.get(`/api/v1/problems/${PRIV_PROB_CODE}`);
    expect(bankProbeBefore.status()).toBe(404);

    // Student opens Contests via nav -> enters contest -> unlocks Private problem A
    await studentNav.locator('a[href="/contests"]').click();
    await expect(studentPage).toHaveURL(/\/contests$/);
    await expect(studentPage.getByRole("heading", { name: "比赛" })).toBeVisible();
    const contestCard = studentPage.getByTestId(`student-contest-card-${contestId}`);
    await expect(contestCard).toBeVisible({ timeout: 15000 });
    await expect(contestCard).toContainText("进行中");
    await expect(contestCard).toContainText("ICPC");
    await studentPage.getByTestId(`student-open-contest-${contestId}`).click();
    await expect(studentPage).toHaveURL(new RegExp(`/contests/${contestId}$`));
    await expect(studentPage.getByTestId("student-contest-status-badge")).toHaveText("进行中");
    await expect(studentPage.getByTestId("open-contest-problem-A")).toBeVisible({ timeout: 15000 });
    await expect(studentPage.getByTestId("open-contest-problem-A")).toContainText("去解题");
    await studentPage.getByTestId("open-contest-problem-A").click();

    await expect(studentPage).toHaveURL(new RegExp(`/contests/${contestId}/problems/A$`));
    await expect(studentPage.getByTestId("problem-statement-panel")).toContainText(PRIV_PROB_TITLE, {
      timeout: 15000,
    });
    await expect(studentPage.getByTestId("contest-submit-btn")).toContainText("提交代码");

    // Submit C++ AC solution via Monaco editor -> real Judge Engine verdict AC
    await setMonacoSource(studentPage, AC_CPP_SOURCE);
    await studentPage.getByTestId("contest-submit-btn").click();
    await expect(studentPage.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    // Private problem STILL 404 on /api/v1/problems/*
    const bankProbeAfter = await studentPage.request.get(`/api/v1/problems/${PRIV_PROB_CODE}`);
    expect(bankProbeAfter.status()).toBe(404);

    // Teacher sees pinned Test Bundle and live AC submission on contest console
    await teacherPage.reload();
    await expect(teacherPage.getByTestId("pinned-bundle-A")).toBeVisible({ timeout: 15000 });
    await expect(teacherPage.getByTestId("teach-contest-submissions-panel")).toContainText("AC", {
      timeout: 15000,
    });
  } finally {
    await studentCtx.close();
    await teacherCtx.close();
  }
});
