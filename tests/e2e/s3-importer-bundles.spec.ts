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

function createRealPngBuffer(width = 20, height = 20): Buffer {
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
      row[1 + x * 3] = 0x16;
      row[1 + x * 3 + 1] = 0xa3;
      row[1 + x * 3 + 2] = 0x4a;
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
    localHeader.writeUInt16LE(0, 6);
    localHeader.writeUInt16LE(0, 8);
    localHeader.writeUInt16LE(0, 10);
    localHeader.writeUInt16LE(0, 12);
    localHeader.writeUInt32LE(checksum, 14);
    localHeader.writeUInt32LE(data.length, 18);
    localHeader.writeUInt32LE(data.length, 22);
    localHeader.writeUInt16LE(nameBuf.length, 26);
    localHeader.writeUInt16LE(0, 28);

    localParts.push(localHeader, nameBuf, data);

    const centralHeader = Buffer.alloc(46);
    centralHeader.writeUInt32LE(0x02014b50, 0);
    centralHeader.writeUInt16LE(20, 4);
    centralHeader.writeUInt16LE(20, 6);
    centralHeader.writeUInt16LE(0, 8);
    centralHeader.writeUInt16LE(0, 10);
    centralHeader.writeUInt16LE(0, 12);
    centralHeader.writeUInt16LE(0, 14);
    centralHeader.writeUInt32LE(checksum, 16);
    centralHeader.writeUInt32LE(data.length, 20);
    centralHeader.writeUInt32LE(data.length, 24);
    centralHeader.writeUInt16LE(nameBuf.length, 28);
    centralHeader.writeUInt16LE(0, 30);
    centralHeader.writeUInt16LE(0, 32);
    centralHeader.writeUInt16LE(0, 34);
    centralHeader.writeUInt16LE(0, 36);
    centralHeader.writeUInt32LE(0, 38);
    centralHeader.writeUInt32LE(offset, 42);

    centralParts.push(centralHeader, nameBuf);
    offset += localHeader.length + nameBuf.length + data.length;
  }

  const centralDir = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(0, 4);
  eocd.writeUInt16LE(0, 6);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralDir.length, 12);
  eocd.writeUInt32LE(offset, 16);
  eocd.writeUInt16LE(0, 20);

  return Buffer.concat([...localParts, centralDir, eocd]);
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

test("Teacher imports ZIP problem with PNG, uploads immutable Test Bundle, publishes, and Student views problem and image", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  const extId = `E2EIMP_${suffix}`;
  const title = `ZIP Imported Grid Path ${suffix}`;

  const importZip = createStoreZipBuffer([
    {
      name: "problems.json",
      data: Buffer.from(
        JSON.stringify({
          schema_version: "1.0",
          problems: [
            {
              source_platform: "codeforces",
              external_id: extId,
              title,
              lang: "en",
              difficulty: "easy",
              time_limit_ms: 1000,
              memory_limit_kb: 262144,
              topic_tags: ["segment-tree", "UnknownPreviewTag"],
              auto_generate_tests: true,
              statement: {
                description: `Compute $a + b$ using the diagram below:\n\n![grid diagram](assets/${extId}/grid.png)`,
                input_format: "Two integers $a$ and $b$.",
                output_format: "Output $a + b$.",
                constraints_and_hints: "$1 \\le a, b \\le 10^9$.",
              },
              samples: [{ input: "3 4\n", output: "7\n" }],
            },
          ],
        }),
        "utf8",
      ),
    },
    {
      name: `assets/${extId}/grid.png`,
      data: createRealPngBuffer(24, 24),
    },
  ]);

  const bundleZip = createStoreZipBuffer([
    { name: "cases/1.in", data: Buffer.from("3 4\n", "utf8") },
    { name: "cases/1.out", data: Buffer.from("7\n", "utf8") },
    { name: "cases/2.in", data: Buffer.from("100 200\n", "utf8") },
    { name: "cases/2.out", data: Buffer.from("300\n", "utf8") },
  ]);

  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);

  await page.goto("/teach/problems");
  await page.getByTestId("import-problems-link").click();
  await expect(page).toHaveURL(/\/teach\/problems\/import$/);

  await page.getByTestId("import-file-input").setInputFiles({
    name: "import-package.zip",
    mimeType: "application/zip",
    buffer: importZip,
  });
  await page.getByTestId("import-auto-generate-checkbox").check();
  await page.getByTestId("import-submit-btn").click();

  await expect(page.getByTestId("import-report-card")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("import-count-created")).toContainText("Created: 1");
  await expect(page.getByTestId("import-count-failed")).toContainText("Failed: 0");
  await expect(page.getByTestId("import-warnings-box")).toContainText("UnknownPreviewTag");

  const row0 = page.getByTestId("import-item-row-0");
  await expect(row0).toContainText(title);
  await expect(row0).toContainText("Draft (No Bundle)");

  const codeLink = row0.locator('a[data-testid^="import-view-"]').first();
  const problemCode = (await codeLink.innerText()).trim();
  expect(problemCode).toMatch(/^P\d+$/);

  await page.getByTestId(`import-manage-bundle-${problemCode}`).click();
  await expect(page).toHaveURL(new RegExp(`/teach/problems\\?bundle=${problemCode}$`));
  await expect(page.getByTestId("test-bundle-panel")).toBeVisible();

  await page.getByTestId("bundle-publish-btn").click();
  await expect(page.getByTestId("bundle-error-alert")).toContainText("TEST_BUNDLE_REQUIRED");

  await page.getByTestId("bundle-file-input").setInputFiles({
    name: "testcases.zip",
    mimeType: "application/zip",
    buffer: bundleZip,
  });
  await page.getByTestId("bundle-upload-submit").click();

  await expect(page.getByTestId("bundle-feedback-alert")).toContainText("v1", { timeout: 15000 });
  await expect(page.getByTestId("bundle-version-row-1")).toContainText("Active");
  await expect(page.getByTestId("bundle-version-row-1")).toContainText("manual");

  await page.getByTestId("bundle-publish-btn").click();
  await expect(page.getByTestId("bundle-problem-status")).toHaveText("published");

  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto("/problems");
  await expect(page.locator("tbody")).toContainText(title);

  await page.locator("tbody a", { hasText: title }).click();
  await expect(page).toHaveURL(new RegExp(`/problems/${problemCode}$`));
  await expect(page.getByTestId("problem-detail-title")).toHaveText(title);

  const img = page.locator('[data-testid="problem-description-section"] img.md-img').first();
  await expect(img).toBeVisible();
  expect(await img.getAttribute("src")).toMatch(/^\/api\/v1\/assets\/[0-9a-f-]{36}$/);
  await expect
    .poll(async () => img.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0))
    .toBe(true);
});

