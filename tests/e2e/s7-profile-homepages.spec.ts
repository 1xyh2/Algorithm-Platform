import { expect, test, type Page } from "@playwright/test";

const ORG_ADMIN_USERNAME = process.env.E2E_S7_ORG_ADMIN_USERNAME || "e2e_s7_org_admin";
const TEACHER_USERNAME = process.env.E2E_S7_TEACHER_USERNAME || "e2e_s7_teacher";
const STUDENT_USERNAME = process.env.E2E_S7_STUDENT_USERNAME || "e2e_s7_student";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const NORMAL_CONTEST_ID = process.env.E2E_S7_NORMAL_CONTEST_ID || "";
const EXAM_CONTEST_ID = process.env.E2E_S7_EXAM_CONTEST_ID || "";
const LIVE_EXAM_ID = process.env.E2E_S7_LIVE_EXAM_ID || "";
const ASSIGNMENT_ID = process.env.E2E_S7_ASSIGNMENT_ID || "";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

test("Student vs teacher /profile/[username] Exam Mode desensitization and Phase 2 widgets on /dashboard, /teach, and /org", async ({
  browser,
}) => {
  test.setTimeout(120_000);
  expect(NORMAL_CONTEST_ID).toBeTruthy();
  expect(EXAM_CONTEST_ID).toBeTruthy();
  expect(LIVE_EXAM_ID).toBeTruthy();
  expect(ASSIGNMENT_ID).toBeTruthy();

  const studentCtx = await browser.newContext();
  const studentPage = await studentCtx.newPage();

  const teacherCtx = await browser.newContext();
  const teacherPage = await teacherCtx.newPage();

  const orgAdminCtx = await browser.newContext();
  const orgAdminPage = await orgAdminCtx.newPage();

  try {
    await loginViaUi(studentPage, STUDENT_USERNAME, DEFAULT_PASSWORD);
    await expect(studentPage).toHaveURL(/\/dashboard$/, { timeout: 15000 });

    await expect(studentPage.getByTestId("dashboard-upcoming-assignments")).toBeVisible({
      timeout: 15000,
    });
    await expect(
      studentPage.getByTestId(`dashboard-assignment-item-${ASSIGNMENT_ID}`),
    ).toBeVisible();

    await expect(studentPage.getByTestId("dashboard-upcoming-contests")).toBeVisible();
    await expect(
      studentPage.getByTestId(`dashboard-contest-item-${LIVE_EXAM_ID}`),
    ).toBeVisible();
    await expect(
      studentPage.getByTestId(`dashboard-contest-exam-badge-${LIVE_EXAM_ID}`),
    ).toBeVisible();
    await expect(
      studentPage.getByTestId(`dashboard-contest-enter-${LIVE_EXAM_ID}`),
    ).toBeVisible();

    await studentPage.goto(`/profile/${encodeURIComponent(STUDENT_USERNAME)}`);
    await expect(studentPage.getByTestId("profile-contest-history-section")).toBeVisible({
      timeout: 15000,
    });
    await expect(studentPage.getByTestId("profile-contest-history-table")).toBeVisible();

    await expect(
      studentPage.getByTestId(`profile-contest-rank-${NORMAL_CONTEST_ID}`),
    ).toContainText("#1 / 2");
    await expect(
      studentPage.getByTestId(`profile-contest-percentile-${NORMAL_CONTEST_ID}`),
    ).toContainText("Top 50.0%");
    await expect(
      studentPage.getByTestId(`profile-trend-point-${NORMAL_CONTEST_ID}`),
    ).toHaveCount(1);

    await expect(
      studentPage.getByTestId(`profile-contest-rank-hidden-${EXAM_CONTEST_ID}`),
    ).toContainText("Hidden (Exam Mode)");
    await expect(
      studentPage.getByTestId(`profile-contest-rank-${EXAM_CONTEST_ID}`),
    ).toHaveCount(0);
    await expect(
      studentPage.getByTestId(`profile-trend-point-${EXAM_CONTEST_ID}`),
    ).toHaveCount(0);
    await expect(studentPage.getByTestId("profile-exam-proctor-alerts")).toHaveCount(0);

    await expect(
      studentPage.getByTestId(`profile-assignment-card-${ASSIGNMENT_ID}`),
    ).toBeVisible();

    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/, { timeout: 15000 });

    await expect(teacherPage.getByTestId("teach-quick-create-assignment")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("teach-quick-create-contest")).toBeVisible();
    await expect(teacherPage.getByTestId("teach-ongoing-assignments-card")).toBeVisible();
    await expect(
      teacherPage.getByTestId(`teach-assignment-row-${ASSIGNMENT_ID}`),
    ).toBeVisible();
    await expect(teacherPage.getByTestId("teach-active-contests-card")).toBeVisible();
    await expect(
      teacherPage.getByTestId(`teach-contest-row-${LIVE_EXAM_ID}`),
    ).toBeVisible();
    await expect(
      teacherPage.getByTestId(`attention-overdue-badge-${STUDENT_USERNAME}`),
    ).toBeVisible();

    await teacherPage.getByTestId("teach-quick-create-assignment").click();
    await expect(teacherPage.getByTestId("assignment-create-form")).toBeVisible({
      timeout: 15000,
    });
    await teacherPage.goto("/teach");
    await teacherPage.getByTestId("teach-quick-create-contest").click();
    await expect(teacherPage.getByTestId("contest-create-form")).toBeVisible({
      timeout: 15000,
    });

    await teacherPage.goto(`/profile/${encodeURIComponent(STUDENT_USERNAME)}`);
    await expect(teacherPage.getByTestId("profile-contest-history-section")).toBeVisible({
      timeout: 15000,
    });
    await expect(
      teacherPage.getByTestId(`profile-contest-rank-${EXAM_CONTEST_ID}`),
    ).toContainText("#1 / 2");
    await expect(
      teacherPage.getByTestId(`profile-contest-percentile-${EXAM_CONTEST_ID}`),
    ).toContainText("Top 50.0%");
    await expect(
      teacherPage.getByTestId(`profile-contest-rank-hidden-${EXAM_CONTEST_ID}`),
    ).toHaveCount(0);
    await expect(
      teacherPage.getByTestId(`profile-trend-point-${NORMAL_CONTEST_ID}`),
    ).toHaveCount(1);
    await expect(
      teacherPage.getByTestId(`profile-trend-point-${EXAM_CONTEST_ID}`),
    ).toHaveCount(1);
    await expect(teacherPage.getByTestId("profile-exam-proctor-alerts")).toBeVisible();
    await expect(teacherPage.getByTestId("profile-proctor-alert-row-0")).toContainText(
      "198.51.100.1 -> 198.51.100.2",
    );

    await loginViaUi(orgAdminPage, ORG_ADMIN_USERNAME, DEFAULT_PASSWORD);
    await expect(orgAdminPage).toHaveURL(/\/org$/, { timeout: 15000 });
    await expect(orgAdminPage.getByTestId("org-phase2-summary-card")).toBeVisible({
      timeout: 15000,
    });
    await expect(orgAdminPage.getByTestId("org-active-assignments-count")).toHaveText("1");
    await expect(orgAdminPage.getByTestId("org-running-contests-count")).toHaveText("1");
    await expect(orgAdminPage.getByTestId("org-finalized-contests-count")).toHaveText("2");
  } finally {
    await studentCtx.close();
    await teacherCtx.close();
    await orgAdminCtx.close();
  }
});
