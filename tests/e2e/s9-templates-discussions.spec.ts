import { expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { publishProblemDiscussion, test } from "./phase3-fixtures";

test("students publish, revise and import a template before a teacher demotes it", async ({
  student, peer, teacher,
}) => {
  test.setTimeout(120_000);
  const token = randomUUID().slice(0, 8);
  const title = `线段树 Dijkstra ${token}`;
  const code = "int segmentsentinel = 1;";
  await student.goto("/templates");
  await student.getByTestId("template-new-btn").click();
  await student.getByTestId("template-title-input").fill(title);
  await student.getByTestId("template-visibility-select").selectOption("org_shared");
  await student.getByTestId("template-topic-tag-picker").getByRole("button").first().click();
  await student.getByTestId("template-code-textarea").fill(code);
  await student.getByTestId("template-create-submit-btn").click();
  await student.getByRole("link", { name: title, exact: true }).click();
  await expect(student.getByTestId("template-detail-title")).toHaveText(title);
  const url = student.url();
  const id = new URL(url).pathname.split("/").pop();
  const rev = student.getByTestId("template-detail-rev");
  await expect(rev).toHaveText("r1");
  await student.getByTestId("template-edit-btn").click();
  await student.getByLabel(/Source Code/).fill("int segmentsentinel = 2;");
  await student.getByRole("button", { name: "Save New Revision" }).click();
  await expect(rev).toHaveText("r2");
  await expect(student.getByTestId("template-code-viewer")).toContainText("= 2;");
  await student.getByTestId("template-tab-revisions").click();
  await student.getByTestId("template-rollback-r1").click();
  await expect(rev).toHaveText("r3");
  await student.getByTestId("template-tab-code").click();
  await expect(student.getByTestId("template-code-viewer")).toContainText(code);

  await teacher.goto(url);
  await teacher.getByTestId("template-verify-btn").click();
  await expect(teacher.getByTestId("template-detail-badge")).toHaveText("Teacher Verified");
  await peer.goto("/templates");
  const card = peer.getByTestId(`template-card-${id}`);
  for (const query of ["segmentsentinel", "线段树", "Dijkstra"]) {
    await peer.getByTestId("templates-search-input").fill(query);
    const result = peer.waitForResponse(r => r.url().includes("/api/v1/templates?") &&
      new URL(r.url()).searchParams.get("q") === query);
    await peer.getByTestId("templates-search-btn").click();
    expect((await result).ok()).toBeTruthy();
    if (query === "segmentsentinel") {
      await expect(peer.getByTestId("templates-empty-state")).toBeVisible();
    } else {
      await expect(card).toContainText("Teacher Verified");
    }
  }

  await peer.goto("/workspace");
  await peer.getByTestId("workspace-new-file-btn").click();
  await peer.getByTestId("ws-modal-name-input").fill(`copy-${token}.cpp`);
  await peer.getByTestId("ws-modal-confirm-btn").click();
  const editor = peer.locator('[data-monaco-ready="true"] .view-lines');
  await expect(editor).toBeVisible();
  await peer.getByTestId("workspace-insert-template-btn").click();
  await peer.getByTestId("template-picker-search").fill(token);
  await peer.getByTestId(`template-picker-item-${id}`).click();
  await expect(peer.getByTestId("template-import-preview")).toHaveText(code);
  await peer.getByTestId("template-insert-active-btn").click();
  await expect(editor).toContainText("segmentsentinel");
  await editor.click();
  await peer.keyboard.press("Control+End");
  await peer.keyboard.insertText(" // localcopy");
  await peer.getByTestId("workspace-save-btn").click();
  await expect(peer.getByTestId("workspace-save-indicator")).toHaveText("Saved");
  await teacher.reload();
  await expect(teacher.getByTestId("template-code-viewer").locator("code")).toHaveText(code);
  await expect(teacher.getByTestId("template-detail-rev")).toHaveText("r3");

  await teacher.getByTestId("template-demote-btn").click();
  await teacher.getByTestId("template-demote-reason-input").fill("Author review requested");
  await teacher.getByTestId("template-demote-confirm-btn").click();
  await expect(teacher.getByTestId("template-detail-badge")).toHaveText("Private");
  await student.reload();
  await expect(student.getByTestId("template-detail-badge")).toHaveText("Private");
  await expect(student.getByTestId("template-code-viewer")).toContainText(code);
  const privateTemplate = await student.request.get(`/api/v1/templates/${id}`);
  await expect(privateTemplate).toBeOK();
  expect(await privateTemplate.json()).toMatchObject({ visibility: "private", is_verified: false, code });
  expect((await peer.request.get(`/api/v1/templates/${id}`)).status()).toBe(404);
  await expect(editor).toContainText("localcopy");
});

test("a problem discussion retains its image, math and accepted reply through locks and restoration", async ({
  student, peer, teacher, admin, problemCode,
}) => {
  test.setTimeout(150_000);
  const token = randomUUID().slice(0, 8);
  const title = `Traversal ${token}`;
  await student.goto(`/problems/${problemCode}`);
  await student.getByTestId("problem-tab-discussion").click();
  await student.getByTestId("problem-discussion-new-btn").click();
  await student.getByTestId("problem-disc-title-input").fill(title);
  const draft = student.getByTestId("problem-disc-editor-textarea");
  await draft.fill('**并查集 Dijkstra** $x^2$\n\n<script id="markup-probe">0</script>');
  const preview = student.getByTestId("problem-disc-editor-preview");
  await expect(preview.locator("strong")).toHaveText("并查集 Dijkstra");
  await expect(preview.locator("#markup-probe")).toHaveCount(0);
  const rejected = student.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/api/v1/discussions"));
  await student.getByTestId("problem-disc-submit-btn").click();
  const rejection = await rejected;
  expect(rejection.status()).toBe(422);
  expect(await rejection.json()).toMatchObject({ code: "UGC_RAW_HTML_FORBIDDEN" });
  await draft.fill("**并查集 Dijkstra** $x^2$");
  await draft.evaluate(element => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    return new Promise<void>(resolve => canvas.toBlob(blob => {
      const clipboardData = new DataTransfer();
      clipboardData.items.add(new File([blob!], "diagram.png", { type: "image/png" }));
      element.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, clipboardData }));
      resolve();
    }, "image/png"));
  });
  await expect(draft).toHaveValue(/!\[diagram\]\(\/api\/v1\/assets\//);
  const id = await publishProblemDiscussion(student);
  await expect(student.getByTestId("detail-title")).toHaveText(title);
  const url = student.url();
  const content = student.getByTestId("detail-content");
  await expect(content.locator(".katex")).toBeVisible();
  await expect(content.getByAltText("diagram")).toHaveJSProperty("naturalWidth", 1);

  await peer.goto("/discussions");
  const link = peer.getByTestId(`discussion-link-${id}`);
  for (const query of [token + "nomatch", "并查集", "Dijkstra"]) {
    await peer.getByTestId("disc-search-input").fill(query);
    const result = peer.waitForResponse(r => r.url().includes("/api/v1/discussions?") &&
      new URL(r.url()).searchParams.get("q") === query);
    await peer.getByTestId("disc-search-submit").click();
    const firstPage = await result;
    expect(firstPage.ok()).toBeTruthy();
    let matches = await firstPage.json();
    while (!matches.items.some((item: { id: number }) => item.id === id) &&
      matches.page * matches.page_size < matches.total) {
      const nextPage = matches.page + 1;
      const next = peer.waitForResponse(response => {
        const url = new URL(response.url());
        return url.pathname === "/api/v1/discussions" && url.searchParams.get("q") === query &&
          Number(url.searchParams.get("page")) === nextPage;
      });
      await peer.getByRole("button", { name: "Next", exact: true }).click();
      const response = await next;
      expect(response.ok()).toBeTruthy();
      matches = await response.json();
    }
    if (query.endsWith("nomatch")) {
      await expect(peer.getByTestId("discussions-empty")).toBeVisible();
    } else {
      await expect(link).toHaveText(title);
    }
  }
  await link.click();
  await peer.getByTestId("detail-upvote-btn").click();
  await expect(peer.getByTestId("detail-upvote-btn")).toContainText("(1)");
  await peer.getByTestId("reply-composer-editor-textarea").fill("Use path compression.");
  await peer.getByTestId("reply-composer-submit").click();
  await expect(peer.getByTestId("replies-list")).toContainText("Use path compression.");
  await student.reload();
  const root = student.getByTestId(/^reply-card-/).filter({ hasText: "Use path compression." });
  await root.getByTestId(/^reply-upvote-/).click();
  await expect(root.getByTestId(/^reply-upvote-/)).toHaveText("▲ 1");
  await root.getByTestId(/^reply-accept-btn-/).click();
  await expect(root.getByTestId(/^reply-accepted-badge-/)).toBeVisible();
  await root.getByTestId(/^reply-to-btn-/).click();
  await student.getByTestId("reply-composer-editor-textarea").fill("That explains the bound.");
  await student.getByTestId("reply-composer-submit").click();
  await expect(student.getByTestId(/^reply-children-/)).toContainText("That explains the bound.");

  const problem = await teacher.request.get(`/api/v1/problems/${problemCode}`);
  await expect(problem).toBeOK();
  const imageUrl = await content.getByAltText("diagram").getAttribute("src");
  expect(imageUrl).toMatch(/^\/api\/v1\/assets\//);
  const now = Date.now();
  const contest = await teacher.request.post("/api/v1/teach/contests", { data: {
    title, scoring_mode: "oi", enrollment_mode: "org_open",
    start_at: new Date(now - 60_000), end_at: new Date(now + 35_000),
    problems: [{ problem_id: (await problem.json()).id }],
  } });
  await expect(contest).toBeOK();
  const contestId = (await contest.json()).id;
  await expect(await teacher.request.post(`/api/v1/teach/contests/${contestId}/publish`)).toBeOK();
  await student.reload();
  await expect(student.getByTestId("discussion-contest-locked-card")).toBeVisible();
  await expect(content).toHaveCount(0);
  const locked = await student.request.get(imageUrl!);
  expect(locked.status()).toBe(403);
  expect(await locked.json()).toMatchObject({ code: "PROBLEM_DISCUSSION_LOCKED_BY_CONTEST" });
  await teacher.goto(url);
  await expect(teacher.getByTestId("detail-contest-lock-banner")).toBeVisible();
  await expect(teacher.getByTestId("detail-title")).toHaveText(title);
  await expect(content).toBeVisible({ timeout: 50_000 });

  await teacher.getByTestId("detail-pin-btn").click();
  await expect(teacher.getByTestId("detail-pin-btn")).toHaveText("Unpin");
  await teacher.getByTestId("detail-lock-btn").click();
  await expect(teacher.getByTestId("detail-lock-btn")).toHaveText("Unlock");
  await student.reload();
  await expect(student.getByTestId("thread-locked-notice")).toBeVisible();
  await expect(student.getByTestId("reply-composer-form")).toHaveCount(0);
  teacher.once("dialog", dialog => dialog.accept(`Review ${token}`));
  await teacher.getByTestId("detail-delete-btn").click();
  await expect.poll(async () => (await student.request.get(`/api/v1/discussions/${id}`)).status()).toBe(404);

  await admin.goto("/discussions");
  await admin.getByTestId("open-moderation-logs-btn").click();
  const rows = admin.getByTestId(/^moderation-log-row-/).filter({
    has: admin.getByText(`discussion_thread #${id}`, { exact: true }),
  });
  for (const action of ["Pinned Thread", "Locked Thread", "Deleted Thread"]) {
    await expect(rows.filter({ hasText: action })).toContainText("Coach Alpha");
  }
  await rows.filter({ hasText: `Review ${token}` }).getByRole("button", { name: "Restore" }).click();
  await expect(rows.filter({ hasText: "Restored Thread" })).toContainText("Live Org Admin");
  await student.reload();
  await expect(content.getByAltText("diagram")).toHaveJSProperty("naturalWidth", 1);
  await expect(student.getByTestId(/^reply-accepted-badge-/)).toBeVisible();
  await expect(student.getByTestId(/^reply-children-/)).toContainText("That explains the bound.");
  await teacher.reload();
  await teacher.getByTestId("detail-pin-btn").click();
  await expect(teacher.getByTestId("detail-pin-btn")).toHaveText("Pin");
});
