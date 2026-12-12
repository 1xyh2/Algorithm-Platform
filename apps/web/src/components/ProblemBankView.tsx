"use client";

import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleDot,
  RotateCcw,
  Search,
  Settings2,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleButton, AppleCard, FilterToggle } from "@/components/ui/ApplePrimitives";
import {
  fetchProblems,
  fetchTopicTags,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import {
  PROBLEM_BANK_PAGE_SIZE,
  fetchAllMatchingProblems,
  filterAndPaginateProblems,
  type PaginatedProblemsSlice,
  type UserSolveFilter,
} from "@/lib/problem-bank-filter";
import {
  hasRoleAtLeast,
  type ProblemDifficulty,
  type ProblemListItem,
  type ProblemListResponse,
  type SourcePlatform,
  type TopicTagSummary,
} from "@/lib/types";

const DIFFICULTY_META: Record<
  ProblemDifficulty,
  { label: string; tone: "green" | "orange" | "red" }
> = {
  easy: { label: "简单", tone: "green" },
  medium: { label: "中等", tone: "orange" },
  hard: { label: "困难", tone: "red" },
};

const VISIBILITY_META: Record<
  string,
  { label: string; tone: "blue" | "purple" | "neutral" }
> = {
  platform_public: { label: "公开题库", tone: "blue" },
  org_only: { label: "机构题库", tone: "purple" },
  private: { label: "私有", tone: "neutral" },
};

const SOURCE_PLATFORM_LABEL: Record<string, string> = {
  local: "本地",
  luogu: "洛谷",
  codeforces: "CF",
  atcoder: "AT",
};

type LoadedProblemBankState =
  | {
      mode: "paged";
      scopeKey: string;
      data: ProblemListResponse;
    }
  | {
      mode: "full";
      scopeKey: string;
      allItems: ProblemListItem[];
    };

export function ProblemBankView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [tags, setTags] = useState<TopicTagSummary[]>([]);
  const [loaded, setLoaded] = useState<LoadedProblemBankState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [difficulty, setDifficulty] = useState<ProblemDifficulty | "">("");
  const [solveStatus, setSolveStatus] = useState<UserSolveFilter>("");
  const [selectedTagId, setSelectedTagId] = useState<string>("");
  const [contestSeries, setContestSeries] = useState("");
  const [contestYear, setContestYear] = useState("");
  const [sourcePlatform, setSourcePlatform] = useState<SourcePlatform | "">("");
  const [page, setPage] = useState(1);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const reqIdRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const listControllerRef = useRef<AbortController | null>(null);

  const isTeacherOrAbove = hasRoleAtLeast(user.role, "teacher");
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    setLoaded(null);
    setError(null);
    setLoading(true);
    setPage(1);
  }, [scopeKey]);

  useEffect(() => {
    if (!switchingOrg) {
      return;
    }
    scopeEpochRef.current += 1;
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    setLoaded(null);
    setError(null);
    setLoading(true);
  }, [switchingOrg]);

  useEffect(() => {
    return () => {
      scopeEpochRef.current += 1;
      listControllerRef.current?.abort();
      listControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetchTopicTags(controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) {
          setTags(list);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  const tagGroups = useMemo(() => {
    const categories = tags.filter((t) => t.parent_id === null);
    const byParent = new Map<number, TopicTagSummary[]>();
    for (const tag of tags) {
      if (tag.parent_id !== null) {
        const list = byParent.get(tag.parent_id) ?? [];
        list.push(tag);
        byParent.set(tag.parent_id, list);
      }
    }
    return categories.map((cat) => ({
      category: cat,
      children: byParent.get(cat.id) ?? [],
    }));
  }, [tags]);

  const isSolveFilterActive = solveStatus !== "";
  const pagedRequestPage = isSolveFilterActive ? 1 : page;

  const loadProblems = useCallback(async () => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;

    const reqId = ++reqIdRef.current;
    const epoch = scopeEpochRef.current;

    if (waitingForInitialOrg || switchingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(true);
      return;
    }

    const controller = new AbortController();
    listControllerRef.current = controller;
    setLoading(true);
    setError(null);

    try {
      const parsedTagId = selectedTagId ? Number.parseInt(selectedTagId, 10) : NaN;
      const parsedYear = contestYear.trim() ? Number.parseInt(contestYear.trim(), 10) : NaN;
      const baseParams = {
        q: appliedSearch,
        difficulty,
        tag_ids: Number.isInteger(parsedTagId) && parsedTagId > 0 ? [parsedTagId] : undefined,
        contest_series: contestSeries.trim() || undefined,
        contest_year:
          Number.isInteger(parsedYear) && parsedYear >= 1970 && parsedYear <= 2100
            ? parsedYear
            : undefined,
        source_platform: sourcePlatform,
      };

      if (isSolveFilterActive) {
        const allItems = await fetchAllMatchingProblems({
          baseParams,
          fetchPage: fetchProblems,
          actingOrgId: targetOrgId,
          signal: controller.signal,
        });
        if (
          controller.signal.aborted ||
          reqId !== reqIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ mode: "full", scopeKey, allItems });
        setLoading(false);
        return;
      }

      const data = await fetchProblems(
        {
          ...baseParams,
          page: pagedRequestPage,
          page_size: PROBLEM_BANK_PAGE_SIZE,
        },
        targetOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current
      ) {
        return;
      }
      setLoaded({ mode: "paged", scopeKey, data });
      setLoading(false);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setLoaded(null);
      setError(getLocalizedApiError(err, "加载题目列表失败"));
      setLoading(false);
    }
  }, [
    appliedSearch,
    contestSeries,
    contestYear,
    difficulty,
    isSolveFilterActive,
    pagedRequestPage,
    scopeKey,
    selectedTagId,
    sourcePlatform,
    switchingOrg,
    targetOrgId,
    waitingForInitialOrg,
  ]);

  useEffect(() => {
    void loadProblems();
    return () => {
      listControllerRef.current?.abort();
      listControllerRef.current = null;
    };
  }, [loadProblems]);

  const viewData = useMemo<PaginatedProblemsSlice | null>(() => {
    if (waitingForInitialOrg || switchingOrg || !loaded || loaded.scopeKey !== scopeKey) {
      return null;
    }
    if (solveStatus) {
      if (loaded.mode !== "full") {
        return null;
      }
      return filterAndPaginateProblems(
        loaded.allItems,
        solveStatus,
        page,
        PROBLEM_BANK_PAGE_SIZE,
      );
    }
    if (loaded.mode !== "paged") {
      return null;
    }
    const pageSize = Math.max(1, loaded.data.page_size || PROBLEM_BANK_PAGE_SIZE);
    const totalPages = Math.max(1, Math.ceil(loaded.data.total / pageSize));
    return {
      items: loaded.data.items,
      total: loaded.data.total,
      page: Math.min(Math.max(1, page), totalPages),
      pageSize,
      totalPages,
    };
  }, [loaded, page, scopeKey, solveStatus, switchingOrg, waitingForInitialOrg]);

  const visibleItems = viewData?.items ?? [];

  const handleSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    setPage(1);
    setAppliedSearch(searchInput);
  };

  const handleResetFilters = () => {
    setSearchInput("");
    setAppliedSearch("");
    setDifficulty("");
    setSolveStatus("");
    setSelectedTagId("");
    setContestSeries("");
    setContestYear("");
    setSourcePlatform("");
    setPage(1);
  };

  const totalPages = viewData?.totalPages ?? 1;
  const currentPage = viewData?.page ?? page;
  const hasActiveFilters = Boolean(
    appliedSearch ||
      difficulty ||
      solveStatus ||
      selectedTagId ||
      contestSeries.trim() ||
      contestYear.trim() ||
      sourcePlatform,
  );

  return (
    <div className="space-y-5" data-testid="problem-bank-view">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">题库</h1>
          {viewData ? (
            <AppleBadge tone="blue" className="apple-tabular">
              共 {viewData.total} 题
            </AppleBadge>
          ) : null}
        </div>

        {isTeacherOrAbove ? (
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href="/teach/problems"
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue)] px-4 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-hover)]"
            >
              <Settings2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>管理机构题库</span>
            </Link>
            {isSuperAdmin ? (
              <Link
                href="/admin/problems"
                className="inline-flex h-9 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 text-[13px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <ShieldCheck className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
                <span>管理公开题库</span>
              </Link>
            ) : null}
          </div>
        ) : null}
      </div>

      <AppleCard className="overflow-hidden p-0!">
        <form className="space-y-3 border-b border-[var(--apple-glass-border)] p-4 sm:p-5" onSubmit={handleSearchSubmit}>
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="relative min-w-0 flex-1 basis-48">
              <Search
                className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                strokeWidth={1.8}
              />
              <input
                id="problem-search-input"
                aria-label="搜索题目"
                value={searchInput}
                type="search"
                placeholder="搜索题号、外站 ID 或标题"
                data-testid="problem-search-input"
                onChange={(e) => setSearchInput(e.target.value)}
                className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] pr-3.5 pl-10 text-[14px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
              />
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <AppleButton
                type="submit"
                variant="primary"
                size="md"
                data-testid="problem-search-submit"
              >
                <Search className="h-4 w-4" strokeWidth={1.8} />
                <span>搜索</span>
              </AppleButton>
              <FilterToggle
                expanded={filtersOpen}
                aria-controls="problem-filters"
                count={[difficulty, solveStatus, selectedTagId, sourcePlatform, contestSeries.trim(), contestYear.trim()].filter(Boolean).length}
                onToggle={() => setFiltersOpen(!filtersOpen)}
              />
              {hasActiveFilters || searchInput ? (
                <AppleButton variant="ghost" onClick={handleResetFilters}>
                  <RotateCcw className="h-4 w-4" aria-hidden />
                  重置
                </AppleButton>
              ) : null}
            </div>
          </div>

          <div
            id="problem-filters"
            hidden={!filtersOpen}
            className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6"
          >
            <div className="space-y-1">
              <label
                htmlFor="problem-filter-difficulty"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                难度
              </label>
              <select
                id="problem-filter-difficulty"
                value={difficulty}
                data-testid="problem-filter-difficulty"
                onChange={(e) => {
                  setDifficulty(e.target.value as ProblemDifficulty | "");
                  setPage(1);
                }}
                className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              >
                <option value="">全部难度</option>
                <option value="easy">简单</option>
                <option value="medium">中等</option>
                <option value="hard">困难</option>
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="problem-filter-status"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                做题状态
              </label>
              <select
                id="problem-filter-status"
                value={solveStatus}
                data-testid="problem-filter-status"
                onChange={(e) => {
                  setSolveStatus(e.target.value as UserSolveFilter);
                  setPage(1);
                }}
                className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              >
                <option value="">全部状态</option>
                <option value="ac">已通过 (AC)</option>
                <option value="attempted">尝试中</option>
                <option value="unattempted">未尝试</option>
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="problem-filter-tag"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                算法标签
              </label>
              <select
                id="problem-filter-tag"
                value={selectedTagId}
                data-testid="problem-filter-tag"
                onChange={(e) => {
                  setSelectedTagId(e.target.value);
                  setPage(1);
                }}
                className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              >
                <option value="">全部标签</option>
                {tagGroups.map(({ category, children }) => (
                  <optgroup key={category.id} label={category.name}>
                    <option value={String(category.id)}>{category.name}（全部）</option>
                    {children.map((child) => (
                      <option key={child.id} value={String(child.id)}>
                        {child.name}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="problem-filter-platform"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                来源平台
              </label>
              <select
                id="problem-filter-platform"
                value={sourcePlatform}
                onChange={(e) => {
                  setSourcePlatform(e.target.value as SourcePlatform | "");
                  setPage(1);
                }}
                className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              >
                <option value="">全部平台</option>
                <option value="local">本地自建</option>
                <option value="luogu">洛谷</option>
                <option value="codeforces">CF</option>
                <option value="atcoder">AT</option>
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="problem-filter-series"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                赛事系列
              </label>
              <input
                id="problem-filter-series"
                value={contestSeries}
                placeholder="输入赛事系列"
                onChange={(e) => {
                  setContestSeries(e.target.value);
                  setPage(1);
                }}
                className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              />
            </div>

            <div className="space-y-1">
              <label
                htmlFor="problem-filter-year"
                className="block text-[13px] font-medium text-[var(--apple-ink-secondary)]"
              >
                赛事年份
              </label>
              <input
                id="problem-filter-year"
                inputMode="numeric"
                value={contestYear}
                placeholder="如 2025"
                onChange={(e) => {
                  setContestYear(e.target.value);
                  setPage(1);
                }}
                className="apple-tabular h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              />
            </div>
          </div>
        </form>

        {error ? (
          <div role="alert" className="bg-[var(--apple-red-soft)] px-5 py-3 text-[14px] text-[var(--apple-red)]">
            {error}
          </div>
        ) : null}

        {viewData && totalPages > 1 ? (
          <div className="flex flex-wrap items-center justify-end gap-3 border-b border-[var(--apple-glass-border)] px-4 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={currentPage <= 1 || loading}
                onClick={() => setPage((p) => Math.max(1, Math.min(p, totalPages) - 1))}
              >
                <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>上一页</span>
              </AppleButton>
              <span
                data-ui-meta
                className="apple-tabular px-1.5 text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                第 {currentPage} / {totalPages} 页
              </span>
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={currentPage >= totalPages || loading}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                <span>下一页</span>
                <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.8} />
              </AppleButton>
            </div>
          </div>
        ) : null}

        {loading && !viewData ? (
          <div className="px-5 py-12 text-center text-[14px] text-[var(--apple-ink-secondary)]">
            正在加载题库...
          </div>
        ) : viewData && visibleItems.length === 0 ? (
          <div
            data-testid="problem-bank-empty"
            data-ui-state="empty"
            className="flex flex-col items-center justify-center gap-3 px-5 py-14 text-center"
          >
            <div className="text-[14px] font-medium text-[var(--apple-ink-secondary)]">
              暂无符合当前筛选条件的已发布题目
            </div>
            {hasActiveFilters ? (
              <AppleButton variant="secondary" size="sm" onClick={handleResetFilters}>
                <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>清除筛选条件</span>
              </AppleButton>
            ) : null}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table aria-label="题目列表" className="w-full border-collapse text-left max-[1200px]:block">
              <thead className="max-[1200px]:sr-only">
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/55 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="py-3 pr-3 pl-5 whitespace-nowrap">状态</th>
                  <th className="px-3 py-3 whitespace-nowrap">题号</th>
                  <th className="px-3 py-3">题目名称</th>
                  <th className="px-3 py-3 whitespace-nowrap">难度</th>
                  <th className="px-3 py-3 whitespace-nowrap">算法标签</th>
                  <th className="px-3 py-3 whitespace-nowrap">来源 / 赛事</th>
                  <th className="px-3 py-3 whitespace-nowrap">范围</th>
                  <th className="py-3 pr-5 pl-3 text-right whitespace-nowrap">通过率</th>
                </tr>
              </thead>
              <tbody className="max-[1200px]:block divide-y divide-[var(--apple-glass-border)] text-[14px]">
                {visibleItems.map((item) => {
                  const diff = DIFFICULTY_META[item.difficulty];
                  const vis = VISIBILITY_META[item.visibility] ?? {
                    label: item.visibility,
                    tone: "neutral" as const,
                  };
                  const userStatus = item.user_status ?? "unattempted";
                  const ratePct =
                    item.submission_count > 0
                      ? `${Math.round((item.accepted_count / item.submission_count) * 100)}%`
                      : null;
                  const platformName = item.source_platform
                    ? (SOURCE_PLATFORM_LABEL[item.source_platform] ?? item.source_platform)
                    : null;
                  const sourceMeta = [
                    item.contest_series
                      ? `${item.contest_series}${item.contest_year ? ` ${item.contest_year}` : ""}`
                      : null,
                    platformName && item.external_id
                      ? `${platformName} · ${item.external_id}`
                      : platformName,
                  ]
                    .filter(Boolean)
                    .join(" / ");

                  return (
                    <tr
                      key={item.id}
                      data-testid={`problem-row-${item.problem_code}`}
                      className="transition-colors hover:bg-[var(--apple-surface-secondary)]/50 max-[1200px]:flex max-[1200px]:flex-wrap max-[1200px]:items-center max-[1200px]:gap-x-2.5 max-[1200px]:gap-y-2 max-[1200px]:p-4 max-[1200px]:[&>td]:p-0"
                    >
                      <td className="py-3.5 pr-3 pl-5 whitespace-nowrap">
                        <span
                          data-testid={`problem-status-${item.problem_code}`}
                          data-user-status={userStatus}
                          className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-medium whitespace-nowrap ${
                            userStatus === "ac"
                              ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                              : userStatus === "attempted"
                                ? "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]"
                                : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]"
                          }`}
                        >
                          {userStatus === "ac" ? (
                            <CheckCircle2 className="h-3.5 w-3.5" strokeWidth={2} />
                          ) : userStatus === "attempted" ? (
                            <CircleDot className="h-3.5 w-3.5" strokeWidth={2} />
                          ) : null}
                          {userStatus === "ac"
                            ? "AC"
                            : userStatus === "attempted"
                              ? "尝试中"
                              : "未尝试"}
                        </span>
                      </td>

                      <td className="max-[1200px]:-order-2 max-[1200px]:mr-auto px-3 py-3.5 font-mono text-[13.5px] font-semibold whitespace-nowrap">
                        <Link
                          href={`/problems/${item.problem_code}`}
                          className="text-[var(--apple-blue)] transition-colors hover:underline"
                        >
                          {item.problem_code}
                        </Link>
                      </td>

                      <td className="min-[1200px]:min-w-[180px] px-3 py-3.5 [overflow-wrap:anywhere] max-[1200px]:order-1 max-[1200px]:basis-full">
                        <div className="flex flex-wrap items-center gap-2">
                          <Link
                            href={`/problems/${item.problem_code}`}
                            className="text-[15px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                          >
                            {item.title}
                          </Link>
                          {item.available_langs.length > 1 ? (
                            <AppleBadge tone="neutral">双语</AppleBadge>
                          ) : null}
                        </div>
                      </td>

                      <td className="px-3 py-3.5 whitespace-nowrap">
                        <AppleBadge tone={diff.tone}>{diff.label}</AppleBadge>
                      </td>

                      <td className="px-3 py-3.5 max-[1200px]:order-2 max-[1200px]:has-[:empty]:hidden">
                        <div className="flex flex-wrap items-center gap-1">
                          {item.tags.slice(0, 4).map((tag) => (
                            <AppleBadge key={tag.id} tone="neutral">
                              {tag.name}
                            </AppleBadge>
                          ))}
                        </div>
                      </td>

                      <td className="apple-tabular max-[1200px]:order-4 max-w-60 px-3 py-3.5 text-[13px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
                        {sourceMeta || "—"}
                      </td>

                      <td className="px-3 py-3.5 whitespace-nowrap max-[1200px]:order-3">
                        <AppleBadge tone={vis.tone}>{vis.label}</AppleBadge>
                      </td>

                      <td className="apple-tabular max-[1200px]:order-5 max-[1200px]:ml-auto py-3.5 pr-5 pl-3 text-right font-mono text-[13px] whitespace-nowrap">
                        <span className="mr-1 min-[1200px]:sr-only">通过率</span>
                        {ratePct ? (
                          <span className="inline-flex items-baseline gap-1.5">
                            <span className="font-semibold text-[var(--apple-ink)]">{ratePct}</span>
                            <span className="text-[12px] text-[var(--apple-ink-secondary)]">
                              ({item.accepted_count}/{item.submission_count})
                            </span>
                          </span>
                        ) : (
                          <span className="text-[var(--apple-ink-tertiary)]">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>
    </div>
  );
}
