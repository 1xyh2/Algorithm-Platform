import { expect, test, type Page } from "@playwright/test";

const STUDENT_USERNAME = process.env.E2E_STUDENT_USERNAME || "e2e_student_a";
const DEFAULT_PASSWORD = process.env.E2E_DEFAULT_PASSWORD || "E2eInitPass#2026";

interface ObservedSseEvent {
  url: string;
  event: string;
  data: {
    event_type?: string;
    status?: string;
    verdict?: string;
    is_terminal?: boolean;
    judged_cases?: number;
    total_cases?: number;
    case?: { case_id?: string; verdict?: string };
  } | null;
  ts: number;
}

interface ObservedDomState {
  stageStatus: string | null;
  stageText: string | null;
  verdict: string | null;
  verdictText: string | null;
  transport: string | null;
  hasCase1: boolean;
  hasCase2: boolean;
}

async function loginViaUi(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录" }).click();
}

async function waitForMonacoReady(page: Page): Promise<void> {
  await expect(
    page.locator('[data-testid="monaco-code-editor"][data-monaco-ready="true"]'),
  ).toBeVisible({ timeout: 20000 });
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

test("Student submits C++20 AC solution, observes live pre-terminal SSE progress before AC, inspects history after deleting workspace file, and sees AC badge in Problem Bank", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const win = window as unknown as {
      EventSource?: typeof EventSource;
      __s4SseEvents?: ObservedSseEvent[];
    };
    const NativeEventSource = win.EventSource;
    if (typeof NativeEventSource !== "function") {
      return;
    }
    win.__s4SseEvents = [];
    class ObservedEventSource extends NativeEventSource {
      constructor(url: string | URL, init?: EventSourceInit) {
        super(url, init);
        const urlStr = String(url);
        if (/\/api\/v1\/submissions\/\d+\/events(\?|$)/.test(urlStr)) {
          const events = (win.__s4SseEvents = win.__s4SseEvents || []);
          for (const eventName of ["progress", "result", "timeout"]) {
            this.addEventListener(eventName, (rawEv: Event) => {
              const rawData = (rawEv as MessageEvent<string>).data;
              let parsed: ObservedSseEvent["data"] = null;
              if (typeof rawData === "string" && rawData) {
                try {
                  parsed = JSON.parse(rawData) as ObservedSseEvent["data"];
                } catch {
                  parsed = null;
                }
              }
              events.push({
                url: urlStr,
                event: eventName,
                data: parsed,
                ts: Date.now(),
              });
            });
          }
        }
      }
    }
    win.EventSource = ObservedEventSource as typeof EventSource;
  });

  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);

  const listResp = await page.request.get("/api/v1/problems");
  expect(listResp.ok()).toBe(true);
  const listData = (await listResp.json()) as {
    items: Array<{ id: number; problem_code: string; title: string }>;
  };
  const targetProblem =
    listData.items.find((p) => p.title.includes("A + B")) ?? listData.items[0];
  expect(targetProblem).toBeTruthy();

  const preTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null }>;
  };
  for (const node of preTree.nodes.filter((n) => n.problem_id === targetProblem.id)) {
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
  }

  await page.goto(`/problems/${targetProblem.problem_code}`);
  await expect(page.getByTestId("problem-statement-panel")).toBeVisible();
  await waitForMonacoReady(page);

  const acSource = [
    "#include <ctime>",
    "#include <iostream>",
    "int main() {",
    "    long long a = 0, b = 0;",
    "    if (std::cin >> a >> b) {",
    "        std::clock_t start = std::clock();",
    "        while (double(std::clock() - start) / CLOCKS_PER_SEC < 0.20) {}",
    '        std::cout << (a + b) << "\\n";',
    "    }",
    "    return 0;",
    "}",
    "",
  ].join("\n");

  await setMonacoSource(page, acSource);

  await page.evaluate(() => {
    const win = window as unknown as {
      __s4DomStates?: ObservedDomState[];
      __s4DomObserver?: MutationObserver;
    };
    win.__s4DomStates = [];
    const states = win.__s4DomStates;
    const capture = () => {
      const panel = document.querySelector('[data-testid="submission-status-panel"]');
      if (!panel) {
        return;
      }
      const stageBadge = panel.querySelector('[data-testid="submission-stage-badge"]');
      const verdictBadge = panel.querySelector('[data-testid="submission-verdict-badge"]');
      const transportEl = panel.querySelector('[data-testid="submission-transport"]');
      const next: ObservedDomState = {
        stageStatus: stageBadge?.getAttribute("data-status") ?? null,
        stageText: stageBadge?.textContent?.trim() ?? null,
        verdict: verdictBadge?.getAttribute("data-verdict") ?? null,
        verdictText: verdictBadge?.textContent?.trim() ?? null,
        transport: transportEl?.getAttribute("data-transport") ?? null,
        hasCase1: panel.querySelector('[data-testid="submission-case-1"]') !== null,
        hasCase2: panel.querySelector('[data-testid="submission-case-2"]') !== null,
      };
      const prev = states[states.length - 1];
      if (!prev || JSON.stringify(prev) !== JSON.stringify(next)) {
        states.push(next);
      }
    };
    const observer = new MutationObserver(capture);
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
    });
    win.__s4DomObserver = observer;
    capture();
  });

  await page.getByTestId("problem-submit-btn").click();

  await expect(page.getByTestId("submission-status-panel")).toBeVisible({ timeout: 10000 });
  await expect(
    page.locator(
      '[data-testid="submission-stage-badge"][data-status="compiling"], [data-testid="submission-stage-badge"][data-status="judging"]',
    ),
  ).toBeVisible({ timeout: 15000 });

  await expect(page.getByTestId("submission-verdict-badge")).toHaveText("AC", {
    timeout: 25000,
  });
  await expect(page.getByTestId("submission-transport")).toHaveText("实时推送");
  await expect(page.getByTestId("submission-case-grid")).toBeVisible();
  await expect(page.getByTestId("submission-case-1")).toContainText("AC");
  await expect(page.getByTestId("submission-case-2")).toContainText("AC");
  await expect(page.getByTestId("problem-detail-user-status")).toHaveText("AC");

  const { sseEvents, domStates } = await page.evaluate(() => {
    const win = window as unknown as {
      __s4SseEvents?: ObservedSseEvent[];
      __s4DomStates?: ObservedDomState[];
      __s4DomObserver?: MutationObserver;
    };
    win.__s4DomObserver?.disconnect();
    return {
      sseEvents: win.__s4SseEvents ?? [],
      domStates: win.__s4DomStates ?? [],
    };
  });

  const resultEventIdx = sseEvents.findIndex((ev) => ev.event === "result");
  expect(resultEventIdx).toBeGreaterThan(0);
  const progressBeforeResult = sseEvents
    .slice(0, resultEventIdx)
    .filter((ev) => ev.event === "progress");
  expect(progressBeforeResult.length).toBeGreaterThanOrEqual(1);
  expect(
    progressBeforeResult.some(
      (ev) => ev.data?.status === "compiling" || ev.data?.status === "judging",
    ),
  ).toBe(true);
  expect(
    progressBeforeResult.some(
      (ev) =>
        ev.data?.event_type === "testcase_progress" &&
        ev.data?.status === "judging" &&
        (ev.data?.judged_cases ?? 0) >= 1 &&
        ev.data?.case?.case_id === "1",
    ),
  ).toBe(true);
  expect(sseEvents[resultEventIdx]?.data?.verdict).toBe("AC");
  expect(sseEvents[resultEventIdx]?.data?.is_terminal).toBe(true);

  const verdictDomIdx = domStates.findIndex((st) => st.verdictText === "AC");
  expect(verdictDomIdx).toBeGreaterThan(0);
  const preTerminalDomStates = domStates.slice(0, verdictDomIdx);
  expect(
    preTerminalDomStates.some(
      (st) =>
        st.verdictText === null &&
        st.transport === "sse" &&
        ((st.stageStatus === "compiling" && st.stageText === "编译中") ||
          (st.stageStatus === "judging" && /^评测中 \(\d+\/2\)$/.test(st.stageText ?? ""))),
    ),
  ).toBe(true);
  expect(
    preTerminalDomStates.some(
      (st) =>
        st.verdictText === null &&
        st.transport === "sse" &&
        st.stageStatus === "judging" &&
        /^评测中 \([12]\/2\)$/.test(st.stageText ?? "") &&
        st.hasCase1,
    ),
  ).toBe(true);

  const activeIdText = (await page.getByTestId("submission-active-id").textContent()) ?? "";
  const submissionId = Number(activeIdText.replace("#", "").trim());
  expect(submissionId).toBeGreaterThan(0);

  await page.getByTestId("submission-open-detail-btn").click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeVisible();
  await expect(page.getByTestId("submission-detail-verdict")).toHaveText("AC");
  await expect(page.getByTestId("submission-detail-case-grid")).toBeVisible();
  await expect(page.getByTestId("submission-detail-source-code")).toContainText("std::cout << (a + b)");
  await page.getByTestId("submission-detail-close").click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeHidden();

  const afterTree = (await (await page.request.get("/api/v1/workspace/tree")).json()) as {
    nodes: Array<{ id: number; problem_id: number | null }>;
  };
  const boundFiles = afterTree.nodes.filter((n) => n.problem_id === targetProblem.id);
  expect(boundFiles.length).toBeGreaterThanOrEqual(1);
  for (const node of boundFiles) {
    const delResp = await page.request.delete(`/api/v1/workspace/nodes/${node.id}`);
    expect(delResp.ok()).toBe(true);
    const purgeResp = await page.request.delete(`/api/v1/workspace/nodes/${node.id}/purge`);
    expect(purgeResp.ok()).toBe(true);
  }

  await page.getByTestId("problem-tab-submissions").click();
  await expect(page.getByTestId("problem-submissions-panel")).toBeVisible();
  await expect(page.getByTestId(`submission-history-row-${submissionId}`)).toBeVisible({
    timeout: 10000,
  });
  await expect(page.getByTestId(`submission-history-verdict-${submissionId}`)).toHaveText("AC");

  await page.getByTestId(`submission-history-open-${submissionId}`).click();
  await expect(page.getByTestId("submission-detail-drawer")).toBeVisible();
  await expect(page.getByTestId("submission-detail-source-code")).toContainText("std::cout << (a + b)");
  await page.getByTestId("submission-detail-close").click();

  await page.goto("/problems");
  await expect(page.getByTestId("problem-bank-view")).toBeVisible();
  const statusBadge = page.getByTestId(`problem-status-${targetProblem.problem_code}`);
  await expect(statusBadge).toHaveText("AC");
  await expect(statusBadge).toHaveAttribute("data-user-status", "ac");
});

