"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { ApiClientError, fetchTopicTags, isAbortError } from "@/lib/api-client";
import {
  createTemplateComment,
  deleteTemplateComment,
  demoteCodeTemplatePrivate,
  fetchCodeTemplateDetail,
  fetchCodeTemplateRevisions,
  fetchTemplateComments,
  restoreCodeTemplate,
  restoreTemplateComment,
  rollbackCodeTemplateRevision,
  softDeleteCodeTemplate,
  toggleCodeTemplateUpvote,
  toggleTemplateCommentUpvote,
  updateCodeTemplate,
  verifyCodeTemplate,
} from "@/lib/template-api";
import {
  TEMPLATE_MAX_CODE_BYTES,
  TEMPLATE_MAX_TOPIC_TAGS,
  buildTemplatePatchPayload,
  computeLineDiff,
  formatTemplateLanguageLabel,
  getTemplateBadgeLabel,
  normalizeFreeTagsInput,
  validateTemplateFormInput,
  type CodeTemplateDetail,
  type CodeTemplateRevision,
  type TemplateCommentListResponse,
  type TemplateEditSnapshot,
  type TemplateVisibility,
} from "@/lib/template-domain";
import type { TopicTagSummary } from "@/lib/types";
import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_LANGUAGE_ORDER,
  formatByteSize,
  utf8ByteLength,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";

import "./templates.css";

interface CodeTemplateDetailViewProps {
  templateId: number;
}

