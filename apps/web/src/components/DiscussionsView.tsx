"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { ModerationLogsDrawer } from "@/components/ModerationLogsDrawer";
import { ApiClientError, isAbortError } from "@/lib/api-client";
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

import "./discussions.css";

interface LoadedDiscussionsState {
  scopeKey: string;
  data: DiscussionThreadListResponse;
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

  const loadDiscussions = useCallback(async (background = false) => {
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
        setError(err.message);
      } else {
        setError(err instanceof Error ? err.message : "Failed to load discussions");
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [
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
  ]);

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
      setError(err instanceof Error ? err.message : "Failed to update upvote");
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
      setCreateError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to create discussion",
      );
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
    <div className="app-main disc-page" data-testid="discussions-view">
      <div className="disc-header">
        <div>
          <h1 className="page-title" style={{ marginBottom: 4 }}>
            Discussions
          </h1>
          <p className="page-subtitle" style={{ margin: 0 }}>
            Organization-isolated forum threads, class Q&amp;A, announcements, and problem discussions.
          </p>
        </div>
        <div className="row-actions">
          {isTeacherOrAbove && !needsActingOrg ? (
            <button
              type="button"
              className="btn"
              data-testid="open-moderation-logs-btn"
              onClick={() => setModLogsOpen(true)}
            >
              Moderation Logs
            </button>
          ) : null}
          {!examLocked && !needsActingOrg ? (
            <button
              type="button"
              className="btn btn-primary"
              data-testid="new-discussion-btn"
              onClick={() => {
                setCreateError(null);
                setCreateOpen(true);
              }}
            >
              + New Discussion
            </button>
          ) : null}
        </div>
      </div>

