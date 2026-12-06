import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const TEACHER_A_USERNAME = process.env.E2E_TEACHER_A_USERNAME || "e2e_gov_teacher_a";
const STUDENT_1_USERNAME = process.env.E2E_STUDENT_1_USERNAME || "e2e_gov_student_1";
const STUDENT_2_USERNAME = process.env.E2E_STUDENT_2_USERNAME || "e2e_gov_student_2";
const STUDENT_3_USERNAME = process.env.E2E_STUDENT_3_USERNAME || "e2e_gov_student_3";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const PROMO_PROBLEM_CODE = process.env.E2E_GOV_PROMO_CODE || "";
const AI_PROBLEM_CODE = process.env.E2E_GOV_AI_CODE || "";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

test("Promotion request -> Super Admin approve -> Teacher edit proposal -> Super Admin apply -> 3-student auto-downgrade", async ({
  browser,
}) => {
  expect(PROMO_PROBLEM_CODE).toBeTruthy();
  expect(AI_PROBLEM_CODE).toBeTruthy();

  const updatedTitle = `E2E Stewarded Title ${Date.now().toString(36).slice(-5)}`;

  const teacherCtx = await browser.newContext();
  const teacherPage = await teacherCtx.newPage();

  const adminCtx = await browser.newContext();
  const adminPage = await adminCtx.newPage();

  try {
    await loginViaUi(teacherPage, TEACHER_A_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/);

    for (const href of [
      "/teach/classes",
      "/teach/problems",
      "/teach/attendance",
      "/teach/board",
      "/teach/assignments",
    ]) {
      await expect(teacherPage.locator(`nav a[href="${href}"]`)).toBeVisible();
    }

    await teacherPage.goto("/teach/problems");
    await expect(teacherPage.getByTestId(`managed-problem-row-${PROMO_PROBLEM_CODE}`)).toBeVisible({
      timeout: 15000,
    });
    await teacherPage.getByTestId(`request-promotion-${PROMO_PROBLEM_CODE}`).click();
    await expect(teacherPage.getByTestId("promotion-request-modal")).toBeVisible();
    await teacherPage.getByTestId("promotion-request-note-input").fill("Ready for Platform Public");
    await teacherPage.getByTestId("promotion-request-submit-btn").click();
    await expect(teacherPage.getByTestId("promotion-request-modal")).toHaveCount(0, {
      timeout: 15000,
    });

    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);
    await adminPage.locator('a[href="/admin/governance"]').first().click();
    await expect(adminPage).toHaveURL(/\/admin\/governance$/);
    await expect(adminPage.getByTestId("admin-governance-view")).toBeVisible();

    const promoRow = adminPage
      .locator('[data-testid^="admin-promotion-row-"]')
      .filter({ hasText: PROMO_PROBLEM_CODE })
      .first();
    await expect(promoRow).toBeVisible({ timeout: 15000 });
    await promoRow.locator('[data-testid^="approve-promotion-"]').click();
    await expect(adminPage.getByTestId("governance-feedback")).toContainText(PROMO_PROBLEM_CODE, {
      timeout: 15000,
    });

    await teacherPage.reload();
    const promotedSection = teacherPage.getByTestId("teach-promoted-problems-section");
    await expect(promotedSection).toContainText(PROMO_PROBLEM_CODE, { timeout: 15000 });
    await teacherPage.getByTestId(`teach-propose-edit-${PROMO_PROBLEM_CODE}`).click();
    await expect(teacherPage.getByTestId("edit-proposal-modal")).toBeVisible();
    await teacherPage.getByTestId("edit-proposal-summary-input").fill("Fix promoted title via E2E");
    await teacherPage.getByTestId("edit-proposal-title-input").fill(updatedTitle);
    await teacherPage.getByTestId("edit-proposal-submit-btn").click();
    await expect(teacherPage.getByTestId("edit-proposal-modal")).toHaveCount(0, { timeout: 15000 });

    await adminPage.getByTestId("gov-tab-proposals").click();
    const propCard = adminPage
      .locator('[data-testid^="admin-proposal-card-"]')
      .filter({ hasText: PROMO_PROBLEM_CODE })
      .first();
    await expect(propCard).toBeVisible({ timeout: 15000 });
    await propCard.locator('[data-testid^="apply-proposal-"]').click();
    await expect(adminPage.getByTestId("governance-feedback")).toContainText(PROMO_PROBLEM_CODE, {
      timeout: 15000,
    });

    await teacherPage.goto(`/problems/${PROMO_PROBLEM_CODE}`);
    await expect(teacherPage.getByTestId("problem-detail-title")).toHaveText(updatedTitle, {
      timeout: 15000,
    });
  } finally {
    await teacherCtx.close();
  }

  for (const [idx, studentUsername] of [
    STUDENT_1_USERNAME,
    STUDENT_2_USERNAME,
    STUDENT_3_USERNAME,
  ].entries()) {
    const stuCtx = await browser.newContext();
    const stuPage = await stuCtx.newPage();
    try {
      await loginViaUi(stuPage, studentUsername, DEFAULT_PASSWORD);
      await expect(stuPage).toHaveURL(/\/dashboard$/);
      await stuPage.goto(`/problems/${AI_PROBLEM_CODE}`);
      await expect(stuPage.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
      await stuPage.getByTestId("report-data-issue-btn").click();
      await expect(stuPage.getByTestId("data-issue-report-modal")).toBeVisible();
      await expect(stuPage.getByTestId("data-issue-submission-select")).toBeVisible({
        timeout: 15000,
      });
      await stuPage
        .getByTestId("data-issue-description-input")
        .fill(`E2E student #${idx + 1} reporting faulty unverified AI test data`);
      await stuPage.getByTestId("data-issue-submit-btn").click();
      await expect(stuPage.getByTestId("data-issue-report-modal")).toHaveCount(0, {
        timeout: 15000,
      });

      if (idx < 2) {
        await expect(stuPage.getByTestId("problem-governance-banner")).toContainText(
          "Maintainers have been notified",
          { timeout: 15000 },
        );
      } else {
        await expect(stuPage.getByTestId("problem-not-found-card")).toBeVisible({
          timeout: 15000,
        });
      }
    } finally {
      await stuCtx.close();
    }
  }

  try {
    await adminPage.goto("/admin/governance");
    await adminPage.getByTestId("gov-tab-reports").click();
    await adminPage.getByTestId("admin-reports-status-filter").selectOption("downgraded");
    await expect(adminPage.getByTestId("admin-reports-queue")).toContainText(AI_PROBLEM_CODE, {
      timeout: 15000,
    });
    await expect(adminPage.getByTestId("admin-reports-queue")).toContainText("草稿", {
      timeout: 15000,
    });
  } finally {
    await adminCtx.close();
  }
});
