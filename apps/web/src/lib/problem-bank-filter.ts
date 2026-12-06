import type { ProblemQueryParams } from "@/lib/api-client";
import type { ProblemListItem, ProblemListResponse } from "@/lib/types";

export type UserSolveFilter = "" | "ac" | "attempted" | "unattempted";

export const PROBLEM_BANK_PAGE_SIZE = 20;
export const PROBLEM_BANK_SCAN_PAGE_SIZE = 100;
export const PROBLEM_BANK_MAX_SCAN_PAGES = 100;

export interface PaginatedProblemsSlice {
  items: ProblemListItem[];
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
}

export interface FetchAllMatchingProblemsOptions {
  baseParams: Omit<ProblemQueryParams, "page" | "page_size">;
  fetchPage: (
    params: ProblemQueryParams,
    actingOrgId?: number | null,
    signal?: AbortSignal,
  ) => Promise<ProblemListResponse>;
  actingOrgId?: number | null;
  signal?: AbortSignal;
  scanPageSize?: number;
  maxScanPages?: number;
}

function createAbortError(): Error {
  if (typeof DOMException !== "undefined") {
    return new DOMException("The operation was aborted.", "AbortError");
  }
  const err = new Error("The operation was aborted.");
  err.name = "AbortError";
  return err;
}

/**
 * Fetches all pages matching the current server-side filters using a capped
 * page loop (default page_size=100, capped at 100 pages / 10,000 items) so
 * client-side solve-status filtering sees items beyond page 1.
 */
export async function fetchAllMatchingProblems({
  baseParams,
  fetchPage,
  actingOrgId,
  signal,
  scanPageSize = PROBLEM_BANK_SCAN_PAGE_SIZE,
  maxScanPages = PROBLEM_BANK_MAX_SCAN_PAGES,
}: FetchAllMatchingProblemsOptions): Promise<ProblemListItem[]> {
  const collected: ProblemListItem[] = [];
  const seenIds = new Set<number>();
  let fetchPageNum = 1;
  let expectedTotal = Number.POSITIVE_INFINITY;

  while (fetchPageNum <= maxScanPages) {
    if (signal?.aborted) {
      throw createAbortError();
    }

    const res = await fetchPage(
      {
        ...baseParams,
        page: fetchPageNum,
        page_size: scanPageSize,
      },
      actingOrgId,
      signal,
    );

    if (signal?.aborted) {
      throw createAbortError();
    }

    expectedTotal =
      typeof res.total === "number" && res.total >= 0
        ? res.total
        : collected.length + res.items.length;

    let addedThisPage = 0;
    for (const item of res.items) {
      if (!seenIds.has(item.id)) {
        seenIds.add(item.id);
        collected.push(item);
        addedThisPage += 1;
      }
    }

    if (
      collected.length >= expectedTotal ||
      res.items.length === 0 ||
      addedThisPage === 0
    ) {
      break;
    }

    fetchPageNum += 1;
  }

  return collected;
}

export function filterAndPaginateProblems(
  allItems: readonly ProblemListItem[],
  solveStatus: Exclude<UserSolveFilter, "">,
  requestedPage: number,
  pageSize = PROBLEM_BANK_PAGE_SIZE,
): PaginatedProblemsSlice {
  const filtered = allItems.filter(
    (item) => (item.user_status ?? "unattempted") === solveStatus,
  );
  const total = filtered.length;
  const safePageSize = Math.max(1, pageSize);
  const totalPages = Math.max(1, Math.ceil(total / safePageSize));
  const page = Math.min(Math.max(1, requestedPage), totalPages);
  const start = (page - 1) * safePageSize;

  return {
    items: filtered.slice(start, start + safePageSize),
    total,
    page,
    pageSize: safePageSize,
    totalPages,
  };
}
