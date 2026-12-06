"use client";

import {
  ArrowUp,
  Building2,
  CheckCircle2,
  Lock,
  MessageSquare,
  Pin,
  Plus,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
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

interface ProblemDiscussionPanelProps {
  problemCode: string;
  isTeacherOrAbove: boolean;
  actingOrgId?: number | null;
  needsActingOrg: boolean;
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

function localizePanelError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "EXAM_MODE_ACTIVE") {
      return "考试模式进行中，讨论区暂已禁用";
    }
    if (err.code === PROBLEM_DISCUSSION_LOCKED_CODE) {
      return PROBLEM_DISCUSSION_LOCKED_MESSAGE;
    }
    if (err.code === "UGC_RAW_HTML_FORBIDDEN") {
      return "内容不支持原始网页标签，请使用标准排版语法";
    }
  }
  return getLocalizedApiError(err, fallback);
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

  const loadPanel = useCallback(
    async (background = false) => {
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
          setError(localizePanelError(err, "考试模式进行中，讨论区暂已禁用"));
        } else if (err instanceof ApiClientError && err.code === PROBLEM_DISCUSSION_LOCKED_CODE) {
          setStatus({
            problem_id: 0,
            problem_code: problemCode,
            locked_by_active_contest: true,
            message: PROBLEM_DISCUSSION_LOCKED_MESSAGE,
          });
        } else {
          setError(localizePanelError(err, "加载题目讨论失败"));
        }
      } finally {
        if (seq === reqSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [actingOrgId, isTeacherOrAbove, needsActingOrg, problemCode],
  );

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
      if (
        err instanceof ApiClientError &&
        ["EXAM_MODE_ACTIVE", PROBLEM_DISCUSSION_LOCKED_CODE, "PROBLEM_NOT_FOUND", "ORG_INACTIVE"].includes(
          err.code,
        )
      ) {
        setThreads([]);
        setTotal(0);
        setComposerOpen(false);
        await loadPanel();
        return;
      }
      setSubmitError(localizePanelError(err, "发布题目讨论失败"));
    } finally {
      setSubmitting(false);
    }
  };

  if (needsActingOrg) {
    return (
      <AppleCard data-testid="problem-discussion-panel">
        <div
          data-ui-state="empty"
          className="flex items-center gap-2.5 text-[13.5px] text-[var(--apple-ink-secondary)]"
        >
          <Building2 className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <span>请先在顶部切换所属机构，再查看本题讨论区。</span>
        </div>
      </AppleCard>
    );
  }

  if (loading) {
    return (
      <AppleCard data-testid="problem-discussion-panel">
        <div className="py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]">
          正在加载题目讨论...
        </div>
      </AppleCard>
    );
  }

  if (examLocked) {
    return (
      <AppleCard data-testid="problem-discussion-exam-locked" className="space-y-2">
        <div className="flex items-center gap-2 text-[var(--apple-orange)]">
          <Lock className="h-4 w-4" strokeWidth={2} />
          <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
            考试模式进行中
          </h2>
        </div>
        <p role="alert" className="text-[13.5px] text-[var(--apple-ink-secondary)]">
          {error ?? "考试模式期间讨论区暂已禁用。"}
        </p>
      </AppleCard>
    );
  }

  const lockedForStudent = Boolean(status?.locked_by_active_contest) && !isTeacherOrAbove;
  if (lockedForStudent) {
    return (
      <AppleCard data-testid="problem-discussion-panel">
        <div
          role="status"
          data-testid="problem-discussion-contest-locked"
          className="space-y-1.5 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3.5 text-[var(--apple-orange)]"
        >
          <div className="flex items-center gap-2 text-[14px] font-semibold">
            <Lock className="h-4 w-4 shrink-0" strokeWidth={2} />
            <span>{status?.message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</span>
          </div>
          <div className="text-[13px]">
            含题目 {problemCode} 的机构比赛正在进行，比赛结束后自动解锁。
          </div>
        </div>
      </AppleCard>
    );
  }

  if (!status && error) {
    return (
      <AppleCard>
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      </AppleCard>
    );
  }

  const allowedCategories = getAllowedCategoriesForRole(isTeacherOrAbove);

  return (
    <AppleCard data-testid="problem-discussion-panel" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="apple-heading flex items-center gap-2 text-[16px] font-semibold text-[var(--apple-ink)]">
          <MessageSquare className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <span>题目讨论 ({total})</span>
        </h2>
        <div className="flex items-center gap-2">
          <AppleButton variant="secondary" size="sm" onClick={() => void loadPanel()}>
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
          <AppleButton
            variant="primary"
            size="sm"
            data-testid="problem-discussion-new-btn"
            onClick={() => {
              setSubmitError(null);
              setComposerOpen((prev) => !prev);
            }}
          >
            <Plus className="h-3.5 w-3.5" strokeWidth={2} />
            <span>{composerOpen ? "收起发帖" : "发起讨论"}</span>
          </AppleButton>
        </div>
      </div>

      {status?.locked_by_active_contest && isTeacherOrAbove ? (
        <div
          role="status"
          data-testid="problem-discussion-teacher-lock-banner"
          className="space-y-1 rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3 text-[var(--apple-orange)]"
        >
          <div className="flex items-center gap-2 text-[13.5px] font-semibold">
            <Lock className="h-4 w-4 shrink-0" strokeWidth={2} />
            <span>{status.message ?? PROBLEM_DISCUSSION_LOCKED_MESSAGE}</span>
          </div>
          <div className="text-[12.5px]">
            比赛进行期间本机构学生无法访问本题讨论，教师与管理员仍保留完整权限。
          </div>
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

      {composerOpen ? (
        <form
          data-testid="problem-discussion-composer"
          onSubmit={handleCreate}
          className="space-y-3.5 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
        >
          {submitError ? (
            <div
              role="alert"
              className="rounded-xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
            >
              {submitError}
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
            <label className="block space-y-1.5 sm:col-span-8">
              <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                标题
              </span>
              <input
                type="text"
                className={INPUT_CLASS}
                maxLength={200}
                placeholder={`围绕 ${problemCode} 提问或分享题解...`}
                data-testid="problem-disc-title-input"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>

            <label className="block space-y-1.5 sm:col-span-4">
              <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                分类
              </span>
              <select
                className={INPUT_CLASS}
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
            label="讨论内容"
            value={content}
            onChange={setContent}
            rows={6}
            allowImageUpload
            allowExternalImages={false}
            actingOrgId={actingOrgId}
            testIdPrefix="problem-disc-editor"
          />

          <div className="flex justify-end">
            <AppleButton
              type="submit"
              variant="primary"
              size="sm"
              disabled={submitting}
              data-testid="problem-disc-submit-btn"
            >
              {submitting ? "正在发布..." : "发布讨论"}
            </AppleButton>
          </div>
        </form>
      ) : null}

      {threads.length === 0 ? (
        <div
          data-ui-state="empty"
          data-testid="problem-discussion-empty"
          className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
        >
          暂无 {problemCode} 的机构讨论
        </div>
      ) : (
        <div className="space-y-2.5" data-testid="problem-discussion-list">
          {threads.map((thread) => {
            const catMeta = DISCUSSION_CATEGORY_META[thread.category];
            return (
              <div
                key={thread.id}
                data-testid={`problem-discussion-item-${thread.id}`}
                className={`space-y-2 rounded-2xl border p-4 transition-colors ${
                  thread.is_pinned
                    ? "border-[var(--apple-blue)]/30 bg-[var(--apple-surface-secondary)]"
                    : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <Link
                    href={`/discussions/${thread.id}`}
                    className="text-[15px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                  >
                    {thread.title}
                  </Link>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {thread.is_pinned ? (
                      <AppleBadge tone="orange">
                        <Pin className="h-3 w-3" strokeWidth={2} />
                        <span>置顶</span>
                      </AppleBadge>
                    ) : null}
                    <AppleBadge tone={categoryBadgeTone(catMeta.tone)}>{catMeta.label}</AppleBadge>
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
                </div>

                {thread.content_excerpt ? (
                  <p className="line-clamp-2 text-[13px] leading-relaxed text-[var(--apple-ink-secondary)]">
                    {thread.content_excerpt}
                  </p>
                ) : null}

                <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-[var(--apple-ink-secondary)]">
                  <span className="font-medium text-[var(--apple-ink)]">
                    {thread.author.display_name}
                  </span>
                  <span className="apple-tabular inline-flex items-center gap-2">
                    <span className="inline-flex items-center gap-0.5">
                      <ArrowUp className="h-3 w-3" strokeWidth={2} />
                      {thread.upvote_count}
                    </span>
                    <span>· {thread.reply_count} 条回复</span>
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </AppleCard>
  );
}
