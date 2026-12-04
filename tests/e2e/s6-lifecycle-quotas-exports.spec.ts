import fs from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const ORG_ADMIN_A_USERNAME = process.env.E2E_ORG_ADMIN_USERNAME || "e2e_org_admin_a";
const STUDENT_B_USERNAME = process.env.E2E_STUDENT_B_USERNAME || "e2e_student_b";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

test("Super Admin cross-org write appears in Org Admin /org/settings audit log, quotas display, and 24h ZIP export downloads cleanly", async ({
  browser,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  const className = `S6 Audit Class ${suffix}`;

  const adminCtx = await browser.newContext({ acceptDownloads: true });
  const adminPage = await adminCtx.newPage();

  try {
    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);

    await adminPage.locator('a[href="/admin/orgs"]').first().click();
    await expect(adminPage).toHaveURL(/\/admin\/orgs$/);

    const alphaRow = adminPage.getByTestId("admin-org-row-xinghuo-oi");
    await expect(alphaRow).toBeVisible();
    await alphaRow.getByRole("button", { name: "Enter Context" }).click();
    await expect(alphaRow.getByRole("button", { name: "Exit Context" })).toBeVisible({
      timeout: 15000,
    });

    await adminPage.goto("/org/classes");
    await expect(adminPage.locator("#create-class-name")).toBeVisible({ timeout: 15000 });
    await adminPage.locator("#create-class-name").fill(className);
    await adminPage.getByRole("button", { name: "Create Class" }).click();
    await expect(adminPage.getByText(className).first()).toBeVisible({ timeout: 15000 });

    await adminPage.goto("/admin/orgs");
    const alphaRowAgain = adminPage.getByTestId("admin-org-row-xinghuo-oi");
    await alphaRowAgain.getByRole("button", { name: "Exit Context" }).click();
    await expect(alphaRowAgain.getByRole("button", { name: "Enter Context" })).toBeVisible({
      timeout: 15000,
    });

    await adminPage.locator('a[href="/admin/audit"]').first().click();
    await expect(adminPage).toHaveURL(/\/admin\/audit$/);
    await expect(adminPage.getByTestId("admin-audit-logs-view")).toBeVisible();

    await adminPage.locator("#admin-audit-action").fill("super_admin.org_write");
    await adminPage.getByTestId("admin-audit-filter-submit").click();
    await expect(adminPage.getByTestId("admin-audit-table")).toContainText("super_admin.org_write", {
      timeout: 15000,
    });

    const csvDownloadPromise = adminPage.waitForEvent("download");
    await adminPage.getByTestId("admin-audit-export-csv").click();
    const csvDownload = await csvDownloadPromise;
    const csvPath = await csvDownload.path();
    expect(csvPath).toBeTruthy();
    const csvText = fs.readFileSync(csvPath!, "utf8");
    expect(csvText).toContain("actor_role");
    expect(csvText).toContain("super_admin.org_write");
  } finally {
    await adminCtx.close();
  }

  const orgCtx = await browser.newContext({ acceptDownloads: true });
  const orgPage = await orgCtx.newPage();

  try {
    await loginViaUi(orgPage, ORG_ADMIN_A_USERNAME, DEFAULT_PASSWORD);
    await expect(orgPage).toHaveURL(/\/org$/);

    for (const hiddenHref of ["/assignments", "/contests", "/templates", "/discussions"]) {
      await expect(orgPage.locator(`a[href="${hiddenHref}"]`)).toHaveCount(0);
    }

    await orgPage.locator('a[href="/org/settings"]').first().click();
    await expect(orgPage).toHaveURL(/\/org\/settings$/);
    await expect(orgPage.getByTestId("org-settings-view")).toBeVisible();

    for (const key of ["students", "teachers", "classes", "storage", "judge", "low"]) {
      await expect(orgPage.getByTestId(`org-quota-${key}`)).toBeVisible();
    }

    const auditTable = orgPage.getByTestId("org-audit-logs-table");
    await expect(auditTable).toBeVisible({ timeout: 15000 });
    await expect(auditTable).toContainText("super_admin.org_write");
    await expect(auditTable).toContainText("super_admin");
    await expect(auditTable.getByRole("button", { name: /delete|edit/i })).toHaveCount(0);

    await orgPage.getByTestId("org-export-create-btn").click();
    const downloadBtn = orgPage.locator('[data-testid^="org-export-download-"]').first();
    await expect(downloadBtn).toBeVisible({ timeout: 30000 });

    const zipDownloadPromise = orgPage.waitForEvent("download");
    await downloadBtn.click();
    const zipDownload = await zipDownloadPromise;
    const zipPath = await zipDownload.path();
    expect(zipPath).toBeTruthy();
    const zipBytes = fs.readFileSync(zipPath!);
    expect(zipBytes.length).toBeGreaterThan(100);
    expect(zipBytes.subarray(0, 4).equals(Buffer.from([0x50, 0x4b, 0x03, 0x04]))).toBe(true);
    expect(zipBytes.includes(Buffer.from("password_hash"))).toBe(false);
  } finally {
    await orgCtx.close();
  }
});

