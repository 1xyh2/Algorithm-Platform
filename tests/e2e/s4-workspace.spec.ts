import { expect, test, type Page } from "@playwright/test";

const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]')).toBeVisible({
    timeout: 20000,
  });
}

async function typeInMonaco(page: Page, textToType: string): Promise<void> {
  await waitForMonacoReady(page);
  const editorLines = page.locator('[data-testid="monaco-code-editor"] .view-lines').first();
  await editorLines.click();
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type(textToType);
}

test("Lazy problem workspace creation on /problems/[id], offline Monaco, and jump to /workspace", async ({
  page,
}) => {
  const externalRequests: string[] = [];
  const baseOrigin = new URL(process.env.E2E_BASE_URL || "http://127.0.0.1:80").origin;
  page.on("request", (req) => {
    const url = req.url();
    if (url.startsWith("http://") || url.startsWith("https://")) {
      const origin = new URL(url).origin;
      if (origin !== baseOrigin) {
        externalRequests.push(url);
      }
    }
  });

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const listResp = await page.request.get("/api/v1/problems");
  expect(listResp.ok()).toBe(true);
  const listData = (await listResp.json()) as {
    items: Array<{ id: number; problem_code: string; title: string }>;
  };
  const targetProblem = listData.items.find((p) => p.title.includes("线段树")) ?? listData.items[0];
  expect(targetProblem).toBeTruthy();

  const preTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null; path: string }>;
  };
  for (const node of preTree.nodes.filter((n) => n.problem_id === targetProblem.id)) {
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
  }

  await page.goto(`/problems/${targetProblem.problem_code}`);
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await waitForMonacoReady(page);
  await expect(page.getByTestId("problem-lazy-file-label")).toContainText(
    `${targetProblem.problem_code}_solution`,
  );

  await page.getByTestId("workspace-language-select").selectOption("java21");
  await expect(page.getByTestId("java-filename-hint")).toContainText("Main.java");
  await page.getByTestId("workspace-language-select").selectOption("cpp20");

  const browseTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null; path: string }>;
  };
  expect(browseTree.nodes.filter((n) => n.problem_id === targetProblem.id)).toHaveLength(0);
  expect(externalRequests, `Monaco must load offline without CDN requests: ${externalRequests.join(", ")}`).toEqual([]);

  const marker = `// lazy-e2e-${Date.now()}`;
  await typeInMonaco(page, marker);
  await expect(page.getByTestId("workspace-save-indicator")).toContainText(/未保存|保存中|已保存/);

  const desktop = page.viewportSize()!;
  const statement = page.getByTestId("problem-statement-panel");
  const editor = page.getByTestId("monaco-code-editor");
  const panes = page.getByRole("tablist", { name: "编程视图" });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(statement).toBeVisible();
  await expect(editor).toBeAttached();
  await expect(editor).toBeHidden();
  await panes.getByRole("tab", { name: "查看题目" }).press("ArrowRight");
  await expect(panes.getByRole("tab", { name: "编写代码" })).toBeFocused();
  await expect(statement).toBeHidden();
  await expect(editor.locator(".view-lines")).toContainText(marker);
  await page.setViewportSize(desktop);
  await expect(panes).toBeHidden();
  await expect(statement).toBeVisible();
  await expect(editor).toBeVisible();

  await page.getByTestId("workspace-save-btn").click();
  await expect(page.getByTestId("workspace-save-indicator")).toHaveText("已保存", { timeout: 10000 });

  const afterTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null; path: string; name: string }>;
  };
  const bound = afterTree.nodes.filter((n) => n.problem_id === targetProblem.id);
  expect(bound).toHaveLength(1);
  expect(bound[0].path).toBe(`Problems/${targetProblem.problem_code}_solution.cpp`);

  await page.getByTestId("problem-open-in-workspace-link").click();
  await expect(page).toHaveURL(new RegExp(`/workspace\\?file=${bound[0].id}$`));
  await expect(page.getByRole("heading", { name: "在线编程" })).toBeVisible();
  await waitForMonacoReady(page);

  await page.getByTestId("workspace-toggle-problem-drawer").click();
  await expect(page.getByTestId("workspace-problem-drawer")).toBeVisible();
  await expect(page.getByTestId("workspace-problem-drawer")).toContainText(targetProblem.problem_code);

  await page.getByTestId("drawer-open-problem-link").click();
  await expect(page).toHaveURL(new RegExp(`/problems/${targetProblem.problem_code}$`));
});

