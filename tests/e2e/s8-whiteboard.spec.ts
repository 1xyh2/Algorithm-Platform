import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, username: string) {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026");
  await page.getByRole("button", { name: "Sign In" }).click();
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
    await expect(teacher.getByTestId("tb-ws-status")).toHaveText("connected");
    const sessionId = (await teacher.getByTestId("tb-session-public-id").innerText()).trim();
    activeSession = sessionId;
    await teacher.getByTestId("board-mode-whiteboard").click();
    const drawing = teacher.locator(".excalidraw canvas.interactive");
    await expect(drawing).toBeVisible();
    await teacher.getByTestId("wb-page-add-btn").click();
    await expect(teacher.getByTestId("wb-page-tab-2")).toHaveAttribute("aria-selected", "true");
    await teacher.getByTestId("wb-broadcast-toggle-btn").click();
    await login(student, process.env.E2E_LIVE_STU1_USERNAME || "e2e_live_stu1");
    await student.goto(`/live/${sessionId}`);
    const viewing = student.locator(".excalidraw canvas.interactive");
    await expect(viewing).toBeVisible();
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
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("1 elem");
    await teacher.getByLabel("Insert algorithm stencil").selectOption({ label: "1D array" });
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("6 elem");
    await expect(student.getByRole("radio", { name: "Rectangle", exact: true })).toHaveCount(0);
    await teacher.getByTestId("main-menu-trigger").click();
    await teacher.getByText("Laser pointer", { exact: true }).click();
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
    const follow = student.getByRole("button", { name: "Return to Teacher View" });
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
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("Page 1");
    await teacher.getByTestId("wb-page-tab-2").click();
    await expect(student.getByTestId("whiteboard-viewer-slot")).toContainText("Page 2");
    await expectPaint(student, "ink");
    await expectPaint(teacher, "ink");

    // Keep the file ID pending across several whiteboard flush intervals.
    await teacher.route(
      "**/api/v1/assets",
      async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 350));
        await route.continue();
      },
      { times: 1 },
    );
    const upload = teacher.waitForResponse(
      (r) => r.url().endsWith("/api/v1/assets") && r.request().method() === "POST",
    );
    const studentImage = student.waitForResponse(
      (r) => r.request().method() === "GET" && /\/api\/v1\/assets\/[a-f0-9-]+$/.test(r.url()),
    );
    await drawing.click();
    const pastedPng = await teacher.evaluate(async () => {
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
    const uploadResponse = await upload;
    expect(uploadResponse.status()).toBe(201);
    const uploaded = await uploadResponse.json();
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
    await teacher.getByLabel("Snapshot label").fill("Algorithm exercise");
    await teacher.getByLabel("PNG preview").check();
    const snapshot = teacher.waitForResponse((r) => r.url().endsWith("/whiteboard/snapshots"));
    await teacher.getByRole("button", { name: "Save", exact: true }).click();
    const response = await snapshot;
    expect(response.status()).toBe(201);
    const { id, class_id, page_count, preview_asset_url, scene } = await response.json();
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
    await student.goto(reviewPath);
    await expect(student.getByRole("heading", { name: "Algorithm exercise" })).toBeVisible();
    await expect(viewing).toBeVisible();
    await expectPaint(student, "red");
    await student.getByRole("button", { name: "Page 1" }).click();
    await expect(student.getByRole("button", { name: "Page 1" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await student.getByRole("button", { name: "Page 2" }).click();
    await expectPaint(student, "red");
    await teacher.getByTestId("end-live-session-btn").click();
    await teacher.getByTestId("live-session-resume-snapshot-select").selectOption(String(id));
    await teacher.getByTestId("start-live-session-btn").click();
    await expect(teacher.getByTestId("tb-ws-status")).toHaveText("connected");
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
