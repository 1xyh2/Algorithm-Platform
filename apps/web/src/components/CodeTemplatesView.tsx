"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUp,
  BadgeCheck,
  Building2,
  ChevronLeft,
  ChevronRight,
  Code2,
  FileCode2,
  Lock,
  MessageSquare,
  Plus,
  Search,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, fetchTopicTags, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  createCodeTemplate,
  fetchCodeTemplates,
  toggleCodeTemplateUpvote,
} from "@/lib/template-api";
import {
  TEMPLATE_MAX_CODE_BYTES,
  TEMPLATE_MAX_TOPIC_TAGS,
  formatTemplateLanguageLabel,
  getTemplateBadgeLabel,
  normalizeFreeTagsInput,
  validateTemplateFormInput,
  type CodeTemplateListResponse,
  type TemplateSort,
  type TemplateVisibility,
  type TemplateVisibilityFilter,
} from "@/lib/template-domain";
import { hasRoleAtLeast, type TopicTagSummary } from "@/lib/types";
import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_LANGUAGE_ORDER,
  formatByteSize,
  normalizeWorkspaceLanguage,
  utf8ByteLength,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";

interface LoadedTemplatesState {
  scopeKey: string;
  data: CodeTemplateListResponse;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

const VISIBILITY_TABS: readonly { value: TemplateVisibilityFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "org_shared", label: "机构共享" },
  { value: "private", label: "私有" },
];

function badgeToneForTemplate(
  tone: "verified" | "community" | "private",
): "green" | "blue" | "neutral" {
  if (tone === "verified") return "green";
  if (tone === "community") return "blue";
  return "neutral";
}

