import { expect, test, type Page } from "@playwright/test";

const SUPER_ADMIN_USERNAME = process.env.E2E_SUPER_ADMIN_USERNAME || "admin";
const SUPER_ADMIN_PASSWORD = process.env.E2E_SUPER_ADMIN_PASSWORD || "";
const ORG_ADMIN_USERNAME = process.env.E2E_ORG_ADMIN_USERNAME || "e2e_org_admin_a";
const TEACHER_USERNAME = process.env.E2E_TEACHER_USERNAME || "e2e_teacher_a";
const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const SECOND_STUDENT_USERNAME = process.env.E2E_SECOND_STUDENT_USERNAME || "e2e_peer_alpha";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

const FORBIDDEN_UNSHIPPED_PREFIXES = [
  "/assignments",
  "/contests",
  "/templates",
  "/discussions",
  "/teach/board",
  "/teach/assignments",
  "/org/settings",
  "/admin/governance",
  "/admin/system",
];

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

test("Dual-track attendance flow: teacher starts session, student daily check-in + attendance check-in, teacher override + audit log + CSV export", async ({
  browser,
}) => {
  const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:80";
  const teacherContext = await browser.newContext({ baseURL, acceptDownloads: true });
  const studentContext = await browser.newContext({ baseURL });

  try {
    const teacherPage = await teacherContext.newPage();
    const studentPage = await studentContext.newPage();

    await loginViaUi(teacherPage, TEACHER_USERNAME, DEFAULT_PASSWORD);
    await expect(teacherPage).toHaveURL(/\/teach$/);
    await expect(teacherPage.getByTestId("teach-today-attendance-card")).toBeVisible();
    await expect(teacherPage.getByTestId("teach-problem-queue-card")).toBeVisible();
    await expect(teacherPage.getByTestId("teach-attention-card")).toBeVisible();
    await expect(teacherPage.getByTestId("teach-home-class-filter")).toBeVisible();
    await assertNoUnshippedChrome(teacherPage);

    await teacherPage.goto("/teach/attendance");
    await expect(teacherPage.getByRole("heading", { name: /Teaching · Attendance/i })).toBeVisible();
    await expect(teacherPage.getByTestId("start-session-form")).toBeVisible();

    const sessionTitle = `Roll Call ${Date.now().toString(36).slice(-5)}`;
    await teacherPage.getByTestId("attendance-title-input").fill(sessionTitle);
    await teacherPage.getByTestId("attendance-duration-input").fill("15");
    await teacherPage.getByTestId("attendance-grace-input").fill("5");
    await teacherPage.getByTestId("start-attendance-session-btn").click();

    await expect(teacherPage.getByTestId("attendance-session-detail")).toBeVisible();
    const checkinCode = (
      await teacherPage.getByTestId("attendance-checkin-code").innerText()
    ).trim();
    expect(checkinCode).toMatch(/^\d{6}$/);
    await expect(teacherPage.getByTestId(`attendance-record-row-${STUDENT_USERNAME}`)).toBeVisible();
    await expect(
      teacherPage.getByTestId(`attendance-record-row-${SECOND_STUDENT_USERNAME}`),
    ).toBeVisible();

    await loginViaUi(studentPage, STUDENT_USERNAME, DEFAULT_PASSWORD);
    await expect(studentPage).toHaveURL(/\/dashboard$/);
    await assertNoUnshippedChrome(studentPage);

    const dailySection = studentPage.getByTestId("dashboard-daily-checkin");
    await expect(dailySection).toBeVisible();
    const checkinBtn = studentPage.getByTestId("daily-checkin-btn");
    if (await checkinBtn.isVisible()) {
      await checkinBtn.click();
    }
    await expect(studentPage.getByTestId("daily-fortune-card")).toBeVisible();
    const fortuneLevelBeforeReload = (
      await studentPage.getByTestId("daily-fortune-level").innerText()
    ).trim();
    expect(["大吉", "中吉", "小吉", "平", "小凶", "大凶"]).toContain(fortuneLevelBeforeReload);
    await expect(studentPage.getByTestId("daily-checkin-streak")).toContainText(/Streak: [1-9]/);

    await studentPage.reload();
    await expect(studentPage.getByTestId("daily-fortune-level")).toHaveText(
      fortuneLevelBeforeReload,
    );

    const activeCard = studentPage.getByTestId("dashboard-active-attendance");
    await expect(activeCard).toContainText(sessionTitle);
    const codeInput = activeCard.locator('input[data-testid^="attendance-code-input-"]').first();
    const submitBtn = activeCard
      .locator('button[data-testid^="attendance-checkin-submit-"]')
      .first();

    const wrongCode = checkinCode === "000000" ? "999999" : "000000";
    await codeInput.fill(wrongCode);
    await submitBtn.click();
    await expect(activeCard).toContainText(/Invalid check-in code/i);

    await codeInput.fill(checkinCode);
    await submitBtn.click();
    await expect(activeCard).toContainText(/Checked in successfully \(present\)/i);

    await teacherPage.reload();
    await expect(
      teacherPage.getByTestId(`attendance-record-row-${STUDENT_USERNAME}`),
    ).toContainText("present");

    await teacherPage
      .getByTestId(`override-status-${SECOND_STUDENT_USERNAME}`)
      .selectOption("excused");
    await teacherPage
      .getByTestId(`override-note-${SECOND_STUDENT_USERNAME}`)
      .fill("School olympiad travel");
    await teacherPage.getByTestId(`override-save-${SECOND_STUDENT_USERNAME}`).click();

    await expect(teacherPage.getByTestId("attendance-feedback")).toContainText("audit logged");
    await expect(
      teacherPage.getByTestId(`attendance-record-row-${SECOND_STUDENT_USERNAME}`),
    ).toContainText("excused");

    const auditCard = teacherPage.getByTestId("attendance-audit-logs");
    await expect(auditCard).toContainText(SECOND_STUDENT_USERNAME);
    await expect(auditCard).toContainText("absent → excused");
    await expect(auditCard).toContainText("School olympiad travel");

    await expect(
      teacherPage.getByTestId(`attendance-rate-${STUDENT_USERNAME}`),
    ).toHaveText("100.0%");
    await expect(
      teacherPage.getByTestId(`attendance-rate-${SECOND_STUDENT_USERNAME}`),
    ).toHaveText("—");

    const downloadPromise = teacherPage.waitForEvent("download");
    await teacherPage.getByTestId("attendance-export-csv-btn").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(/^class-\d+-attendance\.csv$/);
    const stream = await download.createReadStream();
    expect(stream).not.toBeNull();
    const chunks: Buffer[] = [];
    for await (const chunk of stream!) {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    }
    const csvText = Buffer.concat(chunks).toString("utf-8");
    expect(csvText).toContain("student_id,username,display_name,present,late,excused,absent");
    expect(csvText).toContain(STUDENT_USERNAME);
    expect(csvText).toContain(SECOND_STUDENT_USERNAME);
    expect(csvText).toContain("100.0%");
    expect(csvText).toContain("—");
  } finally {
    await teacherContext.close();
    await studentContext.close();
  }
});

