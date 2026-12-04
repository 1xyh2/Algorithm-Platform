import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const TEACHER_USERNAME = process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a";
const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function createPublishedEnglishProblem(
  page: Page,
  title: string,
  externalId: string,
): Promise<string> {
  const createRes = await page.request.post("/api/v1/teach/problems", {
    data: {
      visibility: "org_only",
      difficulty: "easy",
      source_platform: "codeforces",
      external_id: externalId,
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
          samples: [
            {
              input: "2 3\n",
              output: "5\n",
              explanation: "Sum of 2 and 3 is 5.",
            },
          ],
        },
      ],
    },
  });
  expect(createRes.status()).toBe(201);
  const created = await createRes.json();
  const code = created.problem_code as string;

  const uploadResp = await page.evaluate(
    async ({ targetCode }) => {
      const fd = new FormData();
      fd.append("checker_type", "standard");
      fd.append("files", new File(["2 3\n"], "1.in", { type: "text/plain" }));
      fd.append("files", new File(["5\n"], "1.out", { type: "text/plain" }));
      const r = await fetch(`/api/v1/teach/problems/${targetCode}/test-bundles`, {
        method: "POST",
        body: fd,
        credentials: "same-origin",
      });
      return r.status;
    },
    { targetCode: code },
  );
  expect(uploadResp).toBe(201);

  const pubRes = await page.request.post(`/api/v1/teach/problems/${code}/publish`);
  expect(pubRes.status()).toBe(200);
  return code;
}

test("Teacher triggers One-Click AI Translate, refines Chinese in split-preview, and Student reads Chinese default with View Original toggle", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  const origTitle = `Bilingual E2E Sum ${suffix}`;
  const externalId = `E2E_CF_${suffix}`;

  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  const code = await createPublishedEnglishProblem(page, origTitle, externalId);

  await page.goto("/teach/problems");
  await expect(page.getByTestId(`managed-problem-row-${code}`)).toBeVisible({ timeout: 15000 });
  await page.getByTestId(`translate-problem-${code}`).click();
  await expect(page.getByTestId("problem-authoring-form")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("bilingual-translation-panel")).toBeVisible();

  await page.getByTestId("one-click-ai-translate-btn").click();
  await expect(page.getByTestId("translation-status-badge")).toContainText("Succeeded", {
    timeout: 30000,
  });

  await expect(page.getByTestId("bilingual-workbench")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("original-statement-reference")).toContainText(origTitle);
  await expect(page.getByTestId("stmt-desc-zh-preview")).toBeVisible();

  const manualZhTitle = `精修两数之和 ${suffix}`;
  const manualZhDesc = `这是教师在双栏编辑器中手工精修的中文题面，计算 $a + b$（${suffix}）。`;
  await page.getByTestId("stmt-title-zh").fill(manualZhTitle);
  await page.getByTestId("stmt-desc-zh-textarea").fill(manualZhDesc);
  await expect(page.getByTestId("stmt-desc-zh-preview")).toContainText("手工精修的中文题面");

  await page.getByTestId("save-problem-submit").click();
  await expect(page.getByTestId("problem-manager-feedback")).toContainText(`Updated ${code}`, {
    timeout: 15000,
  });

  await page.request.post("/api/v1/auth/logout");
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto(`/problems/${code}`);
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("problem-detail-title")).toHaveText(manualZhTitle);
  await expect(page.getByTestId("problem-description-section")).toContainText("手工精修的中文题面");
  await expect(page.getByTestId("one-click-ai-translate-btn")).toHaveCount(0);
  await expect(page.getByTestId("bilingual-translation-panel")).toHaveCount(0);

  const toggleBtn = page.getByTestId("toggle-original-statement-btn");
  await expect(toggleBtn).toContainText("查看原题面 / View Original");
  await toggleBtn.click();

  await expect(page.getByTestId("problem-detail-title")).toHaveText(origTitle);
  await expect(page.getByTestId("problem-description-section")).toContainText(
    "Compute the sum of two integers",
  );
  await expect(toggleBtn).toContainText("返回中文译文 / Back to Chinese");
  await toggleBtn.click();
  await expect(page.getByTestId("problem-detail-title")).toHaveText(manualZhTitle);
});

test("update_statement surfaces translation_stale banner and Super Admin org switch resets translation editor", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);
  const suffix = Date.now().toString(36).slice(-6);
  const origTitle = `Stale Banner Problem ${suffix}`;
  const externalId = `E2E_STALE_${suffix}`;

  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  const code = await createPublishedEnglishProblem(page, origTitle, externalId);

  const manualPatch = await page.request.patch(`/api/v1/teach/problems/${code}`, {
    data: {
      statements: [
        {
          lang: "en",
          is_original: true,
          title: origTitle,
          description_md: "Original English v1.",
          input_format_md: "Two integers.",
          output_format_md: "One integer.",
          constraints_and_hints_md: "$1 \\le a, b \\le 10^9$.",
          samples: [{ input: "2 3\n", output: "5\n" }],
        },
        {
          lang: "zh",
          title: `手工中文标题 ${suffix}`,
          description_md: "手工中文题面，重新导入后保留。",
          input_format_md: "输入两个整数。",
          output_format_md: "输出和。",
          constraints_and_hints_md: "$1 \\le a, b \\le 10^9$。",
          samples: [{ input: "2 3\n", output: "5\n" }],
        },
      ],
    },
  });
  expect(manualPatch.status()).toBe(200);

  const reimportRes = await page.request.post(
    "/api/v1/teach/problems/import?on_conflict=update_statement",
    {
      data: {
        schema_version: "1.0",
        auto_generate_tests: false,
        auto_translate: false,
        problems: [
          {
            source_platform: "codeforces",
            external_id: externalId,
            statement_language: "en",
            title: `${origTitle} v2`,
            difficulty: "easy",
            time_limit_ms: 1000,
            memory_limit_kb: 262144,
            statement: {
              description: "Original English v2 updated.",
              input_format: "Two integers.",
              output_format: "One integer.",
              constraints_and_hints: "$1 \\le a, b \\le 10^9$.",
            },
            samples: [{ input: "2 3\n", output: "5\n" }],
          },
        ],
      },
    },
  );
  expect(reimportRes.status()).toBe(200);
  const reimportBody = await reimportRes.json();
  expect(reimportBody.items[0].translation_stale).toBe(true);

  await page.goto("/teach/problems");
  await expect(page.getByTestId(`problem-stale-badge-${code}`)).toBeVisible({ timeout: 15000 });
  await page.getByTestId(`translate-problem-${code}`).click();
  await expect(page.getByTestId("translation-stale-banner")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("stmt-title-zh")).toHaveValue(`手工中文标题 ${suffix}`);

  await page.request.post("/api/v1/auth/logout");
  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto("/teach/problems");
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
  await expect(page.getByTestId(`managed-problem-row-${code}`)).toBeVisible({ timeout: 15000 });
  await page.getByTestId(`translate-problem-${code}`).click();
  await expect(page.getByTestId("translation-stale-banner")).toBeVisible({ timeout: 15000 });

  await page.locator("#acting-org-switcher").selectOption(betaVal!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.getByTestId("problem-authoring-form")).toHaveCount(0);
  await expect(page.getByTestId(`managed-problem-row-${code}`)).toHaveCount(0);
});
