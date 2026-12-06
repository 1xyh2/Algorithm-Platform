import { expect, test as base, type Browser, type Page } from "@playwright/test";

const accounts = {
  student: ["e2e_live_stu1", "/dashboard"],
  examStudent: ["e2e_live_exam_stu", "/dashboard"],
  otherAdmin: ["e2e_other_org_admin", "/org"],
  peer: ["e2e_live_stu2", "/dashboard"],
  teacher: ["e2e_live_teacher1", "/teach"],
  admin: ["e2e_live_org_admin", "/org"],
} as const;

type Role = keyof typeof accounts;

async function signedIn(browser: Browser, role: Role, use: (page: Page) => Promise<void>) {
  const page = await browser.newPage();
  try {
    const [username, home] = accounts[role];
    await page.goto("/login");
    await page.getByLabel("用户名").fill(username);
    await page.getByLabel("密码", { exact: true }).fill("E2eInitPass#2026");
    await page.getByRole("button", { name: "登录" }).click();
    await expect(page).toHaveURL(new RegExp(home + "$"));
    await use(page);
  } finally {
    await page.close();
  }
}

export const test = base.extend<Record<Role, Page> & { problemCode: string }>({
  student: ({ browser }, use) => signedIn(browser, "student", use),
  examStudent: ({ browser }, use) => signedIn(browser, "examStudent", use),
  otherAdmin: ({ browser }, use) => signedIn(browser, "otherAdmin", use),
  peer: ({ browser }, use) => signedIn(browser, "peer", use),
  teacher: ({ browser }, use) => signedIn(browser, "teacher", use),
  admin: ({ browser }, use) => signedIn(browser, "admin", use),
  problemCode: async ({}, use) => {
    const code = process.env.E2E_LIVE_PROBLEM_CODE;
    if (!code) throw new Error("Set E2E_LIVE_PROBLEM_CODE from seed-teaching-board.py");
    await use(code);
  },
});

export async function publishProblemDiscussion(page: Page) {
  const created = page.waitForResponse(response =>
    response.request().method() === "POST" && new URL(response.url()).pathname === "/api/v1/discussions"
  );
  await page.getByTestId("problem-disc-submit-btn").click();
  const response = await created;
  expect(response.status()).toBe(201);
  const { id }: { id: number } = await response.json();
  expect(id).toBeGreaterThan(0);
  await page.goto(`/discussions/${id}`);
  return id;
}