test("Workspace tree CRUD, language family switch prompt, and Trash restore/purge", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-5);
  const folderName = `DP_${suffix}`;
  const fileName = `knapsack_${suffix}.cpp`;
  const renamedCpp = `knapsack_v2_${suffix}.cpp`;
  const renamedPy = `knapsack_v2_${suffix}.py`;

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  await page.goto("/workspace");
  await expect(page.getByRole("heading", { name: "在线编程" })).toBeVisible();

  await page.getByTestId("workspace-new-folder-btn").click();
  await page.getByTestId("ws-modal-name-input").fill(folderName);
  await page.getByTestId("ws-modal-confirm-btn").click();
  const folderRow = page.locator(`[data-node-name="${folderName}"]`);
  await expect(folderRow).toBeVisible();

  const folderId = (await folderRow.getAttribute("data-testid"))!.replace("ws-node-", "");
  await page.getByTestId(`ws-action-new-file-${folderId}`).click();
  await page.getByTestId("ws-modal-name-input").fill(fileName);
  await page.getByTestId("ws-modal-confirm-btn").click();
  const fileRow = page.locator(`[data-node-name="${fileName}"]`);
  await expect(fileRow).toBeVisible();
  await waitForMonacoReady(page);

  const fileId = (await fileRow.getAttribute("data-testid"))!.replace("ws-node-", "");
  await page.getByTestId(`ws-action-rename-${fileId}`).click();
  await page.getByTestId("ws-modal-name-input").fill(renamedCpp);
  await page.getByTestId("ws-modal-confirm-btn").click();
  await expect(page.locator(`[data-node-name="${renamedCpp}"]`)).toBeVisible();

  await page.getByTestId("cpp-std-cpp17").click();
  await expect(page.getByTestId("workspace-language-select")).toHaveValue("cpp17");

  await page.getByTestId("workspace-language-select").selectOption("python3");
  await expect(page.getByTestId("language-switch-modal")).toBeVisible();
  await page.getByTestId("lang-switch-rename-btn").click();
  await expect(page.getByTestId("language-switch-modal")).toHaveCount(0);
  await expect(page.locator(`[data-node-name="${renamedPy}"]`)).toBeVisible();

  await page.getByTestId(`ws-action-duplicate-${fileId}`).click();
  const dupName = `knapsack_v2_${suffix}_copy.py`;
  const dupRow = page.locator(`[data-node-name="${dupName}"]`);
  await expect(dupRow).toBeVisible();
  const dupId = (await dupRow.getAttribute("data-testid"))!.replace("ws-node-", "");

  await page.getByTestId(`ws-action-delete-${dupId}`).click();
  await expect(dupRow).toHaveCount(0);

  await page.getByTestId("workspace-tab-trash").click();
  await expect(page.getByTestId(`ws-trash-item-${dupId}`)).toBeVisible();
  await page.getByTestId(`ws-trash-restore-${dupId}`).click();
  await expect(page.getByTestId(`ws-trash-item-${dupId}`)).toHaveCount(0);

  await page.getByTestId("workspace-tab-files").click();
  await expect(page.locator(`[data-node-name="${dupName}"]`)).toBeVisible();

  await page.getByTestId(`ws-action-delete-${dupId}`).click();
  await page.getByTestId("workspace-tab-trash").click();
  await page.getByTestId(`ws-trash-purge-${dupId}`).click();
  await page.getByTestId("ws-modal-confirm-btn").click();
  await expect(page.getByTestId(`ws-trash-item-${dupId}`)).toHaveCount(0);
});

