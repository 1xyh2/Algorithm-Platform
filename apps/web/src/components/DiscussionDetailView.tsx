"use client";

import { motion } from "motion/react";
import {
  ArrowLeft,
  ArrowUp,
  BookOpen,
  Building2,
  CheckCircle2,
  Lock,
  MessageSquare,
  Pencil,
  Pin,
  Reply,
  RotateCcw,
  Trash2,
  Unlock,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  createDiscussionReply,
  fetchDiscussionClasses,
  fetchDiscussionDetail,
  fetchDiscussionReplies,
  lockDiscussion,
  pinDiscussion,
  restoreDiscussion,
  restoreDiscussionReply,
  setDiscussionAcceptedReply,
  softDeleteDiscussion,
  softDeleteDiscussionReply,
  toggleDiscussionReplyUpvote,
  toggleDiscussionUpvote,
  updateDiscussion,
  updateDiscussionReply,
} from "@/lib/discussion-api";
import {
  DISCUSSION_CATEGORY_META,
  PROBLEM_DISCUSSION_LOCKED_CODE,
  PROBLEM_DISCUSSION_LOCKED_MESSAGE,
  buildDiscussionPatchPayload,
  getAllowedCategoriesForRole,
  validateDiscussionReplyInput,
  validateDiscussionThreadInput,
  type DiscussionCategory,
  type DiscussionClassSummary,
  type DiscussionEditSnapshot,
  type DiscussionReplyChild,
  type DiscussionReplyItem,
  type DiscussionReplyListResponse,
  type DiscussionThreadDetail,
} from "@/lib/discussion-domain";
import { hasRoleAtLeast } from "@/lib/types";
import { useDiscussionRefresh } from "@/lib/use-discussion-refresh";

interface DiscussionDetailViewProps {
  threadId: number;
}

interface ReplyTarget {
  replyId: number;
  username: string;
}

