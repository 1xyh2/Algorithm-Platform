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

test("Student runs C++20 A+B via Sample Fill + SSE Custom Run with lazy auto-save, Match/Mismatch diff, and polling fallback", async ({
  page,
}) => {
  const externalRequests: string[] = [];
  const baseOrigin = new URL(process.env.E2E_BASE_URL || "http://127.0.0.1:80").origin;
  page.on("request", (req) => {
    const url = req.url();
    if (url.startsWith("http://") || url.startsWith("https://")) {
      const origin = new URL(url).origin;
      if (origin !== baseOrigin) {
        externalRequests.push(url);
      }
    }
  });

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
    nodes: Array<{ id: number; problem_id: number | null; path: string }>;
  };
  for (const node of preTree.nodes.filter((n) => n.problem_id === targetProblem.id)) {
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
  }

  await page.goto(`/problems/${targetProblem.problem_code}`);
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await waitForMonacoReady(page);
  await expect(page.getByTestId("problem-lazy-file-label")).toContainText(
    `Problems/${targetProblem.problem_code}_solution`,
  );

  await page.getByTestId("custom-run-sample-fill-0").click();
  await expect(page.getByTestId("custom-run-stdin")).toHaveValue("2 3\n");
  await expect(page.getByTestId("custom-run-expected-output")).toHaveValue("5\n");

  const aPlusBSource = [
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

  await setMonacoSource(page, aPlusBSource);
  await expect(page.getByTestId("workspace-save-indicator")).toContainText(/Unsaved|Saving|Saved/);

  await page.getByTestId("custom-run-btn").click();

  await expect(page.getByTestId("workspace-save-indicator")).toHaveText("Saved", { timeout: 15000 });
  await expect(page.getByTestId("custom-run-status-badge")).toHaveText("OK", { timeout: 20000 });
  await expect(page.getByTestId("custom-run-transport")).toHaveText("SSE");
  await expect(page.getByTestId("custom-run-stdout")).toHaveText("5\n");
  await expect(page.getByTestId("custom-run-time-ms")).toContainText("ms");
  await expect(page.getByTestId("custom-run-memory-kb")).toContainText(/(MiB|KiB)/);
  await expect(page.getByTestId("custom-run-diff-badge")).toHaveText("Match");

  const afterTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null; path: string }>;
  };
  const bound = afterTree.nodes.filter((n) => n.problem_id === targetProblem.id);
  expect(bound).toHaveLength(1);
  expect(bound[0].path).toBe(`Problems/${targetProblem.problem_code}_solution.cpp`);

  await page.getByTestId("custom-run-expected-output").fill("999\n");
  await expect(page.getByTestId("custom-run-diff-badge")).toHaveText("Mismatch");
  await expect(page.getByTestId("custom-run-diff-lines")).toContainText("999");

  await page.waitForTimeout(2300);
  await page.getByTestId("custom-run-sample-fill-0").click();
  await setMonacoSource(
    page,
    [
      "#include <iostream>",
      "int main() {",
      "    long long a = 0, b = 0;",
      "    if (std::cin >> a >> b) {",
      '        std::cout << (a + b + 1) << "\\n";',
      "    }",
      "    return 0;",
      "}",
      "",
    ].join("\n"),
  );
  await page.getByTestId("custom-run-btn").click();
  await expect(page.getByTestId("custom-run-stdout")).toHaveText("6\n", { timeout: 20000 });
  await expect(page.getByTestId("custom-run-status-badge")).toHaveText("OK");
  await expect(page.getByTestId("custom-run-diff-badge")).toHaveText("Mismatch");

  await page.getByTestId("problem-open-in-workspace-link").click();
  await expect(page).toHaveURL(new RegExp(`/workspace\\?file=${bound[0].id}$`));
  await waitForMonacoReady(page);
  await page.getByTestId("custom-run-console-toggle").click();
  await expect(page.getByTestId("custom-run-stdin")).toHaveValue("2 3\n");

  await page.waitForTimeout(2300);
  await page.getByTestId("custom-run-sample-fill-1").click();
  await expect(page.getByTestId("custom-run-stdin")).toHaveValue("10 25\n");
  await expect(page.getByTestId("custom-run-expected-output")).toHaveValue("35\n");
  await setMonacoSource(page, aPlusBSource);

  await page.route("**/api/v1/custom-runs/*/events", async (route) => {
    await route.abort("failed");
  });
  await page.getByTestId("custom-run-btn").click();

  await expect(page.getByTestId("custom-run-status-badge")).toHaveText("OK", { timeout: 20000 });
  await expect(page.getByTestId("custom-run-transport")).toHaveText("Polling");
  await expect(page.getByTestId("custom-run-stdout")).toHaveText("35\n");
  await expect(page.getByTestId("custom-run-diff-badge")).toHaveText("Match");

  expect(externalRequests).toEqual([]);
});