test("Multi-tab optimistic-lock 409 Conflict bar resolves non-destructively via Save as Copy and Load Latest", async ({
  browser,
}) => {
  const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:80";
  const context = await browser.newContext({ baseURL });
  try {
    const tab1 = await context.newPage();
    await loginViaUi(tab1, STUDENT_USERNAME, DEFAULT_PASSWORD);
    await expect(tab1).toHaveURL(/\/dashboard$/);

    const fileName = `conflict_${Date.now().toString(36)}.cpp`;
    const createdResp = await tab1.request.post("/api/v1/workspace/files", {
      data: {
        name: fileName,
        language: "cpp20",
        content: "// base v1\nint main() { return 0; }\n",
      },
    });
    expect(createdResp.status()).toBe(201);
    const created = (await createdResp.json()) as { node: { id: number } };
    const fileId = created.node.id;

    await tab1.goto(`/workspace?file=${fileId}`);
    await waitForMonacoReady(tab1);

    const tab2 = await context.newPage();
    await tab2.goto(`/workspace?file=${fileId}`);
    await waitForMonacoReady(tab2);

    await typeInMonaco(tab1, "// saved from tab1 v2");
    await tab1.getByTestId("workspace-save-btn").click();
    await expect(tab1.getByTestId("workspace-save-indicator")).toHaveText("已保存", { timeout: 10000 });

    await typeInMonaco(tab2, "// preserved local edit from tab2");
    await tab2.getByTestId("workspace-save-btn").click();

    const conflictBar = tab2.getByTestId("workspace-conflict-bar");
    await expect(conflictBar).toBeVisible({ timeout: 10000 });
    await expect(tab2.getByTestId("conflict-load-latest-btn")).toBeVisible();
    await expect(tab2.getByTestId("conflict-force-overwrite-btn")).toBeVisible();
    await expect(tab2.getByTestId("conflict-save-copy-btn")).toBeVisible();

    await tab2.getByTestId("conflict-save-copy-btn").click();
    await expect(conflictBar).toHaveCount(0);
    await expect(tab2.getByTestId("editor-file-path")).toContainText("_copy.cpp");

    const origAfter = (await (await tab1.request.get(`/api/v1/workspace/files/${fileId}`)).json()) as {
      content: string;
      version: number;
    };
    expect(origAfter.version).toBe(2);
    expect(origAfter.content).toContain("saved from tab1 v2");
    expect(origAfter.content).not.toContain("preserved local edit from tab2");

    const treeData = (await (await tab1.request.get("/api/v1/workspace/tree")).json()) as {
      nodes: Array<{ id: number; name: string }>;
    };
    const copyNode = treeData.nodes.find((n) => n.name === fileName.replace(".cpp", "_copy.cpp"));
    expect(copyNode).toBeTruthy();
    const copyDetail = (await (
      await tab1.request.get(`/api/v1/workspace/files/${copyNode!.id}`)
    ).json()) as { content: string };
    expect(copyDetail.content).toContain("preserved local edit from tab2");

    await tab2.goto(`/workspace?file=${fileId}`);
    await waitForMonacoReady(tab2);

    await typeInMonaco(tab1, "// saved from tab1 v3");
    await tab1.getByTestId("workspace-save-btn").click();
    await expect(tab1.getByTestId("workspace-save-indicator")).toHaveText("已保存", { timeout: 10000 });

    await typeInMonaco(tab2, "// discarded tab2 edit");
    await tab2.getByTestId("workspace-save-btn").click();
    await expect(tab2.getByTestId("workspace-conflict-bar")).toBeVisible({ timeout: 10000 });

    await tab2.getByTestId("conflict-load-latest-btn").click();
    await expect(tab2.getByTestId("workspace-conflict-bar")).toHaveCount(0);
    await expect(tab2.getByTestId("workspace-save-indicator")).toHaveText("已保存");
  } finally {
    await context.close();
  }
});

