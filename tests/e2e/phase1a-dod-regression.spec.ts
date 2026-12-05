import { readFile } from "node:fs/promises";
import { deflateSync } from "node:zlib";

import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";

const FORBIDDEN_UNSHIPPED_PREFIXES = [
  "/templates",
  "/discussions",
  "/teach/board",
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

function createRealPngBuffer(width = 20, height = 20): Buffer {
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
      row[1 + x * 3] = 0x25;
      row[1 + x * 3 + 1] = 0x63;
      row[1 + x * 3 + 2] = 0xeb;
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

async function assertNoUnshippedChrome(page: Page): Promise<void> {
  const hrefs = await page.locator("a[href]").evaluateAll((els) =>
    els.map((el) => el.getAttribute("href") || ""),
  );
  for (const href of hrefs) {
    for (const forbidden of FORBIDDEN_UNSHIPPED_PREFIXES) {
      expect(href.startsWith(forbidden), `unexpected unshipped nav link: ${href}`).toBe(false);
    }
  }
  const bodyText = await page.locator("body").innerText();
  expect(bodyText).not.toMatch(/coming soon/i);
  expect(bodyText).not.toMatch(/phase 1a shell route/i);
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]'),
  ).toBeVisible({ timeout: 25000 });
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

test("Phase 1A Core MVP End-to-End DoD Regression (S2 -> S3 -> S4 -> /profile/[username])", async ({
  browser,
}) => {
  test.setTimeout(180000);
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:80";
  const suffix = Date.now().toString(36).slice(-6);
  const orgName = `Phase1A DoD Academy ${suffix}`;
  const orgSlug = `p1a-dod-${suffix}`;
  const orgAdminUser = `dod_oa_${suffix}`;
  const orgAdminPass = `DodOrgAdmin#${suffix}9`;
  const className = `NOIP DoD Class ${suffix}`;
  const stu1User = `dod_stu1_${suffix}`;
  const stu2User = `dod_stu2_${suffix}`;
  const stu1Pass = `DodStu1#${suffix}9`;
  const extId = `DODZIP_${suffix}`;
  const problemTitle = `DoD Grid Sum ${suffix}`;

  const adminCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const teacherCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const studentCtx = await browser.newContext({ baseURL, acceptDownloads: true });

  try {
    const adminPage = await adminCtx.newPage();
    const teacherPage = await teacherCtx.newPage();
    const studentPage = await studentCtx.newPage();

    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);
    await assertNoUnshippedChrome(adminPage);

    await adminPage.goto("/admin/orgs");
    await adminPage.getByLabel("Organization Name").fill(orgName);
    await adminPage.getByLabel("Organization Slug").fill(orgSlug);
    await adminPage.getByLabel("IANA Timezone").fill("Asia/Shanghai");
    await adminPage.getByLabel("Initial Org Admin Username").fill(orgAdminUser);
    await adminPage.getByLabel("Initial Org Admin Display Name").fill("Coach Dod");
    await adminPage.getByTestId("create-organization-submit").click();

    await expect(adminPage.getByTestId("credential-receipt-panel")).toBeVisible();
    const orgAdminTempPass = (
      await adminPage.getByTestId(`receipt-password-${orgAdminUser}`).innerText()
    ).trim();
    expect(orgAdminTempPass.length).toBeGreaterThanOrEqual(8);

    const orgRow = adminPage.getByTestId(`admin-org-row-${orgSlug}`);
    await expect(orgRow).toBeVisible();
    await orgRow.getByRole("button", { name: "Enter Context" }).click();
    const banner = adminPage.getByTestId("acting-org-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText("X-Acting-Org-Id:");
    await expect(banner).toContainText(orgName);
    await assertNoUnshippedChrome(adminPage);
    await banner.getByRole("button", { name: "Exit Context" }).click();
    await expect(banner).toHaveCount(0);

    await loginViaUi(teacherPage, orgAdminUser, orgAdminTempPass);
    await expect(teacherPage).toHaveURL(/\/change-password/);
    await teacherPage.getByLabel("Current password").fill(orgAdminTempPass);
    await teacherPage.getByLabel("New password", { exact: true }).fill(orgAdminPass);
    await teacherPage.getByLabel("Confirm new password").fill(orgAdminPass);
    await teacherPage.getByRole("button", { name: "Update Password" }).click();
    await expect(teacherPage).toHaveURL(/\/org$/);
    await assertNoUnshippedChrome(teacherPage);

    await teacherPage.goto("/org/classes");
    await teacherPage.getByLabel("Class Name", { exact: true }).fill(className);
    await teacherPage.getByTestId("create-class-submit").click();
    await expect(teacherPage.getByRole("heading", { name: className })).toBeVisible();

    await teacherPage.goto("/teach/classes");
    const csvRoster = [
      "username,display_name,initial_password",
      `${stu1User},Alice DoD,`,
      `${stu2User},Bob DoD,BobDodPass#2026`,
    ].join("\n");
    await teacherPage.getByTestId("bulk-import-file-input").setInputFiles({
      name: "dod-roster.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(csvRoster, "utf-8"),
    });
    await teacherPage.getByTestId("bulk-import-submit").click();
    await expect(teacherPage.getByTestId("bulk-import-summary")).toContainText("Created: 2");
    const stu1TempPass = (
      await teacherPage.getByTestId(`receipt-password-${stu1User}`).innerText()
    ).trim();
    await expect(teacherPage.getByTestId(`teach-roster-row-${stu1User}`)).toBeVisible();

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
                title: problemTitle,
                lang: "en",
                difficulty: "easy",
                time_limit_ms: 1000,
                memory_limit_kb: 262144,
                topic_tags: ["segment-tree"],
                statement: {
                  description: `Compute $a + b$. <script>window.__dodXss = true;</script>\n\n![grid](assets/${extId}/grid.png)`,
                  input_format: "Two integers $a$ and $b$.",
                  output_format: "Output $a + b$.",
                  constraints_and_hints: "$1 \\le a, b \\le 10^9$.",
                },
                samples: [
                  { input: "2 3\n", output: "5\n" },
                  { input: "10 25\n", output: "35\n" },
                ],
              },
            ],
          }),
          "utf8",
        ),
      },
      { name: `assets/${extId}/grid.png`, data: createRealPngBuffer(20, 20) },
    ]);

    const bundleZip = createStoreZipBuffer([
      { name: "cases/1.in", data: Buffer.from("2 3\n", "utf8") },
      { name: "cases/1.out", data: Buffer.from("5\n", "utf8") },
      { name: "cases/2.in", data: Buffer.from("10 25\n", "utf8") },
      { name: "cases/2.out", data: Buffer.from("35\n", "utf8") },
    ]);

    await teacherPage.goto("/teach/problems/import");
    await teacherPage.getByTestId("import-file-input").setInputFiles({
      name: "dod-import.zip",
      mimeType: "application/zip",
      buffer: importZip,
    });
    await teacherPage.getByTestId("import-submit-btn").click();
    await expect(teacherPage.getByTestId("import-report-card")).toBeVisible({ timeout: 15000 });
    await expect(teacherPage.getByTestId("import-count-created")).toContainText("Created: 1");

    const codeLink = teacherPage
      .getByTestId("import-item-row-0")
      .locator('a[data-testid^="import-view-"]')
      .first();
    const problemCode = (await codeLink.innerText()).trim();
    expect(problemCode).toMatch(/^P\d+$/);

    await teacherPage.getByTestId(`import-manage-bundle-${problemCode}`).click();
    await expect(teacherPage.getByTestId("test-bundle-panel")).toBeVisible();
    await teacherPage.getByTestId("bundle-file-input").setInputFiles({
      name: "testcases.zip",
      mimeType: "application/zip",
      buffer: bundleZip,
    });
    await teacherPage.getByTestId("bundle-upload-submit").click();
    await expect(teacherPage.getByTestId("bundle-feedback-alert")).toContainText("v1", {
      timeout: 15000,
    });
    await teacherPage.getByTestId("bundle-publish-btn").click();
    await expect(teacherPage.getByTestId("bundle-problem-status")).toHaveText("published");

    await teacherPage.goto("/teach/attendance");
    await teacherPage.getByTestId("attendance-title-input").fill(`DoD Roll Call ${suffix}`);
    await teacherPage.getByTestId("attendance-duration-input").fill("15");
    await teacherPage.getByTestId("attendance-grace-input").fill("5");
    await teacherPage.getByTestId("start-attendance-session-btn").click();
    await expect(teacherPage.getByTestId("attendance-session-detail")).toBeVisible();
    const checkinCode = (
      await teacherPage.getByTestId("attendance-checkin-code").innerText()
    ).trim();
    expect(checkinCode).toMatch(/^\d{6}$/);

    await loginViaUi(studentPage, stu1User, stu1TempPass);
    await expect(studentPage).toHaveURL(/\/change-password/);
    await studentPage.getByLabel("Current password").fill(stu1TempPass);
    await studentPage.getByLabel("New password", { exact: true }).fill(stu1Pass);
    await studentPage.getByLabel("Confirm new password").fill(stu1Pass);
    await studentPage.getByRole("button", { name: "Update Password" }).click();
    await expect(studentPage).toHaveURL(/\/dashboard$/);
    await assertNoUnshippedChrome(studentPage);

    await studentPage.getByTestId("daily-checkin-btn").click();
    await expect(studentPage.getByTestId("daily-fortune-card")).toBeVisible();

    const activeCard = studentPage.getByTestId("dashboard-active-attendance");
    await activeCard.locator('input[data-testid^="attendance-code-input-"]').first().fill(checkinCode);
    await activeCard.locator('button[data-testid^="attendance-checkin-submit-"]').first().click();
    await expect(activeCard).toContainText(/Checked in successfully \(present\)/i);

    await teacherPage.reload();
    await teacherPage.getByTestId(`override-status-${stu2User}`).selectOption("excused");
    await teacherPage.getByTestId(`override-note-${stu2User}`).fill("Approved absence");
    await teacherPage.getByTestId(`override-save-${stu2User}`).click();
    await expect(teacherPage.getByTestId("attendance-feedback")).toContainText("audit logged");
    const [classCsvDownload] = await Promise.all([
      teacherPage.waitForEvent("download"),
      teacherPage.getByTestId("attendance-export-csv-btn").click(),
    ]);
    const classCsvPath = await classCsvDownload.path();
    expect(classCsvPath).toBeTruthy();
    const classCsvText = await readFile(classCsvPath!, "utf-8");
    expect(classCsvText).toContain(stu1User);
    expect(classCsvText).toContain("100.0%");

    await studentPage.goto(`/problems/${problemCode}`);
    await expect(studentPage.getByTestId("problem-detail-title")).toHaveText(problemTitle);
    const xssFired = await studentPage.evaluate(
      () => (window as unknown as { __dodXss?: boolean }).__dodXss === true,
    );
    expect(xssFired).toBe(false);
    await expect(studentPage.locator('[data-testid="problem-description-section"] .katex').first()).toBeVisible();
    const problemImg = studentPage
      .locator('[data-testid="problem-description-section"] img.md-img')
      .first();
    await expect(problemImg).toBeVisible();
    await expect
      .poll(async () => problemImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0))
      .toBe(true);

    await waitForMonacoReady(studentPage);
    await expect(studentPage.getByTestId("problem-lazy-file-label")).toContainText(
      `Problems/${problemCode}_solution`,
    );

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

    await studentPage.getByTestId("custom-run-sample-fill-0").click();
    await expect(studentPage.getByTestId("custom-run-stdin")).toHaveValue("2 3\n");
    await expect(studentPage.getByTestId("custom-run-expected-output")).toHaveValue("5\n");
    await setMonacoSource(studentPage, acSource);
    await studentPage.getByTestId("custom-run-btn").click();
    await expect(studentPage.getByTestId("custom-run-status-badge")).toHaveText("OK", {
      timeout: 25000,
    });
    await expect(studentPage.getByTestId("custom-run-diff-badge")).toHaveText("Match");

    await studentPage.getByTestId("problem-submit-btn").click();
    await expect(studentPage.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 30000,
    });
    await expect(studentPage.getByTestId("problem-detail-user-status")).toHaveText("AC");

    await studentPage.goto("/workspace");
    await expect(studentPage.getByRole("heading", { name: "Coding Workspace" })).toBeVisible();
    const fileName = `dod_ws_${suffix}.cpp`;
    await studentPage.getByTestId("workspace-new-file-btn").click();
    await studentPage.getByTestId("ws-modal-name-input").fill(fileName);
    await studentPage.getByTestId("ws-modal-confirm-btn").click();
    const wsRow = studentPage.locator(`[data-node-name="${fileName}"]`);
    await expect(wsRow).toBeVisible();
    const wsFileId = (await wsRow.getAttribute("data-testid"))!.replace("ws-node-", "");
    await waitForMonacoReady(studentPage);

    const studentTab2 = await studentCtx.newPage();
    await studentTab2.goto(`/workspace?file=${wsFileId}`);
    await waitForMonacoReady(studentTab2);

    await setMonacoSource(studentPage, "// v2 from tab1\nint main() { return 0; }\n");
    await expect(studentPage.getByTestId("workspace-save-indicator")).toHaveText(
      "Unsaved changes",
      { timeout: 10000 },
    );
    const tab1SaveResp = studentPage.waitForResponse(
      (resp) =>
        resp.url().includes(`/api/v1/workspace/files/${wsFileId}`) &&
        resp.request().method() === "PUT" &&
        resp.status() === 200,
    );
    await studentPage.getByTestId("workspace-save-btn").click();
    await tab1SaveResp;
    await expect(studentPage.getByTestId("workspace-save-indicator")).toHaveText("Saved", {
      timeout: 10000,
    });

    await setMonacoSource(studentTab2, "// conflicting edit from tab2\nint main() { return 1; }\n");
    await expect(studentTab2.getByTestId("workspace-save-indicator")).toHaveText(
      "Unsaved changes",
      { timeout: 10000 },
    );
    await studentTab2.getByTestId("workspace-save-btn").click();
    await expect(studentTab2.getByTestId("workspace-conflict-bar")).toBeVisible({ timeout: 10000 });
    await studentTab2.getByTestId("conflict-load-latest-btn").click();
    await expect(studentTab2.getByTestId("workspace-conflict-bar")).toHaveCount(0);
    await studentTab2.close();

    await studentPage.getByTestId(`ws-action-delete-${wsFileId}`).click();
    await expect(wsRow).toHaveCount(0);
    await studentPage.getByTestId("workspace-tab-trash").click();
    await expect(studentPage.getByTestId(`ws-trash-item-${wsFileId}`)).toBeVisible();
    await studentPage.getByTestId(`ws-trash-restore-${wsFileId}`).click();
    await studentPage.getByTestId("workspace-tab-files").click();
    await expect(wsRow).toBeVisible();

    await studentPage.goto("/dashboard");
    await expect(studentPage.getByTestId("dashboard-distinct-ac-count")).toHaveText("1");
    await expect(studentPage.getByTestId("dashboard-recent-submissions")).toContainText(problemCode);

    await studentPage.getByTestId("nav-my-profile-link").click();
    await expect(studentPage).toHaveURL(new RegExp(`/profile/${stu1User}$`));
    await assertNoUnshippedChrome(studentPage);
    await expect(studentPage.getByTestId("profile-distinct-ac-count")).toHaveText("1");
    await expect(studentPage.getByTestId("profile-diff-easy")).toHaveText("1");
    await expect(studentPage.getByTestId("profile-submissions-365d")).toHaveText("1");
    await expect(studentPage.getByTestId("profile-heatmap-365d")).toBeVisible();
    await expect(studentPage.getByTestId("profile-topic-mastery")).toBeVisible();
    await expect(studentPage.getByTestId("profile-topic-row-data-structures")).toBeVisible();
    await expect(studentPage.getByTestId("profile-attendance-rate")).toHaveText("100.0%");
    await expect(studentPage.getByTestId("profile-checkin-total")).toContainText("1 total days");
    await expect(studentPage.getByTestId("profile-management-bar")).toHaveCount(0);

    await studentPage.getByTestId("profile-edit-toggle-btn").click();
    await expect(studentPage.getByTestId("profile-self-edit-panel")).toBeVisible();
    const updatedBio = `Phase 1A DoD verified learner ${suffix}`;
    await studentPage.getByTestId("profile-edit-bio-input").fill(updatedBio);
    await studentPage.getByTestId("profile-edit-save-btn").click();
    await expect(studentPage.getByTestId("profile-bio-text")).toHaveText(updatedBio);

    const openSubBtn = studentPage
      .locator('[data-testid^="profile-submission-open-"]')
      .first();
    await openSubBtn.click();
    await expect(studentPage.getByTestId("submission-detail-drawer")).toBeVisible();
    await expect(studentPage.getByTestId("submission-detail-verdict")).toHaveText("AC");
    await studentPage.getByTestId("submission-detail-close").click();

    await teacherPage.goto(`/profile/${stu1User}`);
    await expect(teacherPage.getByTestId("profile-analytics-view")).toBeVisible();
    await expect(teacherPage.getByTestId("profile-management-bar")).toBeVisible();
    await expect(teacherPage.getByTestId("profile-bio-text")).toHaveText(updatedBio);
    await expect(teacherPage.getByTestId("profile-distinct-ac-count")).toHaveText("1");

    const [studentCsvDownload] = await Promise.all([
      teacherPage.waitForEvent("download"),
      teacherPage.getByTestId("profile-manage-export-csv-btn").click(),
    ]);
    expect(studentCsvDownload.suggestedFilename()).toBe(`student-${stu1User}-report.csv`);
    const studentCsvPath = await studentCsvDownload.path();
    expect(studentCsvPath).toBeTruthy();
    const studentCsvText = await readFile(studentCsvPath!, "utf-8");
    expect(studentCsvText).toContain(stu1User);
    expect(studentCsvText).toContain("100.0%");
    expect(studentCsvText).toContain(problemCode);

    await teacherPage.getByTestId("profile-manage-override-toggle").click();
    await expect(teacherPage.getByTestId("profile-override-attendance-form")).toBeVisible();
    await teacherPage.getByTestId("profile-override-status-select").selectOption("late");
    await teacherPage.getByTestId("profile-override-note-input").fill("Late check-in adjustment");
    await teacherPage.getByTestId("profile-override-submit-btn").click();
    await expect(teacherPage.getByTestId("profile-attendance-late")).toHaveText("1");
    await expect(teacherPage.getByTestId("profile-attendance-rate")).toHaveText("100.0%");

    await teacherPage.getByTestId("profile-manage-reset-password-btn").click();
    await expect(teacherPage.getByTestId("credential-receipt-panel")).toBeVisible();
    await expect(teacherPage.getByTestId(`receipt-password-${stu1User}`)).toBeVisible();
  } finally {
    await adminCtx.close();
    await teacherCtx.close();
    await studentCtx.close();
  }
});
