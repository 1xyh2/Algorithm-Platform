import { readFile } from "node:fs/promises";

import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";

const FORBIDDEN_UNSHIPPED_PREFIXES = [
  "/assignments",
  "/contests",
  "/templates",
  "/discussions",
  "/teach/board",
  "/teach/assignments",
  "/org/settings",
  "/admin/governance",
  "/admin/system",
];

async function assertNoUnshippedChrome(page: Page): Promise<void> {
  const hrefs = await page.locator("a[href]").evaluateAll((els) =>
    els.map((el) => el.getAttribute("href") || ""),
  );
  for (const href of hrefs) {
    for (const forbidden of FORBIDDEN_UNSHIPPED_PREFIXES) {
      expect(href.startsWith(forbidden), `unexpected unshipped nav link: ${href}`).toBe(false);
    }
  }
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toMatch(/coming soon/i);
  expect(bodyText).not.toMatch(/phase 1a shell route/i);
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

test("Super Admin creates Org -> Org Admin changes password -> creates Class -> bulk CSV import -> imported student logs in", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const suffix = Date.now().toString(36).slice(-6);
  const orgName = `Zhejiang OI ${suffix}`;
  const orgSlug = `zj-oi-${suffix}`;
  const orgAdminUsername = `zj_admin_${suffix}`;
  const orgAdminNewPassword = `ZjAdminNew#${suffix}9`;
  const className = `NOIP 2026 Class ${suffix}`;
  const student1Username = `zj_stu1_${suffix}`;
  const student2Username = `zj_stu2_${suffix}`;
  const student1NewPassword = `ZjStuNew#${suffix}9`;

  await page.goto("/login");
  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto("/admin/orgs");
  await expect(page.getByRole("heading", { name: /Platform Admin · Organizations/i })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.getByLabel("Organization Name").fill(orgName);
  await page.getByLabel("Organization Slug").fill(orgSlug);
  await page.getByLabel("IANA Timezone").fill("Asia/Shanghai");
  await page.getByLabel("Initial Org Admin Username").fill(orgAdminUsername);
  await page.getByLabel("Initial Org Admin Display Name").fill("Coach Chen");
  await page.getByTestId("create-organization-submit").click();

  const orgReceipt = page.getByTestId("credential-receipt-panel");
  await expect(orgReceipt).toBeVisible();
  const orgAdminTempPassword = (
    await page.getByTestId(`receipt-password-${orgAdminUsername}`).innerText()
  ).trim();
  expect(orgAdminTempPassword.length).toBeGreaterThanOrEqual(8);

  const [orgCsvDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByTestId("receipt-download-btn").click(),
  ]);
  const orgCsvPath = await orgCsvDownload.path();
  expect(orgCsvPath).toBeTruthy();
  const orgCsvText = await readFile(orgCsvPath!, "utf-8");
  expect(orgCsvText).toContain(orgAdminUsername);
  expect(orgCsvText).toContain(orgAdminTempPassword);

  await expect(page.getByTestId(`admin-org-row-${orgSlug}`)).toBeVisible();

  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, orgAdminUsername, orgAdminTempPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await page.getByLabel("Current password").fill(orgAdminTempPassword);
  await page.getByLabel("New password", { exact: true }).fill(orgAdminNewPassword);
  await page.getByLabel("Confirm new password").fill(orgAdminNewPassword);
  await page.getByRole("button", { name: "Update Password" }).click();
  await expect(page).toHaveURL(/\/org$/);

  await page.goto("/org/teachers");
  await expect(page.getByRole("heading", { name: /Organization Admin · Teachers/i })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.goto("/org/students");
  await expect(page.getByRole("heading", { name: /Organization Admin · Students/i })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.goto("/org/classes");
  await expect(page.getByRole("heading", { name: /Organization Admin · Classes/i })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.getByLabel("Class Name", { exact: true }).fill(className);
  await page.getByTestId("create-class-submit").click();
  await expect(page.getByRole("heading", { name: className })).toBeVisible();

  await page.goto("/teach/classes");
  await expect(page.getByRole("heading", { name: /Teaching · Classes/i })).toBeVisible();
  await expect(page.getByRole("main").getByText(orgName).first()).toBeVisible();
  await assertNoUnshippedChrome(page);

  const csvContent = [
    "username,display_name,initial_password",
    `${student1Username},Alice Lin,`,
    `${student2Username},Bob Wu,StudentTwo#2026`,
    "bad username,Invalid Row,",
  ].join("\n");

  await page.getByTestId("bulk-import-file-input").setInputFiles({
    name: "class-roster.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csvContent, "utf-8"),
  });
  await page.getByTestId("bulk-import-submit").click();

  const summary = page.getByTestId("bulk-import-summary");
  await expect(summary).toBeVisible();
  await expect(summary).toContainText("Created: 2");
  await expect(summary).toContainText("Failed: 1");

  const bulkReceipt = page.getByTestId("credential-receipt-panel");
  await expect(bulkReceipt).toBeVisible();
  const student1TempPassword = (
    await page.getByTestId(`receipt-password-${student1Username}`).innerText()
  ).trim();
  expect(student1TempPassword.length).toBeGreaterThanOrEqual(8);

  const [bulkDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByTestId("receipt-download-btn").click(),
  ]);
  const bulkCsvPath = await bulkDownload.path();
  expect(bulkCsvPath).toBeTruthy();
  const bulkCsvText = await readFile(bulkCsvPath!, "utf-8");
  expect(bulkCsvText).toContain(student1Username);
  expect(bulkCsvText).toContain(student1TempPassword);
  expect(bulkCsvText).toContain(student2Username);

  await expect(page.getByTestId(`teach-roster-row-${student1Username}`)).toBeVisible();
  await expect(page.getByTestId(`teach-roster-row-${student2Username}`)).toBeVisible();

  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, student1Username, student1TempPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await page.getByLabel("Current password").fill(student1TempPassword);
  await page.getByLabel("New password", { exact: true }).fill(student1NewPassword);
  await page.getByLabel("Confirm new password").fill(student1NewPassword);
  await page.getByRole("button", { name: "Update Password" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByTestId("user-role-badge")).toContainText("Alice Lin");
});