test("Offline v1 localStorage draft applied against v2 server file triggers 409 Conflict bar without overwriting v2", async ({
  page,
}) => {
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const meResp = await page.request.get("/api/v1/auth/me");
  expect(meResp.ok()).toBe(true);
  const me = (await meResp.json()) as { user: { id: number } };

  const fileName = `stale_draft_${Date.now().toString(36)}.cpp`;
  const createdResp = await page.request.post("/api/v1/workspace/files", {
    data: {
      name: fileName,
      language: "cpp20",
      content: "// server v1 base\nint main() { return 0; }\n",
    },
  });
  expect(createdResp.status()).toBe(201);
  const created = (await createdResp.json()) as { node: { id: number }; version: number };
  const fileId = created.node.id;

  const v2Resp = await page.request.put(`/api/v1/workspace/files/${fileId}`, {
    data: {
      content: "// server v2 latest must stay intact\nint main() { return 2; }\n",
      expected_version: 1,
      language: "cpp20",
    },
  });
  expect(v2Resp.status()).toBe(200);

  const draftKey = `workspace_draft:${me.user.id}:${fileId}`;
  await page.evaluate(
    ({ key, payload }) => {
      window.localStorage.setItem(key, JSON.stringify(payload));
    },
    {
      key: draftKey,
      payload: {
        content: "// offline v1 draft recovered\nint main() { return 1; }\n",
        baseVersion: 1,
        language: "cpp20",
        updatedAt: new Date().toISOString(),
      },
    },
  );

  await page.goto(`/workspace?file=${fileId}`);
  await waitForMonacoReady(page);

  await expect(page.getByTestId("workspace-draft-recovery-bar")).toBeVisible({ timeout: 10000 });
  await page.getByTestId("draft-apply-btn").click();

  await expect(page.getByTestId("workspace-conflict-bar")).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId("conflict-load-latest-btn")).toBeVisible();
  await expect(page.getByTestId("conflict-force-overwrite-btn")).toBeVisible();
  await expect(page.getByTestId("conflict-save-copy-btn")).toBeVisible();

  const serverCheck = (await (await page.request.get(`/api/v1/workspace/files/${fileId}`)).json()) as {
    version: number;
    content: string;
  };
  expect(serverCheck.version).toBe(2);
  expect(serverCheck.content).toContain("server v2 latest must stay intact");
  expect(serverCheck.content).not.toContain("offline v1 draft recovered");

  await page.getByTestId("conflict-save-copy-btn").click();
  await expect(page.getByTestId("workspace-conflict-bar")).toHaveCount(0);
  await expect(page.getByTestId("editor-file-path")).toContainText("_copy.cpp");

  const origFinal = (await (await page.request.get(`/api/v1/workspace/files/${fileId}`)).json()) as {
    version: number;
    content: string;
  };
  expect(origFinal.version).toBe(2);
  expect(origFinal.content).toContain("server v2 latest must stay intact");
});

