"use client";

import { motion } from "motion/react";
import { ChevronDown, FolderTree, Pencil, Plus, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  createAdminTopicTag,
  deleteAdminTopicTag,
  fetchTopicTags,
  getLocalizedApiError,
  updateAdminTopicTag,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
} from "@/lib/console-contrast";
import type { TopicTagSummary } from "@/lib/types";

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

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
  const nameInput = useRef<HTMLInputElement>(null);

  const loadTags = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await fetchTopicTags();
      setTags(list);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "加载算法标签失败"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTags();
  }, [loadTags]);

  const categories = useMemo(() => tags.filter((tag) => tag.parent_id === null), [tags]);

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
    nameInput.current?.focus({ preventScroll: true });
    nameInput.current?.scrollIntoView({ block: "center" });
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
        setStatusMessage(`已更新算法标签「${name.trim()}」。`);
      } else {
        await createAdminTopicTag({
          parent_id: parsedParent,
          slug: slug.trim(),
          name: name.trim(),
          aliases,
          sort_order: parsedSort,
        });
        setStatusMessage(`已创建算法标签「${name.trim()}」。`);
      }
      resetForm();
      await loadTags();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存算法标签失败"));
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
      setStatusMessage(`已删除算法标签「${tag.name}」。`);
      await loadTags();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "删除算法标签失败"));
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="topic-tag-manager"
    >
      <AppleCard>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <Plus className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              {editingId !== null ? "编辑算法标签" : "新增算法标签"}
            </h2>
          </div>
          {editingId !== null ? (
            <AppleButton variant="secondary" size="sm" onClick={resetForm}>
              取消编辑
            </AppleButton>
          ) : null}
        </div>

        {error ? (
          <div
            role="alert"
            className={`mb-4 rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
          >
            {error}
          </div>
        ) : null}
        {statusMessage ? (
          <div
            role="status"
            className={`mb-4 rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
          >
            {statusMessage}
          </div>
        ) : null}

        <form className="space-y-4" onSubmit={(e) => void handleSubmit(e)}>
          <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
            <div className="space-y-1.5">
              <label
                htmlFor="tag-parent"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                父级分类（可选）
              </label>
              <select
                id="tag-parent"
                value={parentId}
                onChange={(e) => setParentId(e.target.value)}
                className={INPUT_CLASS}
              >
                <option value="">一级分类</option>
                {categories
                  .filter((cat) => cat.id !== editingId)
                  .map((cat) => (
                    <option key={cat.id} value={String(cat.id)}>
                      {cat.name} ({cat.slug})
                    </option>
                  ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="tag-slug"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                唯一标识
              </label>
              <input
                id="tag-slug"
                required
                value={slug}
                placeholder="小写字母与短横线标识"
                onChange={(e) => setSlug(e.target.value)}
                className={`${INPUT_CLASS} font-mono`}
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="tag-name"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                显示名称
              </label>
              <input
                id="tag-name"
                ref={nameInput}
                required
                value={name}
                placeholder="如：线段树"
                onChange={(e) => setName(e.target.value)}
                className={INPUT_CLASS}
              />
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <label
                htmlFor="tag-aliases"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                别名（逗号分隔）
              </label>
              <input
                id="tag-aliases"
                value={aliasesInput}
                placeholder="如：区间树、树状结构"
                onChange={(e) => setAliasesInput(e.target.value)}
                className={INPUT_CLASS}
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="tag-sort"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                排序权重
              </label>
              <input
                id="tag-sort"
                type="number"
                value={sortOrder}
                onChange={(e) => setSortOrder(e.target.value)}
                className={`${INPUT_CLASS} apple-tabular font-mono`}
              />
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <AppleButton
              type="submit"
              variant="primary"
              size="md"
              disabled={submitting}
              data-testid="save-topic-tag-submit"
            >
              {submitting ? "保存中..." : editingId !== null ? "保存修改" : "创建标签"}
            </AppleButton>
          </div>
        </form>
      </AppleCard>

      <AppleCard>
        <div className="mb-4 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
            >
              <FolderTree className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              标准算法标签词表
            </h2>
          </div>
          <AppleBadge tone="neutral">{tags.length}</AppleBadge>
        </div>

        {loading ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载算法标签...</div>
        ) : categories.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无算法标签
          </div>
        ) : (
          <div className="divide-y divide-[var(--apple-glass-border)]">
            {categories.map((cat) => {
              const children = childrenByParent.get(cat.id) ?? [];
              return (
                <details key={cat.id} className="group open:pb-4">
                  <summary className="flex cursor-pointer list-none items-center gap-3 py-3.5 text-[15px] font-semibold hover:text-[var(--apple-blue)] [&::-webkit-details-marker]:hidden">
                    <span className="mr-auto min-w-0 [overflow-wrap:anywhere]">{cat.name}</span>
                    <span className="apple-tabular shrink-0 text-[13px] font-normal text-[var(--apple-ink-secondary)]">
                      {children.length} 个标签
                    </span>
                    <ChevronDown aria-hidden className="h-4 w-4 shrink-0 motion-safe:transition-transform group-open:rotate-180" />
                  </summary>
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-2 text-[13px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
                      <span className="font-mono">{cat.slug}</span>
                      {cat.aliases.length > 0 ? (
                        <span className="text-[13px] text-[var(--apple-ink-secondary)]">
                          {cat.aliases.join("、")}
                        </span>
                      ) : null}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <AppleButton variant="secondary" size="sm" onClick={() => startEdit(cat)}>
                        <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                        <span>编辑分类</span>
                      </AppleButton>
                      <AppleButton
                        variant="danger"
                        size="sm"
                        className={CONSOLE_DANGER_BTN_CLASS}
                        disabled={children.length > 0}
                        onClick={() => void handleDelete(cat)}
                      >
                        <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                        <span>删除分类</span>
                      </AppleButton>
                    </div>
                  </div>

                  {children.length > 0 ? (
                    <div className="@container/records overflow-x-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]">
                      <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="whitespace-nowrap px-3.5 py-2">名称</th>
                            <th className="whitespace-nowrap px-3.5 py-2">标识</th>
                            <th className="whitespace-nowrap px-3.5 py-2">别名</th>
                            <th className="whitespace-nowrap px-3.5 py-2">权重</th>
                            <th className="whitespace-nowrap px-3.5 py-2 text-right">操作</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--apple-glass-border)]">
                          {children.map((child) => (
                            <tr key={child.id}>
                              <td data-cell="title" className="px-3.5 py-2 font-medium text-[var(--apple-ink)]">
                                {child.name}
                              </td>
                              <td data-label="标识" className="px-3.5 py-2 font-mono text-[13px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
                                {child.slug}
                              </td>
                              <td data-label="别名" className="px-3.5 py-2 text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
                                {child.aliases.join("、") || "—"}
                              </td>
                              <td data-label="权重" className="apple-tabular px-3.5 py-2 font-mono">
                                {child.sort_order}
                              </td>
                              <td data-cell="actions" className="whitespace-nowrap px-3.5 py-2">
                                <div className="flex items-center justify-end gap-2">
                                  <AppleButton
                                    variant="secondary"
                                    size="sm"
                                    onClick={() => startEdit(child)}
                                  >
                                    编辑
                                  </AppleButton>
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    onClick={() => void handleDelete(child)}
                                  >
                                    删除
                                  </AppleButton>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <div
                      data-ui-state="empty"
                      className="rounded-xl bg-[var(--apple-surface)] px-3.5 py-3 text-[13px] text-[var(--apple-ink-secondary)]"
                    >
                      该分类下暂无子标签
                    </div>
                  )}
                </details>
              );
            })}
          </div>
        )}
      </AppleCard>
    </motion.div>
  );
}
