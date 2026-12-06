"use client";

import { motion } from "motion/react";
import { BadgeCheck, FileCode2, FilePlus2, Import, Search, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchCodeTemplateDetail, fetchCodeTemplates } from "@/lib/template-api";
import {
  buildTemplateWorkspaceFilename,
  formatTemplateLanguageLabel,
  getTemplateBadgeLabel,
  type CodeTemplateDetail,
  type CodeTemplateSummary,
} from "@/lib/template-domain";
import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_LANGUAGE_ORDER,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";
import { reconcileTemplateImportState } from "@/lib/workspace-seams";

interface TemplateInsertModalProps {
  mode: "picker" | "direct";
  initialTemplateId?: number | null;
  hasActiveFile: boolean;
  activeLanguage?: WorkspaceLanguage;
  actingOrgId?: number | null;
  inActiveExam?: boolean;
  onExamModeBlocked?: () => void;
  onClose: () => void;
  onInsertIntoActiveFile: (template: CodeTemplateDetail) => boolean | Promise<boolean> | void;
  onCreateFileFromTemplate: (
    template: CodeTemplateDetail,
    filename: string,
  ) => Promise<boolean | void>;
}

const INPUT_CLASS =
  "h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

function badgeToneForTemplate(
  tone: "verified" | "community" | "private",
): "green" | "blue" | "neutral" {
  if (tone === "verified") return "green";
  if (tone === "community") return "blue";
  return "neutral";
}