test("long submission history scrolls to the last record on phone and desktop", async ({ page }) => {
  const items = Array.from({ length: 24 }, (_, index) => ({
    id: 24 - index,
    created_at: "2026-12-12T08:00:00Z",
    status: "finished",
    verdict: "AC",
    language: "cpp20",
    raw_score: 100,
    max_score: 100,
    time_ms: 8,
    memory_kb: 512,
    blind_masked: false,
  }));
  await page.route(/\/api\/v1\/problems\/[^/]+\/submissions\?/, (route) =>
    route.fulfill({ json: { items, total: items.length, page: 1, page_size: 30 } }),
  );
  await loginViaUi(page, STUDENT_USERNAME, DEFAULT_PASSWORD);
  await expect(page).toHaveURL(/\/dashboard$/);
  await page.goto("/problems");
  await page.locator('[data-testid^="problem-row-"] a').first().click();
  await page.getByTestId("problem-tab-submissions").click();
  await expect(page.getByTestId("submission-history-table").locator("tbody tr")).toHaveCount(items.length);

  const details = page.getByRole("region", { name: "题目详情" });
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    await details.evaluate((element) => { element.scrollTop = element.scrollHeight; });
    await expect(page.getByTestId("submission-history-open-1")).toBeInViewport({ ratio: 1 });
  }
});
