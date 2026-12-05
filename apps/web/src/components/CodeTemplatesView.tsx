"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { ApiClientError, fetchTopicTags, isAbortError } from "@/lib/api-client";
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

import "./templates.css";

interface LoadedTemplatesState {
  scopeKey: string;
  data: CodeTemplateListResponse;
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
        setError(err.message);
      } else {
        setError(err instanceof Error ? err.message : "Failed to load code templates");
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
      setCreateError(err instanceof Error ? err.message : "Failed to create code template");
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
      setError(err instanceof Error ? err.message : "Failed to update upvote");
    }
  };

  const currentData = loaded && loaded.scopeKey === scopeKey ? loaded.data : null;
  const totalPages = currentData ? Math.max(1, Math.ceil(currentData.total / currentData.page_size)) : 1;

  return (
    <div className="tpl-page" data-testid="code-templates-view">
      <div className="tpl-header">
        <div className="tpl-title-group">
          <h1 className="page-title">Code Template Library</h1>
          <p className="muted-note">
            Organization-isolated reusable algorithm code templates with linear revisions, teacher
            verification, and read-only Coding Workspace import.
          </p>
        </div>
        {!needsActingOrg && !examLocked ? (
          <button
            type="button"
            className="btn btn-primary"
            data-testid="template-new-btn"
            onClick={() => {
              setCreateError(null);
              setCreateOpen(true);
            }}
          >
            New Code Template
          </button>
        ) : null}
      </div>

      {needsActingOrg ? (
        <div className="card" data-testid="templates-acting-org-required">
          <p className="muted-note">
            Select an Organization from the top Acting Org switcher to browse or author Code
            Templates.
          </p>
        </div>
      ) : examLocked ? (
        <div className="card error-card" data-testid="templates-exam-locked">
          <strong>Exam Mode Active</strong>
          <p>{error ?? "Code Templates are unavailable while an Exam Mode contest is active."}</p>
          <Link href="/contests" className="btn btn-primary btn-sm">
            Return to Contests
          </Link>
        </div>
      ) : (
        <>
          <form className="card" onSubmit={handleFilterSubmit} data-testid="templates-filter-form">
            <div className="tpl-filter-bar">
              <label className="form-field">
                <span>Search (title, notes, tags)</span>
                <input
                  type="text"
                  className="input"
                  data-testid="templates-search-input"
                  value={searchInput}
                  placeholder="e.g. 线段树, Dijkstra, 并查集..."
                  onChange={(e) => setSearchInput(e.target.value)}
                />
              </label>

              <label className="form-field">
                <span>Language</span>
                <select
                  className="input"
                  data-testid="templates-language-filter"
                  value={language}
                  onChange={(e) => {
                    setLanguage(e.target.value as WorkspaceLanguage | "");
                    setPage(1);
                  }}
                >
                  <option value="">All languages</option>
                  {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                    <option key={langId} value={langId}>
                      {WORKSPACE_LANGUAGES[langId].label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="form-field">
                <span>Topic Tag</span>
                <select
                  className="input"
                  data-testid="templates-topic-tag-filter"
                  value={selectedTagId}
                  onChange={(e) => {
                    setSelectedTagId(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">All topics</option>
                  {tagGroups.map((group) => (
                    <optgroup key={group.category.id} label={group.category.name}>
                      <option value={String(group.category.id)}>{group.category.name} (All)</option>
                      {group.children.map((child) => (
                        <option key={child.id} value={String(child.id)}>
                          {child.name}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>

              <label className="form-field">
                <span>Free Tag</span>
                <input
                  type="text"
                  className="input"
                  data-testid="templates-free-tag-input"
                  value={freeTagInput}
                  placeholder="e.g. lazy-prop"
                  onChange={(e) => setFreeTagInput(e.target.value)}
                />
              </label>

              <label className="form-field">
                <span>Sort</span>
                <select
                  className="input"
                  data-testid="templates-sort-select"
                  value={sort}
                  onChange={(e) => {
                    setSort(e.target.value as TemplateSort);
                    setPage(1);
                  }}
                >
                  <option value="updated">Recently Updated</option>
                  <option value="upvotes">Most Upvoted</option>
                  <option value="verified">Verified First</option>
                </select>
              </label>

              <button type="submit" className="btn btn-primary" data-testid="templates-search-btn">
                Search
              </button>
            </div>

            <div className="tpl-filter-toggles">
              <div role="group" aria-label="Visibility filter" style={{ display: "flex", gap: 6 }}>
                {(["all", "org_shared", "private"] as const).map((vis) => (
                  <button
                    key={vis}
                    type="button"
                    className={`btn btn-sm ${visibility === vis ? "btn-primary" : "btn-ghost"}`}
                    data-testid={`templates-vis-${vis}`}
                    onClick={() => {
                      setVisibility(vis);
                      setPage(1);
                    }}
                  >
                    {vis === "all" ? "All" : vis === "org_shared" ? "Org Shared" : "Private"}
                  </button>
                ))}
              </div>

              <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <input
                  type="checkbox"
                  checked={verifiedOnly}
                  data-testid="templates-verified-only-toggle"
                  onChange={(e) => {
                    setVerifiedOnly(e.target.checked);
                    setPage(1);
                  }}
                />
                <span>Teacher Verified only</span>
              </label>

              {isAdmin ? (
                <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={includeDeleted}
                    data-testid="templates-include-deleted-toggle"
                    onChange={(e) => {
                      setIncludeDeleted(e.target.checked);
                      setPage(1);
                    }}
                  />
                  <span>Include deleted (Admin)</span>
                </label>
              ) : null}
            </div>
          </form>

          {error ? (
            <div className="alert alert-danger" role="alert">
              {error}
            </div>
          ) : null}

          {loading ? (
            <div className="card">
              <p className="muted-note">Loading code templates...</p>
            </div>
          ) : !currentData || currentData.items.length === 0 ? (
            <div className="card" data-testid="templates-empty-state">
              <p className="muted-note">
                No code templates match your current filters. Create the first one for your
                organization.
              </p>
            </div>
          ) : (
            <>
              <div className="tpl-list-grid" data-testid="templates-grid">
                {currentData.items.map((tpl) => {
                  const badge = getTemplateBadgeLabel(tpl);
                  return (
                    <article
                      key={tpl.id}
                      className={`tpl-card${tpl.deleted_at ? " deleted" : ""}`}
                      data-testid={`template-card-${tpl.id}`}
                    >
                      <div className="tpl-card-head">
                        <Link href={`/templates/${tpl.id}`} className="tpl-card-title">
                          {tpl.title}
                        </Link>
                        <span className="tpl-badge mono">
                          {formatTemplateLanguageLabel(tpl.language)}
                        </span>
                      </div>

                      <div className="tpl-badges">
                        <span className={`tpl-badge ${badge.tone}`}>{badge.label}</span>
                        <span className="tpl-badge mono">r{tpl.current_revision_no}</span>
                        {tpl.deleted_at ? (
                          <span className="tpl-badge danger">Deleted</span>
                        ) : null}
                      </div>

                      {tpl.notes_excerpt ? (
                        <p className="muted-note" style={{ margin: 0, fontSize: 13 }}>
                          {tpl.notes_excerpt}
                        </p>
                      ) : null}

                      <div className="tpl-tags-row">
                        {tpl.topic_tags.map((tag) => (
                          <span key={tag.id} className="tpl-tag">
                            {tag.name}
                          </span>
                        ))}
                        {tpl.free_tags.map((ft) => (
                          <span key={ft} className="tpl-tag free">
                            #{ft}
                          </span>
                        ))}
                      </div>

                      <div className="tpl-card-footer">
                        <span>
                          by <strong>{tpl.author.display_name}</strong>
                          {tpl.author.status === "disabled" ? " (disabled)" : ""}
                        </span>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          {!tpl.deleted_at ? (
                            <button
                              type="button"
                              className={`btn btn-sm ${tpl.my_upvoted ? "btn-primary" : "btn-ghost"}`}
                              data-testid={`template-upvote-${tpl.id}`}
                              onClick={() => void handleToggleCardUpvote(tpl.id, tpl.my_upvoted)}
                            >
                              ▲ {tpl.upvote_count}
                            </button>
                          ) : null}
                          <span title="Comments">💬 {tpl.comment_count}</span>
                          {!tpl.deleted_at ? (
                            <Link
                              href={`/workspace?template=${tpl.id}`}
                              className="btn btn-sm"
                              data-testid={`template-open-workspace-${tpl.id}`}
                            >
                              Open in Workspace
                            </Link>
                          ) : null}
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>

              {totalPages > 1 ? (
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                  >
                    Previous
                  </button>
                  <span className="muted-note">
                    Page {page} of {totalPages} ({currentData.total} templates)
                  </span>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  >
                    Next
                  </button>
                </div>
              ) : null}
            </>
          )}
        </>
      )}

      {createOpen ? (
        <div
          className="tpl-modal-backdrop"
          role="dialog"
          aria-modal="true"
          data-testid="template-create-modal"
        >
          <form className="tpl-modal" onSubmit={(e) => void handleCreateSubmit(e)}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h2 style={{ margin: 0 }}>New Code Template</h2>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                onClick={() => setCreateOpen(false)}
              >
                Close
              </button>
            </div>

            {createError ? (
              <div className="alert alert-danger" role="alert" data-testid="template-create-error">
                {createError}
              </div>
            ) : null}

            <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr", gap: 10 }}>
              <label className="form-field">
                <span>Title</span>
                <input
                  type="text"
                  className="input"
                  required
                  data-testid="template-title-input"
                  value={createTitle}
                  placeholder="e.g. Segment Tree with Lazy Propagation"
                  onChange={(e) => setCreateTitle(e.target.value)}
                />
              </label>

              <label className="form-field">
                <span>Language</span>
                <select
                  className="input"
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

              <label className="form-field">
                <span>Visibility</span>
                <select
                  className="input"
                  data-testid="template-visibility-select"
                  value={createVisibility}
                  onChange={(e) => setCreateVisibility(e.target.value as TemplateVisibility)}
                >
                  <option value="org_shared">Org Shared</option>
                  <option value="private">Private</option>
                </select>
              </label>
            </div>

            <div className="form-field">
              <span>Topic Tags (select 1 to {TEMPLATE_MAX_TOPIC_TAGS})</span>
              <div className="tpl-tag-picker" data-testid="template-topic-tag-picker">
                {leafOrSelectableTags.map((tag) => {
                  const selected = createTagIds.includes(tag.id);
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      className={`tpl-tag-option${selected ? " selected" : ""}`}
                      data-testid={`template-pick-tag-${tag.id}`}
                      onClick={() => handleToggleCreateTag(tag.id)}
                    >
                      {tag.name}
                    </button>
                  );
                })}
              </div>
            </div>

            <label className="form-field">
              <span>Free Tags (up to 5, comma-separated)</span>
              <input
                type="text"
                className="input"
                data-testid="template-free-tags-input"
                value={createFreeTags}
                placeholder="e.g. lazy, range-query, oi-template"
                onChange={(e) => setCreateFreeTags(e.target.value)}
              />
            </label>

            <label className="form-field">
              <span>
                Source Code ({formatByteSize(utf8ByteLength(createCode))} /{" "}
                {formatByteSize(TEMPLATE_MAX_CODE_BYTES)})
              </span>
              <textarea
                className="input mono"
                rows={10}
                required
                data-testid="template-code-textarea"
                value={createCode}
                onChange={(e) => setCreateCode(e.target.value)}
              />
            </label>

            <MarkdownLatexEditor
              id="template-create-notes"
              label="Notes (optional, Markdown + LaTeX, platform images only)"
              value={createNotes}
              onChange={setCreateNotes}
              rows={5}
              allowImageUpload={true}
              allowExternalImages={false}
              actingOrgId={targetOrgId}
              testIdPrefix="template-notes"
              placeholder="Explain complexity, invariants, and usage..."
            />

            <label className="form-field">
              <span>Initial Revision Note (optional)</span>
              <input
                type="text"
                className="input"
                value={createChangeNote}
                placeholder="Initial version"
                onChange={(e) => setCreateChangeNote(e.target.value)}
              />
            </label>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                className="btn"
                disabled={creating}
                onClick={() => setCreateOpen(false)}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={creating}
                data-testid="template-create-submit-btn"
              >
                {creating ? "Creating..." : "Create Template"}
              </button>
            </div>
          </form>
        </div>
      ) : null}
    </div>
  );
}
