import { expect, test, type Page } from "@playwright/test";

const ENV = {
  superAdminUsername: process.env.E2E_SUPER_ADMIN_USERNAME || "admin",
  superAdminPassword: process.env.E2E_SUPER_ADMIN_PASSWORD || "",
  studentUsername: process.env.E2E_STUDENT_USERNAME || "e2e_student_a",
  teacherUsername: process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a",
  orgAdminUsername: process.env.E2E_ORG_ADMIN_USERNAME || "e2e_org_admin_a",
  forcedPwUsername: process.env.E2E_FORCED_PW_USERNAME || "e2e_forced_pw",
  defaultPassword: process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026",
  orgAlphaName: process.env.E2E_ORG_ALPHA_NAME || "Xinghuo OI Academy",
  orgAlphaSlug: process.env.E2E_ORG_ALPHA_SLUG || "xinghuo-oi",
  orgBetaName: process.env.E2E_ORG_BETA_NAME || "Haidian Algo Club",
  orgBetaSlug: process.env.E2E_ORG_BETA_SLUG || "haidian-algo",
};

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

test("unauthenticated visits redirect to /login?next=... with no org selector", async ({ page }) => {
  await page.goto("/teach");
  await expect(page).toHaveURL(/\/login\?next=%2Fteach/);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByLabel("Username")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();
  await expect(page.locator("select")).toHaveCount(0);
  await assertNoUnshippedChrome(page);
});