test("Org Admin /org and Super Admin /admin homepages render live metrics and Judge Engine status with zero unshipped chrome", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  await loginViaUi(page, ORG_ADMIN_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/org$/);
  await expect(page.getByTestId("org-classes-stat")).toBeVisible();
  await expect(page.getByTestId("org-roster-stat")).toBeVisible();
  await expect(page.getByTestId("org-attendance-stat")).toBeVisible();
  await expect(page.getByTestId("org-switch-teach-btn")).toBeVisible();
  await assertNoUnshippedChrome(page);

  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByTestId("admin-orgs-stat")).toBeVisible();
  await expect(page.getByTestId("admin-problems-stat")).toBeVisible();
  await expect(page.getByTestId("admin-judge-engine-card")).toBeVisible();
  await expect(page.getByTestId("admin-judge-engine-status")).toContainText("Ready");
  await expect(page.getByTestId("admin-judge-languages")).toContainText("cpp20");
  await expect(page.getByTestId("admin-judge-languages")).toContainText("python3");
  await assertNoUnshippedChrome(page);

  await page.getByTestId("admin-org-row-xinghuo-oi").getByRole("button", { name: "Enter Context" }).click();
  const banner = page.getByTestId("acting-org-banner");
  await expect(banner).toContainText("Xinghuo OI Academy");

  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Teaching" }).click();
  await expect(page).toHaveURL(/\/teach$/);
  const classFilter = page.getByTestId("teach-home-class-filter");
  await expect(classFilter).toBeVisible();
  const firstClassOption = await classFilter.locator("option").nth(1).getAttribute("value");
  expect(firstClassOption).toBeTruthy();
  await classFilter.selectOption(firstClassOption!);
  await expect(page.getByTestId("teach-today-attendance-card")).toBeVisible();

  await banner.getByLabel("Switch Organization").selectOption({
    label: "Haidian Algo Club (haidian-algo)",
  });
  await expect(banner).toContainText("Haidian Algo Club");
  await expect(page.getByTestId("teach-today-attendance-card")).toBeVisible();
  await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
  await expect(page.getByTestId("teach-home-class-filter")).toHaveValue("");
});

