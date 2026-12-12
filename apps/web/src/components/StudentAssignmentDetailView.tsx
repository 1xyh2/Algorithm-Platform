"use client";

import { motion } from "motion/react";
import { ArrowLeft, CheckCircle2, Clock, Code2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchStudentAssignmentDetail } from "@/lib/assignment-api";
import {
  formatAssignmentTimestamp,
  formatCompletionPercent,
  type AssignmentCellStatus,
  type StudentAssignmentDetail,
} from "@/lib/assignment-domain";

interface StudentAssignmentDetailViewProps {
  assignmentId: string;
}

const CELL_STATUS_ZH: Readonly<
  Record<AssignmentCellStatus, { label: string; tone: "blue" | "green" | "orange" | "neutral" }>
> = {
  pre_assigned_ac: { label: "提前 AC", tone: "blue" },
  on_time_ac: { label: "按时 AC", tone: "green" },
  late_ac: { label: "逾期 AC", tone: "orange" },
  attempted: { label: "已尝试", tone: "orange" },
  not_started: { label: "未开始", tone: "neutral" },
};

function difficultyMetaZh(difficulty: string): { label: string; tone: "green" | "orange" | "red" } {
  if (difficulty === "easy") return { label: "简单", tone: "green" };
  if (difficulty === "hard") return { label: "困难", tone: "red" };
  return { label: "中等", tone: "orange" };
}

function formatDueText(dueAt: string | null, tz: string): string {
  return dueAt ? formatAssignmentTimestamp(dueAt, tz) : "无截止时间";
}

