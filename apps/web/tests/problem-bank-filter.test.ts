import assert from "node:assert/strict";
import test from "node:test";

import {
  fetchAllMatchingProblems,
  filterAndPaginateProblems,
} from "../src/lib/problem-bank-filter.ts";
import type { ProblemListItem, ProblemListResponse, UserProblemStatus } from "../src/lib/types.ts";

function makeProblem(id: number, userStatus: UserProblemStatus | undefined): ProblemListItem {
  return {
    id,
    problem_code: `P${1000 + id}`,
    title: `测试题目 ${id}`,
    available_langs: ["zh"],
    visibility: "platform_public",
    status: "published",
    origin_org_id: null,
    created_by: 1,
    source_platform: "local",
    external_id: null,
    source_url: null,
    source_difficulty: null,
    difficulty: "medium",
    contest_series: null,
    contest_year: null,
    time_limit_ms: 1000,
    memory_limit_kb: 262144,
    strict_limits: false,
    has_test_bundle: true,
    active_test_bundle_id: 1,
    submission_count: 10,
    accepted_count: 5,
    user_status: userStatus,
    tags: [],
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  };
}

test("fetchAllMatchingProblems collects items across multiple pages and finds item #21 AC", async () => {
  const dataset = Array.from({ length: 21 }, (_, idx) =>
    makeProblem(idx + 1, idx === 20 ? "ac" : "unattempted"),
  );
  const requestedPages: Array<{ page?: number; page_size?: number }> = [];

  // Simulate a backend that returns at most 20 items per page even when page_size=100 is requested.
  const all = await fetchAllMatchingProblems({
    baseParams: { difficulty: "" },
    fetchPage: async (params): Promise<ProblemListResponse> => {
      requestedPages.push({ page: params.page, page_size: params.page_size });
      const page = params.page ?? 1;
      const start = (page - 1) * 20;
      return {
        items: dataset.slice(start, start + 20),
        total: dataset.length,
        page,
        page_size: 20,
      };
    },
  });

  assert.equal(all.length, 21);
  assert.deepEqual(requestedPages, [
    { page: 1, page_size: 100 },
    { page: 2, page_size: 100 },
  ]);

  const filtered = filterAndPaginateProblems(all, "ac", 1, 20);
  assert.equal(filtered.total, 1);
  assert.equal(filtered.totalPages, 1);
  assert.equal(filtered.page, 1);
  assert.deepEqual(
    filtered.items.map((p) => p.problem_code),
    ["P1021"],
  );
});

test("filterAndPaginateProblems paginates multi-page filtered lists and clamps page bounds", () => {
  const dataset = Array.from({ length: 45 }, (_, idx) =>
    makeProblem(idx + 1, idx % 2 === 0 ? "attempted" : "ac"),
  );
  // 23 attempted (odd ids 1,3,...,45) and 22 ac (even ids 2,4,...,44)
  const page1 = filterAndPaginateProblems(dataset, "attempted", 1, 20);
  assert.equal(page1.total, 23);
  assert.equal(page1.totalPages, 2);
  assert.equal(page1.page, 1);
  assert.equal(page1.items.length, 20);
  assert.equal(page1.items[0].id, 1);

  const page2 = filterAndPaginateProblems(dataset, "attempted", 2, 20);
  assert.equal(page2.total, 23);
  assert.equal(page2.totalPages, 2);
  assert.equal(page2.page, 2);
  assert.deepEqual(
    page2.items.map((p) => p.id),
    [41, 43, 45],
  );

  // Out-of-range page clamps cleanly to last page.
  const clamped = filterAndPaginateProblems(dataset, "attempted", 99, 20);
  assert.equal(clamped.page, 2);
  assert.equal(clamped.items.length, 3);
});

test("fetchAllMatchingProblems respects AbortController cancellation and maxScanPages cap", async () => {
  const controller = new AbortController();
  let calls = 0;

  await assert.rejects(
    () =>
      fetchAllMatchingProblems({
        baseParams: {},
        signal: controller.signal,
        fetchPage: async (params): Promise<ProblemListResponse> => {
          calls += 1;
          if (calls === 1) {
            controller.abort();
          }
          return {
            items: [makeProblem(params.page ?? 1, "unattempted")],
            total: 500,
            page: params.page ?? 1,
            page_size: 1,
          };
        },
      }),
    (err: unknown) => err instanceof Error && err.name === "AbortError",
  );
  assert.equal(calls, 1);

  let cappedCalls = 0;
  const capped = await fetchAllMatchingProblems({
    baseParams: {},
    maxScanPages: 3,
    scanPageSize: 2,
    fetchPage: async (params): Promise<ProblemListResponse> => {
      cappedCalls += 1;
      const p = params.page ?? 1;
      return {
        items: [makeProblem(p * 2 - 1, "ac"), makeProblem(p * 2, "ac")],
        total: 1000,
        page: p,
        page_size: 2,
      };
    },
  });
  assert.equal(cappedCalls, 3);
  assert.equal(capped.length, 6);
});
