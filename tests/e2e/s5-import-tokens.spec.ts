import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const ORG_ADMIN_USERNAME = process.env.E2E_ORG_ADMIN_USERNAME || "e2e_org_admin_a";
const TEACHER_USERNAME = process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a";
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

test("Org Admin issues Import API Token, pushes problem via Bearer endpoint, verifies Test Bundle, and revokes token", async ({
  page,
  request,
}) => {
  const suffix = Date.now().toString(36).slice(-6);
  const tokenName = `Crawler CLI ${suffix}`;
  const extId = `S5_E2E_${suffix}`;
  const problemTitle = `Bearer Imported Matrix Sum ${suffix}`;

  await loginViaUi(page, ORG_ADMIN_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/org$/);

  for (const hiddenHref of [
    "/assignments",
    "/contests",
    "/templates",
    "/discussions",
    "/org/settings",
  ]) {
    await expect(page.locator(`a[href="${hiddenHref}"]`)).toHaveCount(0);
  }

  await page.locator('a[href="/org/import-tokens"]').click();
  await expect(page).toHaveURL(/\/org\/import-tokens$/);
  await expect(page.getByTestId("import-tokens-org")).toBeVisible();

  await page.getByTestId("import-token-name-input").fill(tokenName);
  await page.getByTestId("import-token-visibility-select").selectOption("org_only");
  await page.getByTestId("create-import-token-submit").click();

  await expect(page.getByTestId("import-token-created-modal")).toBeVisible({ timeout: 15000 });
  const plaintextToken = (await page.getByTestId("import-token-plaintext").innerText()).trim();
  expect(plaintextToken).toMatch(/^alg_imp_[A-Za-z0-9_-]{32,}$/);

  await page.getByTestId("import-token-modal-close").click();
  await expect(page.getByTestId("import-token-created-modal")).toHaveCount(0);

  const tokenRow = page.locator("tbody tr", { hasText: tokenName }).first();
  await expect(tokenRow).toBeVisible();
  await expect(tokenRow).toContainText(plaintextToken.slice(0, 16));
  await expect(tokenRow).toContainText("active");

  const zipBuffer = createStoreZipBuffer([
    {
      name: "problems.json",
      data: Buffer.from(
        JSON.stringify({
          schema_version: "1.0",
          problems: [
            {
              source_platform: "codeforces",
              external_id: extId,
              statement_language: "en",
              title: problemTitle,
              difficulty: "easy",
              time_limit_ms: 1000,
              memory_limit_kb: 262144,
              statement: {
                description: "Compute the sum of two integers $a$ and $b$.",
                input_format: "Two integers $a$ and $b$.",
                output_format: "Single integer $a + b$.",
                constraints_and_hints: "$1 \\le a, b \\le 10^9$.",
              },
              samples: [{ input: "7 8\n", output: "15\n" }],
            },
          ],
        }),
        "utf8",
      ),
    },
    { name: `testcases/${extId}/1.in`, data: Buffer.from("7 8\n", "utf8") },
    { name: `testcases/${extId}/1.out`, data: Buffer.from("15\n", "utf8") },
  ]);

  const pushRes = await request.post("/api/v1/import/problems", {
    headers: { Authorization: `Bearer ${plaintextToken}` },
    multipart: {
      file: {
        name: "crawler-batch.zip",
        mimeType: "application/zip",
        buffer: zipBuffer,
      },
    },
  });
  expect(pushRes.status()).toBe(200);
  const pushJson = await pushRes.json();
  expect(pushJson.created).toBe(1);
  expect(pushJson.items[0].has_test_bundle).toBe(true);
  const problemCode: string = pushJson.items[0].problem_code;
  expect(problemCode).toMatch(/^P\d+$/);

  await page.goto(`/teach/problems?bundle=${encodeURIComponent(problemCode)}`);
  await expect(page.getByTestId("test-bundle-panel")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("bundle-version-row-1")).toContainText("imported");
  await expect(page.getByTestId("verify-active-bundle-btn")).toBeVisible();

  await page.getByTestId("verify-active-bundle-btn").click();
  await expect(page.getByTestId("active-bundle-verified-badge")).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId("active-bundle-verified-badge")).toContainText(ORG_ADMIN_USERNAME);

  await page.reload();
  await expect(page.getByTestId("active-bundle-verified-badge")).toBeVisible({ timeout: 15000 });

  await page.goto("/org/import-tokens");
  const updatedRow = page.locator("tbody tr", { hasText: tokenName }).first();
  await expect(updatedRow).toBeVisible();
  await expect(updatedRow).not.toContainText("Never used");

  await updatedRow.getByRole("button", { name: "Revoke" }).click();
  await expect(updatedRow).toContainText("revoked", { timeout: 15000 });

  const postRevokeRes = await request.post("/api/v1/import/problems", {
    headers: { Authorization: `Bearer ${plaintextToken}` },
    data: {
      schema_version: "1.0",
      problems: [
        {
          source_platform: "codeforces",
          external_id: `${extId}_AFTER_REVOKE`,
          title: "Should Be Rejected",
          time_limit_ms: 1000,
          memory_limit_kb: 262144,
          statement: {
            description: "x",
            input_format: "x",
            output_format: "x",
            constraints_and_hints: "x",
          },
          samples: [{ input: "1\n", output: "1\n" }],
        },
      ],
    },
  });
  expect(postRevokeRes.status()).toBe(401);
});

test("Super Admin clears one-time Import API Token modal when switching X-Acting-Org-Id", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);
  const suffix = Date.now().toString(36).slice(-6);

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  for (const hiddenHref of [
    "/assignments",
    "/contests",
    "/templates",
    "/discussions",
    "/admin/governance",
    "/admin/system",
  ]) {
    await expect(page.locator(`a[href="${hiddenHref}"]`)).toHaveCount(0);
  }

  await page.locator('a[href="/admin/import-tokens"]').click();
  await expect(page).toHaveURL(/\/admin\/import-tokens$/);
  await expect(page.getByTestId("import-tokens-admin")).toBeVisible();

  await page.goto("/org/import-tokens");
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
  await expect(page.getByTestId("import-tokens-org")).toBeVisible();

  const alphaTokenName = `Alpha Switch Token ${suffix}`;
  await page.getByTestId("import-token-name-input").fill(alphaTokenName);
  await page.getByTestId("create-import-token-submit").click();
  await expect(page.getByTestId("import-token-created-modal")).toBeVisible({ timeout: 15000 });

  await page.locator("#acting-org-switcher").selectOption(betaVal!);
  await expect(page.getByTestId("acting-org-banner")).toContainText("Haidian Algo Club");
  await expect(page.getByTestId("import-token-created-modal")).toHaveCount(0);
  await expect(page.getByTestId("import-tokens-org")).not.toContainText(alphaTokenName);
});

test("Teacher cannot access Org Import API Tokens route", async ({ page }) => {
  await loginViaUi(page, TEACHER_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/teach$/);
  await page.goto("/org/import-tokens");
  await expect(page).toHaveURL(/\/403/);
});
