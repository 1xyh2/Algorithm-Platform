import { expect, test } from "@playwright/test";

test("cancel preserves a discussion thread and its reply", async ({ page }) => {
  const login = await page.request.post("/api/v1/auth/login", { data: {
    username: process.env.E2E_DISCUSSION_TEACHER_USERNAME,
    password: process.env.E2E_DEFAULT_PASSWORD,
  } });
  expect(login.ok()).toBeTruthy();

  const path = "/api/v1/discussions";
  const thread = await page.request.post(path, { data: {
    scope_type: "org_forum", category: "qa", title: "Practice question", content: "Which case applies?",
  } });
  expect(thread.status()).toBe(201);
  const threadId = (await thread.json()).id;
  const reply = await page.request.post(`${path}/${threadId}/replies`, { data: { content: "The base case." } });
  expect(reply.status()).toBe(201);
  const replyId = (await reply.json()).id;
  const deletes: string[] = [];
  page.on("request", request => {
    if (request.method() === "DELETE") deletes.push(request.url());
  });

  await page.goto(`/discussions/${threadId}`);
  for (const button of [`reply-delete-btn-${replyId}`, "detail-delete-btn"]) {
    page.once("dialog", dialog => dialog.dismiss());
    await page.getByTestId(button).click();
  }
  await page.reload();
  await expect(page.getByTestId("detail-title")).toHaveText("Practice question");
  await expect(page.getByTestId(`reply-card-${replyId}`)).toContainText("The base case.");
  expect(deletes).toEqual([]);

  for (const [button, url] of [
    [`reply-delete-btn-${replyId}`, `${path}/${threadId}/replies/${replyId}`],
    ["detail-delete-btn", `${path}/${threadId}`],
  ]) {
    page.once("dialog", dialog => dialog.accept(""));
    const response = page.waitForResponse(r => r.request().method() === "DELETE" && r.url().endsWith(url));
    await page.getByTestId(button).click();
    expect((await response).ok()).toBeTruthy();
  }
});

test("a denied reply hides an open discussion until access returns", async ({ page }) => {
  const login = await page.request.post("/api/v1/auth/login", { data: {
    username: process.env.E2E_DISCUSSION_STUDENT_USERNAME,
    password: process.env.E2E_DEFAULT_PASSWORD,
  } });
  expect(login.ok()).toBeTruthy();
  const thread = await page.request.post("/api/v1/discussions", { data: {
    scope_type: "problem", problem_code: process.env.E2E_DISCUSSION_PROBLEM_CODE,
    category: "qa", title: "Contest practice", content: "A recurrence for this problem",
  } });
  expect(thread.status()).toBe(201);
  const threadId = (await thread.json()).id;
  const path = `/api/v1/discussions/${threadId}`;
  await page.goto(`/discussions/${threadId}`);
  const content = page.getByTestId("detail-content");
  await expect(content).toBeVisible();

  const draft = page.getByTestId("reply-composer-editor-textarea");
  await draft.fill("What happens in the base case?");
  await page.route("**" + path + "/replies", route => route.fulfill({
    status: 403, json: { code: "THREAD_LOCKED", detail: "This thread is read-only" },
  }), { times: 1 });
  await page.getByTestId("reply-composer-submit").click();
  await expect(page.getByText("This thread is read-only")).toBeVisible();
  await expect(content).toBeVisible();
  await draft.focus();

  // Hold a permitted read across the transition to a locked contest.
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  let ready!: () => void;
  const captured = new Promise<void>(resolve => { ready = resolve; });
  await page.route("**" + path, async route => {
    const response = await route.fetch();
    ready();
    await held;
    await route.fulfill({ response }).catch(() => {});
  }, { times: 1 });

  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await captured;
  await expect(draft).toBeFocused();
  let locked = true;
  await page.route("**" + path + "/replies*", route => locked
    ? route.fulfill({ status: 403, json: {
      code: "PROBLEM_DISCUSSION_LOCKED_BY_CONTEST", detail: "Problem discussions are locked",
    } })
    : route.continue());
  try {
    await page.getByTestId("reply-composer-submit").click();
    await expect(page.getByTestId("discussion-contest-locked-card")).toBeVisible();
  } finally {
    release();
  }
  await expect(content).toHaveCount(0);
  await expect(draft).toHaveCount(0);
  locked = false;
  await expect(content).toBeVisible({ timeout: 12000 });
});
