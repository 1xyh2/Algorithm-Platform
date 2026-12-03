"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import {
  ApiClientError,
  createAdminTopicTag,
  deleteAdminTopicTag,
  fetchTopicTags,
  updateAdminTopicTag,
} from "@/lib/api-client";
import type { TopicTagSummary } from "@/lib/types";

export function TopicTagManager() {
  const [tags, setTags] = useState<TopicTagSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [parentId, setParentId] = useState<string>("");
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [aliasesInput, setAliasesInput] = useState("");
  const [sortOrder, setSortOrder] = useState("100");
  const [submitting, setSubmitting] = useState(false);

  const loadTags = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await fetchTopicTags();
      setTags(list);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load topic tags");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTags();
  }, [loadTags]);

  const categories = useMemo(
    () => tags.filter((tag) => tag.parent_id === null),
    [tags],
  );

  const childrenByParent = useMemo(() => {
    const map = new Map<number, TopicTagSummary[]>();
    for (const tag of tags) {
      if (tag.parent_id !== null) {
        const list = map.get(tag.parent_id) ?? [];
        list.push(tag);
        map.set(tag.parent_id, list);
      }
    }
    return map;
  }, [tags]);

  const resetForm = () => {
    setEditingId(null);
    setParentId("");
    setSlug("");
    setName("");
    setAliasesInput("");
    setSortOrder("100");
  };

  const startEdit = (tag: TopicTagSummary) => {
    setEditingId(tag.id);
    setParentId(tag.parent_id !== null ? String(tag.parent_id) : "");
    setSlug(tag.slug);
    setName(tag.name);
    setAliasesInput(tag.aliases.join(", "));
    setSortOrder(String(tag.sort_order));
    setStatusMessage(null);
    setError(null);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    setStatusMessage(null);

    const aliases = aliasesInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const parsedParent = parentId ? Number.parseInt(parentId, 10) : null;
    const parsedSort = Number.parseInt(sortOrder, 10) || 0;

    try {
      if (editingId !== null) {
        await updateAdminTopicTag(editingId, {
          parent_id: parsedParent,
          slug: slug.trim(),
          name: name.trim(),
          aliases,
          sort_order: parsedSort,
        });
        setStatusMessage(`Updated topic tag "${name.trim()}".`);
      } else {
        await createAdminTopicTag({
          parent_id: parsedParent,
          slug: slug.trim(),
          name: name.trim(),
          aliases,
          sort_order: parsedSort,
        });
        setStatusMessage(`Created topic tag "${name.trim()}".`);
      }
      resetForm();
      await loadTags();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to save topic tag",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (tag: TopicTagSummary) => {
    setError(null);
    setStatusMessage(null);
    try {
      await deleteAdminTopicTag(tag.id);
      if (editingId === tag.id) {
        resetForm();
      }
      setStatusMessage(`Deleted topic tag "${tag.name}".`);
      await loadTags();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to delete topic tag",
      );
    }
  };

  return (
    <div className="section-stack" data-testid="topic-tag-manager">
      <section className="card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            {editingId !== null ? "Edit Topic Tag" : "Create Topic Tag"}
          </h2>
          {editingId !== null ? (
            <button type="button" className="btn btn-sm" onClick={resetForm}>
              Cancel Edit
            </button>
          ) : null}
        </div>

        {error ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
            {error}
          </div>
        ) : null}
        {statusMessage ? (
          <div className="alert alert-success" role="status" style={{ marginBottom: 12 }}>
            {statusMessage}
          </div>
        ) : null}

        <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="tag-parent">Parent Category (optional)</label>
              <select
                id="tag-parent"
                className="select"
                value={parentId}
                onChange={(e) => setParentId(e.target.value)}
              >
                <option value="">Top-Level Category</option>
                {categories
                  .filter((cat) => cat.id !== editingId)
                  .map((cat) => (
                    <option key={cat.id} value={String(cat.id)}>
                      {cat.name} ({cat.slug})
                    </option>
                  ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="tag-slug">Slug</label>
              <input
                id="tag-slug"
                className="input mono"
                required
                value={slug}
                placeholder="segment-tree"
                onChange={(e) => setSlug(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="tag-name">Display Name</label>
              <input
                id="tag-name"
                className="input"
                required
                value={name}
                placeholder="线段树"
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="tag-aliases">Aliases (comma-separated)</label>
              <input
                id="tag-aliases"
                className="input"
                value={aliasesInput}
                placeholder="Segment Tree, 区间树"
                onChange={(e) => setAliasesInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="tag-sort">Sort Order</label>
              <input
                id="tag-sort"
                type="number"
                className="input"
                value={sortOrder}
                onChange={(e) => setSortOrder(e.target.value)}
              />
            </div>
          </div>
          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
              data-testid="save-topic-tag-submit"
            >
              {submitting ? "Saving..." : editingId !== null ? "Update Tag" : "Create Tag"}
            </button>
          </div>
        </form>
      </section>

      <section className="card">
        <h2 className="section-heading">Controlled Topic Vocabulary ({tags.length})</h2>
        {loading ? (
          <p className="muted-note">Loading topic tags...</p>
        ) : (
          <div className="section-stack" style={{ gap: 14 }}>
            {categories.map((cat) => {
              const children = childrenByParent.get(cat.id) ?? [];
              return (
                <div key={cat.id} className="tag-category-card">
                  <div className="card-header-row" style={{ marginBottom: 8 }}>
                    <div className="row-actions">
                      <strong>{cat.name}</strong>
                      <span className="badge mono">{cat.slug}</span>
                      {cat.aliases.length > 0 ? (
                        <span className="muted-note">{cat.aliases.join(", ")}</span>
                      ) : null}
                    </div>
                    <div className="row-actions">
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => startEdit(cat)}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        disabled={children.length > 0}
                        onClick={() => void handleDelete(cat)}
                      >
                        Delete
                      </button>
                    </div>
                  </div>

                  {children.length > 0 ? (
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Name</th>
                            <th>Slug</th>
                            <th>Aliases</th>
                            <th>Order</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {children.map((child) => (
                            <tr key={child.id}>
                              <td>{child.name}</td>
                              <td className="mono">{child.slug}</td>
                              <td className="muted-note">{child.aliases.join(", ") || "—"}</td>
                              <td className="mono">{child.sort_order}</td>
                              <td>
                                <div className="row-actions">
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => startEdit(child)}
                                  >
                                    Edit
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-danger"
                                    onClick={() => void handleDelete(child)}
                                  >
                                    Delete
                                  </button>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p className="muted-note">No algorithm tags under this category yet.</p>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