interface EditingReplyState {
  replyId: number;
  content: string;
  updatedAt: string;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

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
    if (err.code === PROBLEM_DISCUSSION_LOCKED_CODE) {
      return PROBLEM_DISCUSSION_LOCKED_MESSAGE;
    }
    if (err.code === "THREAD_LOCKED") {
      return "该讨论已锁定，暂不允许回复";
    }
    if (err.code === "UGC_RAW_HTML_FORBIDDEN") {
      return "内容不支持原始网页标签，请使用标准排版语法";
    }
    if (err.code === "DISCUSSION_NOT_FOUND" || err.status === 404) {
      return "未找到该讨论主题";
    }
    if (err.status === 409) {
      return "内容已被其他人更新，请刷新页面后再试";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function DiscussionDetailView({ threadId }: DiscussionDetailViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const isTeacherOrAbove = hasRoleAtLeast(user.role, "teacher");
  const isAdmin = hasRoleAtLeast(user.role, "org_admin");
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const needsActingOrg = isSuperAdmin && actingOrgId === null;

  const [thread, setThread] = useState<DiscussionThreadDetail | null>(null);
  const [repliesData, setRepliesData] = useState<DiscussionReplyListResponse | null>(null);
  const [classes, setClasses] = useState<DiscussionClassSummary[]>([]);
  const [includeDeletedReplies, setIncludeDeletedReplies] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [contestLockedMsg, setContestLockedMsg] = useState<string | null>(null);
  const [examLocked, setExamLocked] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  const [editingThread, setEditingThread] = useState(false);
  const [editSnapshot, setEditSnapshot] = useState<DiscussionEditSnapshot | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editContent, setEditContent] = useState("");
  const [editCategory, setEditCategory] = useState<DiscussionCategory>("qa");
  const [editClassId, setEditClassId] = useState<string>("");
  const [editError, setEditError] = useState<string | null>(null);

  const [replyDraft, setReplyDraft] = useState("");
  const [replyTo, setReplyTo] = useState<ReplyTarget | null>(null);
  const [postingReply, setPostingReply] = useState(false);
  const [replyError, setReplyError] = useState<string | null>(null);

  const [editingReply, setEditingReply] = useState<EditingReplyState | null>(null);
  const [savingReplyEdit, setSavingReplyEdit] = useState(false);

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
      .catch(() => {});
    return () => controller.abort();
  }, [isSuperAdmin, loadingOrgs, needsActingOrg, switchingOrg, targetOrgId]);

  const hideRestrictedThread = useCallback((err: unknown) => {
    if (
      !(err instanceof ApiClientError) ||
      !["EXAM_MODE_ACTIVE", PROBLEM_DISCUSSION_LOCKED_CODE, "DISCUSSION_NOT_FOUND", "ORG_INACTIVE"].includes(
        err.code,
      )
    ) {
      return false;
    }
    controllerRef.current?.abort();
    ++reqSeqRef.current;
    setThread(null);
    setRepliesData(null);
    setEditingThread(false);
    setEditSnapshot(null);
    setEditingReply(null);
    setReplyTo(null);
    setLoading(false);
    setError(localizeDiscussionError(err, "当前讨论暂不可访问"));
    setExamLocked(err.code === "EXAM_MODE_ACTIVE");
    setContestLockedMsg(
      err.code === PROBLEM_DISCUSSION_LOCKED_CODE ? PROBLEM_DISCUSSION_LOCKED_MESSAGE : null,
    );
    return true;
  }, []);

  const loadThreadAndReplies = useCallback(
    async (background = false) => {
      if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
        return;
      }
      if (needsActingOrg) {
        setThread(null);
        setRepliesData(null);
        setLoading(false);
        setError(null);
        setContestLockedMsg(null);
        setExamLocked(false);
        return;
      }

      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = ++reqSeqRef.current;

      if (!background) setLoading(true);
      try {
        const [detail, replies] = await Promise.all([
          fetchDiscussionDetail(threadId, targetOrgId, controller.signal),
          fetchDiscussionReplies(
            threadId,
            { include_deleted: isAdmin ? includeDeletedReplies : false },
            targetOrgId,
            controller.signal,
          ),
        ]);
        if (seq !== reqSeqRef.current || controller.signal.aborted) {
          return;
        }
        setExamLocked(false);
        setContestLockedMsg(null);
        setError(null);
        setThread(detail);
        setRepliesData(replies);
      } catch (err: unknown) {
        if (seq !== reqSeqRef.current || controller.signal.aborted || isAbortError(err)) {
          return;
        }
        if (!hideRestrictedThread(err)) {
          setThread(null);
          setRepliesData(null);
          setContestLockedMsg(null);
          setExamLocked(false);
          setError(localizeDiscussionError(err, "未找到该讨论主题"));
        }
      } finally {
        if (seq === reqSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [
      hideRestrictedThread,
      includeDeletedReplies,
      isAdmin,
      isSuperAdmin,
      loadingOrgs,
      needsActingOrg,
      switchingOrg,
      targetOrgId,
      threadId,
    ],
  );

  useEffect(() => {
    void loadThreadAndReplies();
    return () => controllerRef.current?.abort();
  }, [loadThreadAndReplies]);

  useDiscussionRefresh(loadThreadAndReplies, !needsActingOrg);

  const openThreadEdit = () => {
    if (!thread) {
      return;
    }
    setEditSnapshot({
      scope_type: thread.scope_type,
      title: thread.title,
      content: thread.content,
      category: thread.category,
      class_id: thread.class_id,
      updated_at: thread.updated_at,
    });
    setEditTitle(thread.title);
    setEditContent(thread.content);
    setEditCategory(thread.category);
    setEditClassId(thread.class_id !== null ? String(thread.class_id) : "");
    setEditError(null);
    setEditingThread(true);
  };

  const handleThreadEditSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!thread || !editSnapshot) {
      return;
    }
    setEditError(null);
    const check = validateDiscussionThreadInput({
      scopeType: thread.scope_type,
      problemId: thread.problem_id,
      problemCode: thread.problem?.problem_code,
      category: editCategory,
      title: editTitle,
      content: editContent,
      isTeacherOrAbove,
    });
    if (check.error) {
      setEditError(check.error);
      return;
    }

    const patch = buildDiscussionPatchPayload(editSnapshot, {
      title: check.title,
      content: check.content,
      category: editCategory,
      class_id: editClassId ? Number(editClassId) : null,
    });

    setActionBusy(true);
    try {
      const updated = await updateDiscussion(thread.id, patch, targetOrgId);
      setThread((current) => (current?.id === updated.id ? updated : current));
      setEditingThread(false);
      setActionNotice("讨论内容已更新。");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setEditError(localizeDiscussionError(err, "保存修改失败"));
    } finally {
      setActionBusy(false);
    }
  };

  const handleToggleThreadUpvote = async () => {
    if (!thread) {
      return;
    }
    try {
      const res = await toggleDiscussionUpvote(thread.id, !thread.my_upvoted, targetOrgId);
      setThread((prev) =>
        prev ? { ...prev, my_upvoted: res.upvoted, upvote_count: res.upvote_count } : prev,
      );
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(localizeDiscussionError(err, "更新赞同状态失败"));
    }
  };

  const handleTogglePin = async () => {
    if (!thread) {
      return;
    }
    setActionBusy(true);
    setError(null);
    try {
      const updated = await pinDiscussion(thread.id, !thread.is_pinned, null, targetOrgId);
      setThread((current) => (current?.id === updated.id ? updated : current));
      setActionNotice(updated.is_pinned ? "已置顶该讨论。" : "已取消置顶。");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(localizeDiscussionError(err, "更新置顶状态失败"));
    } finally {
      setActionBusy(false);
    }
  };

  const handleToggleLock = async () => {
    if (!thread) {
      return;
    }
    setActionBusy(true);
    setError(null);
    try {
      const updated = await lockDiscussion(thread.id, !thread.is_locked, null, targetOrgId);
      setThread((current) => (current?.id === updated.id ? updated : current));
      setActionNotice(updated.is_locked ? "已锁定该讨论（只读）。" : "已解锁该讨论。");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(localizeDiscussionError(err, "更新锁定状态失败"));
    } finally {
      setActionBusy(false);
    }
  };

  const handleDeleteThread = async () => {
    if (!thread) {
      return;
    }
    const reason = window.prompt("请输入删除该讨论的原因（可选）：", "");
    if (reason === null) return;
    setActionBusy(true);
    setError(null);
    try {
      await softDeleteDiscussion(thread.id, reason, targetOrgId);
      setActionNotice("该讨论已删除。");
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(localizeDiscussionError(err, "删除讨论失败"));
    } finally {
      setActionBusy(false);
    }
  };

  const handleRestoreThread = async () => {
    if (!thread) {
      return;
    }
    setActionBusy(true);
    setError(null);
    try {
      const restored = await restoreDiscussion(thread.id, null, targetOrgId);
      setThread(restored);
      setActionNotice("讨论已恢复。");
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(localizeDiscussionError(err, "恢复讨论失败"));
    } finally {
      setActionBusy(false);
    }
  };

  const handleReplySubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!thread) {
      return;
    }
    setReplyError(null);
    const check = validateDiscussionReplyInput(replyDraft);
    if (check.error) {
      setReplyError(check.error);
      return;
    }

    setPostingReply(true);
    try {
      await createDiscussionReply(
        thread.id,
        {
          content: check.content,
          parent_reply_id: replyTo?.replyId ?? null,
        },
        targetOrgId,
      );
      setReplyDraft("");
      setReplyTo(null);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "发表回复失败"));
    } finally {
      setPostingReply(false);
    }
  };

  const handleSaveReplyEdit = async (event: FormEvent) => {
    event.preventDefault();
    if (!thread || !editingReply) {
      return;
    }
    setReplyError(null);
    const check = validateDiscussionReplyInput(editingReply.content);
    if (check.error) {
      setReplyError(check.error);
      return;
    }

    setSavingReplyEdit(true);
    try {
      await updateDiscussionReply(
        thread.id,
        editingReply.replyId,
        {
          content: check.content,
          expected_updated_at: editingReply.updatedAt,
        },
        targetOrgId,
      );
      setEditingReply(null);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "保存回复失败"));
    } finally {
      setSavingReplyEdit(false);
    }
  };

  const handleDeleteReply = async (replyId: number) => {
    if (!thread) {
      return;
    }
    const reason = window.prompt("请输入删除该回复的原因（可选）：", "");
    if (reason === null) return;
    try {
      await softDeleteDiscussionReply(thread.id, replyId, reason, targetOrgId);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "删除回复失败"));
    }
  };

  const handleRestoreReply = async (replyId: number) => {
    if (!thread) {
      return;
    }
    try {
      await restoreDiscussionReply(thread.id, replyId, null, targetOrgId);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "恢复回复失败"));
    }
  };

  const handleReplyUpvote = async (replyId: number, currentlyUpvoted: boolean) => {
    if (!thread) {
      return;
    }
    try {
      await toggleDiscussionReplyUpvote(thread.id, replyId, !currentlyUpvoted, targetOrgId);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "更新回复赞同失败"));
    }
  };

  const handleToggleAcceptedAnswer = async (replyId: number, currentlyAccepted: boolean) => {
    if (!thread) {
      return;
    }
    try {
      const updated = await setDiscussionAcceptedReply(
        thread.id,
        replyId,
        !currentlyAccepted,
        null,
        targetOrgId,
      );
      setThread((current) => (current?.id === updated.id ? updated : current));
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(localizeDiscussionError(err, "更新采纳状态失败"));
    }
  };

  if (needsActingOrg) {
    return (
      <div data-testid="discussion-detail-view">
        <AppleCard>
          <div
            data-ui-state="empty"
            className="flex items-center gap-3 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <Building2 className="h-5 w-5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>请先在顶部切换所属机构，再查看讨论详情。</span>
          </div>
        </AppleCard>
      </div>
    );
  }

  if (loading) {
    return (
      <div data-testid="discussion-detail-view">
        <AppleCard>
          <div className="py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]">
            正在加载讨论详情...
          </div>
        </AppleCard>
      </div>
    );
  }

  if (examLocked) {
    return (
      <div data-testid="discussion-detail-view">
        <AppleCard data-testid="discussion-exam-locked" className="mx-auto max-w-lg space-y-4">
          <div className="flex items-center gap-2.5 text-[var(--apple-orange)]">
            <Lock className="h-5 w-5" strokeWidth={1.8} />
            <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
              考试模式进行中
            </h1>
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
        </AppleCard>
      </div>
    );
  }

  if (contestLockedMsg) {
    return (
      <div data-testid="discussion-detail-view">
        <AppleCard data-testid="discussion-contest-locked-card" className="mx-auto max-w-xl space-y-4">
          <div
            role="status"
            className="space-y-1.5 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3.5 text-[var(--apple-orange)]"
          >
            <div className="flex items-center gap-2 text-[14.5px] font-semibold">
              <Lock className="h-4 w-4 shrink-0" strokeWidth={2} />
              <span>{contestLockedMsg}</span>
            </div>
            <div className="text-[13px]">本机构比赛结束后将自动恢复访问。</div>
          </div>
          <div>
            <Link
              href="/discussions"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13.5px] font-medium text-[var(--apple-ink)]"
            >
              <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
              <span>返回讨论区</span>
            </Link>
          </div>
        </AppleCard>
      </div>
    );
  }

  if (!thread) {
    return (
      <div data-testid="discussion-detail-view">
        <AppleCard className="mx-auto max-w-lg space-y-4">
          <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
            讨论不可访问
          </h1>
          <p role="alert" className="text-[14px] text-[var(--apple-ink-secondary)]">
            {error ?? "未找到该讨论主题。"}
          </p>
          <Link
            href="/discussions"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[13.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
            <span>返回讨论区</span>
          </Link>
        </AppleCard>
      </div>
    );
  }

  const catMeta = DISCUSSION_CATEGORY_META[thread.category];
  const allowedCategories = getAllowedCategoriesForRole(isTeacherOrAbove);

  const renderReplyControls = (item: DiscussionReplyItem | DiscussionReplyChild) => (
    <div className="flex flex-wrap items-center gap-1.5">
      {!item.is_deleted ? (
        <AppleButton
          variant={item.my_upvoted ? "primary" : "ghost"}
          size="sm"
          data-testid={`reply-upvote-${item.id}`}
          onClick={() => void handleReplyUpvote(item.id, item.my_upvoted)}
        >
          <ArrowUp className="h-3 w-3" strokeWidth={2.2} />
          <span>{item.upvote_count}</span>
        </AppleButton>
      ) : null}
      {!item.is_deleted && thread.can_reply ? (
        <AppleButton
          variant="ghost"
          size="sm"
          data-testid={`reply-to-btn-${item.id}`}
          onClick={() => setReplyTo({ replyId: item.id, username: item.author.username })}
        >
          <Reply className="h-3.5 w-3.5" strokeWidth={1.8} />
          <span>回复</span>
        </AppleButton>
      ) : null}
      {item.can_accept ? (
        <AppleButton
          variant={item.is_accepted ? "primary" : "secondary"}
          size="sm"
          data-testid={`reply-accept-btn-${item.id}`}
          onClick={() => void handleToggleAcceptedAnswer(item.id, item.is_accepted)}
        >
          <CheckCircle2 className="h-3.5 w-3.5" strokeWidth={1.8} />
          <span>{item.is_accepted ? "已采纳" : "采纳回复"}</span>
        </AppleButton>
      ) : null}
      {item.can_edit ? (
        <AppleButton
          variant="ghost"
          size="sm"
          data-testid={`reply-edit-btn-${item.id}`}
          onClick={() =>
            setEditingReply({
              replyId: item.id,
              content: item.content,
              updatedAt: item.updated_at,
            })
          }
        >
          编辑
        </AppleButton>
      ) : null}
      {item.can_delete ? (
        <AppleButton
          variant="ghost"
          size="sm"
          data-testid={`reply-delete-btn-${item.id}`}
          onClick={() => void handleDeleteReply(item.id)}
        >
          删除
        </AppleButton>
      ) : null}
      {item.can_restore ? (
        <AppleButton
          variant="primary"
          size="sm"
          data-testid={`reply-restore-btn-${item.id}`}
          onClick={() => void handleRestoreReply(item.id)}
        >
          恢复
        </AppleButton>
      ) : null}
    </div>
  );

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="mx-auto w-full max-w-[960px] space-y-5 [overflow-wrap:anywhere]"
      data-testid="discussion-detail-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/discussions"
            className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink-secondary)] shadow-[var(--apple-shadow-sm)] transition-colors hover:text-[var(--apple-ink)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>返回讨论区</span>
          </Link>
          {thread.problem ? (
            <Link
              href={`/problems/${thread.problem.problem_code}`}
              className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 font-mono text-[13px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:text-[var(--apple-blue)]"
            >
              <BookOpen className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
              <span>题目 {thread.problem.problem_code}</span>
            </Link>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!thread.deleted_at ? (
            <AppleButton
              variant={thread.my_upvoted ? "primary" : "secondary"}
              size="sm"
              data-testid="detail-upvote-btn"
              onClick={() => void handleToggleThreadUpvote()}
            >
              <ArrowUp className="h-3.5 w-3.5" strokeWidth={2.2} />
              <span>赞同 ({thread.upvote_count})</span>
            </AppleButton>
          ) : null}
          {thread.can_pin ? (
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={actionBusy}
              data-testid="detail-pin-btn"
              onClick={() => void handleTogglePin()}
            >
              <Pin className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{thread.is_pinned ? "取消置顶" : "置顶"}</span>
            </AppleButton>
          ) : null}
          {thread.can_lock ? (
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={actionBusy}
              data-testid="detail-lock-btn"
              onClick={() => void handleToggleLock()}
            >
              {thread.is_locked ? (
                <Unlock className="h-3.5 w-3.5" strokeWidth={1.8} />
              ) : (
                <Lock className="h-3.5 w-3.5" strokeWidth={1.8} />
              )}
              <span>{thread.is_locked ? "解锁" : "锁定"}</span>
            </AppleButton>
          ) : null}
          {thread.can_edit ? (
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={actionBusy}
              data-testid="detail-edit-btn"
              onClick={openThreadEdit}
            >
              <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>编辑</span>
            </AppleButton>
          ) : null}
          {thread.can_delete ? (
            <AppleButton
              variant="danger"
              size="sm"
              disabled={actionBusy}
              data-testid="detail-delete-btn"
              onClick={() => void handleDeleteThread()}
            >
              <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>删除</span>
            </AppleButton>
          ) : null}
          {thread.can_restore ? (
            <AppleButton
              variant="primary"
              size="sm"
              disabled={actionBusy}
              data-testid="detail-restore-btn"
              onClick={() => void handleRestoreThread()}
            >
              <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>恢复讨论</span>
            </AppleButton>
          ) : null}
        </div>
      </div>

      {thread.locked_by_active_contest ? (
        <div
          role="status"
          data-testid="detail-contest-lock-banner"
          className="space-y-1 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3 text-[var(--apple-orange)]"
        >
          <div className="flex items-center gap-2 text-[14px] font-semibold">
            <Lock className="h-4 w-4 shrink-0" strokeWidth={2} />
            <span>{thread.lock_message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</span>
          </div>
          <div className="text-[13px]">
            比赛进行期间本机构学生暂不可查看或回复，教师与管理员可正常管理。
          </div>
        </div>
      ) : null}

      {thread.deleted_at ? (
        <div
          role="status"
          data-testid="detail-deleted-banner"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
        >
          该讨论已于 {new Date(thread.deleted_at).toLocaleString("zh-CN")} 软删除，管理员可随时恢复。
        </div>
      ) : null}

      {actionNotice ? (
        <div
          role="status"
          data-testid="detail-notice"
          className="rounded-2xl bg-[var(--apple-green-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-green)]"
        >
          {actionNotice}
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

      <AppleCard className="space-y-4">
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {thread.is_pinned ? (
              <AppleBadge tone="orange">
                <Pin className="h-3 w-3" strokeWidth={2} />
                <span>置顶</span>
              </AppleBadge>
            ) : null}
            <AppleBadge tone={categoryBadgeTone(catMeta.tone)}>{catMeta.label}</AppleBadge>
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
          </div>

          <h1
            className="apple-display text-[24px] font-semibold text-[var(--apple-ink)]"
            data-testid="detail-title"
          >
            {thread.title}
          </h1>

          <div className="apple-tabular text-[13px] text-[var(--apple-ink-secondary)]">
            <strong className="font-medium text-[var(--apple-ink)]">
              {thread.author.display_name}
            </strong>{" "}
            (@{thread.author.username}) · 发布于 {new Date(thread.created_at).toLocaleString("zh-CN")}
            {thread.updated_at !== thread.created_at ? (
              <span> · 更新于 {new Date(thread.updated_at).toLocaleString("zh-CN")}</span>
            ) : null}
          </div>
        </div>

        <div className="border-t border-[var(--apple-glass-border)] pt-4">
          {editingThread ? (
            <form onSubmit={handleThreadEditSubmit} className="space-y-4">
              {editError ? (
                <div
                  role="alert"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
                >
                  {editError}
                </div>
              ) : null}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
                <label className="block space-y-1.5 sm:col-span-6">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    标题
                  </span>
                  <input
                    type="text"
                    className={INPUT_CLASS}
                    maxLength={200}
                    data-testid="edit-disc-title"
                    value={editTitle}
                    onChange={(event) => setEditTitle(event.target.value)}
                  />
                </label>

                <label className="block space-y-1.5 sm:col-span-3">
                  <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    分类
                  </span>
                  <select
                    className={INPUT_CLASS}
                    data-testid="edit-disc-category"
                    value={editCategory}
                    onChange={(event) => setEditCategory(event.target.value as DiscussionCategory)}
                  >
                    {allowedCategories.map((cat) => (
                      <option key={cat} value={cat}>
                        {DISCUSSION_CATEGORY_META[cat].label}
                      </option>
                    ))}
                  </select>
                </label>

                {thread.scope_type === "org_forum" ? (
                  <label className="block space-y-1.5 sm:col-span-3">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      班级范围
                    </span>
                    <select
                      className={INPUT_CLASS}
                      value={editClassId}
                      onChange={(event) => setEditClassId(event.target.value)}
                    >
                      <option value="">全机构可见</option>
                      {classes.map((cls) => (
                        <option key={cls.id} value={String(cls.id)}>
                          {cls.name}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : null}
              </div>

              <MarkdownLatexEditor
                id="edit-discussion-content"
                label="正文内容"
                value={editContent}
                onChange={setEditContent}
                rows={8}
                allowImageUpload
                allowExternalImages={false}
                actingOrgId={targetOrgId}
                testIdPrefix="edit-disc-editor"
              />

              <div className="flex justify-end gap-2">
                <AppleButton variant="secondary" size="sm" onClick={() => setEditingThread(false)}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="sm"
                  disabled={actionBusy}
                  data-testid="edit-disc-save-btn"
                >
                  {actionBusy ? "正在保存..." : "保存修改"}
                </AppleButton>
              </div>
            </form>
          ) : (
            <div data-testid="detail-content">
              <MarkdownLatexRenderer content={thread.content} allowExternalImages={false} />
            </div>
          )}
        </div>
      </AppleCard>

      <AppleCard data-testid="discussion-replies-section" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <MessageSquare className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
              全部回复 ({repliesData?.total_active_count ?? thread.reply_count})
            </h2>
          </div>

          {isAdmin ? (
            <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
              <input
                type="checkbox"
                className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                checked={includeDeletedReplies}
                data-testid="replies-include-deleted-toggle"
                onChange={(event) => setIncludeDeletedReplies(event.target.checked)}
              />
              <span>显示已删除回复</span>
            </label>
          ) : null}
        </div>

        {replyError ? (
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
          >
            {replyError}
          </div>
        ) : null}

        {!repliesData || repliesData.items.length === 0 ? (
          <div
            data-ui-state="empty"
            data-testid="replies-empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
          >
            暂无回复
          </div>
        ) : (
          <div className="divide-y divide-[var(--apple-glass-border)]" data-testid="replies-list">
            {repliesData.items.map((root) => (
              <div
                key={root.id}
                data-testid={`reply-card-${root.id}`}
                className={`space-y-3 py-4 ${
                  root.is_deleted
                    ? "text-[var(--apple-ink-secondary)]"
                    : root.is_accepted
                      ? "rounded-xl bg-[var(--apple-green-soft)]/50 px-4"
                      : ""
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
                    <strong className="font-semibold text-[var(--apple-ink)]">
                      {root.author.display_name}
                    </strong>
                    <span className="text-[var(--apple-ink-secondary)]">
                      @{root.author.username}
                    </span>
                    <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                      {new Date(root.created_at).toLocaleString("zh-CN")}
                    </span>
                    {root.is_accepted ? (
                      <AppleBadge tone="green" data-testid={`reply-accepted-badge-${root.id}`}>
                        <CheckCircle2 className="h-3 w-3" strokeWidth={2} />
                        <span>已采纳回复</span>
                      </AppleBadge>
                    ) : null}
                    {root.is_deleted ? <AppleBadge tone="red">已删除</AppleBadge> : null}
                  </div>
                  {renderReplyControls(root)}
                </div>

                {editingReply && editingReply.replyId === root.id ? (
                  <form onSubmit={handleSaveReplyEdit} className="space-y-3">
                    <MarkdownLatexEditor
                      id={`edit-reply-${root.id}`}
                      label="编辑回复"
                      value={editingReply.content}
                      onChange={(next) =>
                        setEditingReply((prev) => (prev ? { ...prev, content: next } : prev))
                      }
                      rows={5}
                      allowImageUpload
                      allowExternalImages={false}
                      actingOrgId={targetOrgId}
                    />
                    <div className="flex justify-end gap-2">
                      <AppleButton
                        variant="secondary"
                        size="sm"
                        onClick={() => setEditingReply(null)}
                      >
                        取消
                      </AppleButton>
                      <AppleButton
                        type="submit"
                        variant="primary"
                        size="sm"
                        disabled={savingReplyEdit}
                      >
                        {savingReplyEdit ? "正在保存..." : "保存回复"}
                      </AppleButton>
                    </div>
                  </form>
                ) : root.is_deleted ? (
                  <p className="text-[13.5px] italic text-[var(--apple-ink-secondary)]">
                    该回复已删除
                  </p>
                ) : (
                  <MarkdownLatexRenderer content={root.content} allowExternalImages={false} />
                )}

                {root.replies.length > 0 ? (
                  <div
                    className="space-y-2.5 border-l-2 border-[var(--apple-glass-border)] pl-4"
                    data-testid={`reply-children-${root.id}`}
                  >
                    {root.replies.map((child) => (
                      <div
                        key={child.id}
                        data-testid={`reply-card-${child.id}`}
                        className={`space-y-2 rounded-xl border p-3.5 ${
                          child.is_deleted
                            ? "border-dashed border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/50 opacity-80"
                            : child.is_accepted
                              ? "border-[var(--apple-green)]/40 bg-[var(--apple-green-soft)]/35"
                              : "border-[var(--apple-glass-border)] bg-[var(--apple-surface)]"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                            <strong className="font-semibold text-[var(--apple-ink)]">
                              {child.author.display_name}
                            </strong>
                            <span className="text-[var(--apple-ink-secondary)]">
                              @{child.author.username}
                            </span>
                            {child.reply_to_user ? (
                              <AppleBadge tone="blue">→ @{child.reply_to_user.username}</AppleBadge>
                            ) : null}
                            <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                              {new Date(child.created_at).toLocaleString("zh-CN")}
                            </span>
                            {child.is_accepted ? (
                              <AppleBadge tone="green">已采纳回复</AppleBadge>
                            ) : null}
                            {child.is_deleted ? <AppleBadge tone="red">已删除</AppleBadge> : null}
                          </div>
                          {renderReplyControls(child)}
                        </div>

                        {editingReply && editingReply.replyId === child.id ? (
                          <form onSubmit={handleSaveReplyEdit} className="space-y-3">
                            <MarkdownLatexEditor
                              id={`edit-reply-${child.id}`}
                              label="编辑回复"
                              value={editingReply.content}
                              onChange={(next) =>
                                setEditingReply((prev) =>
                                  prev ? { ...prev, content: next } : prev,
                                )
                              }
                              rows={4}
                              allowImageUpload
                              allowExternalImages={false}
                              actingOrgId={targetOrgId}
                            />
                            <div className="flex justify-end gap-2">
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                onClick={() => setEditingReply(null)}
                              >
                                取消
                              </AppleButton>
                              <AppleButton
                                type="submit"
                                variant="primary"
                                size="sm"
                                disabled={savingReplyEdit}
                              >
                                {savingReplyEdit ? "正在保存..." : "保存回复"}
                              </AppleButton>
                            </div>
                          </form>
                        ) : child.is_deleted ? (
                          <p className="text-[13px] italic text-[var(--apple-ink-secondary)]">
                            该回复已删除
                          </p>
                        ) : (
                          <MarkdownLatexRenderer
                            content={child.content}
                            allowExternalImages={false}
                          />
                        )}
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        )}

        <div className="border-t border-[var(--apple-glass-border)] pt-4">
          {thread.is_locked ? (
            <div
              role="status"
              data-testid="thread-locked-notice"
              className="space-y-1 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3 text-[var(--apple-orange)]"
            >
              <div className="flex items-center gap-2 text-[14px] font-semibold">
                <Lock className="h-4 w-4" strokeWidth={2} />
                <span>该讨论已锁定</span>
              </div>
              <div className="text-[13px]">解锁前暂不支持新增或编辑回复。</div>
            </div>
          ) : thread.deleted_at ? (
            <div
              data-ui-state="empty"
              className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3 text-[13.5px] text-[var(--apple-ink-secondary)]"
            >
              请先恢复该讨论，再发表新回复。
            </div>
          ) : (
            <form
              onSubmit={handleReplySubmit}
              data-testid="reply-composer-form"
              className="space-y-3"
            >
              {replyTo ? (
                <div className="flex items-center justify-between gap-2 rounded-xl bg-[var(--apple-blue-soft)] px-3.5 py-2 text-[13px] font-medium text-[var(--apple-blue)]">
                  <span data-testid="reply-target-indicator">
                    正在回复 @{replyTo.username} (#{replyTo.replyId})
                  </span>
                  <button
                    type="button"
                    onClick={() => setReplyTo(null)}
                    className="cursor-pointer rounded-full px-2 py-0.5 text-[12px] hover:bg-[var(--apple-surface)]/50"
                  >
                    取消指定回复
                  </button>
                </div>
              ) : null}

              <MarkdownLatexEditor
                id="new-discussion-reply"
                label={replyTo ? `回复 @${replyTo.username}` : "发表回复"}
                value={replyDraft}
                onChange={setReplyDraft}
                rows={5}
                allowImageUpload
                allowExternalImages={false}
                actingOrgId={targetOrgId}
                testIdPrefix="reply-composer-editor"
              />

              <div className="flex justify-end">
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={postingReply || !replyDraft.trim()}
                  data-testid="reply-composer-submit"
                >
                  {postingReply ? "正在提交..." : "发表回复"}
                </AppleButton>
              </div>
            </form>
          )}
        </div>
      </AppleCard>
    </motion.div>
  );
}
