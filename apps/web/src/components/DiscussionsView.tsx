"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUp,
  Building2,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Lock,
  MessageSquare,
  Pin,
  Plus,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { ModerationLogsDrawer } from "@/components/ModerationLogsDrawer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  createDiscussion,
  fetchDiscussionClasses,
  fetchDiscussions,
  toggleDiscussionUpvote,
} from "@/lib/discussion-api";
import {
  DISCUSSION_CATEGORY_META,
  DISCUSSION_CATEGORY_ORDER,
  getAllowedCategoriesForRole,
  validateDiscussionThreadInput,
  type DiscussionCategory,
  type DiscussionClassSummary,
  type DiscussionScopeFilter,
  type DiscussionScopeType,
  type DiscussionSort,
  type DiscussionThreadListResponse,
} from "@/lib/discussion-domain";
import { hasRoleAtLeast } from "@/lib/types";
import { useDiscussionRefresh } from "@/lib/use-discussion-refresh";

interface LoadedDiscussionsState {
  scopeKey: string;
  data: DiscussionThreadListResponse;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

const SCOPE_TABS: readonly { id: DiscussionScopeFilter; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "org_forum", label: "机构论坛" },
  { id: "problem", label: "题目讨论" },
];

function categoryBadgeTone(
  tone: "qa" | "solution" | "share" | "announcement",
): "blue" | "green" | "purple" | "orange" {
  if (tone === "solution") return "green";
  if (tone === "share") return "purple";
  if (tone === "announcement") return "orange";
  return "blue";
}

