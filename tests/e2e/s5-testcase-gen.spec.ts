import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const TEACHER_USERNAME = process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function createDraftProblemViaApi(
  page: Page,
  title: string,
): Promise<string> {
  const res = await page.request.post("/api/v1/teach/problems", {
    data: {
      visibility: "org_only",
      difficulty: "easy",
      source_platform: "local",
      time_limit_ms: 1000,
      memory_limit_kb: 262144,
      statements: [
        {
          lang: "en",
          is_original: true,
          title,
          description_md: "Compute the sum of two integers $a$ and $b$.",
          input_format_md: "Two integers $a$ and $b$.",
          output_format_md: "One integer $a + b$.",
          constraints_and_hints_md: "$1 \\le a, b \\le 10^9$.",
          samples: [{ input: "2 3\n", output: "5\n" }],
        },
      ],
    },
  });
  expect(res.status()).toBe(201);
  const body = await res.json();
  return body.problem_code as string;
}

test("Teacher triggers AI Test Case Generator on /teach/problems/[id]/testdata and observes draft -> published", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  for (const hiddenHref of [
    "/assignments",
    "/contests",
    "/templates",
    "/discussions",
    "/teach/board",
    "/teach/assignments",
  ]) {
    await expect(page.locator(`a[href="${hiddenHref}"]`)).toHaveCount(0);
  }

  const happyCode = await createDraftProblemViaApi(
    page,
    `[SCENARIO:HAPPY_EASY] E2E AI Auto Sum ${suffix}`,
  );

  await page.goto(`/teach/problems/${happyCode}/testdata`);
  await expect(page.getByTestId("problem-testdata-teach")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("testdata-problem-status-badge")).toHaveText("draft");

  await page.getByTestId("ai-case-count-input").fill("8");
  await page.getByTestId("trigger-ai-gen-btn").click();

  await expect(page.getByTestId("selected-job-status-badge")).toHaveText("succeeded", {
    timeout: 60000,
  });
  await expect(page.getByTestId("testdata-problem-status-badge")).toHaveText("published", {
    timeout: 15000,
  });
  await expect(page.getByTestId("bundle-version-row-1")).toContainText("ai_generated", {
    timeout: 15000,
  });
  await expect(page.getByTestId("testcase-gen-diagnostic-log")).toContainText("Materialized immutable bundle");
});

test("Teacher inspects SPJ halt and failed AI draft diagnostics then takes over in Manual Generator", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  const spjCode = await createDraftProblemViaApi(
    page,
    `[SCENARIO:SPJ_CONSTRUCTIVE] E2E SPJ Problem ${suffix}`,
  );
  await page.goto(`/teach/problems/${spjCode}/testdata`);
  await expect(page.getByTestId("problem-testdata-teach")).toBeVisible({ timeout: 15000 });
  await page.getByTestId("trigger-ai-gen-btn").click();

  await expect(page.getByTestId("selected-job-status-badge")).toHaveText("halted_spj_required", {
    timeout: 45000,
  });
  await expect(page.getByTestId("testdata-problem-status-badge")).toHaveText("draft");
  await expect(page.getByTestId("selected-job-error-box")).toContainText("SPJ_REQUIRED");

  const failCode = await createDraftProblemViaApi(
    page,
    `[SCENARIO:REPAIR_FAIL_3] E2E Repair Fail ${suffix}`,
  );
  await page.goto(`/teach/problems/${failCode}/testdata`);
  await expect(page.getByTestId("problem-testdata-teach")).toBeVisible({ timeout: 15000 });
  await page.getByTestId("ai-case-count-input").fill("6");
  await page.getByTestId("trigger-ai-gen-btn").click();

  await expect(page.getByTestId("selected-job-status-badge")).toHaveText("failed", {
    timeout: 60000,
  });
  await expect(page.getByTestId("testdata-problem-status-badge")).toHaveText("draft");
  await expect(page.getByTestId("selected-job-error-box")).toContainText(
    "SAMPLE_VERIFICATION_FAILED",
  );
  await expect(page.getByTestId("retained-solution-code")).toBeVisible();
  await expect(page.getByTestId("testcase-gen-diagnostic-log")).toContainText("Wrong Answer");

  await page.getByTestId("takeover-manual-gen-btn").click();
  await expect(page.getByTestId("manual-sol-code-input")).toBeVisible();
  await page
    .getByTestId("manual-sol-code-input")
    .fill(
      "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<'\\n';return 0;}\n",
    );
  await page.getByTestId("manual-gen-count-input").fill("4");
  await page.getByTestId("trigger-manual-gen-btn").click();

  await expect(page.getByTestId("selected-job-status-badge")).toHaveText("succeeded", {
    timeout: 60000,
  });
  await expect(page.getByTestId("bundle-version-row-1")).toContainText("manual", {
    timeout: 15000,
  });
});

test("Super Admin clears stale Test Data Studio state when switching X-Acting-Org-Id", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);
  const suffix = Date.now().toString(36).slice(-6);

  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);
  const alphaProblemCode = await createDraftProblemViaApi(
    page,
    `[SCENARIO:SPJ_CONSTRUCTIVE] Org Switch Problem ${suffix}`,
  );

  await page.request.post("/api/v1/auth/logout");
  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto(`/teach/problems/${alphaProblemCode}/testdata`);
  await expect(page.getByTestId("acting-org-required-card")).toBeVisible();

  const orgPicker = page.getByLabel("Target organization");
  const alphaVal = await orgPicker
    .locator("option", { hasText: "Xinghuo OI Academy" })
    .getAttribute("value");
  const betaVal = await orgPicker
    .locator("option", { hasText: "Haidian Algo Club" })
    .getAttribute("value");
  expect(alphaVal).toBeTruthy();
  expect(betaVal).toBeTruthy();

  await orgPicker.selectOption(alphaVal!);
  await page.getByRole("button", { name: "Enter Organization Context" }).click();
  await expect(page.getByTestId("acting-org-banner")).toContainText("Xinghuo OI Academy");
  await expect(page.getByTestId("problem-testdata-teach")).toContainText(alphaProblemCode, {
    timeout: 15000,
  });

  await page.locator("#acting-org-switcher").selectOption(betaVal!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.getByTestId("testdata-error-alert")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("testcase-gen-job-detail")).toHaveCount(0);
});