export function TemplateInsertModal({
  mode,
  initialTemplateId = null,
  hasActiveFile,
  activeLanguage,
  actingOrgId,
  inActiveExam = false,
  onExamModeBlocked,
  onClose,
  onInsertIntoActiveFile,
  onCreateFileFromTemplate,
}: TemplateInsertModalProps) {
  const [searchQuery, setSearchQuery] = useState("");
  const [languageFilter, setLanguageFilter] = useState<WorkspaceLanguage | "">(
    mode === "picker" && activeLanguage ? activeLanguage : "",
  );
  const [items, setItems] = useState<CodeTemplateSummary[]>([]);
  const [loadingList, setLoadingList] = useState(mode === "picker");
  const [selectedId, setSelectedId] = useState<number | null>(initialTemplateId);
  const [detail, setDetail] = useState<CodeTemplateDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(mode === "direct");
  const [newFilename, setNewFilename] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const listCtrlRef = useRef<AbortController | null>(null);
  const detailCtrlRef = useRef<AbortController | null>(null);

  const clearTemplateState = useCallback(() => {
    listCtrlRef.current?.abort();
    detailCtrlRef.current?.abort();
    setItems([]);
    setSelectedId(null);
    setDetail(null);
    setNewFilename("");
    setError(null);
    setLoadingList(false);
    setLoadingDetail(false);
  }, []);

  useEffect(() => {
    if (!inActiveExam) {
      return;
    }
    clearTemplateState();
    onClose();
  }, [clearTemplateState, inActiveExam, onClose]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy, onClose]);

  const loadList = useCallback(async () => {
    if (mode !== "picker" || inActiveExam) {
      return;
    }
    listCtrlRef.current?.abort();
    const controller = new AbortController();
    listCtrlRef.current = controller;
    setLoadingList(true);
    setError(null);
    try {
      const resp = await fetchCodeTemplates(
        {
          q: searchQuery.trim() || undefined,
          language: languageFilter,
          sort: "verified",
          page: 1,
          page_size: 30,
        },
        actingOrgId,
        controller.signal,
      );
      if (controller.signal.aborted) {
        return;
      }
      setItems(resp.items);
      if (resp.items.length > 0) {
        setSelectedId((prev) =>
          prev !== null && resp.items.some((item) => item.id === prev) ? prev : resp.items[0].id,
        );
      } else {
        setSelectedId(null);
        setDetail(null);
      }
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
        clearTemplateState();
        onExamModeBlocked?.();
        onClose();
        return;
      }
      setError(getLocalizedApiError(err, "加载代码模板失败"));
    } finally {
      if (!controller.signal.aborted) {
        setLoadingList(false);
      }
    }
  }, [
    actingOrgId,
    clearTemplateState,
    inActiveExam,
    languageFilter,
    mode,
    onClose,
    onExamModeBlocked,
    searchQuery,
  ]);

  useEffect(() => {
    if (mode === "picker" && !inActiveExam) {
      void loadList();
    }
    return () => listCtrlRef.current?.abort();
  }, [inActiveExam, loadList, mode]);

  useEffect(() => {
    if (inActiveExam) {
      clearTemplateState();
      return;
    }
    const targetId = mode === "direct" ? initialTemplateId : selectedId;
    if (!targetId) {
      setDetail(null);
      setLoadingDetail(false);
      return;
    }
    detailCtrlRef.current?.abort();
    const controller = new AbortController();
    detailCtrlRef.current = controller;
    setLoadingDetail(true);
    setError(null);
    fetchCodeTemplateDetail(targetId, actingOrgId, controller.signal)
      .then((loaded) => {
        if (controller.signal.aborted) {
          return;
        }
        setDetail(loaded);
        setNewFilename(buildTemplateWorkspaceFilename(loaded.title, loaded.language, loaded.id));
      })
      .catch((err: unknown) => {
        if (isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
          clearTemplateState();
          onExamModeBlocked?.();
          onClose();
          return;
        }
        setDetail(null);
        setError(getLocalizedApiError(err, "加载模板详情失败"));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoadingDetail(false);
        }
      });
    return () => controller.abort();
  }, [
    actingOrgId,
    clearTemplateState,
    inActiveExam,
    initialTemplateId,
    mode,
    onClose,
    onExamModeBlocked,
    selectedId,
  ]);

  const handleCreateFile = async () => {
    if (!detail || inActiveExam) {
      if (inActiveExam) {
        clearTemplateState();
        onClose();
      }
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const targetName =
        newFilename.trim() ||
        buildTemplateWorkspaceFilename(detail.title, detail.language, detail.id);
      const created = await onCreateFileFromTemplate(detail, targetName);
      clearTemplateState();
      if (created !== false) {
        onClose();
      }
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "从模板创建文件失败"));
    } finally {
      setBusy(false);
    }
  };

  const handleInsert = async () => {
    if (!detail || !hasActiveFile || inActiveExam) {
      if (inActiveExam) {
        clearTemplateState();
        onClose();
      }
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const applied = await onInsertIntoActiveFile(detail);
      if (applied === false) {
        if (inActiveExam) {
          clearTemplateState();
          onClose();
        } else {
          setError("当前编辑器处于只读或教师接管状态，请先恢复编辑权限或新建文件导入。");
        }
        return;
      }
      clearTemplateState();
      onClose();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "插入模板代码失败"));
    } finally {
      setBusy(false);
    }
  };

  const effectiveDetail = reconcileTemplateImportState(
    { modal: true, preloadedTemplate: detail },
    inActiveExam,
  ).preloadedTemplate;
  const badge = effectiveDetail ? getTemplateBadgeLabel(effectiveDetail) : null;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      role="dialog"
      aria-modal="true"
      aria-label={mode === "direct" ? "导入代码模板" : "插入代码模板"}
      data-testid="template-insert-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) {
          onClose();
        }
      }}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
    >
      <motion.div
        initial={{ opacity: 0, scale: 0.96, y: 10 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        transition={APPLE_SPRING_DEFAULT}
        onClick={(e) => e.stopPropagation()}
        className="apple-glass-thick flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-[26px] border shadow-[var(--apple-shadow-float)]"
      >
        <div className="flex items-center justify-between border-b border-[var(--apple-glass-border)] px-6 py-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
              <FileCode2 className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              {mode === "direct" ? "导入代码模板" : "插入代码模板"}
            </h2>
          </div>
          <AppleButton
            variant="ghost"
            size="sm"
            disabled={busy}
            aria-label="关闭模板弹窗"
            onClick={onClose}
          >
            <X className="h-4 w-4" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto px-6 py-4">
          {mode === "picker" ? (
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-[200px] flex-1">
                <Search
                  className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-[var(--apple-ink-tertiary)]"
                  strokeWidth={1.8}
                />
                <input
                  type="text"
                  className={`${INPUT_CLASS} w-full pl-8`}
                  data-testid="template-picker-search"
                  placeholder="搜索标题、说明或标签..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
              </div>
              <select
                className={INPUT_CLASS}
                data-testid="template-picker-language"
                value={languageFilter}
                onChange={(e) => setLanguageFilter(e.target.value as WorkspaceLanguage | "")}
              >
                <option value="">全部语言</option>
                {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                  <option key={langId} value={langId}>
                    {WORKSPACE_LANGUAGES[langId].label}
                  </option>
                ))}
              </select>
              <AppleButton variant="secondary" size="sm" onClick={() => void loadList()}>
                搜索
              </AppleButton>
            </div>
          ) : null}

          {error ? (
            <div
              role="alert"
              data-testid="template-insert-error"
              className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
            >
              {error}
            </div>
          ) : null}

          {mode === "picker" ? (
            loadingList ? (
              <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[13px] text-[var(--apple-ink-secondary)]">
                正在加载代码模板...
              </div>
            ) : items.length === 0 ? (
              <div
                data-ui-state="empty"
                data-testid="template-picker-empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[13px] text-[var(--apple-ink-secondary)]"
              >
                未找到匹配的代码模板
              </div>
            ) : (
              <div
                className="max-h-48 space-y-1.5 overflow-y-auto pr-1"
                data-testid="template-picker-list"
              >
                {items.map((item) => {
                  const itemBadge = getTemplateBadgeLabel(item);
                  const selected = selectedId === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      data-testid={`template-picker-item-${item.id}`}
                      onClick={() => setSelectedId(item.id)}
                      className={`flex w-full cursor-pointer items-center justify-between gap-3 rounded-2xl border px-3.5 py-2.5 text-left transition-colors ${
                        selected
                          ? "border-[var(--apple-blue)] bg-[var(--apple-blue-soft)]"
                          : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                      }`}
                    >
                      <span className="min-w-0 truncate text-[13px]">
                        <strong className="font-semibold text-[var(--apple-ink)]">
                          {item.title}
                        </strong>{" "}
                        <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                          · {item.author.display_name} · r{item.current_revision_no}
                        </span>
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        <AppleBadge tone="neutral" className="font-mono">
                          {formatTemplateLanguageLabel(item.language)}
                        </AppleBadge>
                        <AppleBadge tone={badgeToneForTemplate(itemBadge.tone)}>
                          {itemBadge.label}
                        </AppleBadge>
                      </span>
                    </button>
                  );
                })}
              </div>
            )
          ) : null}

          {loadingDetail ? (
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13px] text-[var(--apple-ink-secondary)]">
              正在加载模板源码...
            </div>
          ) : effectiveDetail ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-[13px]">
                <strong
                  className="font-semibold text-[var(--apple-ink)]"
                  data-testid="template-import-title"
                >
                  {effectiveDetail.title}
                </strong>
                <AppleBadge tone="neutral" className="font-mono">
                  {formatTemplateLanguageLabel(effectiveDetail.language)}
                </AppleBadge>
                {badge ? (
                  <AppleBadge tone={badgeToneForTemplate(badge.tone)}>
                    {badge.tone === "verified" ? (
                      <BadgeCheck className="h-3 w-3" strokeWidth={2} />
                    ) : null}
                    <span>{badge.label}</span>
                  </AppleBadge>
                ) : null}
                <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                  {effectiveDetail.author.display_name} · r{effectiveDetail.current_revision_no}
                </span>
              </div>

              <pre
                data-testid="template-import-preview"
                className="max-h-56 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
              >
                {effectiveDetail.code}
              </pre>

              <label className="block space-y-1.5">
                <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  新建文件名
                </span>
                <input
                  type="text"
                  className={`${INPUT_CLASS} w-full font-mono`}
                  data-testid="template-import-filename"
                  value={newFilename}
                  onChange={(e) => setNewFilename(e.target.value)}
                />
              </label>
            </div>
          ) : null}
        </div>

        {effectiveDetail ? (
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--apple-glass-border)] px-6 py-4">
            <AppleButton variant="secondary" size="sm" disabled={busy} onClick={onClose}>
              取消
            </AppleButton>
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={busy || !hasActiveFile || inActiveExam}
              data-testid="template-insert-active-btn"
              onClick={() => void handleInsert()}
            >
              <Import className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>插入当前文件</span>
            </AppleButton>
            <AppleButton
              variant="primary"
              size="sm"
              disabled={busy || inActiveExam}
              data-testid="template-create-file-btn"
              onClick={() => void handleCreateFile()}
            >
              <FilePlus2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{busy ? "正在创建..." : "新建文件并导入"}</span>
            </AppleButton>
          </div>
        ) : null}
      </motion.div>
    </motion.div>
  );
}