test("Typing during an in-flight PUT save is preserved in Monaco and auto-saves to the server", async ({
  page,
}) => {
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const fileName = `inflight_${Date.now().toString(36)}.cpp`;
  const createdResp = await page.request.post("/api/v1/workspace/files", {
    data: {
      name: fileName,
      language: "cpp20",
      content: "// base\nint main() { return 0; }\n",
    },
  });
  expect(createdResp.status()).toBe(201);
  const fileId = ((await createdResp.json()) as { node: { id: number } }).node.id;

  let putCount = 0;
  let resolveFirstPutStarted!: () => void;
  const firstPutStarted = new Promise<void>((resolve) => {
    resolveFirstPutStarted = resolve;
  });
  let releaseFirstPut!: () => void;
  const firstPutGate = new Promise<void>((resolve) => {
    releaseFirstPut = resolve;
  });

  await page.route(`**/api/v1/workspace/files/${fileId}`, async (route) => {
    if (route.request().method() === "PUT") {
      putCount += 1;
      if (putCount === 1) {
        resolveFirstPutStarted();
        await firstPutGate;
      }
    }
    await route.continue();
  });

  await page.goto(`/workspace?file=${fileId}`);
  await waitForMonacoReady(page);

  await typeInMonaco(page, "// first-edit-in-put");
  await page.getByTestId("workspace-save-btn").click();
  await firstPutStarted;

  await typeInMonaco(page, "// second-edit-while-saving");
  await expect(page.getByTestId("workspace-save-indicator")).toHaveText("未保存");

  releaseFirstPut();

  await expect.poll(() => putCount, { timeout: 12000 }).toBeGreaterThanOrEqual(2);
  await expect(page.getByTestId("workspace-save-indicator")).toHaveText("已保存", { timeout: 12000 });
  await expect(page.locator('[data-testid="monaco-code-editor"] .view-lines')).toContainText(
    "second-edit-while-saving",
    { timeout: 10000 },
  );

  const savedAfter = (await (await page.request.get(`/api/v1/workspace/files/${fileId}`)).json()) as {
    version: number;
    content: string;
  };
  expect(savedAfter.version).toBeGreaterThanOrEqual(3);
  expect(savedAfter.content).toContain("first-edit-in-put");
  expect(savedAfter.content).toContain("second-edit-while-saving");
});

test("Folder Duplicate clones nested subtree recursively from Workspace tree UI", async ({
  page,
}) => {
  const suffix = Date.now().toString(36).slice(-5);
  const folderName = `GraphPack_${suffix}`;
  const subName = "ShortestPath";
  const fileName = "dijkstra.cpp";
  const marker = `// folder-dup-marker-${suffix}`;

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const rootRes = await page.request.post("/api/v1/workspace/folders", {
    data: { name: folderName },
  });
  expect(rootRes.status()).toBe(201);
  const rootId = ((await rootRes.json()) as { id: number }).id;

  const subRes = await page.request.post("/api/v1/workspace/folders", {
    data: { name: subName, parent_id: rootId },
  });
  expect(subRes.status()).toBe(201);
  const subId = ((await subRes.json()) as { id: number }).id;

  const fileRes = await page.request.post("/api/v1/workspace/files", {
    data: {
      name: fileName,
      parent_id: subId,
      language: "cpp20",
      content: `${marker}\nint main() { return 0; }\n`,
    },
  });
  expect(fileRes.status()).toBe(201);

  await page.goto("/workspace");
  await expect(page.getByRole("heading", { name: "在线编程" })).toBeVisible();
  await expect(page.locator(`[data-testid="ws-node-${rootId}"]`)).toBeVisible();

  await page.getByTestId(`ws-action-duplicate-${rootId}`).click();

  const copyFolderRow = page.locator(`[data-node-name="${folderName}_copy"]`);
  await expect(copyFolderRow).toBeVisible({ timeout: 10000 });

  const treeData = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; path: string; node_type: string }>;
  };
  const clonedFile = treeData.nodes.find(
    (n) => n.path === `${folderName}_copy/${subName}/${fileName}`,
  );
  expect(clonedFile).toBeTruthy();

  await page.locator(`[data-testid="ws-node-${clonedFile!.id}"] .ws-tree-main`).click();
  await waitForMonacoReady(page);
  await expect(page.getByTestId("editor-file-path")).toHaveText(
    `${folderName}_copy/${subName}/${fileName}`,
  );
  await expect(page.locator('[data-testid="monaco-code-editor"] .view-lines')).toContainText(
    marker,
  );
});
