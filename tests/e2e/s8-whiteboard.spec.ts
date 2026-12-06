import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, username: string) {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

async function expectPaint(page: Page, color: "ink" | "red") {
  const canvas = page.locator(".excalidraw canvas.static");
  await expect
    .poll(() =>
      canvas.evaluate((canvas: HTMLCanvasElement, color) => {
        const { data } = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height);
        let pixels = 0;
        for (let i = 0; i < data.length; i += 4) {
          const r = data[i],
            g = data[i + 1],
            b = data[i + 2];
          if (
            data[i + 3] > 200 &&
            (color === "red" ? r > 230 && g < 30 && b < 30 : Math.max(r, g, b) < 140)
          )
            pixels++;
        }
        return pixels;
      }, color),
    )
    .toBeGreaterThan(30);
}

async function pasteRedPng(page: Page) {
  await page.locator(".excalidraw canvas.interactive").click();
  return dispatchPngPaste(page);
}

async function dispatchPngPaste(page: Page) {
  return page.evaluate(async () => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 32;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "red";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    const png = await new Promise<Blob>((resolve) =>
      canvas.toBlob((b) => resolve(b!), "image/png"),
    );
    const clipboard = new DataTransfer();
    clipboard.items.add(new File([png], "diagram.png", { type: "image/png" }));
    document.activeElement!.dispatchEvent(
      new ClipboardEvent("paste", {
        clipboardData: clipboard,
        bubbles: true,
        cancelable: true,
      }),
    );
    return Array.from(new Uint8Array(await png.arrayBuffer()));
  });
}

async function pasteDuringPageChange(
  page: Page,
  pageButton: string,
  succeed: boolean,
  whileUploading?: () => Promise<void>,
) {
  let releaseUpload!: () => void;
  const hold = new Promise<void>((resolve) => {
    releaseUpload = resolve;
  });
  const uploading = page.waitForRequest(
    (r) => r.url().endsWith("/api/v1/assets") && r.method() === "POST",
  );
  await page.route("**/api/v1/assets", async (route) => {
    await hold;
    if (succeed) await route.continue();
    else await route.fulfill({ status: 503, body: "Upload unavailable" });
  }, { times: 1 });
  try {
    const png = await pasteRedPng(page);
    await uploading;
    await page.getByTestId(pageButton).click();
    await expect(page.getByText("正在同步页面变更…")).toBeVisible();
    await whileUploading?.();
    return png;
  } finally {
    releaseUpload();
  }
}

