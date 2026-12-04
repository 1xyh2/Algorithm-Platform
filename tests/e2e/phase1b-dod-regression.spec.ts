import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const CRAWLER_IMAGE = process.env.E2E_CRAWLER_IMAGE || "";
const MOCK_WEBHOOK_URL = process.env.E2E_MOCK_WEBHOOK_URL || "";
const WEBHOOK_SECRET_CANARY =
  process.env.WEBHOOK_SECRET_CANARY || "CANARY_SPEC3_DOD_WEBHOOK_778899";
const EXPECTED_BACKUP_SNAPSHOT_ID = process.env.E2E_EXPECTED_BACKUP_SNAPSHOT_ID || "";

const FORBIDDEN_PHASE23_PREFIXES = [
  "/assignments",
  "/contests",
  "/templates",
  "/discussions",
  "/teach/board",
  "/teach/assignments",
];

function crc32(buf: Buffer): number {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    c ^= buf[i];
    for (let j = 0; j < 8; j += 1) {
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
  const rows: Buffer[] = [];
  for (let y = 0; y < height; y += 1) {
    const row = Buffer.alloc(1 + width * 3);
    row[0] = 0;
    for (let x = 0; x < width; x += 1) {
      row[1 + x * 3] = 0x16;
      row[1 + x * 3 + 1] = 0xa3;
      row[1 + x * 3 + 2] = 0x4a;
    }
    rows.push(row);
  }
  return Buffer.concat([
    signature,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", deflateSync(Buffer.concat(rows))),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

function createStoreZipBuffer(entries: Array<{ name: string; data: Buffer }>): Buffer {
  const localParts: Buffer[] = [];
  const centralParts: Buffer[] = [];
  let offset = 0;

  for (const entry of entries) {
    const nameBuf = Buffer.from(entry.name, "utf8");
    const data = entry.data;
    const checksum = crc32(data);

    const localHeader = Buffer.alloc(30);
    localHeader.writeUInt32LE(0x04034b50, 0);
    localHeader.writeUInt16LE(20, 4);
    localHeader.writeUInt32LE(checksum, 14);
    localHeader.writeUInt32LE(data.length, 18);
    localHeader.writeUInt32LE(data.length, 22);
    localHeader.writeUInt16LE(nameBuf.length, 26);
    localParts.push(localHeader, nameBuf, data);

    const centralHeader = Buffer.alloc(46);
    centralHeader.writeUInt32LE(0x02014b50, 0);
    centralHeader.writeUInt16LE(20, 4);
    centralHeader.writeUInt16LE(20, 6);
    centralHeader.writeUInt32LE(checksum, 16);
    centralHeader.writeUInt32LE(data.length, 20);
    centralHeader.writeUInt32LE(data.length, 24);
    centralHeader.writeUInt16LE(nameBuf.length, 28);
    centralHeader.writeUInt32LE(offset, 42);
    centralParts.push(centralHeader, nameBuf);

    offset += localHeader.length + nameBuf.length + data.length;
  }

  const centralDir = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralDir.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...localParts, centralDir, eocd]);
}

async function assertNoPhase23Chrome(page: Page): Promise<void> {
  const hrefs = await page.locator("a[href]").evaluateAll((els) =>
    els.map((el) => el.getAttribute("href") || ""),
  );
  for (const href of hrefs) {
    for (const forbidden of FORBIDDEN_PHASE23_PREFIXES) {
      expect(href.startsWith(forbidden), `unexpected Phase 2/3 nav link: ${href}`).toBe(false);
    }
  }
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toMatch(/coming soon/i);
  expect(bodyText).not.toMatch(/phase 1a shell route/i);
  await expect(page.getByTestId("profile-contest-history-section")).toHaveCount(0);
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function loginWithPasswordSetup(
  page: Page,
  username: string,
  initialPassword: string,
  finalPassword: string,
  expectedHome: RegExp,
): Promise<void> {
  await loginViaUi(page, username, initialPassword);
  await expect(page).toHaveURL(/\/change-password/);
  await page.getByLabel("Current password").fill(initialPassword);
  await page.getByLabel("New password", { exact: true }).fill(finalPassword);
  await page.getByLabel("Confirm new password").fill(finalPassword);
  await page.getByRole("button", { name: "Update Password" }).click();
  await expect(page).toHaveURL(expectedHome);
}

interface CrawlerPushItem {
  status: string;
  problem_code?: string;
  external_id?: string;
  testcase_gen_job_uuid?: string | null;
  translation_job_id?: string | null;
}

interface CrawlerPushReport {
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  items: CrawlerPushItem[];
}

function pushFixtureWithCrawler(opts: {
  baseURL: string;
  importToken: string;
  extId: string;
  title: string;
  autoGenerateTests: boolean;
  autoTranslate: boolean;
}): CrawlerPushReport {
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), "p1b-crawler-push-"));
  try {
    const zipBuffer = createStoreZipBuffer([
      {
        name: "problems.json",
        data: Buffer.from(
          JSON.stringify({
            schema_version: "1.0",
            problems: [
              {
                source_platform: "codeforces",
                external_id: opts.extId,
                statement_language: "en",
                title: opts.title,
                difficulty: "easy",
                time_limit_ms: 1000,
                memory_limit_kb: 262144,
                topic_tags: ["implementation"],
                statement: {
                  description: `Compute the sum $a + b$ for two integers.\n\n![diagram](assets/${opts.extId}/diagram.png)`,
                  input_format: "Two space-separated integers $a$ and $b$.",
                  output_format: "Print one integer $a + b$.",
                  constraints_and_hints: "$1 \\le a, b \\le 10^9$.",
                },
                samples: [
                  { input: "2 3\n", output: "5\n", explanation: "2 + 3 equals 5." },
                  { input: "10 25\n", output: "35\n", explanation: "10 + 25 equals 35." },
                ],
              },
            ],
          }),
          "utf8",
        ),
      },
      { name: `assets/${opts.extId}/diagram.png`, data: createRealPngBuffer(16, 16) },
    ]);

    const pkgPath = path.join(workDir, "fixture.zip");
    const reportPath = path.join(workDir, "push-report.json");
    fs.writeFileSync(pkgPath, zipBuffer);

    const pushFlags = [
      "--api-url",
      opts.baseURL,
      "--on-conflict",
      "skip",
      opts.autoGenerateTests ? "--auto-generate-tests" : "--no-auto-generate-tests",
      opts.autoTranslate ? "--auto-translate" : "--no-auto-translate",
    ];

    let stdout = "";
    if (CRAWLER_IMAGE) {
      stdout = execFileSync(
        "docker",
        [
          "run",
          "--rm",
          "--network=host",
          "-e",
          `ALG_IMPORT_TOKEN=${opts.importToken}`,
          "-v",
          `${workDir}:/work:rw`,
          CRAWLER_IMAGE,
          "alg-crawl",
          "push",
          "/work/fixture.zip",
          ...pushFlags,
          "--report-json",
          "/work/push-report.json",
        ],
        { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] },
      );
    } else {
      const crawlerSrc = path.resolve(__dirname, "../../tools/crawlers/src");
      stdout = execFileSync(
        "python3",
        [
          "-m",
          "alg_crawl",
          "push",
          pkgPath,
          ...pushFlags,
          "--report-json",
          reportPath,
        ],
        {
          encoding: "utf8",
          env: {
            ...process.env,
            PYTHONPATH: crawlerSrc,
            ALG_IMPORT_TOKEN: opts.importToken,
          },
          stdio: ["ignore", "pipe", "pipe"],
        },
      );
    }

    expect(stdout).not.toContain(opts.importToken);
    const parsed = JSON.parse(fs.readFileSync(reportPath, "utf8")) as CrawlerPushReport;
    return parsed;
  } finally {
    fs.rmSync(workDir, { recursive: true, force: true });
  }
}

