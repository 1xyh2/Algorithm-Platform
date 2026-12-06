"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  fetchModerationLogs,
  restoreDiscussion,
  restoreDiscussionReply,
} from "@/lib/discussion-api";
import {
  MODERATION_ACTION_LABELS,
  getRestorableModerationTarget,
  type ModerationLogItem,
  type ModerationLogListResponse,
  type ModerationTargetType,
} from "@/lib/discussion-domain";
import { restoreCodeTemplate, restoreTemplateComment } from "@/lib/template-api";

interface ModerationLogsDrawerProps {
  open: boolean;
  onClose: () => void;
  canRestore: boolean;
  actingOrgId?: number | null;
  onRestored?: () => void;
}

const TARGET_TYPE_LABELS: Record<ModerationTargetType, string> = {
  discussion_thread: "讨论区",
  discussion_reply: "讨论回复",
  code_template: "代码模板",
  template_comment: "模板评论",
};

const TARGET_TYPE_OPTIONS: { value: ModerationTargetType | ""; label: string }[] = [
  { value: "", label: "全部对象" },
  { value: "discussion_thread", label: "讨论区" },
  { value: "discussion_reply", label: "讨论回复" },
  { value: "code_template", label: "代码模板" },
  { value: "template_comment", label: "模板评论" },
];

const SELECT_CLASS =
  "h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none";

