"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiClientError, isAbortError } from "@/lib/api-client";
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

import "./discussions.css";

interface ModerationLogsDrawerProps {
  open: boolean;
  onClose: () => void;
  canRestore: boolean;
  actingOrgId?: number | null;
  onRestored?: () => void;
}

const TARGET_TYPE_OPTIONS: { value: ModerationTargetType | ""; label: string }[] = [
  { value: "", label: "All Targets" },
  { value: "discussion_thread", label: "Discussion Threads" },
  { value: "discussion_reply", label: "Discussion Replies" },
  { value: "code_template", label: "Code Templates" },
  { value: "template_comment", label: "Template Comments" },
];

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
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to load moderation logs",
      );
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

  if (!open) {
    return null;
  }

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
        await restoreDiscussion(target.threadId, "Restored from Moderation Logs", actingOrgId);
      } else if (target.kind === "discussion_reply") {
        await restoreDiscussionReply(
          target.threadId,
          target.replyId,
          "Restored from Moderation Logs",
          actingOrgId,
        );
      } else if (target.kind === "code_template") {
        await restoreCodeTemplate(target.templateId, "Restored from Moderation Logs", actingOrgId);
      } else if (target.kind === "template_comment") {
        await restoreTemplateComment(
          target.templateId,
          target.commentId,
          "Restored from Moderation Logs",
          actingOrgId,
        );
      }
      setNotice(`Restored ${log.target_type} #${log.target_id}.`);
      onRestored?.();
      await loadLogs();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to restore target",
      );
    } finally {
      setRestoringLogId(null);
    }
  };

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <div
      className="disc-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Moderation Logs"
      data-testid="moderation-logs-drawer"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="disc-drawer">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ margin: 0 }}>
              Moderation Logs
            </h2>
            <p className="muted-note" style={{ margin: "4px 0 0" }}>
              Read-only community moderation history (separate from platform audit logs).
            </p>
          </div>
          <button
            type="button"
            className="btn btn-sm"
            data-testid="moderation-logs-close-btn"
            onClick={onClose}
          >
            Close
          </button>
        </div>

        <div className="row-actions" style={{ gap: 8, flexWrap: "wrap" }}>
          <select
            aria-label="Filter by target type"
            className="select"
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
            aria-label="Filter by moderation action"
            className="select"
            data-testid="moderation-logs-action-filter"
            value={actionFilter}
            onChange={(event) => {
              setPage(1);
              setActionFilter(event.target.value);
            }}
          >
            <option value="">All Actions</option>
            {Object.entries(MODERATION_ACTION_LABELS).map(([action, label]) => (
              <option key={action} value={action}>
                {label}
              </option>
            ))}
          </select>

          {canRestore && (
            <input
              type="text"
              className="input"
              style={{ width: 140 }}
              placeholder="Actor User ID"
              aria-label="Filter by actor user ID"
              data-testid="moderation-logs-actor-filter"
              value={actorIdInput}
              onChange={(event) => {
                setPage(1);
                setActorIdInput(event.target.value);
              }}
            />
          )}

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void loadLogs()}
            disabled={loading}
          >
            Refresh
          </button>
        </div>

        {notice ? (
          <div className="alert alert-success" role="status" data-testid="moderation-logs-notice">
            {notice}
          </div>
        ) : null}

        {error ? (
          <div className="alert alert-danger" role="alert" data-testid="moderation-logs-error">
            {error}
          </div>
        ) : null}

        {loading && !data ? (
          <p className="muted-note">Loading moderation logs...</p>
        ) : !data || data.items.length === 0 ? (
          <p className="muted-note" data-testid="moderation-logs-empty">
            No moderation log entries match your filters.
          </p>
        ) : (
          <div className="disc-list" data-testid="moderation-logs-list">
            {data.items.map((log) => {
              const restorable = canRestore ? getRestorableModerationTarget(log) : null;
              const targetHref =
                log.target_type === "discussion_thread"
                  ? `/discussions/${log.target_id}`
                  : log.target_type === "discussion_reply" && typeof log.metadata?.thread_id === "number"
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
                  className="disc-card"
                  data-testid={`moderation-log-row-${log.id}`}
                >
                  <div className="disc-card-head">
                    <div className="disc-badges">
                      <span className="disc-badge">
                        {MODERATION_ACTION_LABELS[log.action] ?? log.action}
                      </span>
                      <span className="disc-badge">
                        {log.target_type} #{log.target_id}
                      </span>
                    </div>
                    <span className="muted-note" style={{ fontSize: 12 }}>
                      {new Date(log.created_at).toLocaleString()}
                    </span>
                  </div>
                  <div style={{ fontSize: 13 }}>
                    <strong>
                      {log.actor_display_name || log.actor_username || `User #${log.actor_user_id}`}
                    </strong>{" "}
                    <span className="muted-note">(#{log.actor_user_id})</span>
                    {log.reason ? (
                      <div className="muted-note" style={{ marginTop: 4 }}>
                        Reason: {log.reason}
                      </div>
                    ) : null}
                  </div>
                  <div className="row-actions" style={{ justifyContent: "space-between" }}>
                    {targetHref ? (
                      <Link href={targetHref} className="text-link" onClick={onClose}>
                        Inspect target
                      </Link>
                    ) : (
                      <span />
                    )}
                    {restorable ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={restoringLogId === log.id}
                        data-testid={`moderation-log-restore-${log.id}`}
                        onClick={() => void handleRestore(log)}
                      >
                        {restoringLogId === log.id ? "Restoring..." : "Restore"}
                      </button>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {data && totalPages > 1 ? (
          <div className="row-actions" style={{ justifyContent: "space-between" }}>
            <span className="muted-note">
              Page {data.page} of {totalPages} ({data.total} entries)
            </span>
            <div className="row-actions">
              <button
                type="button"
                className="btn btn-sm"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