      {needsActingOrg ? (
        <div className="card" data-testid="discussions-needs-org">
          <p className="muted-note">
            Select an Acting Organization in the top bar to browse or moderate its discussions.
          </p>
        </div>
      ) : examLocked ? (
        <div className="card error-card" data-testid="discussions-exam-locked">
          <h2 className="section-heading" style={{ marginTop: 0 }}>
            Exam Mode Active
          </h2>
          <p className="muted-note">{error ?? "Discussions are disabled during an active Exam Mode contest."}</p>
        </div>
      ) : (
        <>
          <div className="card">
            <div className="disc-scope-tabs" role="tablist" aria-label="Discussion scope">
              {(
                [
                  { id: "all", label: "All" },
                  { id: "org_forum", label: "Org Forum" },
                  { id: "problem", label: "Problem Discussions" },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={scopeTab === tab.id}
                  data-testid={`disc-scope-tab-${tab.id}`}
                  className={`btn btn-sm ${scopeTab === tab.id ? "btn-primary" : ""}`}
                  onClick={() => {
                    setScopeTab(tab.id);
                    if (tab.id === "problem") {
                      setClassId("");
                    }
                    setPage(1);
                  }}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <form
              className="disc-filter-bar"
              style={{ marginTop: 12 }}
              onSubmit={handleFilterSubmit}
            >
              <label className="field" style={{ margin: 0 }}>
                <span>Search (Chinese / English)</span>
                <input
                  type="search"
                  className="input"
                  placeholder="e.g. 线段树, Dijkstra, DP"
                  data-testid="disc-search-input"
                  value={searchInput}
                  onChange={(event) => setSearchInput(event.target.value)}
                />
              </label>

              <label className="field" style={{ margin: 0 }}>
                <span>Class</span>
                <select
                  className="select"
                  data-testid="disc-class-filter"
                  value={classId}
                  disabled={scopeTab === "problem"}
                  onChange={(event) => {
                    setClassId(event.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">All Classes</option>
                  {classes.map((cls) => (
                    <option key={cls.id} value={String(cls.id)}>
                      {cls.name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="field" style={{ margin: 0 }}>
                <span>Category</span>
                <select
                  className="select"
                  data-testid="disc-category-filter"
                  value={category}
                  onChange={(event) => {
                    setCategory(event.target.value as DiscussionCategory | "");
                    setPage(1);
                  }}
                >
                  <option value="">All Categories</option>
                  {DISCUSSION_CATEGORY_ORDER.map((cat) => (
                    <option key={cat} value={cat}>
                      {DISCUSSION_CATEGORY_META[cat].label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="field" style={{ margin: 0 }}>
                <span>Sort</span>
                <select
                  className="select"
                  data-testid="disc-sort-select"
                  value={sort}
                  onChange={(event) => {
                    setSort(event.target.value as DiscussionSort);
                    setPage(1);
                  }}
                >
                  <option value="activity">Recent Activity</option>
                  <option value="newest">Newest</option>
                  <option value="upvotes">Most Upvoted</option>
                </select>
              </label>

              <button type="submit" className="btn btn-primary" data-testid="disc-search-submit">
                Search
              </button>
            </form>

            {isAdmin ? (
              <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                <label className="row-actions" style={{ gap: 6, fontSize: 13, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={includeDeleted}
                    data-testid="disc-include-deleted-toggle"
                    onChange={(event) => {
                      setIncludeDeleted(event.target.checked);
                      setPage(1);
                    }}
                  />
                  <span>Include soft-deleted threads (Admin)</span>
                </label>
              </div>
            ) : null}
          </div>

          {error ? (
            <div className="alert alert-danger" role="alert" data-testid="discussions-error">
              {error}
            </div>
          ) : null}

          {loading && !currentData ? (
            <div className="card">
              <p className="muted-note">Loading discussions...</p>
            </div>
          ) : !currentData || currentData.items.length === 0 ? (
            <div className="card" data-testid="discussions-empty">
              <p className="muted-note">No discussion threads match the current filters.</p>
            </div>
          ) : (
            <div className="disc-list" data-testid="discussions-list">
              {currentData.items.map((thread) => {
                const catMeta = DISCUSSION_CATEGORY_META[thread.category];
                return (
                  <article
                    key={thread.id}
                    className={`disc-card ${thread.is_pinned ? "pinned" : ""} ${thread.deleted_at ? "deleted" : ""}`}
                    data-testid={`discussion-card-${thread.id}`}
                  >
                    <div className="disc-card-head">
                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        <Link
                          href={`/discussions/${thread.id}`}
                          className="disc-card-title"
                          data-testid={`discussion-link-${thread.id}`}
                        >
                          {thread.title}
                        </Link>
                        <div className="disc-badges">
                          {thread.is_pinned ? (
                            <span className="disc-badge pinned" data-testid={`discussion-pinned-${thread.id}`}>
                              Pinned
                            </span>
                          ) : null}
                          <span className={`disc-badge ${catMeta.tone}`}>{catMeta.label}</span>
                          {thread.problem ? (
                            <Link
                              href={`/problems/${thread.problem.problem_code}`}
                              className="disc-badge"
                            >
                              {thread.problem.problem_code} · {thread.problem.title}
                            </Link>
                          ) : null}
                          {thread.classroom ? (
                            <span className="disc-badge">Class: {thread.classroom.name}</span>
                          ) : null}
                          {thread.accepted_reply_id ? (
                            <span className="disc-badge accepted">Accepted Answer</span>
                          ) : null}
                          {thread.is_locked ? (
                            <span className="disc-badge locked">Locked</span>
                          ) : null}
                          {thread.locked_by_active_contest ? (
                            <span className="disc-badge locked">Contest Auto-Locked (Students)</span>
                          ) : null}
                          {thread.deleted_at ? (
                            <span className="disc-badge danger">Deleted</span>
                          ) : null}
                        </div>
                      </div>

                      {!thread.deleted_at ? (
                        <button
                          type="button"
                          className={`btn btn-sm ${thread.my_upvoted ? "btn-primary" : ""}`}
                          data-testid={`discussion-upvote-${thread.id}`}
                          onClick={() => void handleUpvoteToggle(thread.id, thread.my_upvoted)}
                        >
                          ▲ {thread.upvote_count}
                        </button>
                      ) : null}
                    </div>

                    <p className="disc-excerpt">{thread.content_excerpt}</p>

                    <div className="disc-meta-row">
                      <span>
                        By <strong>{thread.author.display_name}</strong> (@{thread.author.username})
                      </span>
                      <span>
                        {thread.reply_count} {thread.reply_count === 1 ? "reply" : "replies"} ·
                        Active {new Date(thread.last_activity_at).toLocaleString()}
                      </span>
                    </div>
                  </article>
                );
              })}
            </div>
          )}

          {currentData && totalPages > 1 ? (
            <div className="row-actions" style={{ justifyContent: "space-between" }}>
              <span className="muted-note">
                Page {currentData.page} of {totalPages} ({currentData.total} threads)
              </span>
              <div className="row-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page >= totalPages}
                  onClick={() => setPage((p) => p + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          ) : null}
        </>
      )}

      {createOpen ? (
        <div
          className="disc-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="New Discussion Thread"
          data-testid="create-discussion-modal"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              setCreateOpen(false);
            }
          }}
        >
          <form className="disc-modal" onSubmit={handleCreateSubmit}>
            <div className="card-header-row">
              <h2 className="section-heading" style={{ margin: 0 }}>
                New Discussion Thread
              </h2>
              <button type="button" className="btn btn-sm" onClick={() => setCreateOpen(false)}>
                Close
              </button>
            </div>

            {createError ? (
              <div className="alert alert-danger" role="alert" data-testid="create-discussion-error">
                {createError}
              </div>
            ) : null}

            <div className="row-actions" style={{ gap: 12, flexWrap: "wrap" }}>
              <label className="field" style={{ flex: 1, minWidth: 160, margin: 0 }}>
                <span>Scope</span>
                <select
                  className="select"
                  data-testid="create-disc-scope"
                  value={createScope}
                  onChange={(event) => setCreateScope(event.target.value as DiscussionScopeType)}
                >
                  <option value="org_forum">Org Forum</option>
                  <option value="problem">Problem Discussion</option>
                </select>
              </label>

              {createScope === "problem" ? (
                <label className="field" style={{ flex: 1, minWidth: 160, margin: 0 }}>
                  <span>Problem Code</span>
                  <input
                    type="text"
                    className="input"
                    placeholder="e.g. P1001"
                    data-testid="create-disc-problem-code"
                    value={createProblemCode}
                    onChange={(event) => setCreateProblemCode(event.target.value)}
                  />
                </label>
              ) : (
                <label className="field" style={{ flex: 1, minWidth: 160, margin: 0 }}>
                  <span>Class Scope (Optional)</span>
                  <select
                    className="select"
                    data-testid="create-disc-class"
                    value={createClassId}
                    onChange={(event) => setCreateClassId(event.target.value)}
                  >
                    <option value="">Organization-wide</option>
                    {classes.map((cls) => (
                      <option key={cls.id} value={String(cls.id)}>
                        {cls.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <label className="field" style={{ flex: 1, minWidth: 160, margin: 0 }}>
                <span>Category</span>
                <select
                  className="select"
                  data-testid="create-disc-category"
                  value={createCategory}
                  onChange={(event) => setCreateCategory(event.target.value as DiscussionCategory)}
                >
                  {allowedCreateCategories.map((cat) => (
                    <option key={cat} value={cat}>
                      {DISCUSSION_CATEGORY_META[cat].label}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <label className="field" style={{ margin: 0 }}>
              <span>Title</span>
              <input
                type="text"
                className="input"
                maxLength={200}
                placeholder="Summarize your question, solution, or announcement..."
                data-testid="create-disc-title"
                value={createTitle}
                onChange={(event) => setCreateTitle(event.target.value)}
              />
            </label>

            <MarkdownLatexEditor
              id="create-discussion-content"
              label="Content (Markdown + LaTeX; paste or drop PNG/JPEG/WebP/GIF images)"
              value={createContent}
              onChange={setCreateContent}
              rows={8}
              allowImageUpload
              allowExternalImages={false}
              actingOrgId={targetOrgId}
              testIdPrefix="create-disc-editor"
            />

            <div className="row-actions" style={{ justifyContent: "flex-end" }}>
              <button type="button" className="btn" onClick={() => setCreateOpen(false)}>
                Cancel
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={creating}
                data-testid="create-disc-submit"
              >
                {creating ? "Publishing..." : "Publish Thread"}
              </button>
            </div>
          </form>
        </div>
      ) : null}

      <ModerationLogsDrawer
        open={modLogsOpen}
        onClose={() => setModLogsOpen(false)}
        canRestore={isAdmin}
        actingOrgId={targetOrgId}
        onRestored={() => void loadDiscussions()}
      />
    </div>
  );
}