export function StudentAssignmentDetailView({ assignmentId }: StudentAssignmentDetailViewProps) {
  const { actingOrg } = useActingOrg();
  const [detail, setDetail] = useState<StudentAssignmentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchStudentAssignmentDetail(assignmentId, controller.signal)
      .then((resp) => {
        if (!controller.signal.aborted) {
          setDetail(resp);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setError(getLocalizedApiError(err, "无法加载该作业"));
        setLoading(false);
      });
    return () => controller.abort();
  }, [assignmentId]);

  if (loading) {
    return (
      <AppleCard>
        <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载作业详情...</div>
      </AppleCard>
    );
  }

  if (!detail) {
    return (
      <AppleCard data-testid="student-assignment-not-found" className="max-w-[560px] space-y-4">
        <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
          作业不可访问
        </h1>
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {error ?? "未找到该作业或当前账号无权访问。"}
        </div>
        <div>
          <Link
            href="/assignments"
            className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>返回我的作业</span>
          </Link>
        </div>
      </AppleCard>
    );
  }

  const total = detail.progress.total_problems;
  const onTimePct = total > 0 ? Math.min(100, (detail.progress.completed_on_time / total) * 100) : 0;
  const latePct =
    total > 0 ? Math.min(100 - onTimePct, (detail.progress.completed_late / total) * 100) : 0;
  const isAllCompleted = total > 0 && detail.progress.completed_total >= total;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="student-assignment-detail-view"
    >
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/assignments"
            className="inline-flex items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-1 text-[13px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>我的作业</span>
          </Link>
          <AppleBadge tone={detail.hard_deadline ? "red" : "blue"}>
            {detail.hard_deadline ? "硬截止" : "软截止"}
          </AppleBadge>
          {detail.is_overdue ? <AppleBadge tone="orange">已逾期</AppleBadge> : null}
          {isAllCompleted ? (
            <AppleBadge tone="green">
              <CheckCircle2 className="h-3 w-3" strokeWidth={2} />
              <span>已全部完成</span>
            </AppleBadge>
          ) : null}
        </div>

        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="space-y-1.5">
            <h1
              className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]"
              data-testid="student-assignment-title"
            >
              {detail.title}
            </h1>
            {detail.description ? (
              <p className="text-[14px] leading-relaxed text-[var(--apple-ink-secondary)]">
                {detail.description}
              </p>
            ) : null}
          </div>
          <span className="apple-tabular inline-flex items-center gap-1.5 rounded-full bg-[var(--apple-surface)] px-3.5 py-1.5 font-mono text-[13px] font-medium text-[var(--apple-ink-secondary)] border border-[var(--apple-glass-border)]">
            <Clock className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>截止 {formatDueText(detail.due_at, tz)}</span>
          </span>
        </div>
      </div>

      <AppleCard className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            个人完成进度
          </h2>
          <span
            className="apple-tabular font-mono text-[15px] font-semibold text-[var(--apple-ink)]"
            data-testid="student-assignment-progress"
          >
            {detail.progress.completed_total}/{total} 已完成（
            {formatCompletionPercent(detail.progress.completion_rate)}）
          </span>
        </div>

        <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
          <div
            className="h-full bg-[var(--apple-green)] transition-all duration-300"
            style={{ width: `${onTimePct}%` }}
          />
          <div
            className="h-full bg-[var(--apple-orange)] transition-all duration-300"
            style={{ width: `${latePct}%` }}
          />
        </div>

        <div className="grid grid-cols-3 divide-x divide-[var(--apple-glass-border)] text-center">
          <div className="px-1">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">提前 AC</div>
            <div className="apple-tabular mt-1 font-mono text-[20px] font-semibold text-[var(--apple-blue)]">
              {detail.progress.pre_assigned_count}
            </div>
          </div>
          <div className="px-1">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">按时 AC</div>
            <div className="apple-tabular mt-1 font-mono text-[20px] font-semibold text-[var(--apple-green)]">
              {detail.progress.on_time_count}
            </div>
          </div>
          <div className="px-1">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">逾期 AC</div>
            <div className="apple-tabular mt-1 font-mono text-[20px] font-semibold text-[var(--apple-orange)]">
              {detail.progress.completed_late}
            </div>
          </div>
        </div>
      </AppleCard>

      <AppleCard className="overflow-hidden p-0!">
        <div className="@container/records overflow-x-auto">
          <table data-records="standard" className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/70 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                <th className="w-12 px-5 py-3.5">#</th>
                <th className="px-4 py-3.5">题目</th>
                <th className="px-4 py-3.5">难度</th>
                <th className="px-4 py-3.5">完成状态</th>
                <th className="px-4 py-3.5">首次 AC</th>
                <th className="px-5 py-3.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--apple-glass-border)]">
              {detail.problems.map((prob, index) => {
                const statusMeta = CELL_STATUS_ZH[prob.cell_status];
                const diffMeta = difficultyMetaZh(prob.difficulty);
                return (
                  <tr
                    key={prob.problem_id}
                    data-testid={`student-assignment-problem-${prob.problem_code}`}
                    data-cell-status={prob.cell_status}
                    className="transition-colors hover:bg-[var(--apple-surface-secondary)]/50"
                  >
                    <td data-label="序号" className="apple-tabular px-5 py-3.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                      {index + 1}
                    </td>
                    <td data-cell="title" className="px-4 py-3.5">
                      <Link
                        href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                        className="inline-flex items-center gap-2 text-[14px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                      >
                        <span className="apple-tabular font-mono text-[var(--apple-blue)]">
                          {prob.problem_code}
                        </span>
                        <span>{prob.title}</span>
                      </Link>
                    </td>
                    <td className="px-4 py-3.5">
                      <AppleBadge tone={diffMeta.tone}>{diffMeta.label}</AppleBadge>
                    </td>
                    <td className="px-4 py-3.5">
                      <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                    </td>
                    <td data-label="首次AC" className="apple-tabular px-4 py-3.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                      {prob.first_ac_at ? formatAssignmentTimestamp(prob.first_ac_at, tz) : "—"}
                    </td>
                    <td data-cell="actions" className="px-5 py-3.5 text-right">
                      <Link
                        href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                        data-testid={`student-solve-problem-${prob.problem_code}`}
                        className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                      >
                        <Code2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                        <span>去解题</span>
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </AppleCard>
    </motion.div>
  );
}