test("TeachAttendanceView hides stale session overrides during switches and resets busy buttons on acting-org switch", async ({
  page,
}) => {
  expect(SUPER_ADMIN_PASSWORD.length).toBeGreaterThan(0);

  await loginViaUi(page, SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD);
  await expect(page).toHaveURL(/\/admin$/);

  await page.getByTestId("admin-org-row-xinghuo-oi").getByRole("button", { name: "Enter Context" }).click();
  const banner = page.getByTestId("acting-org-banner");
  await expect(banner).toContainText("Xinghuo OI Academy");

  await page.goto("/teach/attendance");
  await expect(page.getByTestId("start-session-form")).toBeVisible();

  await page.getByTestId("attendance-title-input").fill("Guard Session Alpha");
  await page.getByTestId("start-attendance-session-btn").click();
  await expect(page.getByTestId("attendance-session-detail")).toContainText("Guard Session Alpha");
  const firstHeading = await page
    .getByTestId("attendance-session-detail")
    .locator("h2")
    .innerText();
  const firstSessionId = firstHeading.match(/#(\d+)/)?.[1];
  expect(firstSessionId).toBeTruthy();

  await page.getByTestId("attendance-title-input").fill("Guard Session Beta");
  await page.getByTestId("start-attendance-session-btn").click();
  await expect(page.getByTestId("attendance-session-detail")).toContainText("Guard Session Beta");

  let releaseDetailGate!: () => void;
  const detailGate = new Promise<void>((resolve) => {
    releaseDetailGate = resolve;
  });
  let detailRequestSeen!: () => void;
  const detailRequestObserved = new Promise<void>((resolve) => {
    detailRequestSeen = resolve;
  });
  const detailUrlPattern = new RegExp(`/api/v1/teach/attendance-sessions/${firstSessionId}$`);
  await page.route(detailUrlPattern, async (route) => {
    detailRequestSeen();
    await detailGate;
    await route.continue().catch(() => {});
  });

  await page.getByTestId(`session-list-item-${firstSessionId}`).click();
  await detailRequestObserved;
  await expect(page.getByTestId("attendance-session-detail")).toHaveCount(0);
  await expect(page.getByTestId("attendance-session-detail-loading")).toBeVisible();

  releaseDetailGate();
  await expect(page.getByTestId("attendance-session-detail")).toContainText(
    `Session #${firstSessionId}`,
  );
  await page.unroute(detailUrlPattern);

  let releaseExportGate!: () => void;
  const exportGate = new Promise<void>((resolve) => {
    releaseExportGate = resolve;
  });
  let exportRequestSeen!: () => void;
  const exportRequestObserved = new Promise<void>((resolve) => {
    exportRequestSeen = resolve;
  });
  const abortedExportUrls: string[] = [];
  const onRequestFailed = (req: { url: () => string; failure: () => { errorText: string } | null }) => {
    if (req.url().includes("/attendance/export") && req.failure()?.errorText?.includes("ABORTED")) {
      abortedExportUrls.push(req.url());
    }
  };
  page.on("requestfailed", onRequestFailed);

  const exportUrlPattern = /\/api\/v1\/teach\/classes\/\d+\/attendance\/export$/;
  await page.route(exportUrlPattern, async (route) => {
    exportRequestSeen();
    await exportGate;
    await route.continue().catch(() => {});
  });

  await page.getByTestId("attendance-export-csv-btn").click();
  await exportRequestObserved;
  await expect(page.getByTestId("attendance-export-csv-btn")).toBeDisabled();
  await expect(page.getByTestId("start-attendance-session-btn")).toBeDisabled();

  await banner.getByLabel("Switch Organization").selectOption({
    label: "Haidian Algo Club (haidian-algo)",
  });
  await expect(banner).toContainText("Haidian Algo Club");

  await banner.getByLabel("Switch Organization").selectOption({
    label: "Xinghuo OI Academy (xinghuo-oi)",
  });
  await expect(banner).toContainText("Xinghuo OI Academy");

  releaseExportGate();
  await page.unroute(exportUrlPattern);
  page.off("requestfailed", onRequestFailed);

  expect(abortedExportUrls.length).toBeGreaterThan(0);
  await expect(page.getByTestId("start-attendance-session-btn")).toBeEnabled();
  await expect(page.getByTestId("attendance-export-csv-btn")).toBeEnabled();
});
