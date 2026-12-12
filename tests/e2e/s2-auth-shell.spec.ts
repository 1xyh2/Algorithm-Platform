import { expect, test, type Page } from "@playwright/test";

import {
  exitActingOrg,
  fillForcedChangePassword,
  loginViaUi,
  signOutViaUi,
  switchActingOrg,
  switchRoleSpace,
} from "./auth-shell-helpers";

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

const studentNavZh = ["首页", "题库", "在线编程", "作业", "比赛", "代码模板", "讨论区"];
const teachNavZh = ["教学总览", "班级", "题库管理", "课堂点名", "教学看板", "作业与比赛"];
const orgNavZh = ["机构总览", "教师", "学生", "班级", "导入令牌", "设置与审计"];
const adminNavZh = ["平台总览", "机构", "公共题库", "导入令牌", "公开审核", "审计日志", "系统健康"];

async function assertNoPlaceholderText(page: Page): Promise<void> {
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toMatch(/coming soon/i);
  expect(bodyText).not.toMatch(/phase 1a shell route/i);
}

test("unauthenticated visits redirect to /login?next=... with Chinese Apple card and no org selector", async ({
  page,
}) => {
  await page.goto("/teach");
  await expect(page).toHaveURL(/\/login\?next=%2Fteach/);
  await expect(page.getByRole("heading", { name: "登录" })).toBeVisible();
  await expect(page.getByLabel("用户名")).toBeVisible();
  await expect(page.getByLabel("密码", { exact: true })).toBeVisible();
  await expect(page.locator("select")).toHaveCount(0);
  await assertNoPlaceholderText(page);

  await loginViaUi(page, ENV.studentUsername, "WrongPass#9999");
  await expect(page.getByTestId("login-error-alert")).toContainText("用户名或密码错误");
});