function localizeDiscussionError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "EXAM_MODE_ACTIVE") {
      return "考试模式进行中，讨论区暂已禁用";
    }
    if (err.code === "UGC_RAW_HTML_FORBIDDEN") {
      return "内容不支持原始网页标签，请使用标准排版语法";
    }
    if (err.code === "PROBLEM_NOT_FOUND") {
      return "未找到对应题目编号";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function DiscussionsView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const isTeacherOrAbove = hasRoleAtLeast(user.role, "teacher");
  const isAdmin = hasRoleAtLeast(user.role, "org_admin");
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const needsActingOrg = isSuperAdmin && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  const [classes, setClasses] = useState<DiscussionClassSummary[]>([]);
  const [loaded, setLoaded] = useState<LoadedDiscussionsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [examLocked, setExamLocked] = useState(false);

  const [scopeTab, setScopeTab] = useState<DiscussionScopeFilter>("all");
  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [classId, setClassId] = useState<string>("");
  const [category, setCategory] = useState<DiscussionCategory | "">("");
  const [sort, setSort] = useState<DiscussionSort>("activity");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [page, setPage] = useState(1);

  const [createOpen, setCreateOpen] = useState(false);
  const [createScope, setCreateScope] = useState<DiscussionScopeType>("org_forum");
  const [createProblemCode, setCreateProblemCode] = useState("");
  const [createClassId, setCreateClassId] = useState<string>("");
  const [createCategory, setCreateCategory] = useState<DiscussionCategory>("qa");
  const [createTitle, setCreateTitle] = useState("");
  const [createContent, setCreateContent] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const [modLogsOpen, setModLogsOpen] = useState(false);

  const reqSeqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!createOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !creating) {
        setCreateOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [createOpen, creating]);

  useEffect(() => {
    if ((isSuperAdmin && loadingOrgs) || switchingOrg || needsActingOrg) {
      setClasses([]);
      return;
    }
    const controller = new AbortController();
    fetchDiscussionClasses(targetOrgId, controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) {
          setClasses(list);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setClasses([]);
        }
      });
    return () => controller.abort();
  }, [isSuperAdmin, loadingOrgs, needsActingOrg, switchingOrg, targetOrgId]);

  const loadDiscussions = useCallback(
    async (background = false) => {
      if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
        return;
      }
      if (needsActingOrg) {
        setLoaded(null);
        setLoading(false);
        setError(null);
        setExamLocked(false);
        return;
      }

      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = ++reqSeqRef.current;

      if (!background) setLoading(true);
      try {
        const data = await fetchDiscussions(
          {
            scope_type: scopeTab,
            class_id: classId ? Number(classId) : undefined,
            category,
            q: appliedSearch || undefined,
            sort,
            include_deleted: isAdmin ? includeDeleted : false,
            page,
            page_size: 20,
          },
          targetOrgId,
          controller.signal,
        );
        if (seq === reqSeqRef.current && !controller.signal.aborted) {
          setExamLocked(false);
          setError(null);
          setLoaded({ scopeKey, data });
        }
      } catch (err: unknown) {
        if (seq !== reqSeqRef.current || controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setLoaded(null);
        if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
          setExamLocked(true);
          setError(localizeDiscussionError(err, "考试模式进行中，讨论区暂已禁用"));
        } else {
          setError(localizeDiscussionError(err, "加载讨论列表失败"));
        }
      } finally {
        if (seq === reqSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [
      appliedSearch,
      category,
      classId,
      includeDeleted,
      isAdmin,
      isSuperAdmin,
      loadingOrgs,
      needsActingOrg,
      page,
      scopeKey,
      scopeTab,
      sort,
      switchingOrg,
      targetOrgId,
    ],
  );

  useEffect(() => {
    void loadDiscussions();
    return () => controllerRef.current?.abort();
  }, [loadDiscussions]);

  useDiscussionRefresh(loadDiscussions, !needsActingOrg);

  const handleFilterSubmit = (event: FormEvent) => {
    event.preventDefault();
    setPage(1);
    setAppliedSearch(searchInput.trim());
  };

  const handleUpvoteToggle = async (threadId: number, currentlyUpvoted: boolean) => {
    try {
      const updated = await toggleDiscussionUpvote(threadId, !currentlyUpvoted, targetOrgId);
      setLoaded((prev) => {
        if (!prev) {
          return prev;
        }
        return {
          ...prev,
          data: {
            ...prev.data,
            items: prev.data.items.map((item) =>
              item.id === threadId
                ? { ...item, my_upvoted: updated.upvoted, upvote_count: updated.upvote_count }
                : item,
            ),
          },
        };
      });
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 403) {
        setLoaded(null);
        await loadDiscussions();
      }
      setError(localizeDiscussionError(err, "更新赞同状态失败"));
    }
  };

  const handleCreateSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setCreateError(null);
    const check = validateDiscussionThreadInput({
      scopeType: createScope,
      problemCode: createScope === "problem" ? createProblemCode : null,
      category: createCategory,
      title: createTitle,
      content: createContent,
      isTeacherOrAbove,
    });
    if (check.error) {
      setCreateError(check.error);
      return;
    }

    setCreating(true);
    try {
      await createDiscussion(
        {
          scope_type: createScope,
          problem_code: createScope === "problem" ? createProblemCode.trim() : null,
          class_id: createScope === "org_forum" && createClassId ? Number(createClassId) : null,
          category: createCategory,
          title: check.title,
          content: check.content,
        },
        targetOrgId,
      );
      setCreateOpen(false);
      setCreateTitle("");
      setCreateContent("");
      setCreateProblemCode("");
      setCreateClassId("");
      setCreateCategory("qa");
      setPage(1);
      await loadDiscussions();
    } catch (err: unknown) {
      setCreateError(localizeDiscussionError(err, "发布讨论失败"));
    } finally {
      setCreating(false);
    }
  };

  const allowedCreateCategories = getAllowedCategoriesForRole(isTeacherOrAbove);
  const currentData = loaded?.scopeKey === scopeKey ? loaded.data : null;
  const totalPages = currentData
    ? Math.max(1, Math.ceil(currentData.total / currentData.page_size))
    : 1;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="discussions-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
            <MessageSquare className="h-5 w-5" strokeWidth={1.8} />
          </span>
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            讨论区
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {isTeacherOrAbove && !needsActingOrg ? (
            <AppleButton
              variant="secondary"
              size="md"
              data-testid="open-moderation-logs-btn"
              onClick={() => setModLogsOpen(true)}
            >
              <ShieldCheck className="h-4 w-4" strokeWidth={1.8} />
              <span>管理日志</span>
            </AppleButton>
          ) : null}
          {!examLocked && !needsActingOrg ? (
            <AppleButton
              variant="primary"
              size="md"
              data-testid="new-discussion-btn"
              onClick={() => {
                setCreateError(null);
                setCreateOpen(true);
              }}
            >
              <Plus className="h-4 w-4" strokeWidth={2} />
              <span>发起讨论</span>
            </AppleButton>
          ) : null}
        </div>
      </div>

      {needsActingOrg ? (
        <AppleCard data-testid="discussions-needs-org">
          <div
            data-ui-state="empty"
            className="flex items-center gap-3 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <Building2 className="h-5 w-5 shrink-0 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>请先在顶部切换所属机构，再浏览或管理讨论区。</span>
          </div>
        </AppleCard>
      ) : examLocked ? (
        <AppleCard data-testid="discussions-exam-locked" className="mx-auto max-w-lg">
          <div className="flex flex-col items-start gap-4">
            <div className="flex items-center gap-2.5 text-[var(--apple-orange)]">
              <Lock className="h-5 w-5" strokeWidth={1.8} />
              <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                考试模式进行中
              </h2>
            </div>
            <p role="alert" className="text-[14px] text-[var(--apple-ink-secondary)]">
              {error ?? "考试模式期间讨论区暂已禁用。"}
            </p>
            <Link
              href="/contests"
              className="inline-flex h-9 items-center rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[13.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              返回比赛
            </Link>
          </div>
        </AppleCard>
      ) : (
        <>
          <AppleCard className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div
                role="tablist"
                aria-label="讨论范围"
                className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
              >
                {SCOPE_TABS.map((tab) => {
                  const active = scopeTab === tab.id;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-testid={`disc-scope-tab-${tab.id}`}
                      onClick={() => {
                        setScopeTab(tab.id);
                        if (tab.id === "problem") {
                          setClassId("");
                        }
                        setPage(1);
                      }}
                      className={`relative z-10 cursor-pointer rounded-full px-3.5 py-1 text-[13px] font-medium whitespace-nowrap transition-colors ${
                        active
                          ? "text-[var(--apple-ink)]"
                          : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                      }`}
                    >
                      {active ? (
                        <motion.span
                          layoutId="disc-scope-pill"
                          transition={APPLE_SPRING_SNAPPY}
                          className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                        />
                      ) : null}
                      {tab.label}
                    </button>
                  );
                })}
              </div>

              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="快捷分类筛选">
                <button
                  type="button"
                  onClick={() => {
                    setCategory("");
                    setPage(1);
                  }}
                  className={`cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium transition-colors ${
                    category === ""
                      ? "bg-[var(--apple-ink)] text-[var(--apple-surface)]"
                      : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  全部
                </button>
                {DISCUSSION_CATEGORY_ORDER.map((cat) => {
                  const active = category === cat;
                  return (
                    <button
                      key={cat}
                      type="button"
                      onClick={() => {
                        setCategory(active ? "" : cat);
                        setPage(1);
                      }}
                      className={`cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium transition-colors ${
                        active
                          ? "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)]"
                          : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                      }`}
                    >
                      {DISCUSSION_CATEGORY_META[cat].label}
                    </button>
                  );
                })}
              </div>
            </div>

            <form
              onSubmit={handleFilterSubmit}
              className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-12 lg:items-end"
            >
              <label className="block space-y-1.5 lg:col-span-4">
                <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  关键词搜索
                </span>
                <div className="relative">
                  <Search
                    className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                    strokeWidth={1.8}
                  />
                  <input
                    type="search"
                    className={`${INPUT_CLASS} pl-9`}
                    placeholder="搜索线段树、并查集、题号或正文..."
                    data-testid="disc-search-input"
                    value={searchInput}
                    onChange={(event) => setSearchInput(event.target.value)}
                  />
                </div>
              </label>

              <label className="block space-y-1.5 lg:col-span-2">
                <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  班级
                </span>
                <select
                  className={INPUT_CLASS}
                  data-testid="disc-class-filter"
                  value={classId}
                  disabled={scopeTab === "problem"}
                  onChange={(event) => {
                    setClassId(event.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">全部班级</option>
                  {classes.map((cls) => (
                    <option key={cls.id} value={String(cls.id)}>
                      {cls.name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1.5 lg:col-span-2">
                <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  分类
                </span>
                <select
                  className={INPUT_CLASS}
                  data-testid="disc-category-filter"
                  value={category}
                  onChange={(event) => {
                    setCategory(event.target.value as DiscussionCategory | "");
                    setPage(1);
                  }}
                >
                  <option value="">全部分类</option>
                  {DISCUSSION_CATEGORY_ORDER.map((cat) => (
                    <option key={cat} value={cat}>
                      {DISCUSSION_CATEGORY_META[cat].label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1.5 lg:col-span-2">
                <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  排序
                </span>
                <select
                  className={INPUT_CLASS}
                  data-testid="disc-sort-select"
                  value={sort}
                  onChange={(event) => {
                    setSort(event.target.value as DiscussionSort);
                    setPage(1);
                  }}
                >
                  <option value="activity">最近活跃</option>
                  <option value="newest">最新发布</option>
                  <option value="upvotes">最多赞同</option>
                </select>
              </label>

              <div className="lg:col-span-2">
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  fullWidth
                  data-testid="disc-search-submit"
                >
                  搜索
                </AppleButton>
              </div>
            </form>

            {isAdmin ? (
              <div className="border-t border-[var(--apple-glass-border)] pt-3">
                <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
                  <input
                    type="checkbox"
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                    checked={includeDeleted}
                    data-testid="disc-include-deleted-toggle"
                    onChange={(event) => {
                      setIncludeDeleted(event.target.checked);
                      setPage(1);
                    }}
                  />
                  <span>包含已删除讨论</span>
                </label>
              </div>
            ) : null}
          </AppleCard>

          {error ? (
            <div
              role="alert"
              data-testid="discussions-error"
              className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
            >
              {error}
            </div>
          ) : null}

          {loading && !currentData ? (
            <AppleCard>
              <div className="py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                正在加载讨论区...
              </div>
            </AppleCard>
          ) : !currentData || currentData.items.length === 0 ? (
            <AppleCard data-testid="discussions-empty">
              <div
                data-ui-state="empty"
                className="flex flex-col items-center justify-center gap-3 py-10 text-center"
              >
                <MessageSquare
                  className="h-8 w-8 text-[var(--apple-ink-tertiary)]"
                  strokeWidth={1.6}
                />
                <div className="text-[14px] font-medium text-[var(--apple-ink-secondary)]">
                  暂无符合条件的讨论
                </div>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setCreateError(null);
                    setCreateOpen(true);
                  }}
                >
                  <Plus className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>发起首篇讨论</span>
                </AppleButton>
              </div>
            </AppleCard>
          ) : (
            <div className="space-y-3" data-testid="discussions-list">
              {currentData.items.map((thread) => {
                const catMeta = DISCUSSION_CATEGORY_META[thread.category];
                return (
                  <article
                    key={thread.id}
                    data-testid={`discussion-card-${thread.id}`}
                    className={`rounded-[22px] border p-5 transition-shadow hover:shadow-[var(--apple-shadow-card)] ${
                      thread.deleted_at
                        ? "border-[var(--apple-red)]/30 bg-[var(--apple-red-soft)]/50"
                        : thread.is_pinned
                          ? "border-[var(--apple-blue)]/30 bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                          : "border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-4">
                      <div className="min-w-0 flex-1 space-y-2">
                        <Link
                          href={`/discussions/${thread.id}`}
                          data-testid={`discussion-link-${thread.id}`}
                          className="block text-[16.5px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                        >
                          {thread.title}
                        </Link>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {thread.is_pinned ? (
                            <AppleBadge tone="orange" data-testid={`discussion-pinned-${thread.id}`}>
                              <Pin className="h-3 w-3" strokeWidth={2} />
                              <span>置顶</span>
                            </AppleBadge>
                          ) : null}
                          <AppleBadge tone={categoryBadgeTone(catMeta.tone)}>
                            {catMeta.label}
                          </AppleBadge>
                          {thread.problem ? (
                            <Link
                              href={`/problems/${thread.problem.problem_code}`}
                              className="inline-flex items-center rounded-full bg-[var(--apple-surface-secondary)] px-2.5 py-0.5 font-mono text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                            >
                              {thread.problem.problem_code} · {thread.problem.title}
                            </Link>
                          ) : null}
                          {thread.classroom ? (
                            <AppleBadge tone="neutral">班级：{thread.classroom.name}</AppleBadge>
                          ) : null}
                          {thread.accepted_reply_id ? (
                            <AppleBadge tone="green">
                              <CheckCircle2 className="h-3 w-3" strokeWidth={2} />
                              <span>已采纳</span>
                            </AppleBadge>
                          ) : null}
                          {thread.is_locked ? (
                            <AppleBadge tone="orange">
                              <Lock className="h-3 w-3" strokeWidth={2} />
                              <span>已锁定</span>
                            </AppleBadge>
                          ) : null}
                          {thread.locked_by_active_contest ? (
                            <AppleBadge tone="orange">比赛期间自动锁定</AppleBadge>
                          ) : null}
                          {thread.deleted_at ? <AppleBadge tone="red">已删除</AppleBadge> : null}
                        </div>
                      </div>

                      {!thread.deleted_at ? (
                        <button
                          type="button"
                          data-testid={`discussion-upvote-${thread.id}`}
                          onClick={() => void handleUpvoteToggle(thread.id, thread.my_upvoted)}
                          className={`inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-full px-3 text-[12.5px] font-medium apple-tabular transition-colors ${
                            thread.my_upvoted
                              ? "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)]"
                              : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                          }`}
                        >
                          <ArrowUp className="h-3.5 w-3.5" strokeWidth={2.2} />
                          <span>{thread.upvote_count}</span>
                        </button>
                      ) : null}
                    </div>

                    {thread.content_excerpt ? (
                      <p className="mt-2.5 line-clamp-2 text-[13.5px] leading-relaxed text-[var(--apple-ink-secondary)]">
                        {thread.content_excerpt
                          .replace(/\$\$([^$]+)\$\$/g, "$1")
                          .replace(/\$([^$]+)\$/g, "$1")
                          .replace(/\^\{([^}]+)\}/g, "^$1")
                          .replace(/_\{([^}]+)\}/g, "_$1")
                          .replace(/`([^`]+)`/g, "$1")}
                      </p>
                    ) : null}

                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--apple-glass-border)] pt-2.5 text-[12.5px] text-[var(--apple-ink-secondary)]">
                      <span>
                        <strong className="font-medium text-[var(--apple-ink)]">
                          {thread.author.display_name}
                        </strong>{" "}
                        (@{thread.author.username})
                      </span>
                      <span className="apple-tabular">
                        {thread.reply_count} 条回复 · 活跃于{" "}
                        {new Date(thread.last_activity_at).toLocaleString("zh-CN")}
                      </span>
                    </div>
                  </article>
                );
              })}
            </div>
          )}

          {currentData && totalPages > 1 ? (
            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <span className="apple-tabular text-[13px] text-[var(--apple-ink-secondary)]">
                第 {currentData.page} / {totalPages} 页 · 共 {currentData.total} 篇讨论
              </span>
              <div className="flex items-center gap-2">
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>上一页</span>
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => p + 1)}
                >
                  <span>下一页</span>
                  <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                </AppleButton>
              </div>
            </div>
          ) : null}
        </>
      )}

      <AnimatePresence>
        {createOpen ? (
          <motion.div
            key="create-discussion-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="发起新讨论"
            data-testid="create-discussion-modal"
            onClick={(event) => {
              if (event.target === event.currentTarget && !creating) {
                setCreateOpen(false);
              }
            }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.form
              initial={{ opacity: 0, scale: 0.96, y: 12 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 12 }}
              transition={APPLE_SPRING_DEFAULT}
              onClick={(e) => e.stopPropagation()}
              onSubmit={handleCreateSubmit}
              className="apple-glass-thick flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-[26px] border shadow-[var(--apple-shadow-float)]"
            >
              <div className="flex items-center justify-between border-b border-[var(--apple-glass-border)] px-6 py-4">
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  发起新讨论
                </h2>
                <AppleButton
                  variant="ghost"
                  size="sm"
                  aria-label="关闭弹窗"
                  disabled={creating}
                  onClick={() => setCreateOpen(false)}
                >
                  <X className="h-4 w-4" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>

              <div className="flex-1 space-y-4 overflow-y-auto px-6 py-5">
                {createError ? (
                  <div
                    role="alert"
                    data-testid="create-discussion-error"
                    className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
                  >
                    {createError}
                  </div>
                ) : null}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      讨论范围
                    </span>
                    <select
                      className={INPUT_CLASS}
                      data-testid="create-disc-scope"
                      value={createScope}
                      onChange={(event) => setCreateScope(event.target.value as DiscussionScopeType)}
                    >
                      <option value="org_forum">机构论坛</option>
                      <option value="problem">题目讨论</option>
                    </select>
                  </label>

                  {createScope === "problem" ? (
                    <label className="block space-y-1.5">
                      <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                        题目编号
                      </span>
                      <input
                        type="text"
                        className={`${INPUT_CLASS} font-mono`}
                        placeholder="如 P1001"
                        data-testid="create-disc-problem-code"
                        value={createProblemCode}
                        onChange={(event) => setCreateProblemCode(event.target.value)}
                      />
                    </label>
                  ) : (
                    <label className="block space-y-1.5">
                      <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                        所属班级（可选）
                      </span>
                      <select
                        className={INPUT_CLASS}
                        data-testid="create-disc-class"
                        value={createClassId}
                        onChange={(event) => setCreateClassId(event.target.value)}
                      >
                        <option value="">全机构可见</option>
                        {classes.map((cls) => (
                          <option key={cls.id} value={String(cls.id)}>
                            {cls.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}

                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      分类
                    </span>
                    <select
                      className={INPUT_CLASS}
                      data-testid="create-disc-category"
                      value={createCategory}
                      onChange={(event) =>
                        setCreateCategory(event.target.value as DiscussionCategory)
                      }
                    >
                      {allowedCreateCategories.map((cat) => (
                        <option key={cat} value={cat}>
                          {DISCUSSION_CATEGORY_META[cat].label}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <label className="block space-y-1.5">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    标题
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    maxLength={200}
                    placeholder="概括你的问题、题解思路或通知主题..."
                    data-testid="create-disc-title"
                    value={createTitle}
                    onChange={(event) => setCreateTitle(event.target.value)}
                  />
                </label>

                <MarkdownLatexEditor
                  id="create-discussion-content"
                  label="讨论内容（支持数学公式与粘贴上传图片）"
                  value={createContent}
                  onChange={setCreateContent}
                  rows={8}
                  allowImageUpload
                  allowExternalImages={false}
                  actingOrgId={targetOrgId}
                  testIdPrefix="create-disc-editor"
                />
              </div>

              <div className="flex items-center justify-end gap-2 border-t border-[var(--apple-glass-border)] px-6 py-4">
                <AppleButton
                  variant="secondary"
                  size="md"
                  disabled={creating}
                  onClick={() => setCreateOpen(false)}
                >
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={creating}
                  data-testid="create-disc-submit"
                >
                  {creating ? "正在发布..." : "发布讨论"}
                </AppleButton>
              </div>
            </motion.form>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <ModerationLogsDrawer
        open={modLogsOpen}
        onClose={() => setModLogsOpen(false)}
        canRestore={isAdmin}
        actingOrgId={targetOrgId}
        onRestored={() => void loadDiscussions()}
      />
    </motion.div>
  );
}