export function ModerationLogsDrawer({
  open,
  onClose,
  canRestore,
  actingOrgId,
  onRestored,
}: ModerationLogsDrawerProps) {
  const [targetType, setTargetType] = useState<ModerationTargetType | "">("");
  const [actionFilter, setActionFilter] = useState("");
  const [actorIdInput, setActorIdInput] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<ModerationLogListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [restoringLogId, setRestoringLogId] = useState<number | null>(null);

  const reqSeqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const loadLogs = useCallback(async () => {
    if (!open) {
      return;
    }
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const seq = ++reqSeqRef.current;

    const parsedActorId =
      actorIdInput.trim() && /^\d+$/.test(actorIdInput.trim())
        ? Number.parseInt(actorIdInput.trim(), 10)
        : undefined;

    setLoading(true);
    setError(null);
    try {
      const res = await fetchModerationLogs(
        {
          target_type: targetType,
          action: actionFilter || undefined,
          actor_user_id: canRestore ? parsedActorId : undefined,
          page,
          page_size: 20,
        },
        actingOrgId,
        controller.signal,
      );
      if (seq === reqSeqRef.current && !controller.signal.aborted) {
        setData(res);
      }
    } catch (err: unknown) {
      if (seq !== reqSeqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载管理日志失败"));
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [actingOrgId, actionFilter, actorIdInput, canRestore, open, page, targetType]);

  useEffect(() => {
    if (!open) {
      return;
    }
    void loadLogs();
    return () => controllerRef.current?.abort();
  }, [loadLogs, open]);

  const handleRestore = async (log: ModerationLogItem) => {
    const target = getRestorableModerationTarget(log);
    if (!target) {
      return;
    }
    setRestoringLogId(log.id);
    setError(null);
    setNotice(null);
    try {
      if (target.kind === "discussion_thread") {
        await restoreDiscussion(target.threadId, "通过管理日志恢复", actingOrgId);
      } else if (target.kind === "discussion_reply") {
        await restoreDiscussionReply(
          target.threadId,
          target.replyId,
          "通过管理日志恢复",
          actingOrgId,
        );
      } else if (target.kind === "code_template") {
        await restoreCodeTemplate(target.templateId, "通过管理日志恢复", actingOrgId);
      } else if (target.kind === "template_comment") {
        await restoreTemplateComment(
          target.templateId,
          target.commentId,
          "通过管理日志恢复",
          actingOrgId,
        );
      }
      setNotice(`已恢复 ${TARGET_TYPE_LABELS[log.target_type]} #${log.target_id}。`);
      onRestored?.();
      await loadLogs();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "恢复目标内容失败"));
    } finally {
      setRestoringLogId(null);
    }
  };

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          key="moderation-logs-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="社区管理日志"
          data-testid="moderation-logs-drawer"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              onClose();
            }
          }}
          className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-sm"
        >
          <motion.div
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={APPLE_SPRING_DEFAULT}
            onClick={(e) => e.stopPropagation()}
            className="apple-glass-thick flex h-full w-full max-w-[660px] flex-col border-l shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex items-center justify-between gap-3 border-b border-[var(--apple-glass-border)] px-6 py-4">
              <div className="flex items-center gap-2.5">
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
                  <ShieldCheck className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  社区管理日志
                </h2>
              </div>
              <AppleButton
                variant="secondary"
                size="sm"
                data-testid="moderation-logs-close-btn"
                aria-label="关闭管理日志"
                onClick={onClose}
              >
                <X className="h-4 w-4" strokeWidth={1.8} />
                <span>关闭</span>
              </AppleButton>
            </div>

            <div className="flex flex-wrap items-center gap-2 border-b border-[var(--apple-glass-border)] px-6 py-3">
              <select
                aria-label="按对象类型筛选"
                className={SELECT_CLASS}
                data-testid="moderation-logs-target-filter"
                value={targetType}
                onChange={(event) => {
                  setPage(1);
                  setTargetType(event.target.value as ModerationTargetType | "");
                }}
              >
                {TARGET_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value || "all"} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>

              <select
                aria-label="按操作类型筛选"
                className={SELECT_CLASS}
                data-testid="moderation-logs-action-filter"
                value={actionFilter}
                onChange={(event) => {
                  setPage(1);
                  setActionFilter(event.target.value);
                }}
              >
                <option value="">全部操作</option>
                {Object.entries(MODERATION_ACTION_LABELS).map(([action, label]) => (
                  <option key={action} value={action}>
                    {label}
                  </option>
                ))}
              </select>

              {canRestore ? (
                <input
                  type="text"
                  className={`${SELECT_CLASS} w-32 font-mono`}
                  placeholder="操作人 ID"
                  aria-label="按操作人 ID 筛选"
                  data-testid="moderation-logs-actor-filter"
                  value={actorIdInput}
                  onChange={(event) => {
                    setPage(1);
                    setActorIdInput(event.target.value);
                  }}
                />
              ) : null}

              <AppleButton
                variant="secondary"
                size="sm"
                onClick={() => void loadLogs()}
                disabled={loading}
              >
                <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>刷新</span>
              </AppleButton>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto px-6 py-4">
              {notice ? (
                <div
                  role="status"
                  data-testid="moderation-logs-notice"
                  className="rounded-2xl bg-[var(--apple-green-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-green)]"
                >
                  {notice}
                </div>
              ) : null}

              {error ? (
                <div
                  role="alert"
                  data-testid="moderation-logs-error"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {error}
                </div>
              ) : null}

              {loading && !data ? (
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]">
                  正在加载管理日志...
                </div>
              ) : !data || data.items.length === 0 ? (
                <div
                  data-ui-state="empty"
                  data-testid="moderation-logs-empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-8 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
                >
                  暂无符合条件的管理记录
                </div>
              ) : (
                <div className="space-y-2.5" data-testid="moderation-logs-list">
                  {data.items.map((log) => {
                    const restorable = canRestore ? getRestorableModerationTarget(log) : null;
                    const targetHref =
                      log.target_type === "discussion_thread"
                        ? `/discussions/${log.target_id}`
                        : log.target_type === "discussion_reply" &&
                            typeof log.metadata?.thread_id === "number"
                          ? `/discussions/${log.metadata.thread_id}`
                          : log.target_type === "code_template"
                            ? `/templates/${log.target_id}`
                            : log.target_type === "template_comment" &&
                                typeof log.metadata?.template_id === "number"
                              ? `/templates/${log.metadata.template_id}`
                              : null;
                    return (
                      <div
                        key={log.id}
                        data-testid={`moderation-log-row-${log.id}`}
                        className="space-y-2.5 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <AppleBadge tone="blue">
                              {MODERATION_ACTION_LABELS[log.action] ?? log.action}
                            </AppleBadge>
                            <AppleBadge tone="neutral">
                              {TARGET_TYPE_LABELS[log.target_type]} #{log.target_id}
                            </AppleBadge>
                          </div>
                          <span className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]">
                            {new Date(log.created_at).toLocaleString("zh-CN")}
                          </span>
                        </div>

                        <div className="text-[13px] text-[var(--apple-ink)]">
                          <strong className="font-semibold">
                            {log.actor_display_name ||
                              log.actor_username ||
                              `用户 #${log.actor_user_id}`}
                          </strong>{" "}
                          <span className="apple-tabular text-[var(--apple-ink-secondary)]">
                            (#{log.actor_user_id})
                          </span>
                          {log.reason ? (
                            <div className="mt-1 text-[13px] text-[var(--apple-ink-secondary)]">
                              备注：{log.reason}
                            </div>
                          ) : null}
                        </div>

                        <div className="flex items-center justify-between gap-2 pt-0.5">
                          {targetHref ? (
                            <Link
                              href={targetHref}
                              onClick={onClose}
                              className="inline-flex items-center gap-1 text-[12.5px] font-medium text-[var(--apple-blue)] hover:underline"
                            >
                              <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>查看目标</span>
                            </Link>
                          ) : (
                            <span />
                          )}
                          {restorable ? (
                            <AppleButton
                              variant="primary"
                              size="sm"
                              disabled={restoringLogId === log.id}
                              data-testid={`moderation-log-restore-${log.id}`}
                              onClick={() => void handleRestore(log)}
                            >
                              <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>{restoringLogId === log.id ? "正在恢复..." : "恢复"}</span>
                            </AppleButton>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {data && totalPages > 1 ? (
              <div className="flex items-center justify-between gap-3 border-t border-[var(--apple-glass-border)] px-6 py-3.5">
                <span className="apple-tabular text-[12.5px] text-[var(--apple-ink-secondary)]">
                  第 {data.page} / {totalPages} 页 · 共 {data.total} 条
                </span>
                <div className="flex items-center gap-2">
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                  >
                    <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>上一页</span>
                  </AppleButton>
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => p + 1)}
                  >
                    <span>下一页</span>
                    <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                  </AppleButton>
                </div>
              </div>
            ) : null}
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