test("student role-home redirect, Chinese sidebar nav, theme toggle, and unified 403 page", async ({
  page,
}) => {
  await page.goto("/login?next=//evil.com");
  await loginViaUi(page, ENV.studentUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/dashboard$/);

  const canvasBg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(canvasBg).toBe("rgb(245, 245, 247)");

  const primaryNav = page.getByRole("navigation", { name: "主导航" });
  const navLabels = await primaryNav.locator("a").allTextContents();
  expect(navLabels).toEqual(studentNavZh);
  await expect(page.getByTestId("role-space-switcher")).toHaveCount(0);
  await expect(page.getByTestId("acting-org-banner")).toHaveCount(0);
  await expect(page.getByTestId("user-role-badge")).toContainText("学生");
  await assertNoPlaceholderText(page);

  await page.getByTestId("sidebar-collapse-btn").click();
  await expect(page.getByTestId("sidebar-collapse-btn")).toHaveAttribute("aria-label", "展开侧边栏");
  await page.getByTestId("sidebar-collapse-btn").click();
  await expect(page.getByTestId("sidebar-collapse-btn")).toHaveAttribute("aria-label", "收起侧边栏");

  await page.getByRole("button", { name: "切换深色外观" }).first().click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("button", { name: "切换浅色外观" }).first().click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

  await page.goto("/problems");
  await expect(page.getByRole("heading", { name: "题库" })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.goto("/org");
  await expect(page).toHaveURL(/\/403\?from=%2Forg/);
  await expect(page.getByTestId("forbidden-page")).toBeVisible();
  await expect(page.getByText("403 无权访问")).toBeVisible();
  await page.getByRole("link", { name: "返回首页" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto("/admin");
  await expect(page).toHaveURL(/\/403\?from=%2Fadmin/);
});

test("student can navigate on a phone and reopen the selected problem filters", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/login");
  await loginViaUi(page, ENV.studentUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/dashboard$/);

  const trigger = page.getByRole("button", { name: "打开菜单" });
  const menu = page.getByRole("dialog", { name: "导航菜单" });
  await trigger.click();
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(trigger).toBeFocused();
  await trigger.click();
  await menu.getByRole("link", { name: "题库" }).click();
  await expect(page).toHaveURL(/\/problems$/);
  await expect(menu).toBeHidden();

  const filters = page.getByRole("button", { name: /^筛选/ });
  const difficulty = page.getByTestId("problem-filter-difficulty");
  await expect(filters).toHaveAttribute("aria-expanded", "false");
  await filters.click();
  await difficulty.selectOption("medium");
  await filters.click();
  await expect(difficulty).toBeHidden();
  await expect(filters).toHaveText("筛选（1）");
  await filters.click();
  await expect(difficulty).toHaveValue("medium");
  await page.getByRole("button", { name: "重置", exact: true }).click();
  await expect(difficulty).toHaveValue("");
  await expect(filters).toHaveText("筛选");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("teacher login respects ?next= and shows study + teach role spaces", async ({ page }) => {
  await page.goto("/teach/classes");
  await expect(page).toHaveURL(/\/login\?next=%2Fteach%2Fclasses/);

  await loginViaUi(page, ENV.teacherUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/teach\/classes$/);

  const switcher = page.getByTestId("role-space-switcher");
  await expect(switcher).toBeVisible();
  expect(await switcher.locator("button").allTextContents()).toEqual(["学习空间", "教学空间"]);

  const primaryNav = page.getByRole("navigation", { name: "主导航" });
  expect(await primaryNav.locator("a").allTextContents()).toEqual(teachNavZh);
  await expect(page.getByRole("main").getByText(ENV.orgAlphaName)).toBeVisible();
  await assertNoPlaceholderText(page);

  await switchRoleSpace(page, "study");
  await expect(page).toHaveURL(/\/dashboard$/);
  expect(await primaryNav.locator("a").allTextContents()).toEqual(studentNavZh);

  await page.goto("/workspace");
  await expect(page.getByRole("heading", { name: "在线编程" })).toBeVisible();
  await assertNoPlaceholderText(page);

  await page.goto("/org");
  await expect(page).toHaveURL(/\/403\?from=%2Forg/);
});

test("org admin lands on /org, hides 学习空间, and retains 机构管理 + 教学空间", async ({ page }) => {
  await page.goto("/login");
  await loginViaUi(page, ENV.orgAdminUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/org$/);

  const switcher = page.getByTestId("role-space-switcher");
  await expect(switcher).toBeVisible();
  expect(await switcher.locator("button").allTextContents()).toEqual(["机构管理", "教学空间"]);
  await expect(page.getByTestId("role-space-btn-study")).toHaveCount(0);

  const primaryNav = page.getByRole("navigation", { name: "主导航" });
  expect(await primaryNav.locator("a").allTextContents()).toEqual(orgNavZh);
  await expect(page.getByText(ENV.orgAlphaName).first()).toBeVisible();
  await expect(page.getByText(ENV.studentUsername)).toBeVisible();
  await assertNoPlaceholderText(page);

  await switchRoleSpace(page, "teach");
  await expect(page).toHaveURL(/\/teach$/);
  expect(await primaryNav.locator("a").allTextContents()).toEqual(teachNavZh);
  await expect(page.getByText(ENV.orgAlphaName).first()).toBeVisible();

  await page.goto("/admin");
  await expect(page).toHaveURL(/\/403\?from=%2Fadmin/);
});

test("forced password change gates all routes until password is updated", async ({ page }) => {
  const rotatedPassword = "UpdatedE2ePass#2026";

  await page.goto("/login");
  await loginViaUi(page, ENV.forcedPwUsername, ENV.defaultPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await expect(page.getByRole("heading", { name: "请修改初始密码" })).toBeVisible();

  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/change-password/);

  await fillForcedChangePassword(page, ENV.defaultPassword, rotatedPassword);

  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByTestId("user-role-badge")).toContainText("学生");
  await assertNoPlaceholderText(page);

  await signOutViaUi(page);
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, ENV.forcedPwUsername, rotatedPassword);
  await expect(page).toHaveURL(/\/dashboard$/);
});

test("super admin hides 学习空间, enters/switches/exits localized acting-org capsule with tab isolation", async ({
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

    const switcher = tab1.getByTestId("role-space-switcher");
    await expect(switcher).toBeVisible();
    expect(await switcher.locator("button").allTextContents()).toEqual([
      "平台管理",
      "机构管理",
      "教学空间",
    ]);
    await expect(tab1.getByTestId("role-space-btn-study")).toHaveCount(0);

    const primaryNav = tab1.getByRole("navigation", { name: "主导航" });
    expect(await primaryNav.locator("a").allTextContents()).toEqual(adminNavZh);
    await expect(tab1.getByTestId("acting-org-banner")).toHaveCount(0);
    await assertNoPlaceholderText(tab1);

    await switchRoleSpace(tab1, "org");
    await expect(tab1).toHaveURL(/\/org$/);
    const requiredCard = tab1.getByTestId("acting-org-required-card");
    await expect(requiredCard).toBeVisible();
    await expect(requiredCard).toContainText("请选择目标机构");
    await expect(requiredCard).not.toContainText("X-Acting-Org-Id");
    await expect(requiredCard).not.toContainText("org_id = NULL");

    await switchRoleSpace(tab1, "admin");
    await expect(tab1).toHaveURL(/\/admin$/);

    const alphaRow = tab1.getByTestId(`admin-org-row-${ENV.orgAlphaSlug}`);
    await expect(alphaRow).toBeVisible();
    await alphaRow.getByRole("button", { name: "进入机构视角" }).click();

    const banner = tab1.getByTestId("acting-org-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(`当前视角：${ENV.orgAlphaName}`);
    await expect(banner).not.toContainText("X-Acting-Org-Id");
    const storedAlpha = await tab1.evaluate(() =>
      window.sessionStorage.getItem("algo_acting_org_id"),
    );
    expect(storedAlpha).toBeTruthy();

    await switchRoleSpace(tab1, "org");
    await expect(tab1).toHaveURL(/\/org$/);
    await expect(banner).toBeVisible();
    await expect(tab1.getByText(ENV.studentUsername)).toBeVisible();

    await switchActingOrg(tab1, { label: `${ENV.orgBetaName} (${ENV.orgBetaSlug})` });
    await expect(banner).toContainText(`当前视角：${ENV.orgBetaName}`);
    const orgIdentityCard = tab1.getByTestId("org-identity-card");
    await expect(orgIdentityCard).toBeVisible();
    await expect(orgIdentityCard).toContainText(ENV.orgBetaName);

    const tab2 = await context.newPage();
    await tab2.goto("/admin");
    await expect(tab2).toHaveURL(/\/admin$/);
    const tab2Stored = await tab2.evaluate(() =>
      window.sessionStorage.getItem("algo_acting_org_id"),
    );
    expect(tab2Stored).toBeNull();
    await expect(tab2.getByTestId("acting-org-banner")).toHaveCount(0);
    await tab2.close();

    await exitActingOrg(tab1);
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

test("switching acting org clears stale org data immediately and ignores slow prior-org responses", async ({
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

  await alphaRow.getByRole("button", { name: "进入机构视角" }).click();
  const banner = page.getByTestId("acting-org-banner");
  await expect(banner).toContainText(ENV.orgAlphaName);

  await switchRoleSpace(page, "org");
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

  await switchActingOrg(page, betaId);
  await expect(page.getByTestId("org-context-loading")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);
  await expect(page.getByRole("main").getByText(ENV.orgAlphaName)).toHaveCount(0);

  delayBetaOnce = false;
  releaseBeta!();
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);

  delayAlpha = true;
  await switchActingOrg(page, alphaId);
  await slowAlphaStarted;
  await expect(page.getByTestId("org-context-loading")).toBeVisible();
  await expect(page.getByRole("main").getByText("e2e_student_b")).toHaveCount(0);

  await switchActingOrg(page, betaId);
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();

  releaseSlowAlpha!();
  await page.waitForTimeout(300);
  await expect(page.getByRole("main").getByText("e2e_student_b")).toBeVisible();
  await expect(page.getByRole("main").getByText(ENV.studentUsername)).toHaveCount(0);
});
