"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiClientError, isAbortError } from "@/lib/api-client";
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

import "./templates.css";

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
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to load code templates",
      );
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
        setError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load template details",
        );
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
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to create workspace file from template",
      );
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
          setError(
            "Unable to insert template while the editor is read-only or under teacher takeover. Reclaim control or create a new file instead.",
          );
        }
        return;
      }
      clearTemplateState();
      onClose();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to insert template",
      );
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
    <div
      className="ws-modal-backdrop"
      role="dialog"
      aria-modal="true"
      data-testid="template-insert-modal"
    >
      <div className="tpl-ws-modal">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 16 }}>
              {mode === "direct" ? "Import Code Template" : "Insert Code Template"}
            </h2>
            <div style={{ fontSize: 12, color: "#94a3b8", marginTop: 2 }}>
              Read-only copy into your Coding Workspace. Source templates are never modified.
            </div>
          </div>
          <button type="button" className="ws-btn" disabled={busy} onClick={onClose}>
            Close
          </button>
        </div>

        {mode === "picker" ? (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input
              type="text"
              className="ws-input"
              style={{ flex: 1, minWidth: 200 }}
              data-testid="template-picker-search"
              placeholder="Search templates by title, notes, or tag..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            <select
              className="ws-select"
              data-testid="template-picker-language"
              value={languageFilter}
              onChange={(e) => setLanguageFilter(e.target.value as WorkspaceLanguage | "")}
            >
              <option value="">All Languages</option>
              {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                <option key={langId} value={langId}>
                  {WORKSPACE_LANGUAGES[langId].label}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="ws-btn"
              onClick={() => void loadList()}
            >
              Search
            </button>
          </div>
        ) : null}

        {error ? (
          <div className="ws-error-bar" role="alert" data-testid="template-insert-error">
            {error}
          </div>
        ) : null}

        {mode === "picker" ? (
          loadingList ? (
            <div style={{ fontSize: 12.5, color: "#94a3b8" }}>Loading templates...</div>
          ) : items.length === 0 ? (
            <div style={{ fontSize: 12.5, color: "#94a3b8" }} data-testid="template-picker-empty">
              No matching code templates found.
            </div>
          ) : (
            <div className="tpl-ws-list" data-testid="template-picker-list">
              {items.map((item) => {
                const itemBadge = getTemplateBadgeLabel(item);
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`tpl-ws-item${selectedId === item.id ? " selected" : ""}`}
                    data-testid={`template-picker-item-${item.id}`}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <span>
                      <strong>{item.title}</strong>{" "}
                      <span style={{ fontSize: 11.5, color: "#94a3b8" }}>
                        · {item.author.display_name} · r{item.current_revision_no}
                      </span>
                    </span>
                    <span style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 11.5 }}>
                      <span className="mono">{formatTemplateLanguageLabel(item.language)}</span>
                      <span>{itemBadge.label}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          )
        ) : null}

        {loadingDetail ? (
          <div style={{ fontSize: 12.5, color: "#94a3b8" }}>Loading template source...</div>
        ) : effectiveDetail ? (
          <>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: 8,
                flexWrap: "wrap",
                fontSize: 12.5,
              }}
            >
              <div>
                <strong data-testid="template-import-title">{effectiveDetail.title}</strong> ·{" "}
                <span className="mono">{formatTemplateLanguageLabel(effectiveDetail.language)}</span> ·{" "}
                <span>{badge?.label}</span> · by {effectiveDetail.author.display_name} (r
                {effectiveDetail.current_revision_no})
              </div>
            </div>

            <pre className="tpl-ws-preview" data-testid="template-import-preview">
              {effectiveDetail.code}
            </pre>

            <label className="ws-modal-field">
              <span>New file name (if creating a new file)</span>
              <input
                type="text"
                className="ws-input"
                data-testid="template-import-filename"
                value={newFilename}
                onChange={(e) => setNewFilename(e.target.value)}
              />
            </label>

            <div className="ws-modal-actions">
              <button type="button" className="ws-btn" disabled={busy} onClick={onClose}>
                Cancel
              </button>
              <button
                type="button"
                className="ws-btn"
                disabled={busy || !hasActiveFile || inActiveExam}
                data-testid="template-insert-active-btn"
                onClick={() => void handleInsert()}
              >
                Insert into Active File
              </button>
              <button
                type="button"
                className="ws-btn ws-btn-primary"
                disabled={busy || inActiveExam}
                data-testid="template-create-file-btn"
                onClick={() => void handleCreateFile()}
              >
                {busy ? "Creating..." : "Create New File from Template"}
              </button>
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}