test("student role-home redirect, filtered Option A nav, and unified 403 page", async ({ page }) => {
  await page.goto("/login?next=//evil.com");
  await loginViaUi(page, ENV.studentUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/dashboard$/);

  const canvasBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(canvasBg).toBe("rgb(244, 247, 251)");

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const navLabels = await primaryNav.locator("a").allTextContents();
  expect(navLabels).toEqual(["Home", "Problems", "Coding Workspace"]);
  await expect(page.getByTestId("acting-org-banner")).toHaveCount(0);
  await assertNoUnshippedChrome(page);

  await page.goto("/problems");
  await expect(page.getByRole("heading", { name: "Problems" })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.goto("/org");
  await expect(page).toHaveURL(/\/403\?from=%2Forg/);
  await expect(page.getByTestId("forbidden-page")).toBeVisible();
  await expect(page.getByText("403 Forbidden")).toBeVisible();
  await page.getByRole("link", { name: "Return to Home" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto("/admin");
  await expect(page).toHaveURL(/\/403\?from=%2Fadmin/);
});

test("teacher login respects ?next= and shows compact /teach sub-nav", async ({ page }) => {
  await page.goto("/teach/classes");
  await expect(page).toHaveURL(/\/login\?next=%2Fteach%2Fclasses/);

  await loginViaUi(page, ENV.teacherUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/teach\/classes$/);

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const navLabels = await primaryNav.locator("a").allTextContents();
  expect(navLabels).toEqual(["Home", "Problems", "Coding Workspace", "Teaching"]);

  const subNav = page.getByRole("navigation", { name: "Section navigation" });
  const subLabels = await subNav.locator("a").allTextContents();
  expect(subLabels).toEqual(["Overview", "Classes", "Problems", "Attendance"]);
  await expect(page.getByRole("main").getByText(ENV.orgAlphaName)).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.goto("/workspace");
  await expect(page.getByRole("heading", { name: "Coding Workspace" })).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.goto("/org");
  await expect(page).toHaveURL(/\/403\?from=%2Forg/);
});

test("org admin lands on /org and retains Teaching superset navigation", async ({ page }) => {
  await page.goto("/login");
  await loginViaUi(page, ENV.orgAdminUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/org$/);

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const navLabels = await primaryNav.locator("a").allTextContents();
  expect(navLabels).toEqual(["Home", "Problems", "Coding Workspace", "Teaching", "Org Admin"]);

  const subNav = page.getByRole("navigation", { name: "Section navigation" });
  expect(await subNav.locator("a").allTextContents()).toEqual([
    "Overview",
    "Teachers",
    "Students",
    "Classes",
  ]);
  await expect(page.getByText(ENV.orgAlphaName).first()).toBeVisible();
  await expect(page.getByText(ENV.studentUsername)).toBeVisible();
  await assertNoUnshippedChrome(page);

  await primaryNav.getByRole("link", { name: "Teaching" }).click();
  await expect(page).toHaveURL(/\/teach$/);
  await expect(page.getByText(ENV.orgAlphaName).first()).toBeVisible();

  await page.goto("/admin");
  await expect(page).toHaveURL(/\/403\?from=%2Fadmin/);
});

test("forced password change gates all routes until password is updated", async ({ page }) => {
  const rotatedPassword = "UpdatedE2ePass#2026";

  await page.goto("/login");
  await loginViaUi(page, ENV.forcedPwUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await expect(page.getByRole("heading", { name: "Password change required" })).toBeVisible();

  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/change-password/);

  await page.getByLabel("Current password").fill(ENV.defaultPassword);
  await page.getByLabel("New password", { exact: true }).fill(rotatedPassword);
  await page.getByLabel("Confirm new password").fill(rotatedPassword);
  await page.getByRole("button", { name: "Update Password" }).click();

  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByTestId("user-role-badge")).toContainText("Student");
  await assertNoUnshippedChrome(page);

  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, ENV.forcedPwUsername, rotatedPassword);
  await expect(page).toHaveURL(/\/dashboard$/);
});

test("super admin X-Acting-Org-Id banner enter, switch, tab isolation, and exit", async ({
  browser,
}) => {
  expect(ENV.superAdminPassword.length).toBeGreaterThan(0);
  const context = await browser.newContext({
    baseURL: process.env.E2E_BASE_URL || "http://127.0.0.1:80",
  });
  try {
    const tab1 = await context.newPage();
    await tab1.goto("/login");
    await loginViaUi(tab1, ENV.superAdminUsername, ENV.superAdminPassword);
    await expect(tab1).toHaveURL(/\/admin$/);

    const primaryNav = tab1.getByRole("navigation", { name: "Primary navigation" });
    expect(await primaryNav.locator("a").allTextContents()).toEqual([
      "Home",
      "Problems",
      "Coding Workspace",
      "Teaching",
      "Org Admin",
      "Platform Admin",
    ]);

    const subNav = tab1.getByRole("navigation", { name: "Section navigation" });
    expect(await subNav.locator("a").allTextContents()).toEqual([
      "Overview",
      "Organizations",
      "Public Problems",
    ]);
    await expect(tab1.getByTestId("acting-org-banner")).toHaveCount(0);
    await assertNoUnshippedChrome(tab1);

    await primaryNav.getByRole("link", { name: "Org Admin" }).click();
    await expect(tab1).toHaveURL(/\/org$/);
    await expect(tab1.getByTestId("acting-org-required-card")).toBeVisible();

    await primaryNav.getByRole("link", { name: "Platform Admin" }).click();
    await expect(tab1).toHaveURL(/\/admin$/);

    const alphaRow = tab1.getByTestId(`admin-org-row-${ENV.orgAlphaSlug}`);
    await expect(alphaRow).toBeVisible();
    await alphaRow.getByRole("button", { name: "Enter Context" }).click();

    const banner = tab1.getByTestId("acting-org-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText("X-Acting-Org-Id:");
    await expect(banner).toContainText(ENV.orgAlphaName);
    const storedAlpha = await tab1.evaluate(() =>
      window.sessionStorage.getItem("algo_acting_org_id"),
    );
    expect(storedAlpha).toBeTruthy();

    await primaryNav.getByRole("link", { name: "Org Admin" }).click();
    await expect(tab1).toHaveURL(/\/org$/);
    await expect(banner).toBeVisible();
    await expect(tab1.getByText(ENV.studentUsername)).toBeVisible();

    await banner.getByLabel("Switch Organization").selectOption({
      label: `${ENV.orgBetaName} (${ENV.orgBetaSlug})`,
    });
    await expect(banner).toContainText(ENV.orgBetaName);
    await expect(tab1.locator(".card", { hasText: ENV.orgBetaName }).first()).toBeVisible();

    const tab2 = await context.newPage();
    await tab2.goto("/admin");
    await expect(tab2).toHaveURL(/\/admin$/);
    const tab2Stored = await tab2.evaluate(() =>
      window.sessionStorage.getItem("algo_acting_org_id"),
    );
    expect(tab2Stored).toBeNull();
    await expect(tab2.getByTestId("acting-org-banner")).toHaveCount(0);
    await tab2.close();

    await banner.getByRole("button", { name: "Exit Context" }).click();
    await expect(tab1.getByTestId("acting-org-banner")).toHaveCount(0);
    const cleared = await tab1.evaluate(() =>
      window.sessionStorage.getItem("algo_acting_org_id"),
    );
    expect(cleared).toBeNull();
    await expect(tab1.getByTestId("acting-org-required-card")).toBeVisible();
  } finally {
    await context.close();
  }
});

test("switching X-Acting-Org-Id clears stale org data immediately and ignores slow prior-org responses", async ({
  page,
}) => {
  expect(ENV.superAdminPassword.length).toBeGreaterThan(0);

  await page.goto("/login");
  await loginViaUi(page, ENV.superAdminUsername, ENV.superAdminPassword);
  await expect(page).toHaveURL(/\/admin$/);

  const alphaRow = page.getByTestId(`admin-org-row-${ENV.orgAlphaSlug}`);
  await expect(alphaRow).toBeVisible();
  const alphaId = (await alphaRow.locator("td").first().innerText()).trim();
  const betaRow = page.getByTestId(`admin-org-row-${ENV.orgBetaSlug}`);
  await expect(betaRow).toBeVisible();
  const betaId = (await betaRow.locator("td").first().innerText()).trim();

  await alphaRow.getByRole("button", { name: "Enter Context" }).click();
  const banner = page.getByTestId("acting-org-banner");
  await expect(banner).toContainText(ENV.orgAlphaName);

  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Org Admin" }).click();
  await expect(page).toHaveURL(/\/org$/);
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toBeVisible();

  let releaseBeta: (() => void) | null = null;
  const betaGate = new Promise<void>((resolve) => {
    releaseBeta = resolve;
  });

  let releaseSlowAlpha: (() => void) | null = null;
  const slowAlphaGate = new Promise<void>((resolve) => {
    releaseSlowAlpha = resolve;
  });

  let delayBetaOnce = true;
  let delayAlpha = false;
  let slowAlphaStartedResolve: (() => void) | null = null;
  const slowAlphaStarted = new Promise<void>((resolve) => {
    slowAlphaStartedResolve = resolve;
  });

  await page.route("**/api/v1/org/*", async (route) => {
    const headerOrgId = route.request().headers()["x-acting-org-id"];
    if (delayBetaOnce && headerOrgId === betaId) {
      await betaGate;
    } else if (delayAlpha && headerOrgId === alphaId) {
      slowAlphaStartedResolve?.();
      await slowAlphaGate;
    }
    try {
      await route.continue();
    } catch {
      return;
    }
  });

  await banner.getByLabel("Switch Organization").selectOption(betaId);
  await expect(page.getByTestId("org-context-loading")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);
  await expect(page.getByRole("main").getByText(ENV.orgAlphaName)).toHaveCount(0);

  delayBetaOnce = false;
  releaseBeta!();
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);

  delayAlpha = true;
  await banner.getByLabel("Switch Organization").selectOption(alphaId);
  await slowAlphaStarted;
  await expect(page.getByTestId("org-context-loading")).toBeVisible();
  await expect(page.getByRole("main").getByText("e2e_student_b")).toHaveCount(0);

  await banner.getByLabel("Switch Organization").selectOption(betaId);
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();

  releaseSlowAlpha!();
  await page.waitForTimeout(300);
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);
});
