import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const TEACHER_USERNAME = process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a";
const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

function crc32(buf: Buffer): number {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i];
    for (let j = 0; j < 8; j++) {
      c = (c >>> 1) ^ (c & 1 ? 0xedb88320 : 0);
    }
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Buffer): Buffer {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, "ascii");
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crcBuf]);
}

function createRealPngBuffer(width = 16, height = 16): Buffer {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;

  const rows: Buffer[] = [];
  for (let y = 0; y < height; y++) {
    const row = Buffer.alloc(1 + width * 3);
    row[0] = 0;
    for (let x = 0; x < width; x++) {
      row[1 + x * 3] = 0x25;
      row[1 + x * 3 + 1] = 0x63;
      row[1 + x * 3 + 2] = 0xeb;
    }
    rows.push(row);
  }
  const idat = deflateSync(Buffer.concat(rows));
  return Buffer.concat([
    signature,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", idat),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

test("Teacher authors bilingual problem with uploaded PNG, LaTeX, and XSS payloads neutralized", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  const zhTitle = `勾股定理测试 ${suffix}`;
  const enTitle = `Pythagorean Theorem ${suffix}`;

  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  await page.goto("/teach/problems");
  await expect(page.getByRole("heading", { name: "题目管理" })).toBeVisible();

  await page.getByTestId("create-problem-btn").click();
  await expect(page.getByTestId("problem-authoring-form")).toBeVisible();

  await page.getByTestId("stmt-title-zh").fill(zhTitle);
  const zhDesc = page.getByTestId("stmt-desc-zh-textarea");
  await zhDesc.fill(
    [
      "求满足 $a^2 + b^2 = c^2$ 的正整数解。",
      "<script>window.__xss=1</script>",
      '<img src="x" onerror="window.__xss=2" />',
      "[bad](javascript:alert(1))",
      "$\\href{javascript:alert(1)}{evilmath}$",
    ].join("\n\n"),
  );

  await page.getByTestId("stmt-desc-zh-image-input").setInputFiles({
    name: "triangle-diagram.png",
    mimeType: "image/png",
    buffer: createRealPngBuffer(24, 24),
  });

  await expect(zhDesc).toHaveValue(/\/api\/v1\/assets\/[0-9a-f-]{36}/, { timeout: 10000 });

  await page.getByTestId("override-python3-time").fill("4500");
  await page.getByTestId("override-python3-memory").fill("524288");

  await page.getByTestId("add-lang-en-btn").click();
  await page.getByTestId("stmt-title-en").fill(enTitle);
  await page
    .getByTestId("stmt-desc-en-textarea")
    .fill("Find positive integers satisfying $a^2 + b^2 = c^2$.");

  await page.getByTestId("save-problem-submit").click();

  const feedback = page.getByTestId("problem-manager-feedback");
  await expect(feedback).toBeVisible();
  const feedbackText = await feedback.innerText();
  const codeMatch = feedbackText.match(/P\d+/);
  expect(codeMatch, `expected problem code in feedback: ${feedbackText}`).toBeTruthy();
  const problemCode = codeMatch![0];

  const managedRow = page.getByTestId(`managed-problem-row-${problemCode}`);
  await expect(managedRow).toBeVisible();
  await expect(managedRow).toContainText("缺测试数据");

  await page.getByTestId(`edit-problem-${problemCode}`).click();
  await expect(page.getByTestId("problem-authoring-form")).toBeVisible();
  await expect(page.getByTestId("override-python3-time")).toHaveValue("4500");
  await expect(page.getByTestId("override-python3-memory")).toHaveValue("524288");
  await page.getByTestId("problem-strict-limits-checkbox").check();
  await expect(page.getByTestId("language-limit-overrides-section")).toBeHidden();
  await page.getByTestId("problem-strict-limits-checkbox").uncheck();
  await expect(page.getByTestId("language-limit-overrides-section")).toBeVisible();
  await page.getByRole("button", { name: "关闭编辑器" }).click();

  await page.getByTestId(`view-problem-${problemCode}`).click();
  await expect(page).toHaveURL(new RegExp(`/problems/${problemCode}$`));
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await expect(page.getByTestId("problem-detail-title")).toHaveText(zhTitle);

  const assetResponsePromise = page.waitForResponse(
    (resp) => resp.url().includes("/api/v1/assets/") && resp.request().method() === "GET",
  );
  await page.reload();
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();

  const assetResponse = await assetResponsePromise;
  expect(assetResponse.status()).toBe(200);
  const assetCacheControl = (assetResponse.headers()["cache-control"] || "").toLowerCase();
  expect(assetCacheControl).toContain("no-store");
  expect(assetCacheControl).toContain("private");
  expect((assetResponse.headers()["pragma"] || "").toLowerCase()).toBe("no-cache");
  expect((assetResponse.headers()["vary"] || "").toLowerCase()).toContain("cookie");
  expect((assetResponse.headers()["x-content-type-options"] || "").toLowerCase()).toBe("nosniff");

  await page.getByRole("button", { name: "各语言限制" }).click();
  await expect(page.getByTestId("problem-statement-panel")).toContainText("4500 ms");
  await expect(page.getByTestId("problem-statement-panel")).toContainText("512 MiB");

  const img = page.locator('[data-testid="problem-description-section"] img.md-img').first();
  await expect(img).toBeVisible();
  const assetSrc = await img.getAttribute("src");
  expect(assetSrc).toMatch(/^\/api\/v1\/assets\/[0-9a-f-]{36}$/);
  await expect
    .poll(async () =>
      img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
    )
    .toBe(true);

  const katexCount = await page
    .locator('[data-testid="problem-description-section"] .katex')
    .count();
  expect(katexCount).toBeGreaterThan(0);

  const securityAudit = await page.evaluate(() => {
    const panel = document.querySelector('[data-testid="problem-statement-panel"]');
    const scriptCount = panel ? panel.querySelectorAll("script").length : -1;
    const jsHrefs = Array.from(document.querySelectorAll("a[href]"))
      .map((a) => a.getAttribute("href") || "")
      .filter((href) => /^\s*javascript:/i.test(href));
    return {
      xssFlag: (window as unknown as { __xss?: unknown }).__xss,
      scriptCount,
      jsHrefCount: jsHrefs.length,
    };
  });
  expect(securityAudit.xssFlag).toBeUndefined();
  expect(securityAudit.scriptCount).toBe(0);
  expect(securityAudit.jsHrefCount).toBe(0);

  await expect(page.getByTestId("statement-lang-toggle")).toBeVisible();
  await page.getByTestId("statement-lang-tab-en").click();
  await expect(page.getByTestId("problem-detail-title")).toHaveText(enTitle);
  await expect(page.getByTestId("problem-description-section")).toContainText(
    "Find positive integers",
  );

  await page.getByTestId("statement-lang-tab-zh").click();
  await expect(page.getByTestId("problem-detail-title")).toHaveText(zhTitle);

  await page.getByTestId("user-role-badge").click();
  await page.getByTestId("nav-signout-btn").click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto(`/problems/${problemCode}`);
  await expect(page.getByTestId("problem-not-found-card")).toBeVisible();

  const crossAccountAsset = await page.goto(assetSrc!);
  expect(crossAccountAsset?.status()).toBe(404);
});

test("Student browses published Problem Bank with Chinese/English ngram search and org isolation", async ({
  page,
}) => {
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto("/problems");
  await expect(page.getByRole("heading", { name: "题库" })).toBeVisible();

  await expect(page.locator("body")).toContainText("线段树区间求和模板");
  await expect(page.locator("body")).not.toContainText("Beta Secret Graph");

  await page.getByTestId("problem-search-input").fill("线段树");
  await page.getByTestId("problem-search-submit").click();
  await expect(page.locator("tbody")).toContainText("线段树区间求和模板");

  await page.getByTestId("problem-search-input").fill("Segment Tree");
  await page.getByTestId("problem-search-submit").click();
  await expect(page.locator("tbody")).toContainText("线段树区间求和模板");

  await page.locator("tbody a").first().click();
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await expect(page.getByTestId("statement-lang-toggle")).toBeVisible();
  await page.getByTestId("statement-lang-tab-en").click();
  await expect(page.getByTestId("problem-detail-title")).toContainText("Segment Tree");
});

test("Super Admin manages Public Problems and two-level Topic Tags on /admin/problems", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto("/admin/problems");
  await expect(page.getByRole("heading", { name: "平台公开题库" })).toBeVisible();

  await page.getByTestId("admin-topic-tags-tab").click();
  await expect(page.getByTestId("topic-tag-manager")).toBeVisible();
  await expect(page.getByTestId("topic-tag-manager")).toContainText("数据结构");
  await expect(page.getByTestId("topic-tag-manager")).toContainText("线段树");

  await page.setViewportSize({ width: 360, height: 800 });
  const category = page.getByTestId("topic-tag-manager").locator("details").filter({ hasText: "线段树" });
  const summary = category.locator("summary");
  await expect(summary).toContainText("数据结构");
  await summary.click();
  const row = category.locator("tbody tr").filter({ hasText: "线段树" });
  await expect(row).toBeVisible();
  expect(await row.evaluate((element) => element.getBoundingClientRect().right)).toBeLessThanOrEqual(360);
  await row.getByRole("button", { name: "编辑" }).click();
  const name = page.getByLabel("显示名称", { exact: true });
  await expect(name).toBeFocused();
  await expect(name).toHaveValue("线段树");
  await expect(name).toBeInViewport();
});

test("Super Admin acting-org switch immediately clears Problem Bank and aborts stale editor loads", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto("/teach/problems");
  await expect(page.getByTestId("acting-org-required-card")).toBeVisible();

  const orgPicker = page.getByLabel("目标机构");
  const betaOptionValue = await orgPicker
    .locator("option", { hasText: "Haidian Algo Club" })
    .getAttribute("value");
  const alphaOptionValue = await orgPicker
    .locator("option", { hasText: "Xinghuo OI Academy" })
    .getAttribute("value");
  expect(betaOptionValue).toBeTruthy();
  expect(alphaOptionValue).toBeTruthy();

  await orgPicker.selectOption(betaOptionValue!);
  await page.getByRole("button", { name: "进入机构视角" }).click();
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.locator("tbody")).toContainText("Beta Secret Graph");

  let releaseDelayedDetail!: () => void;
  const delayedGate = new Promise<void>((resolve) => {
    releaseDelayedDetail = resolve;
  });
  let detailRequestSeen!: () => void;
  const detailSeenPromise = new Promise<void>((resolve) => {
    detailRequestSeen = resolve;
  });

  const abortedUrls: string[] = [];
  const onRequestFailed = (req: { url: () => string; failure: () => { errorText: string } | null }) => {
    if (req.url().includes("/api/v1/teach/problems/") && req.failure()?.errorText?.includes("ABORTED")) {
      abortedUrls.push(req.url());
    }
  };
  page.on("requestfailed", onRequestFailed);

  await page.route("**/api/v1/teach/problems/*", async (route) => {
    if (route.request().method() === "GET") {
      detailRequestSeen();
      await delayedGate;
    }
    await route.continue().catch(() => {});
  });

  await page
    .locator("tbody tr", { hasText: "Beta Secret Graph" })
    .getByRole("button", { name: "编辑", exact: true })
    .click();
  await detailSeenPromise;

  await page.locator("#acting-org-switcher").selectOption(alphaOptionValue!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Xinghuo OI Academy");

  releaseDelayedDetail();
  await page.unroute("**/api/v1/teach/problems/*");
  page.off("requestfailed", onRequestFailed);
  await page.waitForTimeout(300);

  expect(abortedUrls.length).toBeGreaterThan(0);
  await expect(page.getByTestId("problem-authoring-form")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("Beta Secret Graph");

  await page.goto("/problems");
  await expect(page.locator("body")).toContainText("线段树区间求和模板");
  await expect(page.locator("body")).not.toContainText("Beta Secret Graph");

  await page.locator("#acting-org-switcher").selectOption(betaOptionValue!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.locator("tbody")).toContainText("Beta Secret Graph");

  await page.locator("#acting-org-switcher").selectOption(alphaOptionValue!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Xinghuo OI Academy");
  await expect(page.locator("body")).not.toContainText("Beta Secret Graph");
});
