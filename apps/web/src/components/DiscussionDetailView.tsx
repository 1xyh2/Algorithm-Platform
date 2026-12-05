"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { ApiClientError, isAbortError } from "@/lib/api-client";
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

import "./discussions.css";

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
    if (!(err instanceof ApiClientError) || ![
      "EXAM_MODE_ACTIVE", PROBLEM_DISCUSSION_LOCKED_CODE, "DISCUSSION_NOT_FOUND", "ORG_INACTIVE",
    ].includes(err.code)) {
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
    setError(err.message);
    setExamLocked(err.code === "EXAM_MODE_ACTIVE");
    setContestLockedMsg(err.code === PROBLEM_DISCUSSION_LOCKED_CODE
      ? err.message || PROBLEM_DISCUSSION_LOCKED_MESSAGE : null);
    return true;
  }, []);

  const loadThreadAndReplies = useCallback(async (background = false) => {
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
        setError(err instanceof Error ? err.message : "Discussion thread not found");
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [
    hideRestrictedThread,
    includeDeletedReplies,
    isAdmin,
    isSuperAdmin,
    loadingOrgs,
    needsActingOrg,
    switchingOrg,
    targetOrgId,
    threadId,
  ]);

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
      setThread((current) => current?.id === updated.id ? updated : current);
      setEditingThread(false);
      setActionNotice("Discussion updated.");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setEditError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to save changes",
      );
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
      setError(err instanceof Error ? err.message : "Failed to toggle upvote");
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
      setThread((current) => current?.id === updated.id ? updated : current);
      setActionNotice(updated.is_pinned ? "Thread pinned." : "Thread unpinned.");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(err instanceof Error ? err.message : "Failed to toggle pin");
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
      setThread((current) => current?.id === updated.id ? updated : current);
      setActionNotice(updated.is_locked ? "Thread locked (read-only)." : "Thread unlocked.");
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(err instanceof Error ? err.message : "Failed to toggle lock");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDeleteThread = async () => {
    if (!thread) {
      return;
    }
    const reason = window.prompt("Optional reason for deleting this discussion thread:", "");
    if (reason === null) return;
    setActionBusy(true);
    setError(null);
    try {
      await softDeleteDiscussion(thread.id, reason, targetOrgId);
      setActionNotice("Thread deleted.");
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(err instanceof Error ? err.message : "Failed to delete discussion");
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
      setActionNotice("Thread restored.");
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setError(err instanceof Error ? err.message : "Failed to restore discussion");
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
      setReplyError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to post reply",
      );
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
      setReplyError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to edit reply",
      );
    } finally {
      setSavingReplyEdit(false);
    }
  };

  const handleDeleteReply = async (replyId: number) => {
    if (!thread) {
      return;
    }
    const reason = window.prompt("Optional reason for deleting this reply:", "");
    if (reason === null) return;
    try {
      await softDeleteDiscussionReply(thread.id, replyId, reason, targetOrgId);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(err instanceof Error ? err.message : "Failed to delete reply");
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
      setReplyError(err instanceof Error ? err.message : "Failed to restore reply");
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
      setReplyError(err instanceof Error ? err.message : "Failed to update reply upvote");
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
      setThread((current) => current?.id === updated.id ? updated : current);
      await loadThreadAndReplies();
    } catch (err: unknown) {
      if (hideRestrictedThread(err)) return;
      setReplyError(err instanceof Error ? err.message : "Failed to update accepted answer");
    }
  };

  if (needsActingOrg) {
    return (
      <div className="app-main" data-testid="discussion-detail-view">
        <div className="card">
          <p className="muted-note">
            Select an Acting Organization in the top bar to view this discussion thread.
          </p>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="app-main" data-testid="discussion-detail-view">
        <div className="card">
          <p className="muted-note">Loading discussion...</p>
        </div>
      </div>
    );
  }

  if (examLocked) {
    return (
      <div className="app-main" data-testid="discussion-detail-view">
        <div className="card error-card" data-testid="discussion-exam-locked">
          <h1 className="page-title" style={{ marginBottom: 8 }}>
            Exam Mode Active
          </h1>
          <p className="page-subtitle" style={{ marginBottom: 16 }}>
            {error ?? "Discussions are disabled during an active Exam Mode contest."}
          </p>
          <Link href="/contests" className="btn btn-primary">
            Return to Contests
          </Link>
        </div>
      </div>
    );
  }

  if (contestLockedMsg) {
    return (
      <div className="app-main" data-testid="discussion-detail-view">
        <div className="card" data-testid="discussion-contest-locked-card">
          <div className="disc-contest-lock-box" role="status">
            <strong>{contestLockedMsg}</strong>
            <span style={{ fontSize: 13 }}>
              Access restores automatically once the organization contest ends.
            </span>
          </div>
          <div style={{ marginTop: 14 }}>
            <Link href="/discussions" className="btn">
              Back to Discussions
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (!thread) {
    return (
      <div className="app-main" data-testid="discussion-detail-view">
        <div className="card error-card">
          <h1 className="page-title" style={{ marginBottom: 8 }}>
            Discussion Unavailable
          </h1>
          <p className="page-subtitle" style={{ marginBottom: 16 }}>
            {error ?? "Discussion thread not found."}
          </p>
          <Link href="/discussions" className="btn btn-primary">
            Back to Discussions
          </Link>
        </div>
      </div>
    );
  }

  const catMeta = DISCUSSION_CATEGORY_META[thread.category];
  const allowedCategories = getAllowedCategoriesForRole(isTeacherOrAbove);

  const renderReplyControls = (item: DiscussionReplyItem | DiscussionReplyChild) => (
    <div className="row-actions" style={{ gap: 6, flexWrap: "wrap" }}>
      {!item.is_deleted ? (
        <button
          type="button"
          className={`btn btn-sm ${item.my_upvoted ? "btn-primary" : ""}`}
          data-testid={`reply-upvote-${item.id}`}
          onClick={() => void handleReplyUpvote(item.id, item.my_upvoted)}
        >
          ▲ {item.upvote_count}
        </button>
      ) : null}
      {!item.is_deleted && thread.can_reply ? (
        <button
          type="button"
          className="btn btn-sm"
          data-testid={`reply-to-btn-${item.id}`}
          onClick={() => setReplyTo({ replyId: item.id, username: item.author.username })}
        >
          Reply
        </button>
      ) : null}
      {item.can_accept ? (
        <button
          type="button"
          className={`btn btn-sm ${item.is_accepted ? "btn-primary" : ""}`}
          data-testid={`reply-accept-btn-${item.id}`}
          onClick={() => void handleToggleAcceptedAnswer(item.id, item.is_accepted)}
        >
          {item.is_accepted ? "✓ Accepted Answer" : "Accept Answer"}
        </button>
      ) : null}
      {item.can_edit ? (
        <button
          type="button"
          className="btn btn-sm"
          data-testid={`reply-edit-btn-${item.id}`}
          onClick={() =>
            setEditingReply({
              replyId: item.id,
              content: item.content,
              updatedAt: item.updated_at,
            })
          }
        >
          Edit
        </button>
      ) : null}
      {item.can_delete ? (
        <button
          type="button"
          className="btn btn-sm"
          data-testid={`reply-delete-btn-${item.id}`}
          onClick={() => void handleDeleteReply(item.id)}
        >
          Delete
        </button>
      ) : null}
      {item.can_restore ? (
        <button
          type="button"
          className="btn btn-sm btn-primary"
          data-testid={`reply-restore-btn-${item.id}`}
          onClick={() => void handleRestoreReply(item.id)}
        >
          Restore
        </button>
      ) : null}
    </div>
  );

  return (
    <div className="app-main disc-page" data-testid="discussion-detail-view">
      <div className="row-actions" style={{ justifyContent: "space-between" }}>
        <div className="row-actions">
          <Link href="/discussions" className="btn btn-sm">
            Back to Discussions
          </Link>
          {thread.problem ? (
            <Link href={`/problems/${thread.problem.problem_code}`} className="btn btn-sm">
              Problem {thread.problem.problem_code}
            </Link>
          ) : null}
        </div>
        <div className="row-actions">
          {!thread.deleted_at ? (
            <button
              type="button"
              className={`btn btn-sm ${thread.my_upvoted ? "btn-primary" : ""}`}
              data-testid="detail-upvote-btn"
              onClick={() => void handleToggleThreadUpvote()}
            >
              ▲ Upvote ({thread.upvote_count})
            </button>
          ) : null}
          {thread.can_pin ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={actionBusy}
              data-testid="detail-pin-btn"
              onClick={() => void handleTogglePin()}
            >
              {thread.is_pinned ? "Unpin" : "Pin"}
            </button>
          ) : null}
          {thread.can_lock ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={actionBusy}
              data-testid="detail-lock-btn"
              onClick={() => void handleToggleLock()}
            >
              {thread.is_locked ? "Unlock" : "Lock"}
            </button>
          ) : null}
          {thread.can_edit ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={actionBusy}
              data-testid="detail-edit-btn"
              onClick={openThreadEdit}
            >
              Edit
            </button>
          ) : null}
          {thread.can_delete ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={actionBusy}
              data-testid="detail-delete-btn"
              onClick={() => void handleDeleteThread()}
            >
              Delete
            </button>
          ) : null}
          {thread.can_restore ? (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={actionBusy}
              data-testid="detail-restore-btn"
              onClick={() => void handleRestoreThread()}
            >
              Restore Thread
            </button>
          ) : null}
        </div>
      </div>

      {thread.locked_by_active_contest ? (
        <div
          className="disc-contest-lock-box"
          role="status"
          data-testid="detail-contest-lock-banner"
        >
          <strong>{thread.lock_message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</strong>
          <span style={{ fontSize: 12.5 }}>
            Active contest lock: students in this organization are blocked from viewing or posting
            in this problem discussion until the contest ends.
          </span>
        </div>
      ) : null}

      {thread.deleted_at ? (
        <div className="alert alert-danger" role="status" data-testid="detail-deleted-banner">
          This discussion thread is soft-deleted (deleted {new Date(thread.deleted_at).toLocaleString()}).
          Attached assets are preserved for Admin restore.
        </div>
      ) : null}

      {actionNotice ? (
        <div className="alert alert-success" role="status" data-testid="detail-notice">
          {actionNotice}
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      <article className="card">
        <div className="disc-badges" style={{ marginBottom: 8 }}>
          {thread.is_pinned ? <span className="disc-badge pinned">Pinned</span> : null}
          <span className={`disc-badge ${catMeta.tone}`}>{catMeta.label}</span>
          {thread.problem ? (
            <Link href={`/problems/${thread.problem.problem_code}`} className="disc-badge">
              {thread.problem.problem_code} · {thread.problem.title}
            </Link>
          ) : null}
          {thread.classroom ? (
            <span className="disc-badge">Class: {thread.classroom.name}</span>
          ) : null}
          {thread.accepted_reply_id ? (
            <span className="disc-badge accepted">Accepted Answer</span>
          ) : null}
          {thread.is_locked ? <span className="disc-badge locked">Locked</span> : null}
        </div>

        <h1 className="page-title" style={{ marginBottom: 6 }} data-testid="detail-title">
          {thread.title}
        </h1>
        <p className="muted-note" style={{ marginTop: 0, marginBottom: 14 }}>
          Posted by <strong>{thread.author.display_name}</strong> (@{thread.author.username}) ·{" "}
          {new Date(thread.created_at).toLocaleString()} · Updated{" "}
          {new Date(thread.updated_at).toLocaleString()}
        </p>

        {editingThread ? (
          <form onSubmit={handleThreadEditSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {editError ? (
              <div className="alert alert-danger" role="alert">
                {editError}
              </div>
            ) : null}
            <div className="row-actions" style={{ gap: 10, flexWrap: "wrap" }}>
              <label className="field" style={{ flex: 2, minWidth: 220, margin: 0 }}>
                <span>Title</span>
                <input
                  type="text"
                  className="input"
                  maxLength={200}
                  data-testid="edit-disc-title"
                  value={editTitle}
                  onChange={(event) => setEditTitle(event.target.value)}
                />
              </label>
              <label className="field" style={{ flex: 1, minWidth: 140, margin: 0 }}>
                <span>Category</span>
                <select
                  className="select"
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
                <label className="field" style={{ flex: 1, minWidth: 150, margin: 0 }}>
                  <span>Class Scope</span>
                  <select
                    className="select"
                    value={editClassId}
                    onChange={(event) => setEditClassId(event.target.value)}
                  >
                    <option value="">Organization-wide</option>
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
              label="Content"
              value={editContent}
              onChange={setEditContent}
              rows={8}
              allowImageUpload
              allowExternalImages={false}
              actingOrgId={targetOrgId}
              testIdPrefix="edit-disc-editor"
            />
            <div className="row-actions" style={{ justifyContent: "flex-end" }}>
              <button type="button" className="btn" onClick={() => setEditingThread(false)}>
                Cancel
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={actionBusy}
                data-testid="edit-disc-save-btn"
              >
                {actionBusy ? "Saving..." : "Save Changes"}
              </button>
            </div>
          </form>
        ) : (
          <div data-testid="detail-content">
            <MarkdownLatexRenderer content={thread.content} allowExternalImages={false} />
          </div>
        )}
      </article>

      <section className="card" data-testid="discussion-replies-section">
        <div className="card-header-row" style={{ marginBottom: 12 }}>
          <h2 className="section-heading" style={{ margin: 0 }}>
            Replies ({repliesData?.total_active_count ?? thread.reply_count})
          </h2>
          {isAdmin ? (
            <label className="row-actions" style={{ gap: 6, fontSize: 13, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={includeDeletedReplies}
                data-testid="replies-include-deleted-toggle"
                onChange={(event) => setIncludeDeletedReplies(event.target.checked)}
              />
              <span>Show deleted replies</span>
            </label>
          ) : null}
        </div>

        {replyError ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
            {replyError}
          </div>
        ) : null}

        {!repliesData || repliesData.items.length === 0 ? (
          <p className="muted-note" data-testid="replies-empty">
            No replies yet.
          </p>
        ) : (
          <div className="disc-list" data-testid="replies-list">
            {repliesData.items.map((root) => (
              <div
                key={root.id}
                className={`disc-reply-card ${root.is_accepted ? "accepted" : ""} ${root.is_deleted ? "tombstone" : ""}`}
                data-testid={`reply-card-${root.id}`}
              >
                <div className="disc-card-head">
                  <div className="disc-badges">
                    <strong>{root.author.display_name}</strong>
                    <span className="muted-note">@{root.author.username}</span>
                    <span className="muted-note">{new Date(root.created_at).toLocaleString()}</span>
                    {root.is_accepted ? (
                      <span className="disc-badge accepted" data-testid={`reply-accepted-badge-${root.id}`}>
                        Accepted Answer
                      </span>
                    ) : null}
                    {root.is_deleted ? <span className="disc-badge danger">Deleted</span> : null}
                  </div>
                  {renderReplyControls(root)}
                </div>

                {editingReply && editingReply.replyId === root.id ? (
                  <form onSubmit={handleSaveReplyEdit} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <MarkdownLatexEditor
                      id={`edit-reply-${root.id}`}
                      label="Edit Reply"
                      value={editingReply.content}
                      onChange={(next) =>
                        setEditingReply((prev) => (prev ? { ...prev, content: next } : prev))
                      }
                      rows={5}
                      allowImageUpload
                      allowExternalImages={false}
                      actingOrgId={targetOrgId}
                    />
                    <div className="row-actions" style={{ justifyContent: "flex-end" }}>
                      <button type="button" className="btn btn-sm" onClick={() => setEditingReply(null)}>
                        Cancel
                      </button>
                      <button type="submit" className="btn btn-sm btn-primary" disabled={savingReplyEdit}>
                        {savingReplyEdit ? "Saving..." : "Save Reply"}
                      </button>
                    </div>
                  </form>
                ) : root.is_deleted ? (
                  <p className="muted-note" style={{ margin: 0, fontStyle: "italic" }}>
                    {root.content}
                  </p>
                ) : (
                  <MarkdownLatexRenderer content={root.content} allowExternalImages={false} />
                )}

                {root.replies.length > 0 ? (
                  <div className="disc-children-list" data-testid={`reply-children-${root.id}`}>
                    {root.replies.map((child) => (
                      <div
                        key={child.id}
                        className={`disc-child-card ${child.is_accepted ? "accepted" : ""}`}
                        data-testid={`reply-card-${child.id}`}
                      >
                        <div className="disc-card-head">
                          <div className="disc-badges">
                            <strong>{child.author.display_name}</strong>
                            <span className="muted-note">@{child.author.username}</span>
                            {child.reply_to_user ? (
                              <span className="disc-reply-to-chip">
                                → @{child.reply_to_user.username}
                              </span>
                            ) : null}
                            <span className="muted-note">
                              {new Date(child.created_at).toLocaleString()}
                            </span>
                            {child.is_accepted ? (
                              <span className="disc-badge accepted">Accepted Answer</span>
                            ) : null}
                            {child.is_deleted ? (
                              <span className="disc-badge danger">Deleted</span>
                            ) : null}
                          </div>
                          {renderReplyControls(child)}
                        </div>

                        {editingReply && editingReply.replyId === child.id ? (
                          <form
                            onSubmit={handleSaveReplyEdit}
                            style={{ display: "flex", flexDirection: "column", gap: 8 }}
                          >
                            <MarkdownLatexEditor
                              id={`edit-reply-${child.id}`}
                              label="Edit Reply"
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
                            <div className="row-actions" style={{ justifyContent: "flex-end" }}>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => setEditingReply(null)}
                              >
                                Cancel
                              </button>
                              <button
                                type="submit"
                                className="btn btn-sm btn-primary"
                                disabled={savingReplyEdit}
                              >
                                {savingReplyEdit ? "Saving..." : "Save Reply"}
                              </button>
                            </div>
                          </form>
                        ) : child.is_deleted ? (
                          <p className="muted-note" style={{ margin: 0, fontStyle: "italic" }}>
                            {child.content}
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

        <div style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid var(--border)" }}>
          {thread.is_locked ? (
            <div className="disc-contest-lock-box" role="status" data-testid="thread-locked-notice">
              <strong>This discussion thread is locked.</strong>
              <span style={{ fontSize: 12.5 }}>
                New replies and reply edits are disabled until a Teacher or Admin unlocks the
                thread.
              </span>
            </div>
          ) : thread.deleted_at ? (
            <p className="muted-note">Restore this thread before posting new replies.</p>
          ) : (
            <form
              onSubmit={handleReplySubmit}
              data-testid="reply-composer-form"
              style={{ display: "flex", flexDirection: "column", gap: 10 }}
            >
              {replyTo ? (
                <div className="row-actions" style={{ justifyContent: "space-between" }}>
                  <span className="disc-reply-to-chip" data-testid="reply-target-indicator">
                    Replying to @{replyTo.username} (#{replyTo.replyId})
                  </span>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setReplyTo(null)}
                  >
                    Cancel Reply Target
                  </button>
                </div>
              ) : null}

              <MarkdownLatexEditor
                id="new-discussion-reply"
                label={replyTo ? `Reply to @${replyTo.username}` : "Add a Reply"}
                value={replyDraft}
                onChange={setReplyDraft}
                rows={5}
                allowImageUpload
                allowExternalImages={false}
                actingOrgId={targetOrgId}
                testIdPrefix="reply-composer-editor"
              />

              <div className="row-actions" style={{ justifyContent: "flex-end" }}>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={postingReply || !replyDraft.trim()}
                  data-testid="reply-composer-submit"
                >
                  {postingReply ? "Posting..." : "Post Reply"}
                </button>
              </div>
            </form>
          )}
        </div>
      </section>
    </div>
  );
}
