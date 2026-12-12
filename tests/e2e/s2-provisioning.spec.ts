import { readFile } from "node:fs/promises";

import { expect, test, type Page } from "@playwright/test";

import {
  fillForcedChangePassword,
  loginViaUi,
  signOutViaUi,
  switchActingOrg,
} from "./auth-shell-helpers";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";

async function assertNoPlaceholderText(page: Page): Promise<void> {
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toMatch(/coming soon/i);
  expect(bodyText).not.toMatch(/phase 1a shell route/i);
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
  await expect(page.getByRole("heading", { name: "机构管理", exact: true })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.getByLabel("机构名称", { exact: true }).fill(orgName);
  await page.getByLabel("机构标识", { exact: true }).fill(orgSlug);
  await page.getByLabel("时区", { exact: true }).fill("Asia/Shanghai");
  await page.getByLabel("初始机构管理员用户名", { exact: true }).fill(orgAdminUsername);
  await page.getByLabel("初始机构管理员姓名", { exact: true }).fill("Coach Chen");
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

  await signOutViaUi(page);
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, orgAdminUsername, orgAdminTempPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await fillForcedChangePassword(page, orgAdminTempPassword, orgAdminNewPassword);
  await expect(page).toHaveURL(/\/org$/);

  await page.goto("/org/teachers");
  await expect(page.getByRole("heading", { name: "教师管理", exact: true })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.goto("/org/students");
  await expect(page.getByRole("heading", { name: "学生管理", exact: true })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.goto("/org/classes");
  await expect(page.getByRole("heading", { name: "班级管理", exact: true })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.getByLabel("班级名称", { exact: true }).fill(className);
  await page.getByTestId("create-class-submit").click();
  await expect(page.getByRole("heading", { name: className })).toBeVisible();

  await page.goto("/teach/classes");
  await expect(page.getByRole("heading", { name: /班级管理/ })).toBeVisible();
  await expect(page.getByRole("main").getByText(orgName).first()).toBeVisible();
  await assertNoPlaceholderText(page);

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
  await expect(summary).toContainText("成功 2");
  await expect(summary).toContainText("失败 1");

  const bulkReceipt = page.getByTestId("credential-receipt-panel");
  await expect(bulkReceipt).toBeVisible();
  const desktop = page.viewportSize()!;
  await page.setViewportSize({ width: 360, height: 800 });
  for (const panel of [summary, bulkReceipt]) {
    const table = panel.locator("table");
    await expect(table).toBeVisible();
    expect(await table.evaluate((element) => element.scrollWidth <= element.parentElement!.clientWidth)).toBe(true);
  }
  await page.setViewportSize(desktop);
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

  await signOutViaUi(page);
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, student1Username, student1TempPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await fillForcedChangePassword(page, student1TempPassword, student1NewPassword);
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByTestId("user-role-badge")).toContainText("Alice Lin");
});

test("Super Admin switching X-Acting-Org-Id clears selected import file, drafts, and suppresses delayed prior-org receipts", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const suffix = `sw${Date.now().toString(36).slice(-5)}`;
  const orgAName = `Switch Alpha ${suffix}`;
  const orgASlug = `switch-a-${suffix}`;
  const orgBName = `Switch Beta ${suffix}`;
  const orgBSlug = `switch-b-${suffix}`;
  const clsAName = `Alpha Roster ${suffix}`;
  const clsBName = `Beta Roster ${suffix}`;
  const delayedImportUser = `sw_imp_${suffix}`;
  const delayedStudentUser = `sw_stu_${suffix}`;
  const delayedClassName = `Delayed Alpha Class ${suffix}`;

  await page.goto("/login");
  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  const orgAResp = await page.request.post("/api/v1/admin/organizations", {
    data: {
      name: orgAName,
      slug: orgASlug,
      timezone: "Asia/Shanghai",
      initial_admin: {
        username: `sw_oa_a_${suffix}`,
        display_name: "Switch Admin A",
      },
    },
  });
  expect(orgAResp.status()).toBe(201);
  const orgAId = String((await orgAResp.json()).organization.id);

  const orgBResp = await page.request.post("/api/v1/admin/organizations", {
    data: {
      name: orgBName,
      slug: orgBSlug,
      timezone: "Asia/Shanghai",
      initial_admin: {
        username: `sw_oa_b_${suffix}`,
        display_name: "Switch Admin B",
      },
    },
  });
  expect(orgBResp.status()).toBe(201);
  const orgBId = String((await orgBResp.json()).organization.id);

  const clsAResp = await page.request.post("/api/v1/org/classes", {
    headers: { "X-Acting-Org-Id": orgAId },
    data: { name: clsAName },
  });
  expect(clsAResp.status()).toBe(201);

  const clsBResp = await page.request.post("/api/v1/org/classes", {
    headers: { "X-Acting-Org-Id": orgBId },
    data: { name: clsBName },
  });
  expect(clsBResp.status()).toBe(201);

  await page.reload();
  const orgARow = page.getByTestId(`admin-org-row-${orgASlug}`);
  await expect(orgARow).toBeVisible();
  await orgARow.getByRole("button", { name: "进入机构视角" }).click();
  const banner = page.getByTestId("acting-org-banner");
  await expect(banner).toContainText(`当前视角：${orgAName}`);

  await page.goto("/teach/classes");
  await expect(page.getByRole("heading", { name: clsAName })).toBeVisible();

  const sampleCsv = Buffer.from(
    `username,display_name\n${delayedImportUser},Delayed Imported Student\n`,
    "utf-8",
  );
  await page.getByTestId("bulk-import-file-input").setInputFiles({
    name: "alpha-roster.csv",
    mimeType: "text/csv",
    buffer: sampleCsv,
  });
  await page.locator("#teach-new-student-username").fill("draft_alpha_student");
  await expect(page.getByTestId("bulk-import-submit")).toBeEnabled();

  await switchActingOrg(page, orgBId);
  await expect(page.getByRole("heading", { name: clsBName })).toBeVisible();
  await expect(page.getByTestId("bulk-import-submit")).toBeDisabled();
  await expect(page.getByTestId("bulk-import-file-input")).toHaveValue("");
  await expect(page.locator("#teach-new-student-username")).toHaveValue("");

  await switchActingOrg(page, orgAId);
  await expect(page.getByRole("heading", { name: clsAName })).toBeVisible();

  let releaseBulk!: () => void;
  const bulkGate = new Promise<void>((resolve) => {
    releaseBulk = resolve;
  });
  let resolveBulkStarted!: () => void;
  const bulkStarted = new Promise<void>((resolve) => {
    resolveBulkStarted = resolve;
  });

  const bulkPattern = "**/api/v1/teach/classes/*/students/bulk-import";
  await page.route(bulkPattern, async (route) => {
    if (
      route.request().method() === "POST" &&
      route.request().headers()["x-acting-org-id"] === orgAId
    ) {
      resolveBulkStarted();
      await bulkGate;
    }
    await route.continue();
  });

  await page.getByTestId("bulk-import-file-input").setInputFiles({
    name: "delayed-alpha.csv",
    mimeType: "text/csv",
    buffer: sampleCsv,
  });
  const bulkRespPromise = page.waitForResponse(
    (resp) =>
      resp.url().includes("/students/bulk-import") &&
      resp.request().method() === "POST" &&
      resp.request().headers()["x-acting-org-id"] === orgAId,
  );
  await page.getByTestId("bulk-import-submit").click();
  await bulkStarted;

  await switchActingOrg(page, orgBId);
  await expect(page.getByRole("heading", { name: clsBName })).toBeVisible();

  releaseBulk();
  const bulkResp = await bulkRespPromise;
  expect(bulkResp.status()).toBe(200);
  await page.waitForTimeout(300);

  await expect(page.getByTestId("credential-receipt-panel")).toHaveCount(0);
  await expect(page.getByTestId("bulk-import-summary")).toHaveCount(0);
  await expect(page.getByRole("main")).not.toContainText(delayedImportUser);
  await expect(page.getByTestId("bulk-import-submit")).toBeDisabled();
  await expect(page.getByTestId("bulk-import-submit")).toHaveText("批量导入学生");
  await page.unroute(bulkPattern);

  await switchActingOrg(page, orgAId);
  await expect(page.getByTestId("acting-org-banner")).toContainText(`当前视角：${orgAName}`);
  await page.goto("/org/students");
  await expect(page.getByRole("main")).toContainText(orgAName);

  let releaseCreateStudent!: () => void;
  const createStudentGate = new Promise<void>((resolve) => {
    releaseCreateStudent = resolve;
  });
  let resolveCreateStudentStarted!: () => void;
  const createStudentStarted = new Promise<void>((resolve) => {
    resolveCreateStudentStarted = resolve;
  });

  const orgStudentsPattern = "**/api/v1/org/students";
  await page.route(orgStudentsPattern, async (route) => {
    if (
      route.request().method() === "POST" &&
      route.request().headers()["x-acting-org-id"] === orgAId
    ) {
      resolveCreateStudentStarted();
      await createStudentGate;
    }
    await route.continue();
  });

  await page.locator("#create-student-username").fill(delayedStudentUser);
  await page.locator("#create-student-display-name").fill("Delayed Alpha Student");
  const createStudentRespPromise = page.waitForResponse(
    (resp) =>
      resp.url().endsWith("/api/v1/org/students") &&
      resp.request().method() === "POST" &&
      resp.request().headers()["x-acting-org-id"] === orgAId,
  );
  await page.getByTestId("create-student-submit").click();
  await createStudentStarted;

  await switchActingOrg(page, orgBId);
  await expect(page.getByRole("main")).toContainText(orgBName);

  releaseCreateStudent();
  const createStudentResp = await createStudentRespPromise;
  expect(createStudentResp.status()).toBe(201);
  await page.waitForTimeout(300);

  await expect(page.getByTestId("credential-receipt-panel")).toHaveCount(0);
  await expect(page.getByRole("main")).not.toContainText(delayedStudentUser);
  await expect(page.locator("#create-student-username")).toHaveValue("");
  await expect(page.getByTestId("create-student-submit")).toBeEnabled();
  await expect(page.getByTestId("create-student-submit")).toHaveText("创建学生");
  await page.unroute(orgStudentsPattern);

  await switchActingOrg(page, orgAId);
  await expect(page.getByTestId("acting-org-banner")).toContainText(`当前视角：${orgAName}`);
  await page.goto("/org/classes");
  await expect(page.getByRole("heading", { name: clsAName })).toBeVisible();

  let releaseCreateClass!: () => void;
  const createClassGate = new Promise<void>((resolve) => {
    releaseCreateClass = resolve;
  });
  let resolveCreateClassStarted!: () => void;
  const createClassStarted = new Promise<void>((resolve) => {
    resolveCreateClassStarted = resolve;
  });

  const orgClassesPattern = "**/api/v1/org/classes";
  await page.route(orgClassesPattern, async (route) => {
    if (
      route.request().method() === "POST" &&
      route.request().headers()["x-acting-org-id"] === orgAId
    ) {
      resolveCreateClassStarted();
      await createClassGate;
    }
    await route.continue();
  });

  await page.locator("#create-class-name").fill(delayedClassName);
  const createClassRespPromise = page.waitForResponse(
    (resp) =>
      resp.url().endsWith("/api/v1/org/classes") &&
      resp.request().method() === "POST" &&
      resp.request().headers()["x-acting-org-id"] === orgAId,
  );
  await page.getByTestId("create-class-submit").click();
  await createClassStarted;

  await switchActingOrg(page, orgBId);
  await expect(page.getByRole("heading", { name: clsBName })).toBeVisible();

  releaseCreateClass();
  const createClassResp = await createClassRespPromise;
  expect(createClassResp.status()).toBe(201);
  await page.waitForTimeout(300);

  await expect(page.getByRole("main")).not.toContainText(delayedClassName);
  await expect(page.locator("#create-class-name")).toHaveValue("");
  await expect(page.getByTestId("create-class-submit")).toBeEnabled();
  await expect(page.getByTestId("create-class-submit")).toHaveText("创建班级");
  await page.unroute(orgClassesPattern);
});
