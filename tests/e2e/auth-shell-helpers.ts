import { expect, type Page } from "@playwright/test";

export async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

export async function gotoAndLoginViaUi(
  page: Page,
  username: string,
  password: string,
): Promise<void> {
  await page.goto("/login");
  await loginViaUi(page, username, password);
}

export async function signOutViaUi(page: Page): Promise<void> {
  await page.getByTestId("user-role-badge").click();
  await page.getByTestId("nav-signout-btn").click();
}

export async function openMyProfileFromNav(page: Page): Promise<void> {
  await page.getByTestId("user-role-badge").click();
  await page.getByTestId("nav-my-profile-link").click();
}

export async function switchRoleSpace(
  page: Page,
  space: "study" | "teach" | "org" | "admin",
): Promise<void> {
  await page.getByTestId(`role-space-btn-${space}`).click();
}

export async function switchActingOrg(
  page: Page,
  option: string | { label: string },
): Promise<void> {
  const select = page.getByTestId("acting-org-select");
  await expect(select).toBeVisible();
  await select.selectOption(option);
}

export async function exitActingOrg(page: Page): Promise<void> {
  await page.getByTestId("acting-org-exit-btn").click();
}

export async function enterActingOrgFromRequiredCard(page: Page): Promise<void> {
  const card = page.getByTestId("acting-org-required-card");
  await expect(card).toBeVisible();
  await card.getByRole("button", { name: "进入机构视角" }).click();
}

export async function fillForcedChangePassword(
  page: Page,
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  await page.getByLabel("当前密码", { exact: true }).fill(currentPassword);
  await page.getByLabel("新密码", { exact: true }).fill(newPassword);
  await page.getByLabel("确认新密码", { exact: true }).fill(newPassword);
  await page.getByRole("button", { name: "更新密码" }).click();
}
