"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ArrowLeft,
  ArrowUp,
  BadgeCheck,
  Building2,
  Check,
  Code2,
  Copy,
  History,
  Lock,
  MessageSquare,
  Pencil,
  RotateCcw,
  ShieldAlert,
  Trash2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, fetchTopicTags, getLocalizedApiError, isAbortError } from "@/lib/api-client";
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

interface CodeTemplateDetailViewProps {
  templateId: number;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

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
    if (err.code === "TEMPLATE_CONFLICT" || err.status === 409) {
      return "模板已被其他人修改，请重新加载最新版本后再保存";
    }
    if (err.code === "UGC_RAW_HTML_FORBIDDEN") {
      return "内容不支持原始网页标签，请使用标准排版语法";
    }
    if (err.status === 404) {
      return "未找到该代码模板";
    }
  }
  return getLocalizedApiError(err, fallback);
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
        setDiffBaseRev(
          revResp.items.length > 1 ? revResp.items[1].revision_no : revResp.items[0].revision_no,
        );
      }
    } catch (err: unknown) {
      if (isAbortError(err)) {
        return;
      }
      if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
        setExamLocked(true);
      }
      setError(localizeTemplateError(err, "加载代码模板失败"));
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
      setActionMessage("复制失败，请手动选中代码复制。");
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
      setActionMessage("模板已保存。");
      await loadAll();
    } catch (err: unknown) {
      if (err instanceof ApiClientError && (err.status === 409 || err.code === "TEMPLATE_CONFLICT")) {
        setEditConflict(true);
        setEditError(
          localizeTemplateError(err, "模板已被其他人修改，请重新加载最新版本后再保存。"),
        );
      } else {
        setEditError(localizeTemplateError(err, "保存模板失败"));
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
    setActionMessage("已重新加载最新模板版本。");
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
      setActionMessage(updated.is_verified ? "已标记为教师认证模板。" : "已取消教师认证。");
    } catch (err: unknown) {
      setError(localizeTemplateError(err, "更新认证状态失败"));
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
      setDemoteError("请填写降为私有的原因。");
      return;
    }
    setActionBusy(true);
    setDemoteError(null);
    try {
      const updated = await demoteCodeTemplatePrivate(template.id, demoteReason.trim(), targetOrgId);
      setTemplate(updated);
      setDemoteOpen(false);
      setDemoteReason("");
      setActionMessage("模板已降为私有，源码与说明保持不变。");
    } catch (err: unknown) {
      setDemoteError(localizeTemplateError(err, "降为私有失败"));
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
      setError(localizeTemplateError(err, "删除模板失败"));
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
      setActionMessage("模板已恢复。");
      await loadAll();
    } catch (err: unknown) {
      setError(localizeTemplateError(err, "恢复模板失败"));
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
      setActionMessage(`已回滚至 r${revNo} 并生成新版本。`);
      await loadAll();
    } catch (err: unknown) {
      setError(localizeTemplateError(err, "版本回滚失败"));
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
      setError(localizeTemplateError(err, "更新赞同状态失败"));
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
      setCommentError(localizeTemplateError(err, "发表评论失败"));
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
      setCommentError(localizeTemplateError(err, "删除评论失败"));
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
      setCommentError(localizeTemplateError(err, "恢复评论失败"));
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
      setCommentError(localizeTemplateError(err, "更新评论赞同失败"));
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
      <AppleCard>
        <div
          data-ui-state="empty"
          className="flex items-center gap-3 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
        >
          <Building2 className="h-5 w-5 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <span>请先在顶部切换所属机构，再查看代码模板详情。</span>
        </div>
      </AppleCard>
    );
  }

  if (loading) {
    return (
      <AppleCard>
        <div className="py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]">
          正在加载代码模板...
        </div>
      </AppleCard>
    );
  }

  if (examLocked) {
    return (
      <AppleCard data-testid="template-detail-exam-locked" className="mx-auto max-w-lg">
        <div className="flex flex-col items-start gap-4">
          <div className="flex items-center gap-2.5 text-[var(--apple-orange)]">
            <Lock className="h-5 w-5" strokeWidth={1.8} />
            <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
              考试模式进行中
            </h1>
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
    );
  }

  if (!template) {
    return (
      <AppleCard className="mx-auto max-w-lg space-y-4">
        <p role="alert" className="text-[14px] font-medium text-[var(--apple-ink)]">
          {error ?? "未找到该代码模板。"}
        </p>
        <Link
          href="/templates"
          className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13.5px] font-medium text-[var(--apple-ink)]"
        >
          <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
          <span>返回代码模板</span>
        </Link>
      </AppleCard>
    );
  }

  const badge = getTemplateBadgeLabel(template);
  const fencedLang = WORKSPACE_LANGUAGES[template.language]?.monacoLanguage ?? "";

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="template-detail-view"
    >
      <div className="flex items-center justify-between gap-3">
        <Link
          href="/templates"
          className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink-secondary)] shadow-[var(--apple-shadow-sm)] border border-[var(--apple-glass-border)] transition-colors hover:text-[var(--apple-ink)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
          <span>返回代码模板</span>
        </Link>
      </div>

      {actionMessage ? (
        <div
          role="status"
          data-testid="template-action-msg"
          className="rounded-2xl bg-[var(--apple-green-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-green)]"
        >
          {actionMessage}
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : null}

      <AppleCard variant="glass">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1 space-y-3">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1
                className="apple-display text-[24px] font-semibold text-[var(--apple-ink)]"
                data-testid="template-detail-title"
              >
                {template.title}
              </h1>
              <AppleBadge tone="neutral" className="font-mono">
                {formatTemplateLanguageLabel(template.language)}
              </AppleBadge>
              <AppleBadge
                tone={badgeToneForTemplate(badge.tone)}
                data-testid="template-detail-badge"
              >
                {badge.tone === "verified" ? (
                  <BadgeCheck className="h-3.5 w-3.5" strokeWidth={2} />
                ) : null}
                <span>{badge.label}</span>
              </AppleBadge>
              <AppleBadge tone="neutral" className="font-mono" data-testid="template-detail-rev">
                r{template.current_revision_no}
              </AppleBadge>
              {template.deleted_at ? <AppleBadge tone="red">已删除</AppleBadge> : null}
            </div>

            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-[var(--apple-ink-secondary)]">
              <span>
                作者：<strong className="text-[var(--apple-ink)]">{template.author.display_name}</strong>{" "}
                (@{template.author.username}
                {template.author.status === "disabled" ? " · 已停用" : ""})
              </span>
              {template.is_verified && template.verified_by_display_name ? (
                <span>· 认证教师：{template.verified_by_display_name}</span>
              ) : null}
            </div>

            {template.topic_tags.length > 0 || template.free_tags.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {template.topic_tags.map((tag) => (
                  <span
                    key={tag.id}
                    className="rounded-full bg-[var(--apple-blue-soft)] px-2.5 py-0.5 text-[12px] font-medium text-[var(--apple-blue)]"
                  >
                    {tag.name}
                  </span>
                ))}
                {template.free_tags.map((ft) => (
                  <span
                    key={ft}
                    className="rounded-full bg-[var(--apple-surface-secondary)] px-2.5 py-0.5 text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                  >
                    #{ft}
                  </span>
                ))}
              </div>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {!template.deleted_at ? (
              <>
                <AppleButton
                  variant={template.my_upvoted ? "primary" : "secondary"}
                  size="sm"
                  data-testid="template-detail-upvote-btn"
                  onClick={() => void handleToggleUpvote()}
                >
                  <ArrowUp className="h-3.5 w-3.5" strokeWidth={2.2} />
                  <span>赞同 ({template.upvote_count})</span>
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="template-copy-code-btn"
                  onClick={() => void handleCopyCode()}
                >
                  {copied ? (
                    <Check className="h-3.5 w-3.5 text-[var(--apple-green)]" strokeWidth={2} />
                  ) : (
                    <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
                  )}
                  <span>{copied ? "已复制" : "复制代码"}</span>
                </AppleButton>
                <Link
                  href={`/workspace?template=${template.id}`}
                  data-testid="template-open-workspace-link"
                  className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.24)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                >
                  <Code2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>导入在线编程</span>
                </Link>
              </>
            ) : null}

            {template.can_edit ? (
              <AppleButton
                variant="secondary"
                size="sm"
                data-testid="template-edit-btn"
                onClick={openEditModal}
              >
                <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>编辑</span>
              </AppleButton>
            ) : null}

            {template.can_verify ? (
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={actionBusy}
                data-testid="template-verify-btn"
                onClick={() => void handleToggleVerify()}
              >
                <BadgeCheck className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{template.is_verified ? "取消认证" : "教师认证"}</span>
              </AppleButton>
            ) : null}

            {template.can_demote ? (
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={actionBusy}
                data-testid="template-demote-btn"
                onClick={() => {
                  setDemoteReason("");
                  setDemoteError(null);
                  setDemoteOpen(true);
                }}
              >
                <ShieldAlert className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>降为私有</span>
              </AppleButton>
            ) : null}

            {template.can_delete ? (
              <AppleButton
                variant="danger"
                size="sm"
                disabled={actionBusy}
                data-testid="template-delete-btn"
                onClick={() => {
                  setDeleteReason("");
                  setDeleteOpen(true);
                }}
              >
                <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>删除</span>
              </AppleButton>
            ) : null}

            {template.can_restore ? (
              <AppleButton
                variant="primary"
                size="sm"
                disabled={actionBusy}
                data-testid="template-restore-btn"
                onClick={() => void handleRestoreTemplate()}
              >
                <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>恢复模板</span>
              </AppleButton>
            ) : null}
          </div>
        </div>
      </AppleCard>

      <div
        role="tablist"
        aria-label="模板详情视图切换"
        className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
      >
        {(
          [
            { id: "code", label: "代码与说明" },
            { id: "revisions", label: `版本历史 (${revisions.length})` },
          ] as const
        ).map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              data-testid={`template-tab-${tab.id}`}
              onClick={() => setActiveTab(tab.id)}
              className={`relative z-10 cursor-pointer rounded-full px-4 py-1.5 text-[13px] font-medium whitespace-nowrap transition-colors ${
                active
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {active ? (
                <motion.span
                  layoutId="template-detail-tab-pill"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              {tab.label}
            </button>
          );
        })}
      </div>

      {activeTab === "code" ? (
        <div className="space-y-4">
          <div
            data-testid="template-code-viewer"
            className="overflow-hidden rounded-[22px] border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-card)]"
          >
            <div className="flex items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-5 py-3">
              <span className="apple-tabular font-mono text-[12.5px] font-medium text-[var(--apple-ink)]">
                {formatTemplateLanguageLabel(template.language)} ·{" "}
                {formatByteSize(utf8ByteLength(template.code))}
              </span>
              <AppleBadge tone="neutral">只读快照</AppleBadge>
            </div>
            <div className="px-5 py-3">
              <MarkdownLatexRenderer
                content={`\`\`\`${fencedLang}\n${template.code}\n\`\`\``}
                allowExternalImages={false}
              />
            </div>
          </div>

          {template.notes ? (
            <AppleCard data-testid="template-notes-viewer">
              <h2 className="apple-heading mb-3 text-[16px] font-semibold text-[var(--apple-ink)]">
                模板说明
              </h2>
              <MarkdownLatexRenderer content={template.notes} allowExternalImages={false} />
            </AppleCard>
          ) : null}
        </div>
      ) : (
        <AppleCard data-testid="template-revisions-panel" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <History className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                版本历史与代码对比
              </h2>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-[13px] text-[var(--apple-ink-secondary)]">
                <span>基准</span>
                <select
                  className="h-8 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)]"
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

              <label className="inline-flex items-center gap-2 text-[13px] text-[var(--apple-ink-secondary)]">
                <span>对比</span>
                <select
                  className="h-8 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)]"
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

          <div className="space-y-2">
            {revisions.map((rev) => (
              <div
                key={rev.id}
                data-testid={`template-revision-row-${rev.revision_no}`}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-4 py-3"
              >
                <div className="min-w-0 space-y-0.5 text-[13px]">
                  <div className="flex flex-wrap items-center gap-2">
                    <AppleBadge tone="blue" className="font-mono">
                      r{rev.revision_no}
                    </AppleBadge>
                    <strong className="font-semibold text-[var(--apple-ink)]">{rev.title}</strong>
                  </div>
                  <div className="apple-tabular text-[12.5px] text-[var(--apple-ink-secondary)]">
                    {rev.change_note ?? "无版本备注"} · {rev.editor.display_name} ·{" "}
                    {new Date(rev.created_at).toLocaleString("zh-CN")}
                  </div>
                </div>
                {template.can_edit && rev.revision_no !== template.current_revision_no ? (
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    disabled={actionBusy}
                    data-testid={`template-rollback-r${rev.revision_no}`}
                    onClick={() => void handleRollback(rev.revision_no)}
                  >
                    <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>回滚至 r{rev.revision_no}</span>
                  </AppleButton>
                ) : null}
              </div>
            ))}
          </div>

          {baseRevObj && targetRevObj ? (
            <div
              data-testid="template-revision-diff"
              className="max-h-[420px] overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] font-mono text-[12px] leading-6"
            >
              {codeDiffLines.map((line, idx) => (
                <div
                  key={idx}
                  className={`grid grid-cols-[44px_44px_20px_minmax(0,1fr)] gap-1 px-3 whitespace-pre ${
                    line.kind === "added"
                      ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                      : line.kind === "removed"
                        ? "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
                        : "text-[var(--apple-ink)]"
                  }`}
                >
                  <span className="apple-tabular select-none text-right text-[var(--apple-ink-tertiary)]">
                    {line.oldLineNo ?? ""}
                  </span>
                  <span className="apple-tabular select-none text-right text-[var(--apple-ink-tertiary)]">
                    {line.newLineNo ?? ""}
                  </span>
                  <span className="select-none text-center font-semibold">
                    {line.kind === "added" ? "+" : line.kind === "removed" ? "-" : " "}
                  </span>
                  <span>{line.text}</span>
                </div>
              ))}
            </div>
          ) : null}
        </AppleCard>
      )}

      <AppleCard data-testid="template-comments-section" className="space-y-4">
        <div className="flex items-center gap-2">
          <MessageSquare className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
            模板评论 ({commentsData?.total_active_count ?? 0})
          </h2>
        </div>

        {commentError ? (
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
          >
            {commentError}
          </div>
        ) : null}

        {!template.deleted_at ? (
          <form onSubmit={(e) => void handleCommentSubmit(e)} className="space-y-3">
            {replyTo ? (
              <div className="flex items-center justify-between gap-2 rounded-xl bg-[var(--apple-blue-soft)] px-3.5 py-2 text-[13px] font-medium text-[var(--apple-blue)]">
                <span>正在回复 {replyTo.label}</span>
                <button
                  type="button"
                  onClick={() => setReplyTo(null)}
                  className="cursor-pointer rounded-full px-2 py-0.5 text-[12px] hover:bg-[var(--apple-surface)]/50"
                >
                  取消回复
                </button>
              </div>
            ) : null}

            <MarkdownLatexEditor
              id="template-comment-editor"
              label={replyTo ? `回复 ${replyTo.label}` : "发表模板评论"}
              value={commentText}
              onChange={setCommentText}
              rows={3}
              allowImageUpload={true}
              allowExternalImages={false}
              actingOrgId={targetOrgId}
              testIdPrefix="template-comment"
              placeholder="讨论边界情况、复杂度或改进建议..."
            />

            <div className="flex justify-end">
              <AppleButton
                type="submit"
                variant="primary"
                size="sm"
                disabled={postingComment || !commentText.trim()}
                data-testid="template-comment-submit-btn"
              >
                {postingComment ? "正在提交..." : replyTo ? "发表回复" : "发表评论"}
              </AppleButton>
            </div>
          </form>
        ) : null}

        <div className="space-y-3">
          {(commentsData?.items ?? []).length === 0 ? (
            <div
              data-ui-state="empty"
              className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
            >
              暂无模板评论
            </div>
          ) : (
            (commentsData?.items ?? []).map((cmt) => (
              <div
                key={cmt.id}
                data-testid={`template-comment-${cmt.id}`}
                className={`space-y-2.5 rounded-2xl border p-4 ${
                  cmt.is_deleted
                    ? "border-dashed border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 opacity-80"
                    : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px]">
                  <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                    <strong className="font-semibold text-[var(--apple-ink)]">
                      {cmt.author.display_name}
                    </strong>{" "}
                    (@{cmt.author.username}
                    {cmt.author.status === "disabled" ? " · 已停用" : ""}) ·{" "}
                    {new Date(cmt.created_at).toLocaleString("zh-CN")}
                  </span>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {!cmt.is_deleted ? (
                      <>
                        <AppleButton
                          variant={cmt.my_upvoted ? "primary" : "ghost"}
                          size="sm"
                          onClick={() => void handleCommentUpvote(cmt.id, cmt.my_upvoted)}
                        >
                          <ArrowUp className="h-3 w-3" strokeWidth={2.2} />
                          <span>{cmt.upvote_count}</span>
                        </AppleButton>
                        {!template.deleted_at ? (
                          <AppleButton
                            variant="ghost"
                            size="sm"
                            onClick={() =>
                              setReplyTo({ commentId: cmt.id, label: cmt.author.display_name })
                            }
                          >
                            回复
                          </AppleButton>
                        ) : null}
                      </>
                    ) : null}
                    {cmt.can_delete ? (
                      <AppleButton
                        variant="ghost"
                        size="sm"
                        onClick={() => void handleCommentDelete(cmt.id)}
                      >
                        删除
                      </AppleButton>
                    ) : null}
                    {cmt.can_restore ? (
                      <AppleButton
                        variant="primary"
                        size="sm"
                        onClick={() => void handleCommentRestore(cmt.id)}
                      >
                        恢复
                      </AppleButton>
                    ) : null}
                  </div>
                </div>

                {cmt.is_deleted ? (
                  <p className="text-[13.5px] italic text-[var(--apple-ink-secondary)]">
                    该评论已删除
                  </p>
                ) : (
                  <MarkdownLatexRenderer content={cmt.content} allowExternalImages={false} />
                )}

                {cmt.replies.length > 0 ? (
                  <div className="space-y-2 border-l-2 border-[var(--apple-glass-border)] pl-4">
                    {cmt.replies.map((reply) => (
                      <div
                        key={reply.id}
                        data-testid={`template-comment-reply-${reply.id}`}
                        className={`space-y-2 rounded-xl border p-3 ${
                          reply.is_deleted
                            ? "border-dashed border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/50 opacity-80"
                            : "border-[var(--apple-glass-border)] bg-[var(--apple-surface)]"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                          <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                            <strong className="font-semibold text-[var(--apple-ink)]">
                              {reply.author.display_name}
                            </strong>
                            {reply.reply_to_user ? ` → @${reply.reply_to_user.username}` : ""} ·{" "}
                            {new Date(reply.created_at).toLocaleString("zh-CN")}
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {!reply.is_deleted ? (
                              <>
                                <AppleButton
                                  variant={reply.my_upvoted ? "primary" : "ghost"}
                                  size="sm"
                                  onClick={() =>
                                    void handleCommentUpvote(reply.id, reply.my_upvoted)
                                  }
                                >
                                  <ArrowUp className="h-3 w-3" strokeWidth={2.2} />
                                  <span>{reply.upvote_count}</span>
                                </AppleButton>
                                {!template.deleted_at ? (
                                  <AppleButton
                                    variant="ghost"
                                    size="sm"
                                    onClick={() =>
                                      setReplyTo({
                                        commentId: reply.id,
                                        label: reply.author.display_name,
                                      })
                                    }
                                  >
                                    回复
                                  </AppleButton>
                                ) : null}
                              </>
                            ) : null}
                            {reply.can_delete ? (
                              <AppleButton
                                variant="ghost"
                                size="sm"
                                onClick={() => void handleCommentDelete(reply.id)}
                              >
                                删除
                              </AppleButton>
                            ) : null}
                            {reply.can_restore ? (
                              <AppleButton
                                variant="primary"
                                size="sm"
                                onClick={() => void handleCommentRestore(reply.id)}
                              >
                                恢复
                              </AppleButton>
                            ) : null}
                          </div>
                        </div>

                        {reply.is_deleted ? (
                          <p className="text-[13px] italic text-[var(--apple-ink-secondary)]">
                            该回复已删除
                          </p>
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
      </AppleCard>

      <AnimatePresence>
        {editOpen ? (
          <motion.div
            key="template-edit-modal"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="编辑代码模板"
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.form
              initial={{ opacity: 0, scale: 0.96, y: 12 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 12 }}
              transition={APPLE_SPRING_DEFAULT}
              onSubmit={(e) => void handleEditSubmit(e)}
              className="apple-glass-thick flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-[26px] border shadow-[var(--apple-shadow-float)]"
            >
              <div className="flex items-center justify-between border-b border-[var(--apple-glass-border)] px-6 py-4">
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  编辑代码模板
                </h2>
                <AppleButton
                  variant="ghost"
                  size="sm"
                  aria-label="关闭编辑弹窗"
                  onClick={() => setEditOpen(false)}
                >
                  <X className="h-4 w-4" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>

              <div className="flex-1 space-y-4 overflow-y-auto px-6 py-5">
                {editError ? (
                  <div
                    role="alert"
                    data-testid="template-edit-error"
                    className="space-y-2 rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
                  >
                    <div>{editError}</div>
                    {editConflict ? (
                      <div>
                        <AppleButton
                          variant="primary"
                          size="sm"
                          data-testid="template-edit-conflict-reload-btn"
                          onClick={() => void handleReloadAfterConflict()}
                        >
                          重新加载最新版本
                        </AppleButton>
                      </div>
                    ) : null}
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
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                    />
                  </label>

                  <label className="block space-y-1.5 sm:col-span-3">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      语言
                    </span>
                    <select
                      className={INPUT_CLASS}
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

                  <label className="block space-y-1.5 sm:col-span-3">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      可见范围
                    </span>
                    <select
                      className={INPUT_CLASS}
                      value={editVisibility}
                      onChange={(e) => setEditVisibility(e.target.value as TemplateVisibility)}
                    >
                      <option value="org_shared">机构共享</option>
                      <option value="private">私有</option>
                    </select>
                  </label>
                </div>

                <div className="space-y-2">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    算法标签（1–{TEMPLATE_MAX_TOPIC_TAGS} 个）
                  </span>
                  <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3">
                    {selectableTags.map((tag) => {
                      const selected = editTagIds.includes(tag.id);
                      return (
                        <button
                          key={tag.id}
                          type="button"
                          onClick={() =>
                            setEditTagIds((prev) =>
                              prev.includes(tag.id)
                                ? prev.filter((id) => id !== tag.id)
                                : prev.length < TEMPLATE_MAX_TOPIC_TAGS
                                  ? [...prev, tag.id]
                                  : prev,
                            )
                          }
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
                    value={editFreeTags}
                    onChange={(e) => setEditFreeTags(e.target.value)}
                  />
                </label>

                <label className="block space-y-1.5">
                  <span className="apple-tabular text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    模板源码（{formatByteSize(utf8ByteLength(editCode))} /{" "}
                    {formatByteSize(TEMPLATE_MAX_CODE_BYTES)}）
                  </span>
                  <textarea
                    className="w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5 font-mono text-[13px] leading-relaxed text-[var(--apple-ink)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none"
                    rows={10}
                    required
                    data-testid="template-edit-code-textarea"
                    value={editCode}
                    onChange={(e) => setEditCode(e.target.value)}
                  />
                </label>

                <MarkdownLatexEditor
                  id="template-edit-notes"
                  label="模板说明（支持数学公式与站内图片）"
                  value={editNotes}
                  onChange={setEditNotes}
                  rows={5}
                  allowImageUpload={true}
                  allowExternalImages={false}
                  actingOrgId={targetOrgId}
                />

                <label className="block space-y-1.5">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    版本变更备注
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    value={editChangeNote}
                    placeholder="简述本次修订内容"
                    onChange={(e) => setEditChangeNote(e.target.value)}
                  />
                </label>
              </div>

              <div className="flex items-center justify-end gap-2 border-t border-[var(--apple-glass-border)] px-6 py-4">
                <AppleButton variant="secondary" size="md" onClick={() => setEditOpen(false)}>
                  取消
                </AppleButton>
                <AppleButton type="submit" variant="primary" size="md" disabled={actionBusy}>
                  {actionBusy ? "正在保存..." : "保存新版本"}
                </AppleButton>
              </div>
            </motion.form>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence>
        {demoteOpen ? (
          <motion.div
            key="template-demote-modal"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="降为私有模板"
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.form
              initial={{ opacity: 0, scale: 0.96, y: 12 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 12 }}
              transition={APPLE_SPRING_DEFAULT}
              onSubmit={(e) => void handleDemoteSubmit(e)}
              className="apple-glass-thick w-full max-w-md space-y-4 rounded-[26px] border p-6 shadow-[var(--apple-shadow-float)]"
            >
              <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                降为私有模板
              </h2>
              {demoteError ? (
                <div
                  role="alert"
                  className="rounded-xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {demoteError}
                </div>
              ) : null}
              <label className="block space-y-1.5">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  降级原因（必填）
                </span>
                <textarea
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3 text-[13.5px] text-[var(--apple-ink)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none"
                  rows={3}
                  required
                  data-testid="template-demote-reason-input"
                  value={demoteReason}
                  placeholder="填写降为私有的原因..."
                  onChange={(e) => setDemoteReason(e.target.value)}
                />
              </label>
              <div className="flex justify-end gap-2">
                <AppleButton variant="secondary" size="sm" onClick={() => setDemoteOpen(false)}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="danger"
                  size="sm"
                  disabled={actionBusy}
                  data-testid="template-demote-confirm-btn"
                >
                  确认降为私有
                </AppleButton>
              </div>
            </motion.form>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence>
        {deleteOpen ? (
          <motion.div
            key="template-delete-modal"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="删除代码模板"
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 12 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 12 }}
              transition={APPLE_SPRING_DEFAULT}
              className="apple-glass-thick w-full max-w-md space-y-4 rounded-[26px] border p-6 shadow-[var(--apple-shadow-float)]"
            >
              <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                删除代码模板
              </h2>
              <label className="block space-y-1.5">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  删除原因（可选）
                </span>
                <input
                  type="text"
                  className={INPUT_CLASS}
                  value={deleteReason}
                  placeholder="填写删除备注"
                  onChange={(e) => setDeleteReason(e.target.value)}
                />
              </label>
              <div className="flex justify-end gap-2">
                <AppleButton variant="secondary" size="sm" onClick={() => setDeleteOpen(false)}>
                  取消
                </AppleButton>
                <AppleButton
                  variant="danger"
                  size="sm"
                  disabled={actionBusy}
                  data-testid="template-delete-confirm-btn"
                  onClick={() => void handleDeleteConfirm()}
                >
                  确认删除
                </AppleButton>
              </div>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