export function CodeTemplateDetailView({ templateId }: CodeTemplateDetailViewProps) {
  const router = useRouter();
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const needsActingOrg = isSuperAdmin && actingOrgId === null;

  const [template, setTemplate] = useState<CodeTemplateDetail | null>(null);
  const [revisions, setRevisions] = useState<CodeTemplateRevision[]>([]);
  const [commentsData, setCommentsData] = useState<TemplateCommentListResponse | null>(null);
  const [tags, setTags] = useState<TopicTagSummary[]>([]);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [examLocked, setExamLocked] = useState(false);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  const [activeTab, setActiveTab] = useState<"code" | "revisions">("code");
  const [diffBaseRev, setDiffBaseRev] = useState<number | null>(null);
  const [diffTargetRev, setDiffTargetRev] = useState<number | null>(null);

  const [editOpen, setEditOpen] = useState(false);
  const [editInitialSnapshot, setEditInitialSnapshot] = useState<TemplateEditSnapshot | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editLanguage, setEditLanguage] = useState<WorkspaceLanguage>("cpp20");
  const [editVisibility, setEditVisibility] = useState<TemplateVisibility>("org_shared");
  const [editTagIds, setEditTagIds] = useState<number[]>([]);
  const [editFreeTags, setEditFreeTags] = useState("");
  const [editCode, setEditCode] = useState("");
  const [editNotes, setEditNotes] = useState("");
  const [editChangeNote, setEditChangeNote] = useState("");
  const [editError, setEditError] = useState<string | null>(null);
  const [editConflict, setEditConflict] = useState(false);

  const [demoteOpen, setDemoteOpen] = useState(false);
  const [demoteReason, setDemoteReason] = useState("");
  const [demoteError, setDemoteError] = useState<string | null>(null);

  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteReason, setDeleteReason] = useState("");

  const [commentText, setCommentText] = useState("");
  const [replyTo, setReplyTo] = useState<{ commentId: number; label: string } | null>(null);
  const [commentError, setCommentError] = useState<string | null>(null);
  const [postingComment, setPostingComment] = useState(false);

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

  const selectableTags = useMemo(() => {
    const childTags = tags.filter((t) => t.parent_id !== null);
    return childTags.length > 0 ? childTags : tags;
  }, [tags]);

  const loadAll = useCallback(async () => {
    if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
      return;
    }
    if (needsActingOrg) {
      setLoading(false);
      return;
    }

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;

    setLoading(true);
    setError(null);
    setExamLocked(false);
    try {
      const [detail, revResp, cmtResp] = await Promise.all([
        fetchCodeTemplateDetail(templateId, targetOrgId, controller.signal),
        fetchCodeTemplateRevisions(templateId, targetOrgId, controller.signal),
        fetchTemplateComments(templateId, targetOrgId, controller.signal),
      ]);
      if (controller.signal.aborted) {
        return;
      }
      setTemplate(detail);
      setRevisions(revResp.items);
      setCommentsData(cmtResp);
      if (revResp.items.length > 0) {
        setDiffTargetRev(revResp.items[0].revision_no);
        setDiffBaseRev(revResp.items.length > 1 ? revResp.items[1].revision_no : revResp.items[0].revision_no);
      }
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
        setExamLocked(true);
      }
      setError(err instanceof Error ? err.message : "Failed to load code template");
      setTemplate(null);
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [isSuperAdmin, loadingOrgs, needsActingOrg, switchingOrg, targetOrgId, templateId]);

  useEffect(() => {
    void loadAll();
    return () => controllerRef.current?.abort();
  }, [loadAll]);

  const openEditModal = () => {
    if (!template) {
      return;
    }
    const snapshot: TemplateEditSnapshot = {
      title: template.title,
      language: template.language,
      code: template.code,
      notes: template.notes ?? "",
      topic_tag_ids: template.topic_tags.map((t) => t.id),
      free_tags: [...template.free_tags],
      free_tags_raw: template.free_tags.join(", "),
      visibility: template.visibility,
      updated_at: template.updated_at,
    };
    setEditInitialSnapshot(snapshot);
    setEditTitle(snapshot.title);
    setEditLanguage(snapshot.language);
    setEditVisibility(snapshot.visibility);
    setEditTagIds(snapshot.topic_tag_ids);
    setEditFreeTags(snapshot.free_tags.join(", "));
    setEditCode(snapshot.code);
    setEditNotes(snapshot.notes);
    setEditChangeNote("");
    setEditError(null);
    setEditConflict(false);
    setEditOpen(true);
  };

  const handleCopyCode = async () => {
    if (!template) {
      return;
    }
    try {
      await navigator.clipboard.writeText(template.code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setActionMessage("Copy failed; select the code block manually.");
    }
  };

  const handleEditSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!template) {
      return;
    }
    setEditError(null);
    setEditConflict(false);
    const validationErr = validateTemplateFormInput({
      title: editTitle,
      language: editLanguage,
      code: editCode,
      topicTagIds: editTagIds,
      freeTagsRaw: editFreeTags,
    });
    if (validationErr) {
      setEditError(validationErr);
      return;
    }
    const { tags: parsedFreeTags } = normalizeFreeTagsInput(editFreeTags);
    const baseline: TemplateEditSnapshot = editInitialSnapshot ?? {
      title: template.title,
      language: template.language,
      code: template.code,
      notes: template.notes ?? "",
      topic_tag_ids: template.topic_tags.map((t) => t.id),
      free_tags: [...template.free_tags],
      free_tags_raw: template.free_tags.join(", "),
      visibility: template.visibility,
      updated_at: template.updated_at,
    };
    const patchPayload = buildTemplatePatchPayload(baseline, {
      title: editTitle,
      language: editLanguage,
      code: editCode,
      notes: editNotes,
      topic_tag_ids: editTagIds,
      free_tags: parsedFreeTags,
      free_tags_raw: editFreeTags,
      visibility: editVisibility,
      change_note: editChangeNote,
    });
    setActionBusy(true);
    try {
      await updateCodeTemplate(template.id, patchPayload, targetOrgId);
      setEditOpen(false);
      setEditInitialSnapshot(null);
      setEditConflict(false);
      setActionMessage("Template saved.");
      await loadAll();
    } catch (err: unknown) {
      if (err instanceof ApiClientError && (err.status === 409 || err.code === "TEMPLATE_CONFLICT")) {
        setEditConflict(true);
        setEditError(
          err.message || "Template was modified by another user or moderator; reload before saving.",
        );
      } else {
        setEditError(err instanceof Error ? err.message : "Failed to save template");
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleReloadAfterConflict = async () => {
    setEditOpen(false);
    setEditInitialSnapshot(null);
    setEditConflict(false);
    setEditError(null);
    await loadAll();
    setActionMessage("Reloaded the latest template version.");
  };

  const handleToggleVerify = async () => {
    if (!template) {
      return;
    }
    setActionBusy(true);
    setActionMessage(null);
    try {
      const updated = await verifyCodeTemplate(template.id, !template.is_verified, null, targetOrgId);
      setTemplate(updated);
      setActionMessage(updated.is_verified ? "Template marked as Teacher Verified." : "Verification removed.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to update verification");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDemoteSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!template) {
      return;
    }
    if (!demoteReason.trim()) {
      setDemoteError("Please enter a reason before demoting to Private.");
      return;
    }
    setActionBusy(true);
    setDemoteError(null);
    try {
      const updated = await demoteCodeTemplatePrivate(template.id, demoteReason.trim(), targetOrgId);
      setTemplate(updated);
      setDemoteOpen(false);
      setDemoteReason("");
      setActionMessage("Template demoted to Private; source code and notes were left untouched.");
    } catch (err: unknown) {
      setDemoteError(err instanceof Error ? err.message : "Failed to demote template");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDeleteConfirm = async () => {
    if (!template) {
      return;
    }
    setActionBusy(true);
    try {
      await softDeleteCodeTemplate(template.id, deleteReason.trim() || null, targetOrgId);
      setDeleteOpen(false);
      router.push("/templates");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to delete template");
    } finally {
      setActionBusy(false);
    }
  };

  const handleRestoreTemplate = async () => {
    if (!template) {
      return;
    }
    setActionBusy(true);
    try {
      await restoreCodeTemplate(template.id, null, targetOrgId);
      setActionMessage("Template restored.");
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to restore template");
    } finally {
      setActionBusy(false);
    }
  };

  const handleRollback = async (revNo: number) => {
    if (!template) {
      return;
    }
    setActionBusy(true);
    setActionMessage(null);
    try {
      await rollbackCodeTemplateRevision(template.id, revNo, targetOrgId);
      setActionMessage(`Rolled back to r${revNo} as a new revision.`);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to rollback revision");
    } finally {
      setActionBusy(false);
    }
  };

  const handleToggleUpvote = async () => {
    if (!template) {
      return;
    }
    try {
      const updated = await toggleCodeTemplateUpvote(template.id, !template.my_upvoted, targetOrgId);
      setTemplate((prev) =>
        prev
          ? {
              ...prev,
              my_upvoted: updated.upvoted,
              upvote_count: updated.upvote_count,
            }
          : prev,
      );
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to toggle upvote");
    }
  };

  const handleCommentSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!template || !commentText.trim()) {
      return;
    }
    setCommentError(null);
    setPostingComment(true);
    try {
      await createTemplateComment(
        template.id,
        {
          content: commentText.trimEnd(),
          parent_comment_id: replyTo?.commentId ?? null,
        },
        targetOrgId,
      );
      setCommentText("");
      setReplyTo(null);
      const refreshed = await fetchTemplateComments(template.id, targetOrgId);
      setCommentsData(refreshed);
    } catch (err: unknown) {
      setCommentError(err instanceof Error ? err.message : "Failed to post comment");
    } finally {
      setPostingComment(false);
    }
  };

  const handleCommentDelete = async (commentId: number) => {
    if (!template) {
      return;
    }
    try {
      await deleteTemplateComment(template.id, commentId, null, targetOrgId);
      const refreshed = await fetchTemplateComments(template.id, targetOrgId);
      setCommentsData(refreshed);
    } catch (err: unknown) {
      setCommentError(err instanceof Error ? err.message : "Failed to delete comment");
    }
  };

  const handleCommentRestore = async (commentId: number) => {
    if (!template) {
      return;
    }
    try {
      await restoreTemplateComment(template.id, commentId, null, targetOrgId);
      const refreshed = await fetchTemplateComments(template.id, targetOrgId);
      setCommentsData(refreshed);
    } catch (err: unknown) {
      setCommentError(err instanceof Error ? err.message : "Failed to restore comment");
    }
  };

  const handleCommentUpvote = async (commentId: number, currentlyUpvoted: boolean) => {
    if (!template) {
      return;
    }
    try {
      await toggleTemplateCommentUpvote(template.id, commentId, !currentlyUpvoted, targetOrgId);
      const refreshed = await fetchTemplateComments(template.id, targetOrgId);
      setCommentsData(refreshed);
    } catch (err: unknown) {
      setCommentError(err instanceof Error ? err.message : "Failed to update comment upvote");
    }
  };

  const baseRevObj = useMemo(
    () => revisions.find((r) => r.revision_no === diffBaseRev) ?? null,
    [diffBaseRev, revisions],
  );
  const targetRevObj = useMemo(
    () => revisions.find((r) => r.revision_no === diffTargetRev) ?? null,
    [diffTargetRev, revisions],
  );
  const codeDiffLines = useMemo(() => {
    if (!baseRevObj || !targetRevObj) {
      return [];
    }
    return computeLineDiff(baseRevObj.code, targetRevObj.code);
  }, [baseRevObj, targetRevObj]);

  if (needsActingOrg) {
    return (
      <div className="card">
        <p className="muted-note">Select an Organization from the top switcher first.</p>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="card">
        <p className="muted-note">Loading code template...</p>
      </div>
    );
  }

  if (examLocked) {
    return (
      <div className="card error-card" data-testid="template-detail-exam-locked">
        <strong>Exam Mode Active</strong>
        <p>{error ?? "Code Templates are unavailable during an active Exam Mode contest."}</p>
        <Link href="/contests" className="btn btn-primary btn-sm">
          Return to Contests
        </Link>
      </div>
    );
  }

  if (!template) {
    return (
      <div className="card error-card">
        <p>{error ?? "Code template not found."}</p>
        <Link href="/templates" className="btn btn-sm">
          Back to Code Templates
        </Link>
      </div>
    );
  }

  const badge = getTemplateBadgeLabel(template);
  const fencedLang = WORKSPACE_LANGUAGES[template.language]?.monacoLanguage ?? "text";

  return (
    <div className="tpl-page" data-testid="template-detail-view">
      <div>
        <Link href="/templates" className="btn btn-sm btn-ghost">
          ← Back to Code Templates
        </Link>
      </div>

      {actionMessage ? (
        <div className="alert alert-success" role="status" data-testid="template-action-msg">
          {actionMessage}
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      <div className="card">
        <div className="tpl-header">
          <div className="tpl-title-group">
            <div className="tpl-title-row">
              <h1 className="page-title" style={{ margin: 0 }} data-testid="template-detail-title">
                {template.title}
              </h1>
              <span className="tpl-badge mono">{formatTemplateLanguageLabel(template.language)}</span>
              <span className={`tpl-badge ${badge.tone}`} data-testid="template-detail-badge">
                {badge.label}
              </span>
              <span className="tpl-badge mono" data-testid="template-detail-rev">
                r{template.current_revision_no}
              </span>
              {template.deleted_at ? <span className="tpl-badge danger">Deleted</span> : null}
            </div>
            <div className="muted-note" style={{ fontSize: 13 }}>
              Author: <strong>{template.author.display_name}</strong> (@{template.author.username}
              {template.author.status === "disabled" ? " · disabled" : ""})
              {template.is_verified && template.verified_by_display_name
                ? ` · Verified by ${template.verified_by_display_name}`
                : ""}
            </div>
            <div className="tpl-tags-row">
              {template.topic_tags.map((tag) => (
                <span key={tag.id} className="tpl-tag">
                  {tag.name}
                </span>
              ))}
              {template.free_tags.map((ft) => (
                <span key={ft} className="tpl-tag free">
                  #{ft}
                </span>
              ))}
            </div>
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            {!template.deleted_at ? (
              <>
                <button
                  type="button"
                  className={`btn btn-sm ${template.my_upvoted ? "btn-primary" : ""}`}
                  data-testid="template-detail-upvote-btn"
                  onClick={() => void handleToggleUpvote()}
                >
                  ▲ Upvote ({template.upvote_count})
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  data-testid="template-copy-code-btn"
                  onClick={() => void handleCopyCode()}
                >
                  {copied ? "Copied!" : "Copy Code"}
                </button>
                <Link
                  href={`/workspace?template=${template.id}`}
                  className="btn btn-sm btn-primary"
                  data-testid="template-open-workspace-link"
                >
                  Open in Coding Workspace
                </Link>
              </>
            ) : null}

            {template.can_edit ? (
              <button
                type="button"
                className="btn btn-sm"
                data-testid="template-edit-btn"
                onClick={openEditModal}
              >
                Edit
              </button>
            ) : null}

            {template.can_verify ? (
              <button
                type="button"
                className="btn btn-sm"
                disabled={actionBusy}
                data-testid="template-verify-btn"
                onClick={() => void handleToggleVerify()}
              >
                {template.is_verified ? "Unverify" : "Verify"}
              </button>
            ) : null}

            {template.can_demote ? (
              <button
                type="button"
                className="btn btn-sm"
                disabled={actionBusy}
                data-testid="template-demote-btn"
                onClick={() => {
                  setDemoteReason("");
                  setDemoteError(null);
                  setDemoteOpen(true);
                }}
              >
                Demote to Private
              </button>
            ) : null}

            {template.can_delete ? (
              <button
                type="button"
                className="btn btn-sm btn-danger"
                disabled={actionBusy}
                data-testid="template-delete-btn"
                onClick={() => {
                  setDeleteReason("");
                  setDeleteOpen(true);
                }}
              >
                Delete
              </button>
            ) : null}

            {template.can_restore ? (
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={actionBusy}
                data-testid="template-restore-btn"
                onClick={() => void handleRestoreTemplate()}
              >
                Restore Template
              </button>
            ) : null}
          </div>
        </div>
      </div>

      <div style={{ display: "flex", gap: 8 }}>
        <button
          type="button"
          className={`btn btn-sm ${activeTab === "code" ? "btn-primary" : "btn-ghost"}`}
          data-testid="template-tab-code"
          onClick={() => setActiveTab("code")}
        >
          Code &amp; Notes
        </button>
        <button
          type="button"
          className={`btn btn-sm ${activeTab === "revisions" ? "btn-primary" : "btn-ghost"}`}
          data-testid="template-tab-revisions"
          onClick={() => setActiveTab("revisions")}
        >
          Revision History ({revisions.length})
        </button>
      </div>

      {activeTab === "code" ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="tpl-code-viewer" data-testid="template-code-viewer">
            <div className="tpl-code-toolbar">
              <span className="mono">
                {formatTemplateLanguageLabel(template.language)} ·{" "}
                {formatByteSize(utf8ByteLength(template.code))}
              </span>
              <span>Read-only snapshot</span>
            </div>
            <div style={{ padding: "8px 14px" }}>
              <MarkdownLatexRenderer
                content={`\`\`\`${fencedLang}\n${template.code}\n\`\`\``}
                allowExternalImages={false}
              />
            </div>
          </div>

          {template.notes ? (
            <div className="card" data-testid="template-notes-viewer">
              <h2 style={{ marginTop: 0, fontSize: 16 }}>Template Notes</h2>
              <MarkdownLatexRenderer content={template.notes} allowExternalImages={false} />
            </div>
          ) : null}
        </div>
      ) : (
        <div className="card" data-testid="template-revisions-panel">
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: 10,
              marginBottom: 12,
            }}
          >
            <h2 style={{ margin: 0, fontSize: 16 }}>Linear Revision History &amp; Diff</h2>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <label style={{ fontSize: 12.5 }}>
                Base:{" "}
                <select
                  className="input"
                  value={diffBaseRev ?? ""}
                  onChange={(e) => setDiffBaseRev(Number(e.target.value))}
                >
                  {revisions.map((r) => (
                    <option key={r.revision_no} value={r.revision_no}>
                      r{r.revision_no}
                    </option>
                  ))}
                </select>
              </label>
              <label style={{ fontSize: 12.5 }}>
                Compare:{" "}
                <select
                  className="input"
                  value={diffTargetRev ?? ""}
                  onChange={(e) => setDiffTargetRev(Number(e.target.value))}
                >
                  {revisions.map((r) => (
                    <option key={r.revision_no} value={r.revision_no}>
                      r{r.revision_no}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 14 }}>
            {revisions.map((rev) => (
              <div
                key={rev.id}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  padding: "8px 10px",
                  border: "1px solid var(--border)",
                  borderRadius: 6,
                }}
                data-testid={`template-revision-row-${rev.revision_no}`}
              >
                <div>
                  <strong className="mono">r{rev.revision_no}</strong> · {rev.title} ·{" "}
                  <span className="muted-note">
                    {rev.change_note ?? "No change note"} — by {rev.editor.display_name} (
                    {new Date(rev.created_at).toLocaleString()})
                  </span>
                </div>
                {template.can_edit && rev.revision_no !== template.current_revision_no ? (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={actionBusy}
                    data-testid={`template-rollback-r${rev.revision_no}`}
                    onClick={() => void handleRollback(rev.revision_no)}
                  >
                    Rollback to r{rev.revision_no}
                  </button>
                ) : null}
              </div>
            ))}
          </div>

          {baseRevObj && targetRevObj ? (
            <div className="tpl-diff-box" data-testid="template-revision-diff">
              {codeDiffLines.map((line, idx) => (
                <div key={idx} className={`tpl-diff-line ${line.kind}`}>
                  <span className="tpl-diff-ln">{line.oldLineNo ?? ""}</span>
                  <span className="tpl-diff-ln">{line.newLineNo ?? ""}</span>
                  <span>{line.kind === "added" ? "+" : line.kind === "removed" ? "-" : " "}</span>
                  <span>{line.text}</span>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      )}

      <section className="card" data-testid="template-comments-section">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Template Comments ({commentsData?.total_active_count ?? 0})
        </h2>

        {commentError ? (
          <div className="alert alert-danger" role="alert">
            {commentError}
          </div>
        ) : null}

        {!template.deleted_at ? (
          <form onSubmit={(e) => void handleCommentSubmit(e)} style={{ marginBottom: 16 }}>
            {replyTo ? (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  padding: "6px 10px",
                  marginBottom: 8,
                  borderRadius: 6,
                  background: "var(--accent-soft)",
                  fontSize: 12.5,
                }}
              >
                <span>Replying to {replyTo.label}</span>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={() => setReplyTo(null)}
                >
                  Cancel Reply
                </button>
              </div>
            ) : null}

            <MarkdownLatexEditor
              id="template-comment-editor"
              label={replyTo ? `Reply to ${replyTo.label}` : "Add a comment"}
              value={commentText}
              onChange={setCommentText}
              rows={3}
              allowImageUpload={true}
              allowExternalImages={false}
              actingOrgId={targetOrgId}
              testIdPrefix="template-comment"
              placeholder="Ask about edge cases, complexity, or improvements..."
            />

            <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 8 }}>
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={postingComment || !commentText.trim()}
                data-testid="template-comment-submit-btn"
              >
                {postingComment ? "Posting..." : replyTo ? "Post Reply" : "Post Comment"}
              </button>
            </div>
          </form>
        ) : null}

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {(commentsData?.items ?? []).length === 0 ? (
            <p className="muted-note">No comments yet.</p>
          ) : (
            (commentsData?.items ?? []).map((cmt) => (
              <div
                key={cmt.id}
                className={`tpl-comment-card${cmt.is_deleted ? " tpl-comment-tombstone" : ""}`}
                data-testid={`template-comment-${cmt.id}`}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    fontSize: 12.5,
                  }}
                >
                  <span>
                    <strong>{cmt.author.display_name}</strong> (@{cmt.author.username}
                    {cmt.author.status === "disabled" ? " · disabled" : ""}) ·{" "}
                    {new Date(cmt.created_at).toLocaleString()}
                  </span>
                  <div style={{ display: "flex", gap: 6 }}>
                    {!cmt.is_deleted ? (
                      <>
                        <button
                          type="button"
                          className={`btn btn-sm ${cmt.my_upvoted ? "btn-primary" : "btn-ghost"}`}
                          onClick={() => void handleCommentUpvote(cmt.id, cmt.my_upvoted)}
                        >
                          ▲ {cmt.upvote_count}
                        </button>
                        {!template.deleted_at ? (
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost"
                            onClick={() =>
                              setReplyTo({ commentId: cmt.id, label: cmt.author.display_name })
                            }
                          >
                            Reply
                          </button>
                        ) : null}
                      </>
                    ) : null}
                    {cmt.can_delete ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => void handleCommentDelete(cmt.id)}
                      >
                        Delete
                      </button>
                    ) : null}
                    {cmt.can_restore ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => void handleCommentRestore(cmt.id)}
                      >
                        Restore
                      </button>
                    ) : null}
                  </div>
                </div>

                {cmt.is_deleted ? (
                  <p style={{ margin: 0 }}>[Deleted]</p>
                ) : (
                  <MarkdownLatexRenderer content={cmt.content} allowExternalImages={false} />
                )}

                {cmt.replies.length > 0 ? (
                  <div className="tpl-reply-list">
                    {cmt.replies.map((reply) => (
                      <div
                        key={reply.id}
                        className={`tpl-reply-card${reply.is_deleted ? " tpl-comment-tombstone" : ""}`}
                        data-testid={`template-comment-reply-${reply.id}`}
                      >
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            fontSize: 12,
                          }}
                        >
                          <span>
                            <strong>{reply.author.display_name}</strong>
                            {reply.reply_to_user ? ` → @${reply.reply_to_user.username}` : ""} ·{" "}
                            {new Date(reply.created_at).toLocaleString()}
                          </span>
                          <div style={{ display: "flex", gap: 6 }}>
                            {!reply.is_deleted ? (
                              <>
                                <button
                                  type="button"
                                  className={`btn btn-sm ${reply.my_upvoted ? "btn-primary" : "btn-ghost"}`}
                                  onClick={() =>
                                    void handleCommentUpvote(reply.id, reply.my_upvoted)
                                  }
                                >
                                  ▲ {reply.upvote_count}
                                </button>
                                {!template.deleted_at ? (
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-ghost"
                                    onClick={() =>
                                      setReplyTo({
                                        commentId: reply.id,
                                        label: reply.author.display_name,
                                      })
                                    }
                                  >
                                    Reply
                                  </button>
                                ) : null}
                              </>
                            ) : null}
                            {reply.can_delete ? (
                              <button
                                type="button"
                                className="btn btn-sm btn-ghost"
                                onClick={() => void handleCommentDelete(reply.id)}
                              >
                                Delete
                              </button>
                            ) : null}
                            {reply.can_restore ? (
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                onClick={() => void handleCommentRestore(reply.id)}
                              >
                                Restore
                              </button>
                            ) : null}
                          </div>
                        </div>

                        {reply.is_deleted ? (
                          <p style={{ margin: 0 }}>[Deleted]</p>
                        ) : (
                          <MarkdownLatexRenderer
                            content={reply.content}
                            allowExternalImages={false}
                          />
                        )}
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            ))
          )}
        </div>
      </section>

      {editOpen ? (
        <div className="tpl-modal-backdrop" role="dialog" aria-modal="true">
          <form className="tpl-modal" onSubmit={(e) => void handleEditSubmit(e)}>
            <h2 style={{ margin: 0 }}>Edit Code Template</h2>
            {editError ? (
              <div className="alert alert-danger" role="alert" data-testid="template-edit-error">
                <div>{editError}</div>
                {editConflict ? (
                  <div style={{ marginTop: 8 }}>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      data-testid="template-edit-conflict-reload-btn"
                      onClick={() => void handleReloadAfterConflict()}
                    >
                      Reload Latest Template
                    </button>
                  </div>
                ) : null}
              </div>
            ) : null}

            <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr", gap: 10 }}>
              <label className="form-field">
                <span>Title</span>
                <input
                  type="text"
                  className="input"
                  required
                  value={editTitle}
                  onChange={(e) => setEditTitle(e.target.value)}
                />
              </label>

              <label className="form-field">
                <span>Language</span>
                <select
                  className="input"
                  value={editLanguage}
                  onChange={(e) => setEditLanguage(e.target.value as WorkspaceLanguage)}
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
                  value={editVisibility}
                  onChange={(e) => setEditVisibility(e.target.value as TemplateVisibility)}
                >
                  <option value="org_shared">Org Shared</option>
                  <option value="private">Private</option>
                </select>
              </label>
            </div>

            <div className="form-field">
              <span>Topic Tags (1–{TEMPLATE_MAX_TOPIC_TAGS})</span>
              <div className="tpl-tag-picker">
                {selectableTags.map((tag) => {
                  const selected = editTagIds.includes(tag.id);
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      className={`tpl-tag-option${selected ? " selected" : ""}`}
                      onClick={() =>
                        setEditTagIds((prev) =>
                          prev.includes(tag.id)
                            ? prev.filter((id) => id !== tag.id)
                            : prev.length < TEMPLATE_MAX_TOPIC_TAGS
                              ? [...prev, tag.id]
                              : prev,
                        )
                      }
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
                value={editFreeTags}
                onChange={(e) => setEditFreeTags(e.target.value)}
              />
            </label>

            <label className="form-field">
              <span>
                Source Code ({formatByteSize(utf8ByteLength(editCode))} /{" "}
                {formatByteSize(TEMPLATE_MAX_CODE_BYTES)})
              </span>
              <textarea
                className="input mono"
                rows={10}
                required
                value={editCode}
                onChange={(e) => setEditCode(e.target.value)}
              />
            </label>

            <MarkdownLatexEditor
              id="template-edit-notes"
              label="Notes (Markdown + LaTeX)"
              value={editNotes}
              onChange={setEditNotes}
              rows={5}
              allowImageUpload={true}
              allowExternalImages={false}
              actingOrgId={targetOrgId}
            />

            <label className="form-field">
              <span>Revision Change Note</span>
              <input
                type="text"
                className="input"
                value={editChangeNote}
                placeholder="Describe what changed in this revision"
                onChange={(e) => setEditChangeNote(e.target.value)}
              />
            </label>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" onClick={() => setEditOpen(false)}>
                Cancel
              </button>
              <button type="submit" className="btn btn-primary" disabled={actionBusy}>
                {actionBusy ? "Saving..." : "Save New Revision"}
              </button>
            </div>
          </form>
        </div>
      ) : null}

      {demoteOpen ? (
        <div className="tpl-modal-backdrop" role="dialog" aria-modal="true">
          <form className="tpl-modal" style={{ maxWidth: 480 }} onSubmit={(e) => void handleDemoteSubmit(e)}>
            <h2 style={{ margin: 0 }}>Demote Template to Private</h2>
            <p className="muted-note" style={{ margin: 0 }}>
              This moves the template back to the author&apos;s Private visibility and clears
              verification without altering its code or notes. The action and reason are recorded in
              moderation logs.
            </p>
            {demoteError ? <div className="alert alert-danger">{demoteError}</div> : null}
            <label className="form-field">
              <span>Reason (required)</span>
              <textarea
                className="input"
                rows={3}
                required
                data-testid="template-demote-reason-input"
                value={demoteReason}
                placeholder="Explain why this template should return to Private..."
                onChange={(e) => setDemoteReason(e.target.value)}
              />
            </label>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" onClick={() => setDemoteOpen(false)}>
                Cancel
              </button>
              <button
                type="submit"
                className="btn btn-danger"
                disabled={actionBusy}
                data-testid="template-demote-confirm-btn"
              >
                Demote to Private
              </button>
            </div>
          </form>
        </div>
      ) : null}

      {deleteOpen ? (
        <div className="tpl-modal-backdrop" role="dialog" aria-modal="true">
          <div className="tpl-modal" style={{ maxWidth: 460 }}>
            <h2 style={{ margin: 0 }}>Delete Code Template?</h2>
            <p className="muted-note" style={{ margin: 0 }}>
              Soft-deleted templates are hidden from members and can be restored by an Org Admin.
            </p>
            <label className="form-field">
              <span>Reason (optional)</span>
              <input
                type="text"
                className="input"
                value={deleteReason}
                onChange={(e) => setDeleteReason(e.target.value)}
              />
            </label>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" onClick={() => setDeleteOpen(false)}>
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={actionBusy}
                data-testid="template-delete-confirm-btn"
                onClick={() => void handleDeleteConfirm()}
              >
                Soft Delete
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
