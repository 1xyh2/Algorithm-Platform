import { expect, test, type Page } from "@playwright/test";

const TEACHER_USERNAME = process.env.E2E_SR_TEACHER_USERNAME || "e2e_sr_teacher";
const STU1_USERNAME = process.env.E2E_SR_STU1_USERNAME || "e2e_sr_stu1";
const STU2_USERNAME = process.env.E2E_SR_STU2_USERNAME || "e2e_sr_stu2";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const FREEZE_CONTEST_ID = process.env.E2E_SR_FREEZE_CONTEST_ID || "";
const FINALIZE_CONTEST_ID = process.env.E2E_SR_FINALIZE_CONTEST_ID || "";
const STU1_ID = process.env.E2E_SR_STU1_ID || "";
const STU2_ID = process.env.E2E_SR_STU2_ID || "";
const PRIV_PROB_CODE = process.env.E2E_SR_PRIV_PROB_CODE || "";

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

test("Live standings 5s ETag polling, Scoreboard Freeze ? vs teacher live view, finalization reveal, and post-contest Upsolving", async ({
  browser,
}) => {
  test.setTimeout(120_000);
  expect(FREEZE_CONTEST_ID).toBeTruthy();
  expect(FINALIZE_CONTEST_ID).toBeTruthy();
  expect(STU1_ID).toBeTruthy();
  expect(STU2_ID).toBeTruthy();
  expect(PRIV_PROB_CODE).toBeTruthy();

  const teacherCtx = await browser.newContext();
  const teacherPage = await teacherCtx.newPage();

  const stu1Ctx = await browser.newContext();
  const stu1Page = await stu1Ctx.newPage();

  const stu2Ctx = await browser.newContext();
  const stu2Page = await stu2Ctx.newPage();

  try {
    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/);

    await loginViaUi(stu1Page, STU1_USERNAME, DEFAULT_PASSWORD);
    await expect(stu1Page).toHaveURL(/\/dashboard$/);

    await loginViaUi(stu2Page, STU2_USERNAME, DEFAULT_PASSWORD);
    await expect(stu2Page).toHaveURL(/\/dashboard$/);

    await stu2Page.goto(`/contests/${FREEZE_CONTEST_ID}/problems/A`);
    await setMonacoSource(stu2Page, AC_CPP_SOURCE);
    await stu2Page.getByTestId("contest-submit-btn").click();
    await expect(stu2Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    const standingsStatuses: number[] = [];
    stu1Page.on("response", (resp) => {
      if (resp.url().includes(`/api/v1/contests/${FREEZE_CONTEST_ID}/standings`)) {
        standingsStatuses.push(resp.status());
      }
    });

    await stu1Page.goto(`/contests/${FREEZE_CONTEST_ID}/standings`);
    await expect(stu1Page.getByTestId("standings-freeze-banner")).toBeVisible({ timeout: 15000 });
    await expect(stu1Page.getByTestId("standings-view-scope")).toContainText("封榜视图");
    await expect(stu1Page.getByTestId(`standings-cell-${STU1_ID}-A`)).toContainText("+");
    await expect(stu1Page.getByTestId(`standings-cell-${STU2_ID}-A`)).toContainText("?");

    await expect
      .poll(() => standingsStatuses.includes(304), {
        timeout: 12000,
        message: "Expected 5-second ETag standings poll to return HTTP 304 Not Modified",
      })
      .toBe(true);
    await expect(stu1Page.getByTestId("standings-poll-indicator")).toContainText("304 已同步");

    await teacherPage.goto(`/contests/${FREEZE_CONTEST_ID}/standings`);
    await expect(teacherPage.getByTestId("standings-view-scope")).toContainText("实时视图", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId(`standings-cell-${STU2_ID}-A`)).toContainText("+");

    await teacherPage.getByTestId("standings-view-frozen-btn").click();
    await expect(teacherPage.getByTestId("standings-view-scope")).toContainText("封榜视图");
    await expect(teacherPage.getByTestId(`standings-cell-${STU2_ID}-A`)).toContainText("?");

    await teacherPage.getByTestId("standings-unfreeze-btn").click();
    await expect(teacherPage.getByTestId("standings-view-scope")).toContainText("实时视图", {
      timeout: 15000,
    });

    await expect(stu1Page.getByTestId("standings-view-scope")).toContainText("实时视图", {
      timeout: 12000,
    });
    await expect(stu1Page.getByTestId(`standings-cell-${STU2_ID}-A`)).toContainText("+");

    await teacherPage.goto(`/teach/contests/${FINALIZE_CONTEST_ID}`);
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Finalized", {
      timeout: 20000,
    });

    await teacherPage.getByTestId("contest-upsolving-toggle-btn").click();
    await expect(teacherPage.getByTestId("contest-upsolving-toggle-btn")).toContainText(
      "Upsolving: ON",
      { timeout: 15000 },
    );

    await stu2Page.goto(`/contests/${FINALIZE_CONTEST_ID}/standings`);
    await expect(stu2Page.getByTestId("standings-status-badge")).toHaveText("已终榜", {
      timeout: 15000,
    });
    await expect(stu2Page.getByTestId(`standings-total-${STU1_ID}`)).toHaveText("100");
    await expect(stu2Page.getByTestId(`standings-rank-${STU1_ID}`)).toHaveText("1");
    await expect(stu2Page.getByTestId(`standings-rank-${STU2_ID}`)).toHaveText("—");

    const privProbe = await stu2Page.request.get(`/api/v1/problems/${PRIV_PROB_CODE}`);
    expect(privProbe.status()).toBe(404);

    await stu2Page.goto(`/contests/${FINALIZE_CONTEST_ID}`);
    await expect(stu2Page.getByTestId("contest-upsolving-badge")).toHaveText("赛后补题", {
      timeout: 15000,
    });
    await stu2Page.getByTestId("open-contest-problem-A").click();
    await expect(stu2Page).toHaveURL(new RegExp(`/contests/${FINALIZE_CONTEST_ID}/problems/A$`));
    await expect(stu2Page.getByTestId("contest-upsolving-banner")).toBeVisible({ timeout: 15000 });
    await expect(stu2Page.getByTestId("contest-submit-btn")).toHaveAttribute(
      "data-upsolving",
      "true",
    );
    await expect(stu2Page.getByTestId("contest-submit-btn")).toContainText("补题提交");

    await setMonacoSource(stu2Page, AC_CPP_SOURCE);
    await stu2Page.getByTestId("contest-submit-btn").click();
    await expect(stu2Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    await stu2Page.goto(`/contests/${FINALIZE_CONTEST_ID}/standings`);
    await expect(stu2Page.getByTestId(`standings-rank-${STU2_ID}`)).toHaveText("—", {
      timeout: 15000,
    });
    await expect(stu2Page.getByTestId("standings-participant-count")).toContainText(
      "有效参赛：1 人",
    );
  } finally {
    await stu2Ctx.close();
    await stu1Ctx.close();
    await teacherCtx.close();
  }
});