async function submitWrongAnswerAndWait(
  page: Page,
  problemCode: string,
): Promise<number> {
  const waCode = [
    "#include <iostream>",
    "int main() {",
    "  long long a = 0, b = 0;",
    "  if (std::cin >> a >> b) std::cout << (a + b + 1) << '\\n';",
    "  return 0;",
    "}",
    "",
  ].join("\n");

  const subRes = await page.request.post(`/api/v1/problems/${problemCode}/submissions`, {
    data: { language: "cpp20", source_code: waCode },
  });
  expect(subRes.status()).toBe(202);
  const created = await subRes.json();
  const subId = created.id as number;

  await expect
    .poll(
      async () => {
        const pollRes = await page.request.get(`/api/v1/submissions/${subId}`);
        if (pollRes.status() !== 200) return "pending";
        const body = await pollRes.json();
        return body.is_terminal ? (body.verdict as string) : "running";
      },
      { timeout: 45000, intervals: [250, 500, 1000] },
    )
    .toBe("WA");

  return subId;
}

test("Phase 1B Supply & Governance End-to-End DoD Regression (S5 + S6 + 4-role Phase 2/3 hiding)", async ({
  browser,
}) => {
  test.setTimeout(300000);
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:80";
  const suffix = Date.now().toString(36).slice(-6);
  const orgName = `Phase1B DoD Academy ${suffix}`;
  const orgSlug = `p1b-dod-${suffix}`;
  const orgAdminUser = `p1b_oa_${suffix}`;
  const orgAdminPass = `P1bOrgAdmin#${suffix}9`;
  const teacherUser = `p1b_t_${suffix}`;
  const teacherPass = `P1bTeacher#${suffix}9`;
  const stu1User = `p1b_s1_${suffix}`;
  const stu2User = `p1b_s2_${suffix}`;
  const stu3User = `p1b_s3_${suffix}`;
  const studentPass = `P1bStudent#${suffix}9`;
  const tokenName = `P1B Crawler Token ${suffix}`;
  const s5ExtId = `P1B_S5_${suffix}`;
  const s5OrigTitle = `[SCENARIO:HAPPY_EASY] Phase1B Sum ${suffix}`;
  const aiExtId = `P1B_AI_${suffix}`;
  const aiOrigTitle = `[SCENARIO:HAPPY_EASY] Phase1B Unverified AI ${suffix}`;
  const refinedZhTitle = `精修两数之和 ${suffix}`;
  const stewardedZhTitle = `治理精修两数之和 ${suffix}`;
  const auditClassName = `P1B Audit Write Class ${suffix}`;

  const adminCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const orgAdminCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const teacherCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const stu1Ctx = await browser.newContext({ baseURL });
  const stu2Ctx = await browser.newContext({ baseURL });
  const stu3Ctx = await browser.newContext({ baseURL });

  try {
    const adminPage = await adminCtx.newPage();
    const orgAdminPage = await orgAdminCtx.newPage();
    const teacherPage = await teacherCtx.newPage();
    const stu1Page = await stu1Ctx.newPage();
    const stu2Page = await stu2Ctx.newPage();
    const stu3Page = await stu3Ctx.newPage();

    const adminPageErrors: string[] = [];
    adminPage.on("pageerror", (err) => adminPageErrors.push(err.message));

    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);
    await assertNoPhase23Chrome(adminPage);
    for (const phase1bHref of [
      "/admin/import-tokens",
      "/admin/governance",
      "/admin/audit",
      "/admin/system",
    ]) {
      await expect(adminPage.locator(`a[href="${phase1bHref}"]`).first()).toBeVisible();
    }

    await adminPage.goto("/admin/orgs");
    await adminPage.getByLabel("Organization Name").fill(orgName);
    await adminPage.getByLabel("Organization Slug").fill(orgSlug);
    await adminPage.getByLabel("IANA Timezone").fill("Asia/Shanghai");
    await adminPage.getByLabel("Initial Org Admin Username").fill(orgAdminUser);
    await adminPage.getByLabel("Initial Org Admin Display Name").fill("Org Admin P1B");
    await adminPage.getByTestId("create-organization-submit").click();
    await expect(adminPage.getByTestId("credential-receipt-panel")).toBeVisible();
    const orgAdminTempPass = (
      await adminPage.getByTestId(`receipt-password-${orgAdminUser}`).innerText()
    ).trim();

    await loginWithPasswordSetup(
      orgAdminPage,
      orgAdminUser,
      orgAdminTempPass,
      orgAdminPass,
      /\/org$/,
    );
    await assertNoPhase23Chrome(orgAdminPage);
    for (const orgPhase1bHref of ["/org/import-tokens", "/org/settings"]) {
      await expect(orgAdminPage.locator(`a[href="${orgPhase1bHref}"]`).first()).toBeVisible();
    }

    const createTeacherRes = await orgAdminPage.request.post("/api/v1/org/teachers", {
      data: {
        username: teacherUser,
        display_name: "Teacher P1B",
        initial_password: `Init${teacherPass}`,
      },
    });
    expect(createTeacherRes.status()).toBe(201);

    for (const [uname, display] of [
      [stu1User, "Student One P1B"],
      [stu2User, "Student Two P1B"],
      [stu3User, "Student Three P1B"],
    ]) {
      const res = await orgAdminPage.request.post("/api/v1/org/students", {
        data: {
          username: uname,
          display_name: display,
          initial_password: `Init${studentPass}`,
        },
      });
      expect(res.status()).toBe(201);
    }

    // S5: Org Admin creates Import API Token
    await orgAdminPage.locator('a[href="/org/import-tokens"]').first().click();
    await expect(orgAdminPage).toHaveURL(/\/org\/import-tokens$/);
    await expect(orgAdminPage.getByTestId("import-tokens-org")).toBeVisible();
    await orgAdminPage.getByTestId("import-token-name-input").fill(tokenName);
    await orgAdminPage.getByTestId("import-token-visibility-select").selectOption("org_only");
    await orgAdminPage.getByTestId("create-import-token-submit").click();
    await expect(orgAdminPage.getByTestId("import-token-created-modal")).toBeVisible({
      timeout: 15000,
    });
    const plaintextToken = (
      await orgAdminPage.getByTestId("import-token-plaintext").innerText()
    ).trim();
    expect(plaintextToken).toMatch(/^alg_imp_[A-Za-z0-9_-]{32,}$/);
    await orgAdminPage.getByTestId("import-token-modal-close").click();

    // S5: tools/crawlers/ pushes fixture package with auto_generate_tests + auto_translate
    const s5Push = pushFixtureWithCrawler({
      baseURL,
      importToken: plaintextToken,
      extId: s5ExtId,
      title: s5OrigTitle,
      autoGenerateTests: true,
      autoTranslate: true,
    });
    expect(s5Push.created).toBe(1);
    expect(s5Push.failed).toBe(0);
    const s5ProblemCode = s5Push.items[0]?.problem_code || "";
    expect(s5ProblemCode).toMatch(/^P\d+$/);

    await orgAdminPage.reload();
    const usedTokenRow = orgAdminPage.locator("tbody tr", { hasText: tokenName }).first();
    await expect(usedTokenRow).toBeVisible();
    await expect(usedTokenRow).not.toContainText("Never used");

    // S5: Teacher observes AI Test Case Generator produce & publish Test Bundle, then verifies it
    await loginWithPasswordSetup(
      teacherPage,
      teacherUser,
      `Init${teacherPass}`,
      teacherPass,
      /\/teach$/,
    );
    await assertNoPhase23Chrome(teacherPage);

    await teacherPage.goto(`/teach/problems/${s5ProblemCode}/testdata`);
    await expect(teacherPage.getByTestId("problem-testdata-teach")).toBeVisible({ timeout: 15000 });
    await expect(teacherPage.getByTestId("selected-job-status-badge")).toHaveText("succeeded", {
      timeout: 90000,
    });
    await expect(teacherPage.getByTestId("testdata-problem-status-badge")).toHaveText("published", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("bundle-version-row-1")).toContainText("ai_generated", {
      timeout: 15000,
    });

    await teacherPage.getByTestId("verify-active-bundle-btn").click();
    await expect(teacherPage.getByTestId("active-bundle-verified-badge")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("active-bundle-verified-badge")).toContainText(
      teacherUser,
    );

    // S5: Teacher inspects auto-translated Chinese statement & refines it
    await teacherPage.goto("/teach/problems");
    await expect(teacherPage.getByTestId(`managed-problem-row-${s5ProblemCode}`)).toBeVisible({
      timeout: 15000,
    });
    await teacherPage.getByTestId(`translate-problem-${s5ProblemCode}`).click();
    await expect(teacherPage.getByTestId("problem-authoring-form")).toBeVisible({ timeout: 15000 });
    await expect(teacherPage.getByTestId("bilingual-translation-panel")).toBeVisible();
    await expect(teacherPage.getByTestId("stmt-title-zh")).toHaveValue(/中文译文/, {
      timeout: 45000,
    });
    const aiZhDesc = await teacherPage.getByTestId("stmt-desc-zh-textarea").inputValue();
    expect(aiZhDesc).toContain("/api/v1/assets/");

    const refinedZhDesc = `教师精修题面：给定 $a, b$ 求 $a + b$（${suffix}）。\n\n${aiZhDesc}`;
    await teacherPage.getByTestId("stmt-title-zh").fill(refinedZhTitle);
    await teacherPage.getByTestId("stmt-desc-zh-textarea").fill(refinedZhDesc);
    await expect(teacherPage.getByTestId("stmt-desc-zh-preview")).toContainText("教师精修题面");
    await teacherPage.getByTestId("save-problem-submit").click();
    await expect(teacherPage.getByTestId("problem-manager-feedback")).toContainText(
      `Updated ${s5ProblemCode}`,
      { timeout: 15000 },
    );

    // S5: Student sees Chinese default + View Original toggle + no translate button + zero Phase 2/3 nav
    await loginWithPasswordSetup(
      stu1Page,
      stu1User,
      `Init${studentPass}`,
      studentPass,
      /\/dashboard$/,
    );
    await assertNoPhase23Chrome(stu1Page);

    await stu1Page.goto(`/problems/${s5ProblemCode}`);
    await expect(stu1Page.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
    await expect(stu1Page.getByTestId("problem-detail-title")).toHaveText(refinedZhTitle);
    await expect(stu1Page.getByTestId("problem-description-section")).toContainText("教师精修题面");
    await expect(stu1Page.getByTestId("one-click-ai-translate-btn")).toHaveCount(0);
    await expect(stu1Page.getByTestId("bilingual-translation-panel")).toHaveCount(0);

    const renderedImg = stu1Page
      .locator('[data-testid="problem-description-section"] img.md-img')
      .first();
    await expect(renderedImg).toBeVisible();
    await expect
      .poll(async () =>
        renderedImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0),
      )
      .toBe(true);

    const toggleOrigBtn = stu1Page.getByTestId("toggle-original-statement-btn");
    await expect(toggleOrigBtn).toContainText("查看原题面 / View Original");
    await toggleOrigBtn.click();
    await expect(stu1Page.getByTestId("problem-detail-title")).toHaveText(s5OrigTitle);
    await expect(stu1Page.getByTestId("problem-description-section")).toContainText(
      "Compute the sum",
    );
    await expect(toggleOrigBtn).toContainText("返回中文译文 / Back to Chinese");
    await toggleOrigBtn.click();
    await expect(stu1Page.getByTestId("problem-detail-title")).toHaveText(refinedZhTitle);

    // S6: Teacher submits Promotion Request -> Super Admin approves in /admin/governance
    await teacherPage.goto("/teach/problems");
    await expect(teacherPage.getByTestId(`managed-problem-row-${s5ProblemCode}`)).toBeVisible({
      timeout: 15000,
    });
    await teacherPage.getByTestId(`request-promotion-${s5ProblemCode}`).click();
    await expect(teacherPage.getByTestId("promotion-request-modal")).toBeVisible();
    await teacherPage
      .getByTestId("promotion-request-note-input")
      .fill("Verified AI test bundle and refined Chinese statement ready for Platform Public");
    await teacherPage.getByTestId("promotion-request-submit-btn").click();
    await expect(teacherPage.getByTestId("promotion-request-modal")).toHaveCount(0, {
      timeout: 15000,
    });

    await adminPage.goto("/admin/governance");
    await expect(adminPage.getByTestId("admin-governance-view")).toBeVisible();
    const promoRow = adminPage
      .locator('[data-testid^="admin-promotion-row-"]')
      .filter({ hasText: s5ProblemCode })
      .first();
    await expect(promoRow).toBeVisible({ timeout: 15000 });
    await promoRow.locator('[data-testid^="approve-promotion-"]').click();
    await expect(adminPage.getByTestId("governance-feedback")).toContainText(s5ProblemCode, {
      timeout: 15000,
    });

    // S6: Original Teacher submits problem_edit_proposals -> Super Admin applies
    await teacherPage.reload();
    const promotedSection = teacherPage.getByTestId("teach-promoted-problems-section");
    await expect(promotedSection).toContainText(s5ProblemCode, { timeout: 15000 });
    await teacherPage.getByTestId(`teach-propose-edit-${s5ProblemCode}`).click();
    await expect(teacherPage.getByTestId("edit-proposal-modal")).toBeVisible();
    await teacherPage
      .getByTestId("edit-proposal-summary-input")
      .fill("Stewarded title polish after promotion");
    await teacherPage.getByTestId("edit-proposal-title-input").fill(stewardedZhTitle);
    await teacherPage.getByTestId("edit-proposal-submit-btn").click();
    await expect(teacherPage.getByTestId("edit-proposal-modal")).toHaveCount(0, { timeout: 15000 });

    await adminPage.getByTestId("gov-tab-proposals").click();
    const propCard = adminPage
      .locator('[data-testid^="admin-proposal-card-"]')
      .filter({ hasText: s5ProblemCode })
      .first();
    await expect(propCard).toBeVisible({ timeout: 15000 });
    await propCard.locator('[data-testid^="apply-proposal-"]').click();
    await expect(adminPage.getByTestId("governance-feedback")).toContainText(s5ProblemCode, {
      timeout: 15000,
    });

    await stu1Page.goto(`/problems/${s5ProblemCode}`);
    await expect(stu1Page.getByTestId("problem-detail-title")).toHaveText(stewardedZhTitle, {
      timeout: 15000,
    });

    // S6: 3 distinct Students trigger guarded Data Issue Report auto-downgrade on an unverified AI problem
    const aiPush = pushFixtureWithCrawler({
      baseURL,
      importToken: plaintextToken,
      extId: aiExtId,
      title: aiOrigTitle,
      autoGenerateTests: true,
      autoTranslate: false,
    });
    expect(aiPush.created).toBe(1);
    expect(aiPush.failed).toBe(0);
    const aiProblemCode = aiPush.items[0]?.problem_code || "";
    expect(aiProblemCode).toMatch(/^P\d+$/);

    await teacherPage.goto(`/teach/problems/${aiProblemCode}/testdata`);
    await expect(teacherPage.getByTestId("selected-job-status-badge")).toHaveText("succeeded", {
      timeout: 90000,
    });
    await expect(teacherPage.getByTestId("testdata-problem-status-badge")).toHaveText("published", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("active-bundle-verified-badge")).toHaveCount(0);

    await loginWithPasswordSetup(
      stu2Page,
      stu2User,
      `Init${studentPass}`,
      studentPass,
      /\/dashboard$/,
    );
    await loginWithPasswordSetup(
      stu3Page,
      stu3User,
      `Init${studentPass}`,
      studentPass,
      /\/dashboard$/,
    );

    const reporters: Array<{ page: Page; label: string }> = [
      { page: stu1Page, label: "Student #1" },
      { page: stu2Page, label: "Student #2" },
      { page: stu3Page, label: "Student #3" },
    ];

    for (const [idx, reporter] of reporters.entries()) {
      await submitWrongAnswerAndWait(reporter.page, aiProblemCode);
      await reporter.page.goto(`/problems/${aiProblemCode}`);
      await expect(reporter.page.getByTestId("problem-statement-panel")).toBeVisible({
        timeout: 15000,
      });
      await reporter.page.getByTestId("report-data-issue-btn").click();
      await expect(reporter.page.getByTestId("data-issue-report-modal")).toBeVisible();
      await expect(reporter.page.getByTestId("data-issue-submission-select")).toBeVisible({
        timeout: 15000,
      });
      await reporter.page
        .getByTestId("data-issue-description-input")
        .fill(`${reporter.label} reports unverified AI testcase discrepancy on ${aiProblemCode}`);
      await reporter.page.getByTestId("data-issue-submit-btn").click();
      await expect(reporter.page.getByTestId("data-issue-report-modal")).toHaveCount(0, {
        timeout: 15000,
      });

      if (idx < 2) {
        await expect(reporter.page.getByTestId("problem-governance-banner")).toContainText(
          "Maintainers have been notified",
          { timeout: 15000 },
        );
      } else {
        await expect(reporter.page.getByTestId("problem-not-found-card")).toBeVisible({
          timeout: 15000,
        });
      }
    }

    await adminPage.goto("/admin/governance");
    await adminPage.getByTestId("gov-tab-reports").click();
    await adminPage.getByTestId("admin-reports-status-filter").selectOption("downgraded");
    await expect(adminPage.getByTestId("admin-reports-queue")).toContainText(aiProblemCode, {
      timeout: 15000,
    });
    await expect(adminPage.getByTestId("admin-reports-queue")).toContainText("draft", {
      timeout: 15000,
    });

    // S6: Super Admin cross-org write -> Org Admin inspects audit_logs & downloads 24h ZIP org_exports
    await adminPage.goto("/admin/orgs");
    const targetOrgRow = adminPage.getByTestId(`admin-org-row-${orgSlug}`);
    await expect(targetOrgRow).toBeVisible();
    await targetOrgRow.getByRole("button", { name: "Enter Context" }).click();
    await expect(targetOrgRow.getByRole("button", { name: "Exit Context" })).toBeVisible({
      timeout: 15000,
    });

    await adminPage.goto("/org/classes");
    await expect(adminPage.locator("#create-class-name")).toBeVisible({ timeout: 15000 });
    await adminPage.locator("#create-class-name").fill(auditClassName);
    await adminPage.getByRole("button", { name: "Create Class" }).click();
    await expect(adminPage.getByText(auditClassName).first()).toBeVisible({ timeout: 15000 });

    await adminPage.goto("/admin/orgs");
    const targetOrgRowExit = adminPage.getByTestId(`admin-org-row-${orgSlug}`);
    await targetOrgRowExit.getByRole("button", { name: "Exit Context" }).click();
    await expect(targetOrgRowExit.getByRole("button", { name: "Enter Context" })).toBeVisible({
      timeout: 15000,
    });

    await orgAdminPage.locator('a[href="/org/settings"]').first().click();
    await expect(orgAdminPage).toHaveURL(/\/org\/settings$/);
    await expect(orgAdminPage.getByTestId("org-settings-view")).toBeVisible();
    for (const quotaKey of ["students", "teachers", "classes", "storage", "judge", "low"]) {
      await expect(orgAdminPage.getByTestId(`org-quota-${quotaKey}`)).toBeVisible();
    }

    const orgAuditTable = orgAdminPage.getByTestId("org-audit-logs-table");
    await expect(orgAuditTable).toBeVisible({ timeout: 15000 });
    await expect(orgAuditTable).toContainText("super_admin.org_write");
    await expect(orgAuditTable).toContainText("super_admin");
    await expect(orgAuditTable.getByRole("button", { name: /delete|edit/i })).toHaveCount(0);

    await orgAdminPage.getByTestId("org-export-create-btn").click();
    const exportDlBtn = orgAdminPage.locator('[data-testid^="org-export-download-"]').first();
    await expect(exportDlBtn).toBeVisible({ timeout: 30000 });
    const [zipDownload] = await Promise.all([
      orgAdminPage.waitForEvent("download"),
      exportDlBtn.click(),
    ]);
    const zipPath = await zipDownload.path();
    expect(zipPath).toBeTruthy();
    const zipBytes = fs.readFileSync(zipPath!);
    expect(zipBytes.length).toBeGreaterThan(100);
    expect(zipBytes.subarray(0, 4).equals(Buffer.from([0x50, 0x4b, 0x03, 0x04]))).toBe(true);
    expect(zipBytes.includes(Buffer.from("password_hash"))).toBe(false);

    const exportListResp = await orgAdminPage.request.get("/api/v1/org/exports");
    expect(exportListResp.status()).toBe(200);
    const exportListJson = (await exportListResp.json()) as {
      items: Array<{ status: string; finished_at: string | null; expires_at: string | null }>;
    };
    const readyExport = exportListJson.items.find((item) => item.status === "ready");
    expect(readyExport).toBeTruthy();
    expect(readyExport!.finished_at).toBeTruthy();
    expect(readyExport!.expires_at).toBeTruthy();
    const exportTtlMs =
      Date.parse(readyExport!.expires_at!) - Date.parse(readyExport!.finished_at!);
    expect(exportTtlMs).toBe(24 * 60 * 60 * 1000);

    // S6: Super Admin suspends org -> active student kicked out immediately
    await stu1Page.goto("/dashboard");
    await expect(stu1Page).toHaveURL(/\/dashboard$/);

    await adminPage.goto("/admin/orgs");
    await adminPage.getByTestId(`org-status-btn-${orgSlug}-suspended`).click();
    await expect(adminPage.getByTestId(`admin-org-status-${orgSlug}`)).toHaveText("suspended", {
      timeout: 15000,
    });

    await expect(stu1Page).toHaveURL(/\/login/, { timeout: 15000 });
    await stu1Page.getByLabel("Username").fill(stu1User);
    await stu1Page.getByLabel("Password").fill(studentPass);
    await stu1Page.getByRole("button", { name: "Sign In" }).click();
    await expect(stu1Page.locator('.alert-danger[role="alert"]')).toContainText(
      /not active|inactive|suspended/i,
      { timeout: 10000 },
    );

    // S6: Super Admin verifies /admin/system live health, backup status, and Webhook alert
    await adminPage.locator('a[href="/admin/system"]').first().click();
    await expect(adminPage).toHaveURL(/\/admin\/system$/);
    await expect(adminPage.getByTestId("admin-system-health-view")).toBeVisible();
    await expect(adminPage.getByTestId("system-overall-status")).toBeVisible({ timeout: 15000 });

    for (const cardId of [
      "health-card-mysql",
      "health-card-redis-cache",
      "health-card-redis-mq",
      "health-card-judge-engine",
      "health-card-api-worker",
      "health-card-disk",
      "health-card-backup",
    ]) {
      await expect(adminPage.getByTestId(cardId)).toBeVisible({ timeout: 15000 });
    }

    await expect(adminPage.getByTestId("health-card-judge-engine")).toContainText("READY");
    await expect(adminPage.getByTestId("disk-usage-bar")).toBeVisible();
    await expect(adminPage.getByTestId("backup-status-badge")).toBeVisible();
    if (EXPECTED_BACKUP_SNAPSHOT_ID) {
      await expect(adminPage.getByTestId("health-card-backup")).toContainText(
        EXPECTED_BACKUP_SNAPSHOT_ID,
      );
      await expect(adminPage.getByTestId("backup-status-badge")).toContainText(/OK|Healthy/i);
    }

    await expect(adminPage.getByTestId("system-alerts-table")).toBeVisible();
    await expect(adminPage.getByTestId("alert-row-backup_stale")).toBeVisible();
    await expect(adminPage.getByTestId("alert-row-judge_dlq_growth")).toBeVisible();

    if (MOCK_WEBHOOK_URL) {
      await adminPage.request.post(`${MOCK_WEBHOOK_URL.replace(/\/$/, "")}/reset`);
    }

    await adminPage.getByTestId("system-test-webhook-btn").click();
    const webhookFeedback = adminPage.getByTestId("system-webhook-feedback");
    await expect(webhookFeedback).toBeVisible({ timeout: 15000 });
    await expect(webhookFeedback).toContainText(/Test webhook delivered/i);
    await expect(webhookFeedback).not.toContainText(WEBHOOK_SECRET_CANARY);

    if (MOCK_WEBHOOK_URL) {
      const evResp = await adminPage.request.get(`${MOCK_WEBHOOK_URL.replace(/\/$/, "")}/events`);
      expect(evResp.status()).toBe(200);
      const evJson = (await evResp.json()) as {
        events: Array<{ body?: { event_type?: string; rule?: string } }>;
      };
      expect(
        evJson.events.some(
          (e) => e.body?.event_type === "test" && e.body?.rule === "test_webhook",
        ),
      ).toBe(true);
    }

    expect(adminPageErrors).toEqual([]);
  } finally {
    await adminCtx.close();
    await orgAdminCtx.close();
    await teacherCtx.close();
    await stu1Ctx.close();
    await stu2Ctx.close();
    await stu3Ctx.close();
  }
});