test("Super Admin acting-org switch clears selected import file and aborts in-flight import", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const suffix = Date.now().toString(36).slice(-6);
  const sampleJson = Buffer.from(
    JSON.stringify({
      schema_version: "1.0",
      source_platform: "codeforces",
      external_id: `SWITCH_ORG_${suffix}`,
      title: `Switch Guard Problem ${suffix}`,
      time_limit_ms: 1000,
      memory_limit_kb: 262144,
      difficulty: "easy",
      statement: {
        description: "Org-scoped import payload.",
        input_format: "One integer.",
        output_format: "One integer.",
        constraints_and_hints: "$n \\le 10$.",
      },
      samples: [{ input: "1\n", output: "1\n" }],
    }),
    "utf8",
  );

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.goto("/teach/problems/import");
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
  await expect(page.getByTestId("problem-import-teach")).toBeVisible();

  await page.getByTestId("import-file-input").setInputFiles({
    name: "org-alpha-import.json",
    mimeType: "application/json",
    buffer: sampleJson,
  });
  await expect(page.getByTestId("import-file-input")).toHaveValue(/org-alpha-import\.json$/);

  await page.locator("#acting-org-switcher").selectOption(betaVal!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.getByTestId("import-file-input")).toHaveValue("");

  await page.getByTestId("import-submit-btn").click();
  await expect(page.getByTestId("import-error-alert")).toContainText("Select a .json or .zip");
  await expect(page.getByTestId("import-report-card")).toHaveCount(0);

  let releaseDelayedImport!: () => void;
  const delayedImportGate = new Promise<void>((resolve) => {
    releaseDelayedImport = resolve;
  });
  let importRequestSeen!: () => void;
  const importSeenPromise = new Promise<void>((resolve) => {
    importRequestSeen = resolve;
  });

  const abortedImportUrls: string[] = [];
  const onRequestFailed = (req: {
    url: () => string;
    failure: () => { errorText: string } | null;
  }) => {
    if (
      req.url().includes("/api/v1/teach/problems/import") &&
      req.failure()?.errorText?.includes("ABORTED")
    ) {
      abortedImportUrls.push(req.url());
    }
  };
  page.on("requestfailed", onRequestFailed);

  await page.route("**/api/v1/teach/problems/import", async (route) => {
    importRequestSeen();
    await delayedImportGate;
    await route.continue().catch(() => {});
  });

  await page.getByTestId("import-file-input").setInputFiles({
    name: "org-beta-inflight.json",
    mimeType: "application/json",
    buffer: sampleJson,
  });
  await page.getByTestId("import-submit-btn").click();
  await importSeenPromise;

  await page.locator("#acting-org-switcher").selectOption(alphaVal!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Xinghuo OI Academy");

  releaseDelayedImport();
  await page.unroute("**/api/v1/teach/problems/import");
  page.off("requestfailed", onRequestFailed);
  await page.waitForTimeout(300);

  expect(abortedImportUrls.length).toBeGreaterThan(0);
  await expect(page.getByTestId("import-file-input")).toHaveValue("");
  await expect(page.getByTestId("import-report-card")).toHaveCount(0);

  await page.goto("/admin/problems/import");
  await expect(page.getByTestId("problem-import-admin")).toBeVisible();
  await page.getByTestId("import-visibility-select").selectOption("org_only");
  await page.getByTestId("import-file-input").setInputFiles({
    name: "admin-org-draft.json",
    mimeType: "application/json",
    buffer: sampleJson,
  });
  await expect(page.getByTestId("import-file-input")).toHaveValue(/admin-org-draft\.json$/);

  await page.getByRole("button", { name: "Exit Context" }).click();
  await expect(page.getByTestId("acting-org-banner")).toHaveCount(0);
  await expect(page.getByTestId("import-file-input")).toHaveValue("");
  await expect(page.getByTestId("import-visibility-select")).toHaveValue("platform_public");
});