test("Super Admin edits quotas, suspends org kicking live student to /login, archives with toggle visibility, and exports archived org", async ({
  browser,
}) => {
  const adminCtx = await browser.newContext({ acceptDownloads: true });
  const studentCtx = await browser.newContext();
  const adminPage = await adminCtx.newPage();
  const studentPage = await studentCtx.newPage();

  try {
    await loginViaUi(studentPage, STUDENT_B_USERNAME, DEFAULT_PASSWORD);
    await expect(studentPage).toHaveURL(/\/dashboard$/);

    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);
    await adminPage.locator('a[href="/admin/orgs"]').first().click();
    await expect(adminPage).toHaveURL(/\/admin\/orgs$/);

    const betaRow = adminPage.getByTestId("admin-org-row-haidian-algo");
    await expect(betaRow).toBeVisible();

    await adminPage.getByTestId("org-quotas-btn-haidian-algo").click();
    await expect(adminPage.getByTestId("admin-org-quotas-modal")).toBeVisible();
    await adminPage.locator("#quota-max-students").fill("123");
    await adminPage.getByTestId("admin-org-quotas-save-btn").click();
    await expect(adminPage.getByTestId("admin-org-quotas-modal")).toHaveCount(0, {
      timeout: 15000,
    });

    await adminPage.getByTestId("org-status-btn-haidian-algo-suspended").click();
    await expect(adminPage.getByTestId("admin-org-status-haidian-algo")).toHaveText("suspended", {
      timeout: 15000,
    });

    await studentPage.reload();
    await expect(studentPage).toHaveURL(/\/login/, { timeout: 15000 });

    await studentPage.getByLabel("Username").fill(STUDENT_B_USERNAME);
    await studentPage.getByLabel("Password").fill(DEFAULT_PASSWORD);
    await studentPage.getByRole("button", { name: "Sign In" }).click();
    await expect(studentPage.locator('.alert-danger[role="alert"]')).toContainText(
      /not active|inactive|suspended/i,
      {
        timeout: 10000,
      },
    );

    await adminPage.getByTestId("org-status-btn-haidian-algo-archived").click();
    await expect(adminPage.getByTestId("admin-org-row-haidian-algo")).toHaveCount(0, {
      timeout: 15000,
    });

    await adminPage.getByTestId("admin-orgs-include-archived").check();
    await expect(adminPage.getByTestId("admin-org-row-haidian-algo")).toBeVisible({
      timeout: 15000,
    });
    await expect(adminPage.getByTestId("admin-org-status-haidian-algo")).toHaveText("archived");

    await adminPage.getByTestId("org-exports-btn-haidian-algo").click();
    await expect(adminPage.getByTestId("admin-org-exports-modal")).toBeVisible();
    await adminPage.getByTestId("admin-org-export-create-btn").click();
    const adminDlBtn = adminPage.locator('[data-testid^="admin-org-export-download-"]').first();
    await expect(adminDlBtn).toBeVisible({ timeout: 30000 });

    const archivedZipPromise = adminPage.waitForEvent("download");
    await adminDlBtn.click();
    const archivedZip = await archivedZipPromise;
    const archivedZipPath = await archivedZip.path();
    expect(archivedZipPath).toBeTruthy();
    const archivedZipBytes = fs.readFileSync(archivedZipPath!);
    expect(archivedZipBytes.subarray(0, 4).equals(Buffer.from([0x50, 0x4b, 0x03, 0x04]))).toBe(
      true,
    );
    await adminPage.getByTestId("admin-org-exports-modal").getByRole("button", { name: "Close" }).click();

    await adminPage.getByTestId("org-status-btn-haidian-algo-active").click();
    await expect(adminPage.getByTestId("admin-org-status-haidian-algo")).toHaveText("active", {
      timeout: 15000,
    });
  } finally {
    await studentCtx.close();
    await adminCtx.close();
  }
});
