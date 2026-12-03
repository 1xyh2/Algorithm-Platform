import { expect, test, type Page } from "@playwright/test";

const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]'),
  ).toBeVisible({ timeout: 20000 });
}

async function setMonacoSource(page: Page, code: string): Promise<void> {
  await waitForMonacoReady(page);
  await page.evaluate((nextCode) => {
    const monacoGlobal = (window as unknown as {
      monaco?: {
        editor?: {
          getEditors?: () => Array<{ setValue: (val: string) => void }>;
          getModels?: () => Array<{ setValue: (val: string) => void }>;
        };
      };
    }).monaco;
    const editors = monacoGlobal?.editor?.getEditors?.() ?? [];
    if (editors.length > 0) {
      editors[editors.length - 1].setValue(nextCode);
      return;
    }
    const models = monacoGlobal?.editor?.getModels?.() ?? [];
    if (models.length === 0) {
      throw new Error("Monaco model not mounted");
    }
    models[models.length - 1].setValue(nextCode);
  }, code);
}

test("Student submits C++20 AC solution, views live verdict and case grid, inspects history after deleting workspace file, and sees AC badge in Problem Bank", async ({
  page,
}) => {
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const listResp = await page.request.get("/api/v1/problems");
  expect(listResp.ok()).toBe(true);
  const listData = (await listResp.json()) as {
    items: Array<{ id: number; problem_code: string; title: string }>;
  };
  const targetProblem =
    listData.items.find((p) => p.title.includes("A + B")) ?? listData.items[0];
  expect(targetProblem).toBeTruthy();

  const preTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null }>;
  };
  for (const node of preTree.nodes.filter((n) => n.problem_id === targetProblem.id)) {
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
  }

  await page.goto(`/problems/${targetProblem.problem_code}`);
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await waitForMonacoReady(page);

  const acSource = [
    "#include <iostream>",
    "int main() {",
    "    long long a = 0, b = 0;",
    "    if (std::cin >> a >> b) {",
    '        std::cout << (a + b) << "\\n";',
    "    }",
    "    return 0;",
    "}",
    "",
  ].join("\n");

  await setMonacoSource(page, acSource);
  await page.getByTestId("problem-submit-btn").click();

  await expect(page.getByTestId("submission-status-panel")).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
    timeout: 25000,
  });
  await expect(page.getByTestId("submission-transport")).toHaveText("SSE");
  await expect(page.getByTestId("submission-case-grid")).toBeVisible();
  await expect(page.getByTestId("submission-case-1")).toContainText("AC");
  await expect(page.getByTestId("submission-case-2")).toContainText("AC");
  await expect(page.getByTestId("problem-detail-user-status")).toHaveText("AC");

  const activeIdText = (await page.getByTestId("submission-active-id").textContent()) ?? "";
  const submissionId = Number(activeIdText.replace("#", "").trim());
  expect(submissionId).toBeGreaterThan(0);

  await page.getByTestId("submission-open-detail-btn").click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeVisible();
  await expect(page.getByTestId("submission-detail-verdict")).toHaveText("AC");
  await expect(page.getByTestId("submission-detail-case-grid")).toBeVisible();
  await expect(page.getByTestId("submission-detail-source-code")).toContainText("std::cout << (a + b)");
  await page.getByTestId("submission-detail-close").click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeHidden();

  const afterTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null }>;
  };
  const boundFiles = afterTree.nodes.filter((n) => n.problem_id === targetProblem.id);
  expect(boundFiles.length).toBeGreaterThanOrEqual(1);
  for (const node of boundFiles) {
    const delResp = await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    expect(delResp.ok()).toBe(true);
    const purgeResp = await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
    expect(purgeResp.ok()).toBe(true);
  }

  await page.getByTestId("problem-tab-submissions").click();
  await expect(page.getByTestId("problem-submissions-panel")).toBeVisible();
  await expect(page.getByTestId(`submission-history-row-${submissionId}`)).toBeVisible({
    timeout: 10000,
  });
  await expect(page.getByTestId(`submission-history-verdict-${submissionId}`)).toHaveText("AC");

  await page.getByTestId(`submission-history-open-${submissionId}`).click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeVisible();
  await expect(page.getByTestId("submission-detail-source-code")).toContainText("std::cout << (a + b)");
  await page.getByTestId("submission-detail-close").click();

  await page.goto("/problems");
  await expect(page.getByTestId("problem-bank-view")).toBeVisible();
  const statusBadge = page.getByTestId(`problem-status-${targetProblem.problem_code}`);
  await expect(statusBadge).toHaveText("AC");
  await expect(statusBadge).toHaveAttribute("data-user-status", "ac");
});
