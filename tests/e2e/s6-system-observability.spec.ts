import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_ops_student";
const STUDENT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";
const WEBHOOK_SECRET_CANARY =
  process.env.WEBHOOK_SECRET_CANARY || "CANARY_WEBHOOK_SECRET_TOKEN_778899";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

test("Super Admin opens /admin/system, views live health cards, backup status, alerts, and sends test webhook", async ({
  browser,
}) => {
  const adminCtx = await browser.newContext();
  const page = await adminCtx.newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  try {
    await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(page).toHaveURL(/\/admin$/);

    for (const hiddenHref of [
      "/assignments",
      "/contests",
      "/templates",
      "/discussions",
      "/teach/board",
      "/admin/governance",
    ]) {
      await expect(page.locator(`a[href="${hiddenHref}"]`)).toHaveCount(0);
    }

    const systemLink = page.locator('a[href="/admin/system"]').first();
    await expect(systemLink).toBeVisible();
    await systemLink.click();
    await expect(page).toHaveURL(/\/admin\/system$/);

    await expect(page.getByTestId("admin-system-health-view")).toBeVisible();
    await expect(page.getByTestId("system-overall-status")).toBeVisible({ timeout: 15000 });

    for (const cardId of [
      "health-card-mysql",
      "health-card-redis-cache",
      "health-card-redis-mq",
      "health-card-judge-engine",
      "health-card-api-worker",
      "health-card-disk",
      "health-card-backup",
    ]) {
      await expect(page.getByTestId(cardId)).toBeVisible({ timeout: 15000 });
    }

    await expect(page.getByTestId("health-card-judge-engine")).toContainText("READY");
    await expect(page.getByTestId("health-card-judge-engine")).toContainText("cpp20");
    await expect(page.getByTestId("health-card-judge-engine")).toContainText("python3");
    await expect(page.getByTestId("disk-usage-bar")).toBeVisible();
    await expect(page.getByTestId("backup-status-badge")).toBeVisible();

    const alertsTable = page.getByTestId("system-alerts-table");
    await expect(alertsTable).toBeVisible();
    await expect(page.getByTestId("alert-row-redis_cache_evictions")).toBeVisible();
    await expect(page.getByTestId("alert-row-judge_dlq_growth")).toBeVisible();
    await expect(page.getByTestId("alert-row-backup_stale")).toBeVisible();
    await expect(page.getByTestId("alert-row-ws_4408_slow_consumer")).toBeVisible();

    await page.getByTestId("system-test-webhook-btn").click();
    const feedback = page.getByTestId("system-webhook-feedback");
    await expect(feedback).toBeVisible({ timeout: 15000 });
    await expect(feedback).toContainText(/Test webhook delivered/i);
    await expect(feedback).not.toContainText(WEBHOOK_SECRET_CANARY);

    await page.getByTestId("system-health-refresh-btn").click();
    await expect(page.getByTestId("health-card-mysql")).toBeVisible();
    expect(pageErrors).toEqual([]);
  } finally {
    await adminCtx.close();
  }
});

test("Non-Super-Admin cannot access /admin/system", async ({ browser }) => {
  const studentCtx = await browser.newContext();
  const page = await studentCtx.newPage();

  try {
    await loginViaUi(page, STUDENT_USERNAME, STUDENT_PASSWORD);
    await expect(page).toHaveURL(/\/dashboard$/);
    await page.goto("/admin/system");
    await expect(page).toHaveURL(/\/403(\?|$)/);
  } finally {
    await studentCtx.close();
  }
});
