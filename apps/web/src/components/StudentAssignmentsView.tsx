"use client";

import { motion } from "motion/react";
import { ArrowRight, CheckCircle2, ClipboardList, Clock, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchStudentAssignments } from "@/lib/assignment-api";
import {
  formatAssignmentTimestamp,
  formatCompletionPercent,
  type StudentAssignmentSummary,
} from "@/lib/assignment-domain";

function formatDueText(dueAt: string | null, tz: string): string {
  return dueAt ? formatAssignmentTimestamp(dueAt, tz) : "无截止时间";
}

export function StudentAssignmentsView() {
  const { actingOrg } = useActingOrg();
  const [items, setItems] = useState<StudentAssignmentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadAssignments = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const resp = await fetchStudentAssignments(controller.signal);
      if (!controller.signal.aborted) {
        setItems(resp.items);
        setLoading(false);
      }
    } catch (err: unknown) {
      if (controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "作业列表加载失败"));
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAssignments();
    return () => controllerRef.current?.abort();
  }, [loadAssignments]);

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="student-assignments-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
            <ClipboardList className="h-5 w-5" strokeWidth={1.8} />
          </span>
          <div className="flex items-center gap-2.5">
            <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
              我的作业
            </h1>
            {!loading ? <AppleBadge tone="neutral">{items.length} 项</AppleBadge> : null}
          </div>
        </div>
        <AppleButton
          variant="secondary"
          size="sm"
          disabled={loading}
          onClick={() => void loadAssignments()}
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} strokeWidth={1.8} />
          <span>刷新</span>
        </AppleButton>
      </div>

      {error ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : null}

      {loading ? (
        <AppleCard>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载作业...</div>
        </AppleCard>
      ) : items.length === 0 ? (
        <AppleCard data-testid="student-assignments-empty">
          <div
            data-ui-state="empty"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-5 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <span>当前暂无待完成的作业</span>
            <Link
              href="/problems"
              className="inline-flex items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 py-1.5 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <span>前往题库</span>
              <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.8} />
            </Link>
          </div>
        </AppleCard>
      ) : (
        <div className="space-y-4">
          {items.map((item) => {
            const total = item.progress.total_problems;
            const onTimePct = total > 0 ? Math.min(100, (item.progress.completed_on_time / total) * 100) : 0;
            const latePct =
              total > 0
                ? Math.min(100 - onTimePct, (item.progress.completed_late / total) * 100)
                : 0;
            const isAllCompleted = total > 0 && item.progress.completed_total >= total;

            return (
              <AppleCard
                key={item.id}
                data-testid={`student-assignment-card-${item.id}`}
                className="transition-shadow hover:shadow-[var(--apple-shadow-float)]"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        href={`/assignments/${item.id}`}
                        data-testid={`student-open-assignment-${item.id}`}
                        className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                      >
                        {item.title}
                      </Link>
                      <AppleBadge tone={item.hard_deadline ? "red" : "blue"}>
                        {item.hard_deadline ? "硬截止" : "软截止"}
                      </AppleBadge>
                      {item.is_overdue ? <AppleBadge tone="orange">已逾期</AppleBadge> : null}
                      {isAllCompleted ? (
                        <AppleBadge tone="green">
                          <CheckCircle2 className="h-3 w-3" strokeWidth={2} />
                          <span>已完成</span>
                        </AppleBadge>
                      ) : null}
                    </div>
                    {item.description ? (
                      <p className="text-[14px] leading-relaxed text-[var(--apple-ink-secondary)]">
                        {item.description}
                      </p>
                    ) : null}
                  </div>

                  <Link
                    href={`/assignments/${item.id}`}
                    className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.22)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                  >
                    <span>进入作业</span>
                    <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                  </Link>
                </div>

                <div className="mt-4 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                    <span className="apple-tabular inline-flex items-center gap-1.5 font-mono text-[var(--apple-ink-secondary)]">
                      <Clock className="h-3.5 w-3.5 shrink-0" strokeWidth={1.8} />
                      <span>截止 {formatDueText(item.due_at, tz)}</span>
                    </span>
                    <span className="apple-tabular font-mono font-semibold text-[var(--apple-ink)]">
                      {item.progress.completed_total}/{total} 题已完成（
                      {formatCompletionPercent(item.progress.completion_rate)}）
                    </span>
                  </div>

                  <div className="flex h-2 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                    <div
                      className="h-full bg-[var(--apple-green)] transition-all duration-300"
                      style={{ width: `${onTimePct}%` }}
                    />
                    <div
                      className="h-full bg-[var(--apple-orange)] transition-all duration-300"
                      style={{ width: `${latePct}%` }}
                    />
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <AppleBadge tone="green">按时 {item.progress.completed_on_time}</AppleBadge>
                    {item.progress.completed_late > 0 ? (
                      <AppleBadge tone="orange">逾期补交 {item.progress.completed_late}</AppleBadge>
                    ) : null}
                  </div>
                </div>
              </AppleCard>
            );
          })}
        </div>
      )}
    </motion.div>
  );
}
