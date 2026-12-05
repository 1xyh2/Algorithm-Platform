import fs from "node:fs";

import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";

const FORBIDDEN_PHASE3_HREFS = ["/templates", "/discussions", "/teach/board"];
const FORBIDDEN_PHASE3_LABELS = ["Teaching Board", "Code Templates", "Discussions"];

const AC_ADD_CPP_SOURCE = [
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

const WA_CPP_SOURCE = [
  "#include <iostream>",
  "int main() {",
  "    long long a = 0, b = 0;",
  "    if (std::cin >> a >> b) {",
  '        std::cout << (a + b + 99) << "\\n";',
  "    }",
  "    return 0;",
  "}",
  "",
].join("\n");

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

function makeAddBundleZip(): Buffer {
  return createStoreZipBuffer([
    { name: "cases/1.in", data: Buffer.from("2 3\n", "utf8") },
    { name: "cases/1.out", data: Buffer.from("5\n", "utf8") },
    { name: "cases/2.in", data: Buffer.from("10 25\n", "utf8") },
    { name: "cases/2.out", data: Buffer.from("35\n", "utf8") },
  ]);
}

function makeMulBundleZip(): Buffer {
  return createStoreZipBuffer([
    { name: "cases/1.in", data: Buffer.from("2 3\n", "utf8") },
    { name: "cases/1.out", data: Buffer.from("6\n", "utf8") },
    { name: "cases/2.in", data: Buffer.from("10 25\n", "utf8") },
    { name: "cases/2.out", data: Buffer.from("250\n", "utf8") },
  ]);
}

function formatLocalDateTimeInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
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

async function assertPhase2NavAndNoPhase3Chrome(
  page: Page,
  opts: { expectTeachSubnav?: boolean } = {},
): Promise<void> {
  const topNav = page.locator('nav[aria-label="Primary navigation"]');
  await expect(topNav.locator('a[href="/assignments"]')).toHaveText("Assignments");
  await expect(topNav.locator('a[href="/contests"]')).toHaveText("Contests");

  if (opts.expectTeachSubnav) {
    const subNav = page.locator('nav[aria-label="Section navigation"]');
    await expect(subNav.locator('a[href="/teach/assignments"]')).toHaveText(
      "Assignments & Contests",
    );
  }

  for (const forbiddenHref of FORBIDDEN_PHASE3_HREFS) {
    await expect(page.locator(`a[href="${forbiddenHref}"]`)).toHaveCount(0);
  }
  for (const forbiddenLabel of FORBIDDEN_PHASE3_LABELS) {
    await expect(page.getByRole("link", { name: forbiddenLabel, exact: true })).toHaveCount(0);
  }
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

async function createProblemWithBundle(
  teacherPage: Page,
  opts: {
    title: string;
    visibility: "org_only" | "private";
    bundleZip: Buffer;
    publish: boolean;
  },
): Promise<{ id: number; problemCode: string }> {
  const createRes = await teacherPage.request.post("/api/v1/teach/problems", {
    data: {
      visibility: opts.visibility,
      difficulty: "easy",
      time_limit_ms: 1000,
      memory_limit_kb: 262144,
      statements: [
        {
          lang: "en",
          title: opts.title,
          description_md: "Read two integers $a$ and $b$ and print $a + b$.",
          input_format_md: "Two space-separated integers $a$ and $b$.",
          output_format_md: "Print one integer $a + b$.",
          constraints_and_hints_md: "$1 \\le a, b \\le 10^9$.",
          samples: [{ input: "2 3\n", output: "5\n" }],
        },
      ],
    },
  });
  expect(createRes.status(), await createRes.text()).toBe(201);
  const created = (await createRes.json()) as { id: number; problem_code: string };

  const uploadRes = await teacherPage.request.post(
    `/api/v1/teach/problems/${created.problem_code}/test-bundles`,
    {
      multipart: {
        file: {
          name: "bundle-v1.zip",
          mimeType: "application/zip",
          buffer: opts.bundleZip,
        },
      },
    },
  );
  expect(uploadRes.status(), await uploadRes.text()).toBe(201);

  if (opts.publish) {
    const pubRes = await teacherPage.request.post(
      `/api/v1/teach/problems/${created.problem_code}/publish`,
    );
    expect(pubRes.status(), await pubRes.text()).toBe(200);
  }

  return { id: created.id, problemCode: created.problem_code };
}

async function waitForContestFinalized(
  teacherPage: Page,
  contestId: string,
  timeoutMs = 95_000,
): Promise<void> {
  await expect
    .poll(
      async () => {
        const res = await teacherPage.request.get(`/api/v1/teach/contests/${contestId}`);
        if (res.status() !== 200) return "error";
        return ((await res.json()) as { status: string }).status;
      },
      {
        timeout: timeoutMs,
        intervals: [1000, 1500, 2000],
        message: `Expected contest ${contestId} to reach finalized status`,
      },
    )
    .toBe("finalized");
}

test("Phase 2 Assignments, Contests, Exam Mode & Profile Desensitization End-to-End DoD Regression", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:80";
  const suffix = Date.now().toString(36).slice(-6);
  const orgName = `Phase2 DoD Academy ${suffix}`;
  const orgSlug = `p2-dod-${suffix}`;
  const orgAdminUser = `p2_oa_${suffix}`;
  const orgAdminPass = `P2OrgAdmin#${suffix}9`;
  const teacherUser = `p2_t_${suffix}`;
  const teacherPass = `P2Teacher#${suffix}9`;
  const stu1User = `p2_s1_${suffix}`;
  const stu2User = `p2_s2_${suffix}`;
  const stu3User = `p2_s3_${suffix}`;
  const studentPass = `P2Student#${suffix}9`;

  const adminCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const orgAdminCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const teacherCtx = await browser.newContext({ baseURL, acceptDownloads: true });
  const stu1Dev1Ctx = await browser.newContext({ baseURL });
  const stu1Dev2Ctx = await browser.newContext({ baseURL });
  const stu2Ctx = await browser.newContext({ baseURL });

  try {
    const adminPage = await adminCtx.newPage();
    const orgAdminPage = await orgAdminCtx.newPage();
    const teacherPage = await teacherCtx.newPage();
    const stu1Page = await stu1Dev1Ctx.newPage();
    const stu1Dev2Page = await stu1Dev2Ctx.newPage();
    const stu2Page = await stu2Ctx.newPage();

    const pageErrors: string[] = [];
    for (const p of [adminPage, orgAdminPage, teacherPage, stu1Page, stu1Dev2Page, stu2Page]) {
      p.on("pageerror", (err) => pageErrors.push(err.message));
    }

    await loginViaUi(adminPage, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
    await expect(adminPage).toHaveURL(/\/admin$/);
    await assertPhase2NavAndNoPhase3Chrome(adminPage);

    await adminPage.goto("/admin/orgs");
    await adminPage.getByLabel("Organization Name").fill(orgName);
    await adminPage.getByLabel("Organization Slug").fill(orgSlug);
    await adminPage.getByLabel("IANA Timezone").fill("Asia/Shanghai");
    await adminPage.getByLabel("Initial Org Admin Username").fill(orgAdminUser);
    await adminPage.getByLabel("Initial Org Admin Display Name").fill("Org Admin P2");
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
    await assertPhase2NavAndNoPhase3Chrome(orgAdminPage);

    const createTeacherRes = await orgAdminPage.request.post("/api/v1/org/teachers", {
      data: {
        username: teacherUser,
        display_name: "Teacher P2",
        initial_password: `Init${teacherPass}`,
      },
    });
    expect(createTeacherRes.status()).toBe(201);
    const teacherId = ((await createTeacherRes.json()) as { user: { id: number } }).user.id;

    const createStu = async (uname: string, display: string): Promise<number> => {
      const res = await orgAdminPage.request.post("/api/v1/org/students", {
        data: {
          username: uname,
          display_name: display,
          initial_password: `Init${studentPass}`,
        },
      });
      expect(res.status()).toBe(201);
      return ((await res.json()) as { user: { id: number } }).user.id;
    };

    const stu1Id = await createStu(stu1User, "Student One P2");
    const stu2Id = await createStu(stu2User, "Student Two P2");
    const stu3Id = await createStu(stu3User, "Student Individual P2");

    const createClass = async (name: string): Promise<number> => {
      const res = await orgAdminPage.request.post("/api/v1/org/classes", { data: { name } });
      expect(res.status()).toBe(201);
      return ((await res.json()) as { id: number }).id;
    };

    const classAlphaId = await createClass(`P2 Class Alpha ${suffix}`);
    const classBetaId = await createClass(`P2 Class Beta ${suffix}`);

    for (const cid of [classAlphaId, classBetaId]) {
      const assignRes = await orgAdminPage.request.post(`/api/v1/org/classes/${cid}/teachers`, {
        data: { teacher_id: teacherId, is_lead: true },
      });
      expect(assignRes.status()).toBe(200);
    }
    expect(
      (
        await orgAdminPage.request.post(`/api/v1/org/classes/${classAlphaId}/students`, {
          data: { student_id: stu1Id },
        })
      ).status(),
    ).toBe(200);
    expect(
      (
        await orgAdminPage.request.post(`/api/v1/org/classes/${classBetaId}/students`, {
          data: { student_id: stu2Id },
        })
      ).status(),
    ).toBe(200);

    await loginWithPasswordSetup(
      teacherPage,
      teacherUser,
      `Init${teacherPass}`,
      teacherPass,
      /\/teach$/,
    );
    await assertPhase2NavAndNoPhase3Chrome(teacherPage, { expectTeachSubnav: true });

    await loginWithPasswordSetup(
      stu1Page,
      stu1User,
      `Init${studentPass}`,
      studentPass,
      /\/dashboard$/,
    );
    await assertPhase2NavAndNoPhase3Chrome(stu1Page);

    await loginWithPasswordSetup(
      stu2Page,
      stu2User,
      `Init${studentPass}`,
      studentPass,
      /\/dashboard$/,
    );

    const addZip = makeAddBundleZip();
    const probPre = await createProblemWithBundle(teacherPage, {
      title: `P2 Assignment Pre-AC ${suffix}`,
      visibility: "org_only",
      bundleZip: addZip,
      publish: true,
    });
    const probOnTime = await createProblemWithBundle(teacherPage, {
      title: `P2 Assignment On-Time ${suffix}`,
      visibility: "org_only",
      bundleZip: addZip,
      publish: true,
    });
    const probLate = await createProblemWithBundle(teacherPage, {
      title: `P2 Assignment Late ${suffix}`,
      visibility: "org_only",
      bundleZip: addZip,
      publish: true,
    });
    const privCfA = await createProblemWithBundle(teacherPage, {
      title: `P2 Secret CF Problem A ${suffix}`,
      visibility: "private",
      bundleZip: addZip,
      publish: false,
    });
    const privCfB = await createProblemWithBundle(teacherPage, {
      title: `P2 Secret CF Problem B ${suffix}`,
      visibility: "private",
      bundleZip: addZip,
      publish: false,
    });
    const privExamA = await createProblemWithBundle(teacherPage, {
      title: `P2 Secret Exam OI Problem ${suffix}`,
      visibility: "private",
      bundleZip: addZip,
      publish: false,
    });

    await stu1Page.goto(`/problems/${probPre.problemCode}`);
    await expect(stu1Page.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("problem-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    await teacherPage.locator('a[href="/teach/assignments"]').first().click();
    await expect(teacherPage).toHaveURL(/\/teach\/assignments$/);
    await expect(teacherPage.getByTestId("teach-assignments-view")).toBeVisible();

    await teacherPage.getByTestId("assignment-create-toggle-btn").click();
    await teacherPage.getByTestId("assignment-title-input").fill(`P2 Multi-Target HW ${suffix}`);
    await teacherPage
      .getByTestId("assignment-description-input")
      .fill("Multi-class plus individual student soft-deadline assignment");
    await teacherPage
      .getByTestId("assignment-due-at-input")
      .fill(formatLocalDateTimeInput(new Date(Date.now() + 2 * 60 * 60 * 1000)));
    await expect(teacherPage.getByTestId("assignment-hard-deadline-checkbox")).not.toBeChecked();

    await teacherPage.getByTestId(`create-target-class-${classAlphaId}`).check();
    await teacherPage.getByTestId(`create-target-class-${classBetaId}`).check();
    await teacherPage.getByTestId(`create-target-student-${stu3Id}`).check();

    await teacherPage.getByTestId(`create-add-problem-${probPre.problemCode}`).click();
    await teacherPage.getByTestId(`create-add-problem-${probOnTime.problemCode}`).click();
    await teacherPage.getByTestId(`create-add-problem-${probLate.problemCode}`).click();
    await teacherPage.getByTestId("assignment-create-submit-btn").click();

    await expect(teacherPage).toHaveURL(/\/teach\/assignments\/\d+$/, { timeout: 15000 });
    const assignmentId = teacherPage.url().split("/").pop()!;

    await teacherPage.getByTestId("assignment-publish-btn").click();
    await expect(teacherPage.getByTestId("assignment-status-badge")).toHaveText("Published", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("assignment-matrix-table")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("matrix-total-students")).toHaveText("3");
    await expect(
      teacherPage.getByTestId(`matrix-cell-${stu1User}-${probPre.problemCode}`),
    ).toHaveAttribute("data-cell-status", "pre_assigned_ac");
    await expect(
      teacherPage.getByTestId(`matrix-cell-${stu2User}-${probPre.problemCode}`),
    ).toHaveAttribute("data-cell-status", "not_started");
    await expect(
      teacherPage.getByTestId(`matrix-cell-${stu3User}-${probPre.problemCode}`),
    ).toHaveAttribute("data-cell-status", "not_started");

    await stu1Page.locator('a[href="/assignments"]').first().click();
    await expect(stu1Page).toHaveURL(/\/assignments$/);
    await expect(stu1Page.getByTestId(`student-assignment-card-${assignmentId}`)).toBeVisible({
      timeout: 15000,
    });
    await stu1Page.getByTestId(`student-open-assignment-${assignmentId}`).click();
    await expect(stu1Page).toHaveURL(new RegExp(`/assignments/${assignmentId}$`));
    await expect(
      stu1Page.getByTestId(`student-assignment-problem-${probPre.problemCode}`),
    ).toHaveAttribute("data-cell-status", "pre_assigned_ac");

    await stu1Page.getByTestId(`student-solve-problem-${probOnTime.problemCode}`).click();
    await expect(stu1Page).toHaveURL(new RegExp(`/problems/${probOnTime.problemCode}`));
    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("problem-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    const softCutoffIso = new Date(Date.now() + 1000).toISOString();
    const patchDueRes = await teacherPage.request.patch(`/api/v1/teach/assignments/${assignmentId}`, {
      data: { due_at: softCutoffIso, hard_deadline: false },
    });
    expect(patchDueRes.status(), await patchDueRes.text()).toBe(200);
    await stu1Page.waitForTimeout(2200);

    await stu1Page.goto(`/problems/${probLate.problemCode}`);
    await expect(stu1Page.getByTestId("problem-statement-panel")).toBeVisible({ timeout: 15000 });
    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("problem-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    await teacherPage.getByTestId("matrix-refresh-btn").click();
    await expect(
      teacherPage.getByTestId(`matrix-cell-${stu1User}-${probPre.problemCode}`),
    ).toHaveAttribute("data-cell-status", "pre_assigned_ac", { timeout: 15000 });
    const onTimeCell = teacherPage.getByTestId(`matrix-cell-${stu1User}-${probOnTime.problemCode}`);
    await expect(onTimeCell).toHaveAttribute("data-cell-status", "on_time_ac", { timeout: 15000 });
    await expect(
      teacherPage.getByTestId(`matrix-cell-${stu1User}-${probLate.problemCode}`),
    ).toHaveAttribute("data-cell-status", "late_ac", { timeout: 15000 });

    await onTimeCell.click();
    await expect(teacherPage.getByTestId("assignment-cell-drawer")).toBeVisible();
    await expect(teacherPage.getByTestId("cell-drawer-source-code")).toContainText(
      "std::cout << (a + b)",
      { timeout: 15000 },
    );
    await teacherPage.getByTestId("assignment-cell-drawer-close").click();

    const csvRespPromise = teacherPage.waitForResponse(
      (resp) =>
        resp.url().includes(`/api/v1/teach/assignments/${assignmentId}/matrix/export.csv`) &&
        resp.status() === 200,
    );
    const csvDownloadPromise = teacherPage.waitForEvent("download");
    await teacherPage.getByTestId("assignment-export-csv-btn").click();
    const [, csvDownload] = await Promise.all([csvRespPromise, csvDownloadPromise]);
    expect(csvDownload.suggestedFilename()).toBe(`assignment-${assignmentId}-matrix.csv`);
    const csvPath = await csvDownload.path();
    expect(csvPath).toBeTruthy();
    const csvBuf = fs.readFileSync(csvPath!);
    expect(csvBuf.subarray(0, 3).equals(Buffer.from([0xef, 0xbb, 0xbf]))).toBe(true);
    const csvText = csvBuf.toString("utf-8");
    expect(csvText).toContain(stu1User);
    expect(csvText).toContain(stu2User);
    expect(csvText).toContain(stu3User);
    expect(csvText).toContain("pre_assigned_ac");
    expect(csvText).toContain("on_time_ac");
    expect(csvText).toContain("late_ac");

    await teacherPage.goto("/teach/assignments");
    await teacherPage.getByTestId("teach-tab-contests").click();
    await expect(teacherPage.getByTestId("teach-contests-panel")).toBeVisible();

    await teacherPage.getByTestId("contest-create-toggle-btn").click();
    await teacherPage.getByTestId("contest-title-input").fill(`P2 CF Freeze Round ${suffix}`);
    await teacherPage.getByTestId("contest-scoring-mode-select").selectOption("cf");
    await teacherPage.getByTestId("contest-enrollment-mode-select").selectOption("classes");
    await teacherPage
      .getByTestId("contest-start-at-input")
      .fill(formatLocalDateTimeInput(new Date(Date.now() + 10 * 60 * 1000)));
    await teacherPage
      .getByTestId("contest-end-at-input")
      .fill(formatLocalDateTimeInput(new Date(Date.now() + 70 * 60 * 1000)));
    await teacherPage.getByTestId("contest-freeze-input").fill("1");
    await teacherPage.getByTestId(`contest-target-class-${classAlphaId}`).check();
    await teacherPage.getByTestId(`contest-target-class-${classBetaId}`).check();
    await teacherPage.getByTestId(`contest-add-problem-${privCfA.problemCode}`).click();
    await teacherPage.getByTestId(`contest-add-problem-${privCfB.problemCode}`).click();
    await teacherPage.getByTestId("contest-create-submit-btn").click();

    await expect(teacherPage).toHaveURL(/\/teach\/contests\/\d+$/, { timeout: 15000 });
    const cfContestId = teacherPage.url().split("/").pop()!;

    const cfAnchorMs = Date.now();
    const cfStartMs = cfAnchorMs + 12_000;
    const cfEndMs = cfAnchorMs + 102_000;
    const cfFreezeMs = cfEndMs - 60_000;
    const cfPatchRes = await teacherPage.request.patch(`/api/v1/teach/contests/${cfContestId}`, {
      data: {
        start_at: new Date(cfStartMs).toISOString(),
        end_at: new Date(cfEndMs).toISOString(),
        freeze_minutes_before_end: 1,
      },
    });
    expect(cfPatchRes.status(), await cfPatchRes.text()).toBe(200);

    await teacherPage.reload();
    await teacherPage.getByTestId("contest-publish-btn").click();
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Upcoming", {
      timeout: 15000,
    });

    const privBankBefore = await stu1Page.request.get(`/api/v1/problems/${privCfA.problemCode}`);
    expect(privBankBefore.status()).toBe(404);
    await stu1Page.goto(`/contests/${cfContestId}`);
    await expect(stu1Page.getByTestId("contest-locked-before-start")).toBeVisible({
      timeout: 15000,
    });
    const preStartProbRes = await stu1Page.request.get(
      `/api/v1/contests/${cfContestId}/problems/A`,
    );
    expect(preStartProbRes.status()).toBe(403);

    const waitStartMs = cfStartMs - Date.now() + 1200;
    if (waitStartMs > 0) {
      await stu1Page.waitForTimeout(waitStartMs);
    }
    await stu1Page.reload();
    await expect(stu1Page.getByTestId("open-contest-problem-A")).toBeVisible({ timeout: 15000 });
    const privBankRunning = await stu1Page.request.get(`/api/v1/problems/${privCfA.problemCode}`);
    expect(privBankRunning.status()).toBe(404);

    await stu1Page.getByTestId("open-contest-problem-A").click();
    await expect(stu1Page).toHaveURL(new RegExp(`/contests/${cfContestId}/problems/A$`));
    await expect(stu1Page.getByTestId("problem-statement-panel")).toContainText(
      `P2 Secret CF Problem A ${suffix}`,
      { timeout: 15000 },
    );
    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("contest-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    const waitFreezeMs = cfFreezeMs - Date.now() + 1500;
    if (waitFreezeMs > 0) {
      await stu1Page.waitForTimeout(waitFreezeMs);
    }
    await stu1Page.goto(`/contests/${cfContestId}/problems/B`);
    await expect(stu1Page.getByTestId("problem-statement-panel")).toContainText(
      `P2 Secret CF Problem B ${suffix}`,
      { timeout: 15000 },
    );
    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("contest-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    const stuStandingsStatuses: number[] = [];
    stu1Page.on("response", (resp) => {
      if (resp.url().includes(`/api/v1/contests/${cfContestId}/standings`)) {
        stuStandingsStatuses.push(resp.status());
      }
    });
    await stu1Page.goto(`/contests/${cfContestId}/standings`);
    await expect(stu1Page.getByTestId("standings-freeze-banner")).toBeVisible({ timeout: 15000 });
    await expect(stu1Page.getByTestId("standings-view-scope")).toContainText("frozen");
    await expect(stu1Page.getByTestId(`standings-cell-${stu1Id}-A`)).toContainText(/\d+/);
    await expect(stu1Page.getByTestId(`standings-cell-${stu1Id}-B`)).toContainText("?");

    const teachStandingsStatuses: number[] = [];
    teacherPage.on("response", (resp) => {
      if (resp.url().includes(`/api/v1/contests/${cfContestId}/standings`)) {
        teachStandingsStatuses.push(resp.status());
      }
    });
    await teacherPage.goto(`/contests/${cfContestId}/standings`);
    await expect(teacherPage.getByTestId("standings-view-scope")).toContainText("live", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId(`standings-cell-${stu1Id}-B`)).toContainText(/\d+/);
    await expect(teacherPage.getByTestId(`standings-cell-${stu1Id}-B`)).not.toContainText("?");

    await expect
      .poll(() => stuStandingsStatuses.includes(304), {
        timeout: 15000,
        message: "Expected student ETag standings poll to return HTTP 304",
      })
      .toBe(true);
    await expect
      .poll(() => teachStandingsStatuses.includes(304), {
        timeout: 15000,
        message: "Expected teacher ETag standings poll to return HTTP 304",
      })
      .toBe(true);
    await expect(teacherPage.getByTestId("standings-poll-indicator")).toContainText("304 synced");

    await waitForContestFinalized(teacherPage, cfContestId, 95_000);
    await teacherPage.goto(`/teach/contests/${cfContestId}`);
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Finalized", {
      timeout: 15000,
    });

    await teacherPage.getByTestId("contest-upsolving-toggle-btn").click();
    await expect(teacherPage.getByTestId("contest-upsolving-toggle-btn")).toContainText(
      "Upsolving: ON",
      { timeout: 15000 },
    );

    await stu2Page.goto(`/contests/${cfContestId}/standings`);
    await expect(stu2Page.getByTestId("standings-status-badge")).toHaveText("Finalized", {
      timeout: 15000,
    });
    await expect(stu2Page.getByTestId(`standings-rank-${stu1Id}`)).toHaveText("1");
    await expect(stu2Page.getByTestId(`standings-rank-${stu2Id}`)).toHaveText("—");
    await expect(stu2Page.getByTestId("standings-participant-count")).toContainText(
      "Active Participants: 1",
    );

    await stu2Page.goto(`/contests/${cfContestId}`);
    await expect(stu2Page.getByTestId("contest-upsolving-badge")).toBeVisible({ timeout: 15000 });
    await stu2Page.getByTestId("open-contest-problem-A").click();
    await expect(stu2Page.getByTestId("contest-upsolving-banner")).toBeVisible({ timeout: 15000 });
    await expect(stu2Page.getByTestId("contest-submit-btn")).toHaveAttribute(
      "data-upsolving",
      "true",
    );
    await setMonacoSource(stu2Page, AC_ADD_CPP_SOURCE);
    await stu2Page.getByTestId("contest-submit-btn").click();
    await expect(stu2Page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
      timeout: 45000,
    });

    await stu2Page.goto(`/contests/${cfContestId}/standings`);
    await expect(stu2Page.getByTestId(`standings-rank-${stu2Id}`)).toHaveText("—", {
      timeout: 15000,
    });
    await expect(stu2Page.getByTestId("standings-participant-count")).toContainText(
      "Active Participants: 1",
    );

    const v2UploadRes = await teacherPage.request.post(
      `/api/v1/teach/problems/${privCfA.problemCode}/test-bundles`,
      {
        multipart: {
          file: {
            name: "bundle-v2.zip",
            mimeType: "application/zip",
            buffer: makeMulBundleZip(),
          },
        },
      },
    );
    expect(v2UploadRes.status(), await v2UploadRes.text()).toBe(201);

    await teacherPage.goto(`/teach/contests/${cfContestId}`);
    await expect(teacherPage.getByTestId("bundle-update-available-A")).toContainText("v2", {
      timeout: 15000,
    });
    await teacherPage.getByTestId("rejudge-scope-problem").check();
    await teacherPage.getByTestId("rejudge-problem-select").selectOption(String(privCfA.id));
    await teacherPage.getByTestId("rejudge-upgrade-bundle-checkbox").check();
    await teacherPage.getByTestId("contest-rejudge-submit-btn").click();

    await expect
      .poll(
        async () => {
          const stRes = await teacherPage.request.get(
            `/api/v1/teach/contests/${cfContestId}/rejudge/status`,
          );
          if (stRes.status() !== 200) return true;
          return ((await stRes.json()) as { in_progress: boolean }).in_progress;
        },
        { timeout: 60000, intervals: [500, 1000] },
      )
      .toBe(false);

    await teacherPage.reload();
    await expect(teacherPage.getByTestId("pinned-bundle-A")).toContainText("v2", {
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId("teach-contest-submissions-panel")).toContainText("WA", {
      timeout: 15000,
    });

    await teacherPage.goto("/teach/assignments");
    await teacherPage.getByTestId("teach-tab-contests").click();
    await teacherPage.getByTestId("contest-create-toggle-btn").click();
    await teacherPage.getByTestId("contest-title-input").fill(`P2 Exam OI Round ${suffix}`);
    await teacherPage.getByTestId("contest-scoring-mode-select").selectOption("oi");
    await teacherPage.getByTestId("contest-enrollment-mode-select").selectOption("classes");
    await teacherPage
      .getByTestId("contest-start-at-input")
      .fill(formatLocalDateTimeInput(new Date(Date.now() - 2 * 60 * 1000)));
    await teacherPage
      .getByTestId("contest-end-at-input")
      .fill(formatLocalDateTimeInput(new Date(Date.now() + 30 * 60 * 1000)));
    await teacherPage.getByTestId("contest-exam-mode-checkbox").check();
    await expect(teacherPage.getByTestId("contest-lock-workspace-checkbox")).toBeChecked();
    await teacherPage.getByTestId("contest-single-device-checkbox").check();
    await expect(teacherPage.getByTestId("contest-disclose-rank-checkbox")).not.toBeChecked();
    await teacherPage.getByTestId(`contest-target-class-${classAlphaId}`).check();
    await teacherPage.getByTestId(`contest-target-class-${classBetaId}`).check();
    await teacherPage.getByTestId(`contest-add-problem-${privExamA.problemCode}`).click();
    await teacherPage.getByTestId("contest-create-submit-btn").click();

    await expect(teacherPage).toHaveURL(/\/teach\/contests\/\d+$/, { timeout: 15000 });
    const examContestId = teacherPage.url().split("/").pop()!;

    const examAnchorMs = Date.now();
    const examPatchRes = await teacherPage.request.patch(`/api/v1/teach/contests/${examContestId}`, {
      data: {
        start_at: new Date(examAnchorMs - 5_000).toISOString(),
        end_at: new Date(examAnchorMs + 85_000).toISOString(),
      },
    });
    expect(examPatchRes.status(), await examPatchRes.text()).toBe(200);

    await teacherPage.reload();
    await teacherPage.getByTestId("contest-publish-btn").click();
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Running", {
      timeout: 15000,
    });

    await stu1Page.goto(`/contests/${examContestId}`);
    await expect(stu1Page.getByTestId("student-exam-mode-banner")).toBeVisible({ timeout: 15000 });
    await expect(stu1Page.getByTestId("student-open-standings-btn")).toHaveCount(0);
    const examHiddenStandings = await stu1Page.request.get(
      `/api/v1/contests/${examContestId}/standings`,
    );
    expect(examHiddenStandings.status()).toBe(403);
    expect((await examHiddenStandings.json()).code).toBe("EXAM_STANDINGS_HIDDEN");

    await stu1Page.goto("/workspace");
    await expect(stu1Page.getByTestId("workspace-exam-lock-banner")).toBeVisible({
      timeout: 15000,
    });
    await expect(stu1Page.getByTestId("workspace-ide-view")).toHaveAttribute(
      "data-tree-locked",
      "true",
    );
    await expect(stu1Page.getByTestId("monaco-code-editor")).toHaveAttribute(
      "data-tree-locked",
      "true",
    );
    const lockedTreeRes = await stu1Page.request.get("/api/v1/workspace/tree");
    expect(lockedTreeRes.status()).toBe(403);
    expect((await lockedTreeRes.json()).code).toBe("EXAM_MODE_WORKSPACE_LOCKED");

    await stu1Page.getByTestId("workspace-return-to-exam-link").click();
    await expect(stu1Page).toHaveURL(new RegExp(`/contests/${examContestId}$`), { timeout: 15000 });
    await stu1Page.getByTestId("open-contest-problem-A").click();
    await expect(stu1Page).toHaveURL(new RegExp(`/contests/${examContestId}/problems/A$`));
    await expect(stu1Page.getByTestId("contest-problem-exam-banner")).toBeVisible({
      timeout: 15000,
    });

    await setMonacoSource(stu1Page, AC_ADD_CPP_SOURCE);
    await stu1Page.getByTestId("contest-custom-run-btn").click();
    await expect(stu1Page.getByTestId("custom-run-status-badge")).toHaveAttribute(
      "data-status",
      "OK",
      { timeout: 45000 },
    );
    await expect(stu1Page.getByTestId("custom-run-diff-badge")).toHaveAttribute(
      "data-diff-match",
      "true",
    );

    await stu1Page.getByTestId("contest-submit-btn").click();
    await expect(stu1Page.getByTestId("oi-blind-confirm-box")).toBeVisible({ timeout: 10000 });
    await stu1Page.getByTestId("oi-confirm-submit-btn").click();
    await expect(stu1Page.getByTestId("submission-blind-badge")).toBeVisible({ timeout: 45000 });

    await stu2Page.goto(`/contests/${examContestId}/problems/A`);
    await setMonacoSource(stu2Page, WA_CPP_SOURCE);
    await stu2Page.getByTestId("contest-submit-btn").click();
    await expect(stu2Page.getByTestId("oi-blind-confirm-box")).toBeVisible({ timeout: 10000 });
    await stu2Page.getByTestId("oi-confirm-submit-btn").click();
    await expect(stu2Page.getByTestId("submission-blind-badge")).toBeVisible({ timeout: 45000 });

    await loginViaUi(stu1Dev2Page, stu1User, studentPass);
    await expect(stu1Dev2Page).toHaveURL(/\/dashboard$/, { timeout: 15000 });

    const dev1Me = await stu1Page.request.get("/api/v1/auth/me");
    expect(dev1Me.status()).toBe(401);

    await stu1Page.bringToFront();
    await expect(stu1Page).toHaveURL(/\/login/, { timeout: 15000 });

    await stu1Dev2Page.goto(`/contests/${examContestId}`);
    await expect(stu1Dev2Page.getByTestId("student-exam-mode-banner")).toBeVisible({
      timeout: 15000,
    });

    await teacherPage.goto(`/teach/contests/${examContestId}`);
    await expect(teacherPage.getByTestId("teach-contest-proctor-panel")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId(`proctor-verdict-${stu1Id}-A`)).toContainText("AC", {
      timeout: 25000,
    });
    await expect(teacherPage.getByTestId("proctor-unacknowledged-count")).toContainText(
      "1 Unacknowledged Alert",
    );
    await expect(teacherPage.getByTestId(`proctor-alert-badge-${stu1Id}`)).toContainText(
      "1 Handover Alert",
    );

    await waitForContestFinalized(teacherPage, examContestId, 95_000);
    await teacherPage.reload();
    await expect(teacherPage.getByTestId("contest-status-badge")).toHaveText("Finalized", {
      timeout: 15000,
    });

    await stu1Dev2Page.goto(`/profile/${encodeURIComponent(stu1User)}`);
    await expect(stu1Dev2Page.getByTestId("profile-contest-history-section")).toBeVisible({
      timeout: 15000,
    });
    await expect(stu1Dev2Page.getByTestId(`profile-contest-rank-${cfContestId}`)).toContainText(
      "#1 / 1",
    );
    await expect(stu1Dev2Page.getByTestId(`profile-trend-point-${cfContestId}`)).toHaveCount(1);

    await expect(
      stu1Dev2Page.getByTestId(`profile-contest-rank-hidden-${examContestId}`),
    ).toContainText("Hidden (Exam Mode)");
    await expect(stu1Dev2Page.getByTestId(`profile-contest-rank-${examContestId}`)).toHaveCount(0);
    await expect(stu1Dev2Page.getByTestId(`profile-trend-point-${examContestId}`)).toHaveCount(0);
    await expect(stu1Dev2Page.getByTestId("profile-exam-proctor-alerts")).toHaveCount(0);

    await teacherPage.goto(`/profile/${encodeURIComponent(stu1User)}`);
    await expect(teacherPage.getByTestId("profile-contest-history-section")).toBeVisible({
      timeout: 15000,
    });
    await expect(teacherPage.getByTestId(`profile-contest-rank-${examContestId}`)).toContainText(
      "#1 / 2",
    );
    await expect(
      teacherPage.getByTestId(`profile-contest-percentile-${examContestId}`),
    ).toContainText("Top 50.0%");
    await expect(
      teacherPage.getByTestId(`profile-contest-rank-hidden-${examContestId}`),
    ).toHaveCount(0);
    await expect(teacherPage.getByTestId(`profile-trend-point-${cfContestId}`)).toHaveCount(1);
    await expect(teacherPage.getByTestId(`profile-trend-point-${examContestId}`)).toHaveCount(1);
    await expect(teacherPage.getByTestId("profile-exam-proctor-alerts")).toBeVisible();
    await expect(teacherPage.getByTestId("profile-proctor-alert-row-0")).toContainText("->");

    expect(pageErrors).toEqual([]);
  } finally {
    await stu2Ctx.close();
    await stu1Dev2Ctx.close();
    await stu1Dev1Ctx.close();
    await teacherCtx.close();
    await orgAdminCtx.close();
    await adminCtx.close();
  }
});
