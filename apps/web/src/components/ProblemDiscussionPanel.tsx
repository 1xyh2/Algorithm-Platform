"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  createDiscussion,
  fetchDiscussions,
  fetchProblemDiscussionStatus,
} from "@/lib/discussion-api";
import {
  DISCUSSION_CATEGORY_META,
  PROBLEM_DISCUSSION_LOCKED_CODE,
  PROBLEM_DISCUSSION_LOCKED_MESSAGE,
  getAllowedCategoriesForRole,
  validateDiscussionThreadInput,
  type DiscussionCategory,
  type DiscussionThreadSummary,
  type ProblemDiscussionStatus,
} from "@/lib/discussion-domain";
import { useDiscussionRefresh } from "@/lib/use-discussion-refresh";

import "./discussions.css";

interface ProblemDiscussionPanelProps {
  problemCode: string;
  isTeacherOrAbove: boolean;
  actingOrgId?: number | null;
  needsActingOrg: boolean;
}

export function ProblemDiscussionPanel({
  problemCode,
  isTeacherOrAbove,
  actingOrgId,
  needsActingOrg,
}: ProblemDiscussionPanelProps) {
  const [status, setStatus] = useState<ProblemDiscussionStatus | null>(null);
  const [threads, setThreads] = useState<DiscussionThreadSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [examLocked, setExamLocked] = useState(false);

  const [composerOpen, setComposerOpen] = useState(false);
  const [category, setCategory] = useState<DiscussionCategory>("qa");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const reqSeqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const loadPanel = useCallback(async (background = false) => {
    if (needsActingOrg) {
      setStatus(null);
      setThreads([]);
      setTotal(0);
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
      const nextStatus = await fetchProblemDiscussionStatus(
        problemCode,
        actingOrgId,
        controller.signal,
      );
      if (seq !== reqSeqRef.current || controller.signal.aborted) {
        return;
      }
      setError(null);
      setExamLocked(false);
      setStatus(nextStatus);

      if (nextStatus.locked_by_active_contest && !isTeacherOrAbove) {
        setComposerOpen(false);
        setThreads([]);
        setTotal(0);
        setLoading(false);
        return;
      }

      const listRes = await fetchDiscussions(
        {
          scope_type: "problem",
          problem_code: problemCode,
          sort: "activity",
          page: 1,
          page_size: 20,
        },
        actingOrgId,
        controller.signal,
      );
      if (seq !== reqSeqRef.current || controller.signal.aborted) {
        return;
      }
      setThreads(listRes.items);
      setTotal(listRes.total);
    } catch (err: unknown) {
      if (seq !== reqSeqRef.current || controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setComposerOpen(false);
      setThreads([]);
      setTotal(0);
      setStatus(null);
      if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
        setExamLocked(true);
        setError(err.message);
      } else if (
        err instanceof ApiClientError &&
        err.code === PROBLEM_DISCUSSION_LOCKED_CODE
      ) {
        setStatus({
          problem_id: 0,
          problem_code: problemCode,
          locked_by_active_contest: true,
          message: err.message || PROBLEM_DISCUSSION_LOCKED_MESSAGE,
        });
      } else {
        setError(err instanceof Error ? err.message : "Failed to load problem discussions");
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [actingOrgId, isTeacherOrAbove, needsActingOrg, problemCode]);

  useEffect(() => {
    void loadPanel();
    return () => controllerRef.current?.abort();
  }, [loadPanel]);

  useDiscussionRefresh(loadPanel, !needsActingOrg);

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitError(null);
    const check = validateDiscussionThreadInput({
      scopeType: "problem",
      problemCode,
      category,
      title,
      content,
      isTeacherOrAbove,
    });
    if (check.error) {
      setSubmitError(check.error);
      return;
    }

    setSubmitting(true);
    try {
      await createDiscussion(
        {
          scope_type: "problem",
          problem_code: problemCode,
          category,
          title: check.title,
          content: check.content,
        },
        actingOrgId,
      );
      setTitle("");
      setContent("");
      setCategory("qa");
      setComposerOpen(false);
      await loadPanel();
    } catch (err: unknown) {
      if (err instanceof ApiClientError && [
        "EXAM_MODE_ACTIVE", PROBLEM_DISCUSSION_LOCKED_CODE, "PROBLEM_NOT_FOUND", "ORG_INACTIVE",
      ].includes(err.code)) {
        setThreads([]);
        setTotal(0);
        setComposerOpen(false);
        await loadPanel();
        return;
      }
      setSubmitError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to publish problem discussion",
      );
    } finally {
      setSubmitting(false);
    }
  };

  if (needsActingOrg) {
    return (
      <section className="card" data-testid="problem-discussion-panel">
        <p className="muted-note">
          Select an Acting Organization in the top bar to view organization-scoped problem discussions.
        </p>
      </section>
    );
  }

  if (loading) {
    return (
      <section className="card" data-testid="problem-discussion-panel">
        <p className="muted-note">Loading problem discussions...</p>
      </section>
    );
  }

  if (examLocked) {
    return (
      <section className="card" data-testid="problem-discussion-exam-locked">
        <h2 className="section-heading" style={{ marginTop: 0 }}>
          Exam Mode Active
        </h2>
        <p className="muted-note">
          {error ?? "Discussions are disabled during an active Exam Mode contest."}
        </p>
      </section>
    );
  }

  const lockedForStudent = Boolean(status?.locked_by_active_contest) && !isTeacherOrAbove;
  if (lockedForStudent) {
    return (
      <section className="card" data-testid="problem-discussion-panel">
        <div
          className="disc-contest-lock-box"
          role="status"
          data-testid="problem-discussion-contest-locked"
        >
          <strong>{status?.message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</strong>
          <span style={{ fontSize: 13 }}>
            Problem discussions are temporarily locked for students while an organization contest
            referencing {problemCode} is running.
          </span>
        </div>
      </section>
    );
  }

  if (!status && error) {
    return <section className="card" role="alert">{error}</section>;
  }

  const allowedCategories = getAllowedCategoriesForRole(isTeacherOrAbove);

  return (
    <section className="card" data-testid="problem-discussion-panel">
      <div className="card-header-row" style={{ marginBottom: 12 }}>
        <div>
          <h2 className="section-heading" style={{ margin: 0 }}>
            Problem Discussion ({total})
          </h2>
        </div>
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void loadPanel()}
          >
            Refresh
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            data-testid="problem-discussion-new-btn"
            onClick={() => {
              setSubmitError(null);
              setComposerOpen((prev) => !prev);
            }}
          >
            {composerOpen ? "Close Composer" : "+ New Thread"}
          </button>
        </div>
      </div>

      {status?.locked_by_active_contest && isTeacherOrAbove ? (
        <div
          className="disc-contest-lock-box"
          role="status"
          style={{ marginBottom: 12 }}
          data-testid="problem-discussion-teacher-lock-banner"
        >
          <strong>{status.message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</strong>
          <span style={{ fontSize: 12.5 }}>
            Students in this organization cannot access these discussions while the active contest
            is running. Teachers and admins retain full moderation access.
          </span>
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
          {error}
        </div>
      ) : null}

      {composerOpen ? (
        <form
          className="disc-card"
          style={{ marginBottom: 14 }}
          data-testid="problem-discussion-composer"
          onSubmit={handleCreate}
        >
          {submitError ? (
            <div className="alert alert-danger" role="alert">
              {submitError}
            </div>
          ) : null}
          <div className="row-actions" style={{ gap: 10, flexWrap: "wrap" }}>
            <label className="field" style={{ flex: 2, minWidth: 200, margin: 0 }}>
              <span>Title</span>
              <input
                type="text"
                className="input"
                maxLength={200}
                placeholder={`Ask or share about ${problemCode}...`}
                data-testid="problem-disc-title-input"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>
            <label className="field" style={{ flex: 1, minWidth: 130, margin: 0 }}>
              <span>Category</span>
              <select
                className="select"
                data-testid="problem-disc-category-select"
                value={category}
                onChange={(event) => setCategory(event.target.value as DiscussionCategory)}
              >
                {allowedCategories.map((cat) => (
                  <option key={cat} value={cat}>
                    {DISCUSSION_CATEGORY_META[cat].label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <MarkdownLatexEditor
            id="problem-discussion-content"
            label="Content"
            value={content}
            onChange={setContent}
            rows={6}
            allowImageUpload
            allowExternalImages={false}
            actingOrgId={actingOrgId}
            testIdPrefix="problem-disc-editor"
          />
          <div className="row-actions" style={{ justifyContent: "flex-end" }}>
            <button
              type="submit"
              className="btn btn-sm btn-primary"
              disabled={submitting}
              data-testid="problem-disc-submit-btn"
            >
              {submitting ? "Posting..." : "Post Thread"}
            </button>
          </div>
        </form>
      ) : null}

      {threads.length === 0 ? (
        <p className="muted-note" data-testid="problem-discussion-empty">
          No organization discussions yet for {problemCode}. Start one above.
        </p>
      ) : (
        <div className="disc-list" data-testid="problem-discussion-list">
          {threads.map((thread) => {
            const catMeta = DISCUSSION_CATEGORY_META[thread.category];
            return (
              <div
                key={thread.id}
                className={`disc-card ${thread.is_pinned ? "pinned" : ""}`}
                data-testid={`problem-discussion-item-${thread.id}`}
              >
                <div className="disc-card-head">
                  <Link href={`/discussions/${thread.id}`} className="disc-card-title">
                    {thread.title}
                  </Link>
                  <div className="disc-badges">
                    {thread.is_pinned ? <span className="disc-badge pinned">Pinned</span> : null}
                    <span className={`disc-badge ${catMeta.tone}`}>{catMeta.label}</span>
                    {thread.accepted_reply_id ? (
                      <span className="disc-badge accepted">Accepted</span>
                    ) : null}
                    {thread.is_locked ? <span className="disc-badge locked">Locked</span> : null}
                  </div>
                </div>
                <p className="disc-excerpt">{thread.content_excerpt}</p>
                <div className="disc-meta-row">
                  <span>{thread.author.display_name}</span>
                  <span>
                    ▲ {thread.upvote_count} · {thread.reply_count} replies
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