function localizeTemplateError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "EXAM_MODE_ACTIVE") {
      return "考试模式进行中，暂不可访问代码模板";
    }
    if (err.code === "UGC_RAW_HTML_FORBIDDEN") {
      return "内容不支持原始网页标签，请使用标准排版语法";
    }
    if (err.code === "TEMPLATE_CONFLICT" || err.status === 409) {
      return "模板已被其他人修改，请刷新后再保存";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function CodeTemplatesView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const isAdmin = hasRoleAtLeast(user.role, "org_admin");
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const needsActingOrg = isSuperAdmin && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  const [tags, setTags] = useState<TopicTagSummary[]>([]);
  const [loaded, setLoaded] = useState<LoadedTemplatesState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [examLocked, setExamLocked] = useState(false);

  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [language, setLanguage] = useState<WorkspaceLanguage | "">("");
  const [selectedTagId, setSelectedTagId] = useState<string>("");
  const [freeTagInput, setFreeTagInput] = useState("");
  const [appliedFreeTag, setAppliedFreeTag] = useState("");
  const [visibility, setVisibility] = useState<TemplateVisibilityFilter>("all");
  const [verifiedOnly, setVerifiedOnly] = useState(false);
  const [sort, setSort] = useState<TemplateSort>("updated");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [page, setPage] = useState(1);

  const [createOpen, setCreateOpen] = useState(false);
  const [createTitle, setCreateTitle] = useState("");
  const [createLanguage, setCreateLanguage] = useState<WorkspaceLanguage>(
    normalizeWorkspaceLanguage(user.preferred_language),
  );
  const [createVisibility, setCreateVisibility] = useState<TemplateVisibility>("org_shared");
  const [createTagIds, setCreateTagIds] = useState<number[]>([]);
  const [createFreeTags, setCreateFreeTags] = useState("");
  const [createCode, setCreateCode] = useState(
    WORKSPACE_LANGUAGES[normalizeWorkspaceLanguage(user.preferred_language)].starterCode,
  );
  const [createNotes, setCreateNotes] = useState("");
  const [createChangeNote, setCreateChangeNote] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const reqIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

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

  const leafOrSelectableTags = useMemo(() => {
    const childTags = tags.filter((t) => t.parent_id !== null);
    return childTags.length > 0 ? childTags : tags;
  }, [tags]);

  const loadTemplates = useCallback(async () => {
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
    const reqId = ++reqIdRef.current;

    setLoading(true);
    setError(null);
    setExamLocked(false);
    try {
      const data = await fetchCodeTemplates(
        {
          q: appliedSearch || undefined,
          language,
          topic_tag_id: selectedTagId ? Number(selectedTagId) : undefined,
          free_tag: appliedFreeTag || undefined,
          visibility,
          verified_only: verifiedOnly,
          sort,
          include_deleted: isAdmin ? includeDeleted : false,
          page,
          page_size: 20,
        },
        targetOrgId,
        controller.signal,
      );
      if (reqId !== reqIdRef.current || controller.signal.aborted) {
        return;
      }
      setLoaded({ scopeKey, data });
    } catch (err: unknown) {
      if (reqId !== reqIdRef.current || isAbortError(err)) {
        return;
      }
      if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
        setExamLocked(true);
        setLoaded(null);
        setError(localizeTemplateError(err, "考试模式进行中，暂不可访问代码模板"));
      } else {
        setError(localizeTemplateError(err, "加载代码模板失败"));
      }
    } finally {
      if (reqId === reqIdRef.current) {
        setLoading(false);
      }
    }
  }, [
    appliedFreeTag,
    appliedSearch,
    includeDeleted,
    isAdmin,
    isSuperAdmin,
    language,
    loadingOrgs,
    needsActingOrg,
    page,
    scopeKey,
    selectedTagId,
    sort,
    switchingOrg,
    targetOrgId,
    verifiedOnly,
    visibility,
  ]);

  useEffect(() => {
    void loadTemplates();
    return () => controllerRef.current?.abort();
  }, [loadTemplates]);

  const handleFilterSubmit = (event: FormEvent) => {
    event.preventDefault();
    setPage(1);
    setAppliedSearch(searchInput.trim());
    setAppliedFreeTag(freeTagInput.trim());
  };

  const handleToggleCreateTag = (tagId: number) => {
    setCreateTagIds((prev) => {
      if (prev.includes(tagId)) {
        return prev.filter((id) => id !== tagId);
      }
      if (prev.length >= TEMPLATE_MAX_TOPIC_TAGS) {
        return prev;
      }
      return [...prev, tagId];
    });
  };

  const handleCreateSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setCreateError(null);
    const validationErr = validateTemplateFormInput({
      title: createTitle,
      language: createLanguage,
      code: createCode,
      topicTagIds: createTagIds,
      freeTagsRaw: createFreeTags,
    });
    if (validationErr) {
      setCreateError(validationErr);
      return;
    }
    const { tags: parsedFreeTags } = normalizeFreeTagsInput(createFreeTags);
    setCreating(true);
    try {
      await createCodeTemplate(
        {
          title: createTitle.trim(),
          language: createLanguage,
          code: createCode,
          notes: createNotes.trim() ? createNotes : null,
          topic_tag_ids: createTagIds,
          free_tags: parsedFreeTags,
          visibility: createVisibility,
          change_note: createChangeNote.trim() || undefined,
        },
        targetOrgId,
      );
      setCreateOpen(false);
      setCreateTitle("");
      setCreateTagIds([]);
      setCreateFreeTags("");
      setCreateNotes("");
      setCreateChangeNote("");
      setPage(1);
      await loadTemplates();
    } catch (err: unknown) {
      setCreateError(localizeTemplateError(err, "创建代码模板失败"));
    } finally {
      setCreating(false);
    }
  };

  const handleToggleCardUpvote = async (templateId: number, currentlyUpvoted: boolean) => {
    try {
      const updated = await toggleCodeTemplateUpvote(templateId, !currentlyUpvoted, targetOrgId);
      setLoaded((prev) => {
        if (!prev) {
          return prev;
        }
        return {
          ...prev,
          data: {
            ...prev.data,
            items: prev.data.items.map((item) =>
              item.id === templateId
                ? {
                    ...item,
                    my_upvoted: updated.upvoted,
                    upvote_count: updated.upvote_count,
                  }
                : item,
            ),
          },
        };
      });
    } catch (err: unknown) {
      setError(localizeTemplateError(err, "更新赞同状态失败"));
    }
  };

  const currentData = loaded && loaded.scopeKey === scopeKey ? loaded.data : null;
  const totalPages = currentData ? Math.max(1, Math.ceil(currentData.total / currentData.page_size)) : 1;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="code-templates-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
            <FileCode2 className="h-5 w-5" strokeWidth={1.8} />
          </span>
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            代码模板
          </h1>
        </div>
        {!needsActingOrg && !examLocked ? (
          <AppleButton
            variant="primary"
            size="md"
            data-testid="template-new-btn"
            onClick={() => {
              setCreateError(null);
              setCreateOpen(true);
            }}
          >
            <Plus className="h-4 w-4" strokeWidth={2} />
            <span>新建代码模板</span>
          </AppleButton>
        ) : null}
      </div>

      {needsActingOrg ? (
        <AppleCard data-testid="templates-acting-org-required">
          <div
            data-ui-state="empty"
            className="flex items-center gap-3 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <Building2 className="h-5 w-5 shrink-0 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>请先在顶部切换所属机构，再浏览或创建代码模板。</span>
          </div>
        </AppleCard>
      ) : examLocked ? (
        <AppleCard data-testid="templates-exam-locked" className="mx-auto max-w-lg">
          <div className="flex flex-col items-start gap-4">
            <div className="flex items-center gap-2.5 text-[var(--apple-orange)]">
              <Lock className="h-5 w-5" strokeWidth={1.8} />
              <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                考试模式进行中
              </h2>
            </div>
            <p role="alert" className="text-[14px] text-[var(--apple-ink-secondary)]">
              {error ?? "考试模式期间暂不可访问代码模板。"}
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
          <AppleCard>
            <form
              onSubmit={handleFilterSubmit}
              data-testid="templates-filter-form"
              className="space-y-4"
            >
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-12 lg:items-end">
                <label className="block space-y-1.5 lg:col-span-3">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    关键词
                  </span>
                  <div className="relative">
                    <Search
                      className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                      strokeWidth={1.8}
                    />
                    <input
                      type="text"
                      className={`${INPUT_CLASS} pl-9`}
                      data-testid="templates-search-input"
                      value={searchInput}
                      placeholder="搜索线段树、并查集、最短路..."
                      onChange={(e) => setSearchInput(e.target.value)}
                    />
                  </div>
                </label>

                <label className="block space-y-1.5 lg:col-span-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    语言
                  </span>
                  <select
                    className={INPUT_CLASS}
                    data-testid="templates-language-filter"
                    value={language}
                    onChange={(e) => {
                      setLanguage(e.target.value as WorkspaceLanguage | "");
                      setPage(1);
                    }}
                  >
                    <option value="">全部语言</option>
                    {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                      <option key={langId} value={langId}>
                        {WORKSPACE_LANGUAGES[langId].label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1.5 lg:col-span-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    算法标签
                  </span>
                  <select
                    className={INPUT_CLASS}
                    data-testid="templates-topic-tag-filter"
                    value={selectedTagId}
                    onChange={(e) => {
                      setSelectedTagId(e.target.value);
                      setPage(1);
                    }}
                  >
                    <option value="">全部专题</option>
                    {tagGroups.map((group) => (
                      <optgroup key={group.category.id} label={group.category.name}>
                        <option value={String(group.category.id)}>
                          {group.category.name}（全部）
                        </option>
                        {group.children.map((child) => (
                          <option key={child.id} value={String(child.id)}>
                            {child.name}
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1.5 lg:col-span-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    自定义标签
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    data-testid="templates-free-tag-input"
                    value={freeTagInput}
                    placeholder="如 懒标记、区间查询"
                    onChange={(e) => setFreeTagInput(e.target.value)}
                  />
                </label>

                <label className="block space-y-1.5 lg:col-span-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    排序
                  </span>
                  <select
                    className={INPUT_CLASS}
                    data-testid="templates-sort-select"
                    value={sort}
                    onChange={(e) => {
                      setSort(e.target.value as TemplateSort);
                      setPage(1);
                    }}
                  >
                    <option value="updated">最近更新</option>
                    <option value="upvotes">最多赞同</option>
                    <option value="verified">教师认证优先</option>
                  </select>
                </label>

                <div className="lg:col-span-1">
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    fullWidth
                    data-testid="templates-search-btn"
                  >
                    搜索
                  </AppleButton>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--apple-glass-border)] pt-3.5">
                <div
                  role="tablist"
                  aria-label="可见范围筛选"
                  className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
                >
                  {VISIBILITY_TABS.map((opt) => {
                    const active = visibility === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        data-testid={`templates-vis-${opt.value}`}
                        onClick={() => {
                          setVisibility(opt.value);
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
                            layoutId="templates-vis-pill"
                            transition={APPLE_SPRING_SNAPPY}
                            className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                          />
                        ) : null}
                        {opt.label}
                      </button>
                    );
                  })}
                </div>

                <div className="flex flex-wrap items-center gap-4">
                  <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
                    <input
                      type="checkbox"
                      className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      checked={verifiedOnly}
                      data-testid="templates-verified-only-toggle"
                      onChange={(e) => {
                        setVerifiedOnly(e.target.checked);
                        setPage(1);
                      }}
                    />
                    <span>仅看教师认证</span>
                  </label>

                  {isAdmin ? (
                    <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
                      <input
                        type="checkbox"
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                        checked={includeDeleted}
                        data-testid="templates-include-deleted-toggle"
                        onChange={(e) => {
                          setIncludeDeleted(e.target.checked);
                          setPage(1);
                        }}
                      />
                      <span>包含已删除</span>
                    </label>
                  ) : null}
                </div>
              </div>
            </form>
          </AppleCard>

          {error ? (
            <div
              role="alert"
              className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
            >
              {error}
            </div>
          ) : null}

          {loading ? (
            <AppleCard>
              <div className="py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                正在加载代码模板...
              </div>
            </AppleCard>
          ) : !currentData || currentData.items.length === 0 ? (
            <AppleCard data-testid="templates-empty-state">
              <div
                data-ui-state="empty"
                className="flex flex-col items-center justify-center gap-3 py-10 text-center"
              >
                <FileCode2 className="h-8 w-8 text-[var(--apple-ink-tertiary)]" strokeWidth={1.6} />
                <div className="text-[14px] font-medium text-[var(--apple-ink-secondary)]">
                  暂无符合条件的代码模板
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
                  <span>创建首份模板</span>
                </AppleButton>
              </div>
            </AppleCard>
          ) : (
            <>
              <div
                className={
                  currentData.items.length <= 2
                    ? "grid grid-cols-1 gap-4 md:grid-cols-2"
                    : "grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
                }
                data-testid="templates-grid"
              >
                {currentData.items.map((tpl) => {
                  const badge = getTemplateBadgeLabel(tpl);
                  return (
                    <article
                      key={tpl.id}
                      data-testid={`template-card-${tpl.id}`}
                      className={`flex flex-col justify-between gap-3.5 rounded-[22px] border p-5 transition-shadow hover:shadow-[var(--apple-shadow-card)] ${
                        tpl.deleted_at
                          ? "border-[var(--apple-red)]/30 bg-[var(--apple-red-soft)]/50"
                          : "border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                      }`}
                    >
                      <div className="space-y-3">
                        <div className="flex items-start justify-between gap-3">
                          <Link
                            href={`/templates/${tpl.id}`}
                            className="line-clamp-2 text-[16px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                          >
                            {tpl.title}
                          </Link>
                          <AppleBadge tone="neutral" className="shrink-0 font-mono">
                            {formatTemplateLanguageLabel(tpl.language)}
                          </AppleBadge>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          <AppleBadge tone={badgeToneForTemplate(badge.tone)}>
                            {badge.tone === "verified" ? (
                              <BadgeCheck className="h-3.5 w-3.5" strokeWidth={2} />
                            ) : null}
                            <span>{badge.label}</span>
                          </AppleBadge>
                          <AppleBadge tone="neutral" className="font-mono">
                            r{tpl.current_revision_no}
                          </AppleBadge>
                          {tpl.deleted_at ? <AppleBadge tone="red">已删除</AppleBadge> : null}
                        </div>

                        {tpl.notes_excerpt ? (
                          <p className="line-clamp-2 text-[13px] leading-relaxed text-[var(--apple-ink-secondary)]">
                            {tpl.notes_excerpt}
                          </p>
                        ) : null}

                        {tpl.topic_tags.length > 0 || tpl.free_tags.length > 0 ? (
                          <div className="flex flex-wrap gap-1.5">
                            {tpl.topic_tags.map((tag) => (
                              <span
                                key={tag.id}
                                className="rounded-full bg-[var(--apple-blue-soft)] px-2.5 py-0.5 text-[11.5px] font-medium text-[var(--apple-blue)]"
                              >
                                {tag.name}
                              </span>
                            ))}
                            {tpl.free_tags.map((ft) => (
                              <span
                                key={ft}
                                className="rounded-full bg-[var(--apple-surface-secondary)] px-2.5 py-0.5 text-[11.5px] font-medium text-[var(--apple-ink-secondary)]"
                              >
                                #{ft}
                              </span>
                            ))}
                          </div>
                        ) : null}
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--apple-glass-border)] pt-3">
                        <span className="truncate text-[12.5px] text-[var(--apple-ink-secondary)]">
                          <strong className="font-medium text-[var(--apple-ink)]">
                            {tpl.author.display_name}
                          </strong>
                          {tpl.author.status === "disabled" ? "（已停用）" : ""}
                        </span>

                        <div className="flex items-center gap-2">
                          {!tpl.deleted_at ? (
                            <button
                              type="button"
                              data-testid={`template-upvote-${tpl.id}`}
                              onClick={() => void handleToggleCardUpvote(tpl.id, tpl.my_upvoted)}
                              className={`inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium apple-tabular transition-colors ${
                                tpl.my_upvoted
                                  ? "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)]"
                                  : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                              }`}
                            >
                              <ArrowUp className="h-3 w-3" strokeWidth={2.2} />
                              <span>{tpl.upvote_count}</span>
                            </button>
                          ) : null}

                          <span
                            title="模板评论"
                            className="inline-flex items-center gap-1 text-[12px] text-[var(--apple-ink-secondary)] apple-tabular"
                          >
                            <MessageSquare className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>{tpl.comment_count}</span>
                          </span>

                          {!tpl.deleted_at ? (
                            <Link
                              href={`/workspace?template=${tpl.id}`}
                              data-testid={`template-open-workspace-${tpl.id}`}
                              className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:border-[var(--apple-blue)] hover:text-[var(--apple-blue)]"
                            >
                              <Code2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>在线编程</span>
                            </Link>
                          ) : null}
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>

              {totalPages > 1 ? (
                <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                  <span className="apple-tabular text-[13px] text-[var(--apple-ink-secondary)]">
                    第 {page} / {totalPages} 页 · 共 {currentData.total} 份模板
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
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    >
                      <span>下一页</span>
                      <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                    </AppleButton>
                  </div>
                </div>
              ) : null}
            </>
          )}
        </>
      )}

      <AnimatePresence>
        {createOpen ? (
          <motion.div
            key="template-create-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="新建代码模板"
            data-testid="template-create-modal"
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
              onSubmit={(e) => void handleCreateSubmit(e)}
              className="apple-glass-thick flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-[26px] border shadow-[var(--apple-shadow-float)]"
            >
              <div className="flex items-center justify-between border-b border-[var(--apple-glass-border)] px-6 py-4">
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  新建代码模板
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
                    data-testid="template-create-error"
                    className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
                  >
                    {createError}
                  </div>
                ) : null}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
                  <label className="block space-y-1.5 sm:col-span-6">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      模板标题
                    </span>
                    <input
                      type="text"
                      className={INPUT_CLASS}
                      required
                      data-testid="template-title-input"
                      value={createTitle}
                      placeholder="如 线段树懒标记模板"
                      onChange={(e) => setCreateTitle(e.target.value)}
                    />
                  </label>

                  <label className="block space-y-1.5 sm:col-span-3">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      语言
                    </span>
                    <select
                      className={INPUT_CLASS}
                      data-testid="template-language-select"
                      value={createLanguage}
                      onChange={(e) => setCreateLanguage(e.target.value as WorkspaceLanguage)}
                    >
                      {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                        <option key={langId} value={langId}>
                          {WORKSPACE_LANGUAGES[langId].label}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="block space-y-1.5 sm:col-span-3">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      可见范围
                    </span>
                    <select
                      className={INPUT_CLASS}
                      data-testid="template-visibility-select"
                      value={createVisibility}
                      onChange={(e) => setCreateVisibility(e.target.value as TemplateVisibility)}
                    >
                      <option value="org_shared">机构共享</option>
                      <option value="private">私有</option>
                    </select>
                  </label>
                </div>

                <div className="space-y-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    算法标签（选择 1 至 {TEMPLATE_MAX_TOPIC_TAGS} 个）
                  </span>
                  <div
                    className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3"
                    data-testid="template-topic-tag-picker"
                  >
                    {leafOrSelectableTags.map((tag) => {
                      const selected = createTagIds.includes(tag.id);
                      return (
                        <button
                          key={tag.id}
                          type="button"
                          data-testid={`template-pick-tag-${tag.id}`}
                          onClick={() => handleToggleCreateTag(tag.id)}
                          className={`cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium transition-colors ${
                            selected
                              ? "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)]"
                              : "bg-[var(--apple-surface)] text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                          }`}
                        >
                          {tag.name}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <label className="block space-y-1.5">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    自定义标签（最多 5 个，逗号分隔）
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    data-testid="template-free-tags-input"
                    value={createFreeTags}
                    placeholder="如 懒标记, 区间查询, 模板"
                    onChange={(e) => setCreateFreeTags(e.target.value)}
                  />
                </label>

                <label className="block space-y-1.5">
                  <span className="apple-tabular text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    模板源码（{formatByteSize(utf8ByteLength(createCode))} /{" "}
                    {formatByteSize(TEMPLATE_MAX_CODE_BYTES)}）
                  </span>
                  <textarea
                    className="w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5 font-mono text-[13px] leading-relaxed text-[var(--apple-ink)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none"
                    rows={10}
                    required
                    data-testid="template-code-textarea"
                    value={createCode}
                    onChange={(e) => setCreateCode(e.target.value)}
                  />
                </label>

                <MarkdownLatexEditor
                  id="template-create-notes"
                  label="模板说明（可选，支持数学公式与站内图片）"
                  value={createNotes}
                  onChange={setCreateNotes}
                  rows={5}
                  allowImageUpload={true}
                  allowExternalImages={false}
                  actingOrgId={targetOrgId}
                  testIdPrefix="template-notes"
                  placeholder="补充时间复杂度、边界条件或调用示例..."
                />

                <label className="block space-y-1.5">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    初始版本备注（可选）
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    value={createChangeNote}
                    placeholder="初始版本"
                    onChange={(e) => setCreateChangeNote(e.target.value)}
                  />
                </label>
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
                  data-testid="template-create-submit-btn"
                >
                  {creating ? "正在创建..." : "创建模板"}
                </AppleButton>
              </div>
            </motion.form>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