test("teacher drawing, pasted image, student viewport and class snapshot work offline", async ({
  browser,
  baseURL,
}) => {
  test.setTimeout(90_000);
  const teacher = await browser.newPage({ baseURL });
  const student = await browser.newPage({ baseURL });
  teacher.setDefaultTimeout(10_000);
  student.setDefaultTimeout(10_000);
  const outbound: string[] = [];
  const external: string[] = [];
  const errors: string[] = [];
  for (const page of [teacher, student]) {
    page.on("pageerror", (e) => errors.push(e.message));
    await page.route(/^https?:\/\//, (route) => {
      if (new URL(route.request().url()).origin === new URL(baseURL!).origin)
        return route.continue();
      external.push(route.request().url());
      return route.abort();
    });
  }
  teacher.on("websocket", (socket) =>
    socket.on("framesent", ({ payload }) => outbound.push(payload.toString())),
  );
  let activeSession: string | undefined;
  try {
    await login(teacher, process.env.E2E_LIVE_TEACHER1_USERNAME || "e2e_live_teacher1");
    await teacher.goto("/teach/board");
    await teacher.getByTestId("start-live-session-btn").click();
    await expect(teacher.getByTestId("tb-ws-status")).toHaveText("已连接");
    const sessionId = (await teacher.getByTestId("tb-session-public-id").innerText()).trim();
    activeSession = sessionId;
    await teacher.getByTestId("board-mode-whiteboard").click();
    const drawing = teacher.locator(".excalidraw canvas.interactive");
    await expect(drawing).toBeVisible();
    await teacher.getByTestId("wb-broadcast-toggle-btn").click();
    await login(student, process.env.E2E_LIVE_STU1_USERNAME || "e2e_live_stu1");
    await student.goto(`/live/${sessionId}`);
    const viewing = student.locator(".excalidraw canvas.interactive");
    await expect(viewing).toBeVisible();

    const stencil = teacher.getByLabel("插入算法图元");
    async function insertThenNavigate(buttonId: string) {
      await expect(stencil.locator("option", { hasText: "1D array" })).toHaveCount(1);
      await stencil.evaluate((select: HTMLSelectElement, buttonId) => {
        select.value = [...select.options].find((option) => option.text === "1D array")!.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        document.querySelector<HTMLButtonElement>(`[data-testid="${buttonId}"]`)!.click();
      }, buttonId);
    }
    const viewer = student.getByTestId("whiteboard-viewer-slot");
    await insertThenNavigate("wb-page-add-btn");
    for (let groups = 1; groups <= 3; groups++) {
      await expect(viewer).toContainText("第 2 页");
      await expect(viewer).toContainText("0 个元素");
      await teacher.getByTestId("wb-page-tab-1").click();
      await expect(viewer).toContainText("第 1 页");
      await expect(viewer).toContainText(`${groups * 5} 个元素`);
      await expectPaint(student, "ink");
      if (groups < 3) await insertThenNavigate("wb-page-tab-2");
    }
    await teacher.getByTestId("wb-page-tab-2").click();
    await expect(viewer).toContainText("第 2 页");
    await teacher
      .locator("label")
      .filter({ has: teacher.getByRole("radio", { name: "Rectangle", exact: true }) })
      .click();
    const box = (await drawing.boundingBox())!;
    const x = box.x + box.width / 2,
      y = box.y + box.height / 2;
    await teacher.mouse.move(x, y);
    await teacher.mouse.down();
    await teacher.mouse.move(x + 100, y + 60, { steps: 6 });
    await teacher.mouse.up();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("1 个元素");
    await teacher.getByLabel("插入算法图元").selectOption({ label: "1D array" });
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("6 个元素");
    await expect(student.getByRole("radio", { name: "Rectangle", exact: true })).toHaveCount(0);
    await teacher.getByTestId("main-menu-trigger").click();
    await teacher.getByText("激光笔", { exact: true }).click();
    await teacher.mouse.move(x, y);
    await teacher.mouse.down();
    await teacher.mouse.move(x + 45, y + 15, { steps: 12 });
    await expect(student.locator(".wb-laser")).toBeVisible();
    await teacher.mouse.up();
    const teacherZoom = teacher.locator(".reset-zoom-button");
    const studentZoom = student.locator(".reset-zoom-button");
    await teacher.getByRole("button", { name: "Zoom in", exact: true }).click();
    const firstZoom = (await teacherZoom.innerText()).trim();
    await expect(studentZoom).toHaveText(firstZoom);
    await viewing.hover();
    await student.mouse.wheel(0, 150);
    const follow = student.getByRole("button", { name: "回到教师视角" });
    await expect(follow).toBeVisible();
    await teacher.getByRole("button", { name: "Zoom in", exact: true }).click();
    const nextZoom = (await teacherZoom.innerText()).trim();
    expect(nextZoom).not.toBe(firstZoom);
    await expect(studentZoom).toHaveText(firstZoom);
    await follow.click();
    await expect(studentZoom).toHaveText(nextZoom);
    await expect(follow).toBeHidden();

    await student.reload();
    await expectPaint(student, "ink");
    await teacher.getByTestId("wb-page-tab-1").click();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("第 1 页");
    await teacher.getByTestId("wb-page-tab-2").click();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("第 2 页");
    await expectPaint(student, "ink");
    await expectPaint(teacher, "ink");

    const upload = teacher.waitForResponse(
      (r) => r.url().endsWith("/api/v1/assets") && r.request().method() === "POST",
    );
    const studentImage = student.waitForResponse(
      (r) => r.request().method() === "GET" && /\/api\/v1\/assets\/[a-f0-9-]+$/.test(r.url()),
    );
    const pastedPng = await pasteDuringPageChange(teacher, "wb-page-tab-1", true, async () => {
      await teacher.getByTestId("board-mode-grid").click();
      await expect(teacher.getByTestId("live-grid-panel")).toBeVisible();
      await teacher.getByTestId("board-mode-split").click();
      await expect(teacher.getByTestId("wb-page-add-btn")).toBeDisabled();
      await teacher.getByTestId("board-mode-whiteboard").click();
    });
    const uploadResponse = await upload;
    expect(uploadResponse.status()).toBe(201);
    const uploaded = await uploadResponse.json();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("第 1 页");
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("15 个元素");
    await teacher.getByTestId("wb-page-tab-2").click();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("第 2 页");
    expect((await studentImage).status()).toBe(200);
    await expect.poll(() => outbound.some((f) => f.includes("/api/v1/assets/"))).toBe(true);
    await expectPaint(teacher, "red");
    await expectPaint(student, "red");
    const sentImages = outbound
      .map((frame) => JSON.parse(frame))
      .filter((frame) => frame.type === "wb.elements_delta")
      .flatMap((frame) => frame.payload.elements)
      .filter((el) => el.type === "image");
    expect(sentImages.length).toBeGreaterThan(0);
    expect(sentImages.every((el) => el.fileId)).toBe(true);
    await teacher.getByTestId("wb-save-snapshot-btn").click();
    await teacher.getByLabel("快照备注").fill("Algorithm exercise");
    await teacher.getByLabel("生成预览图").check();
    const snapshot = teacher.waitForResponse((r) => r.url().endsWith("/whiteboard/snapshots"));
    await teacher.getByRole("button", { name: "保存", exact: true }).click();
    const response = await snapshot;
    expect(response.status()).toBe(201);
    const { id, class_id, page_count, preview_asset_url, scene } = await response.json();
    const firstPage = scene.pages_data[scene.pages[0].id];
    expect(Object.values(firstPage.elements)).toHaveLength(15);
    expect(firstPage.files).toEqual({});
    const saved = scene.pages_data[scene.active_page_id];
    expect(Object.values(saved.elements)).toContainEqual(
      expect.objectContaining({
        type: "image",
        isDeleted: false,
        fileId: uploaded.public_id,
      }),
    );
    expect(saved.files[uploaded.public_id].url).toBe(uploaded.url);
    const asset = await student.request.get(saved.files[uploaded.public_id].url);
    expect(asset.status()).toBe(200);
    expect(await asset.body()).toEqual(Buffer.from(pastedPng));
    expect(page_count).toBe(2);
    expect(preview_asset_url).toMatch(/^\/api\/v1\/assets\//);
    const reviewPath = `/classes/${class_id}/whiteboard-snapshots/${id}`;
    const examStudent = await browser.newPage({ baseURL });
    try {
      await login(examStudent, process.env.E2E_LIVE_EXAM_STU_USERNAME || "e2e_live_exam_stu");
      expect((await examStudent.request.get(reviewPath)).status()).toBe(403);
    } finally {
      await examStudent.close();
    }
    await student.goto(`/classes/${class_id}/whiteboard-snapshots`);
    await expect(student.getByTestId("whiteboard-snapshots-gallery")).toBeVisible();
    await expect(student.getByTestId(`whiteboard-snapshot-card-${id}`)).toContainText("Algorithm exercise");
    await student.goto(reviewPath);
    await expect(student.getByRole("heading", { name: "Algorithm exercise" })).toBeVisible();
    await expect(viewing).toBeVisible();
    await expectPaint(student, "red");
    await student.getByRole("button", { name: "第 1 页" }).click();
    await expect(student.getByRole("button", { name: "第 1 页" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await student.getByRole("button", { name: "第 2 页" }).click();
    await expectPaint(student, "red");
    await teacher.getByTestId("end-live-session-btn").click();
    await teacher.getByTestId("live-session-resume-snapshot-select").selectOption(String(id));
    await teacher.getByTestId("start-live-session-btn").click();
    await expect(teacher.getByTestId("tb-ws-status")).toHaveText("已连接");
    activeSession = (await teacher.getByTestId("tb-session-public-id").innerText()).trim();
    await teacher.getByTestId("board-mode-whiteboard").click();
    await expect(teacher.getByTestId("wb-page-tab-2")).toHaveAttribute("aria-selected", "true");
    await expectPaint(teacher, "red");
    await teacher.getByTestId("wb-broadcast-toggle-btn").click();
    await student.goto(`/live/${activeSession}`);
    await expectPaint(student, "red");
    expect(outbound.filter((f) => /data:image\//i.test(f))).toEqual([]);
    expect(external).toEqual([]);
    expect(errors).toEqual([]);
  } finally {
    if (activeSession) await teacher.request.post(`/api/v1/live-sessions/${activeSession}/end`);
    await teacher.close();
    await student.close();
  }
});

test("a teacher can retry a page change when the server has not received the edits", async ({
  page,
}) => {
  let deliverEdits = false;
  await page.routeWebSocket(/live-sessions/, (client) => {
    const server = client.connectToServer();
    client.onMessage((message) => {
      if (JSON.parse(message.toString()).type !== "wb.elements_delta" || deliverEdits)
        server.send(message);
    });
  });

  await login(page, process.env.E2E_LIVE_TEACHER1_USERNAME || "e2e_live_teacher1");
  await page.goto("/teach/board");
  await page.getByTestId("start-live-session-btn").click();
  await expect(page.getByTestId("tb-ws-status")).toHaveText("已连接");
  const session = (await page.getByTestId("tb-session-public-id").innerText()).trim();
  try {
    await page.getByTestId("board-mode-whiteboard").click();
    await expect(page.getByLabel("插入算法图元").locator("option", {
      hasText: "1D array",
    })).toHaveCount(1);
    await pasteDuringPageChange(page, "wb-page-add-btn", false);
    await expect(page.getByText("图片上传失败，请重新粘贴图片后再切换页面。")).toBeVisible();
    await expect(page.getByTestId("wb-page-tab-2")).toHaveCount(0);
    // Excalidraw also reports the rejected file in its error dialog.
    const dialog = page.getByRole("dialog").filter({ hasText: "Request failed (503)" });
    await expect(dialog).toBeVisible();
    await dialog.click({ position: { x: 2, y: 2 } });
    await expect(dialog).toBeHidden();
    await page.getByLabel("插入算法图元").selectOption({ label: "1D array" });
    await page.getByTestId("wb-page-add-btn").click();
    await expect(page.getByText("当前修改尚未同步确认", { exact: false })).toBeVisible();
    await expect(page.getByTestId("wb-page-tab-2")).toHaveCount(0);
    await expectPaint(page, "ink");

    deliverEdits = true;
    await page.getByTestId("wb-page-add-btn").click();
    await expect(page.getByTestId("wb-page-tab-2")).toHaveAttribute("aria-selected", "true");
    const response = await page.request.post(`/api/v1/live-sessions/${session}/whiteboard/snapshots`, {
      data: { label: "Retry page change" },
    });
    expect(response.status()).toBe(201);
    const { scene } = await response.json();
    expect(Object.values(scene.pages_data[scene.pages[0].id].elements).filter(
      (el) => !(el as { isDeleted: boolean }).isDeleted,
    )).toHaveLength(5);
    expect(Object.keys(scene.pages_data[scene.pages[1].id].elements)).toHaveLength(0);
  } finally {
    await page.request.post(`/api/v1/live-sessions/${session}/end`);
  }
});

test("a delayed page confirmation survives Grid, Whiteboard and Split", async ({ browser, baseURL }) => {
  test.setTimeout(60_000);
  const teacher = await browser.newPage({ baseURL });
  const student = await browser.newPage({ baseURL });
  let session: string | undefined;
  let creates = 0;
  let edits = 0;
  let uploads = 0;
  let release = () => {};
  let dropSelection = false;
  let syncs = 0;
  teacher.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/api/v1/assets")) uploads++;
  });
  await teacher.routeWebSocket(/live-sessions/, (client) => {
    const server = client.connectToServer();
    const held: (string | Buffer)[] = [];
    let paused = false;
    release = () => {
      paused = false;
      for (const message of held.splice(0)) client.send(message);
    };
    server.onMessage((message) => {
      if (JSON.parse(message.toString()).type === "session.state_sync") syncs++;
      if (paused) held.push(message);
      else client.send(message);
    });
    client.onMessage((message) => {
      const { type } = JSON.parse(message.toString());
      if (dropSelection && type === "wb.page_select") {
        dropSelection = false;
        client.close({ code: 1012 });
        server.close();
        return;
      }
      if (type === "wb.page_create") {
        creates++;
        paused = true;
      }
      if (type === "wb.elements_delta") edits++;
      server.send(message);
    });
  });

  try {
    await Promise.all([
      login(teacher, process.env.E2E_LIVE_TEACHER1_USERNAME || "e2e_live_teacher1"),
      login(student, process.env.E2E_LIVE_STU1_USERNAME || "e2e_live_stu1"),
    ]);
    await teacher.goto("/teach/board");
    await teacher.getByTestId("start-live-session-btn").click();
    await expect(teacher.getByTestId("tb-ws-status")).toHaveText("已连接");
    session = (await teacher.getByTestId("tb-session-public-id").innerText()).trim();
    await teacher.getByTestId("board-mode-whiteboard").click();
    await teacher.getByTestId("wb-broadcast-toggle-btn").click();
    await student.goto(`/live/${session}`);
    const viewer = student.getByTestId("whiteboard-viewer-slot");
    await expect(viewer).toContainText("第 1 页");

    const add = teacher.getByTestId("wb-page-add-btn");
    await add.click();
    await expect(viewer).toContainText("第 2 页");
    await expect(teacher.getByText("等待服务器响应超时", { exact: false })).toBeVisible();
    for (const mode of ["whiteboard", "split"]) {
      await teacher.getByTestId("board-mode-grid").click();
      await expect(add).toHaveCount(0);
      await teacher.getByTestId(`board-mode-${mode}`).click();
      await expect(teacher.getByTestId("wb-page-tab-1")).toHaveAttribute("aria-selected", "true");
      const canvas = teacher.locator("canvas.interactive");
      await expect(canvas).toBeVisible();
      const bounds = (await canvas.boundingBox())!;
      await teacher.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
      await dispatchPngPaste(teacher);
      await add.click({ force: true });
      await expect(add).toBeDisabled();
    }
    expect({ creates, edits, uploads }).toEqual({ creates: 1, edits: 0, uploads: 0 });
    release();
    await expect(teacher.getByTestId("wb-page-tab-2")).toHaveAttribute("aria-selected", "true");
    await expect(add).toBeEnabled();
    const png = await pasteRedPng(teacher);
    await expectPaint(teacher, "red");
    await expectPaint(student, "red");
    const snapshot = await teacher.request.post(`/api/v1/live-sessions/${session}/whiteboard/snapshots`, {
      data: { label: "Confirmed page" },
    });
    expect(snapshot.status()).toBe(201);
    const { scene } = await snapshot.json();
    expect(scene.pages).toHaveLength(2);
    const [first, second] = scene.pages.map(({ id }: { id: string }) => scene.pages_data[id]);
    expect(first.elements).toEqual({});
    expect(first.files).toEqual({});
    expect(Object.values(second.elements)).toEqual([expect.objectContaining({ type: "image" })]);
    const [asset] = Object.values(second.files) as { url: string }[];
    expect(Object.keys(second.files)).toHaveLength(1);
    expect(await (await student.request.get(asset.url)).body()).toEqual(Buffer.from(png));
    expect({ creates, uploads }).toEqual({ creates: 1, uploads: 1 });

    // Drop a manual selection before delivery. Reconnect must unlock the same active page.
    const previousSyncs = syncs;
    dropSelection = true;
    await teacher.getByTestId("wb-page-tab-1").click();
    await expect.poll(() => syncs).toBeGreaterThan(previousSyncs);
    await expect(add).toBeEnabled();
    await expect(teacher.getByTestId("wb-page-tab-2")).toHaveAttribute("aria-selected", "true");
    await expectPaint(teacher, "red");
    await teacher.getByTestId("wb-page-tab-1").click();
    await expect(viewer).toContainText("第 1 页");
  } finally {
    release();
    if (session) await teacher.request.post(`/api/v1/live-sessions/${session}/end`);
    await teacher.close();
    await student.close();
  }
});
