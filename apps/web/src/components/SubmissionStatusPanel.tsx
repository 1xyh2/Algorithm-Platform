"use client";

import { AnimatePresence, motion } from "motion/react";
import { ChevronDown, ChevronUp, ClipboardCheck, Eye, Flag, X } from "lucide-react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  formatSubmissionMemoryKb,
  type SubmissionCaseResult,
  type SubmissionDetail,
  type SubmissionStatus,
} from "@/lib/submission-api";
import {
  formatSubmissionStatusZh,
  getSubmissionBadgeTone,
  type SubmissionBadgeTone,
} from "@/lib/submission-status";

export type SubmissionPhase =
  | { kind: "idle" }
  | { kind: "submitting" }
  | {
      kind: "waiting";
      submissionId: number;
      status: SubmissionStatus;
      passedCases: number;
      judgedCases: number;
      totalCases: number;
      liveCases: SubmissionCaseResult[];
      transport: "sse" | "polling";
    }
  | {
      kind: "finished";
      result: SubmissionDetail;
      transport: "sse" | "polling";
    }
  | {
      kind: "error";
      message: string;
      retryAfterSeconds?: number | null;
    };

export interface SubmissionStatusPanelProps {
  phase: SubmissionPhase;
  open: boolean;
  onToggleOpen: () => void;
  onDismiss: () => void;
  onInspectDetail?: (detail: SubmissionDetail) => void;
  onReportDataIssue?: (detail: SubmissionDetail) => void;
}

function formatStageProgressZh(
  status: SubmissionStatus,
  judgedCases: number,
  totalCases: number,
): string {
  const base = formatSubmissionStatusZh(null, status);
  if (status === "judging" && totalCases > 0) {
    return `${base} (${judgedCases}/${totalCases})`;
  }
  return base;
}

const SUBMISSION_BADGE_TONE_CLASSES: Record<SubmissionBadgeTone, string> = {
  green: "bg-[#e6f6ec] text-[#146c2e] dark:bg-[#10351d] dark:text-[#6ee7b7]",
  blue: "bg-[#e8f2ff] text-[#0055b3] dark:bg-[#0d2847] dark:text-[#93c5fd]",
  red: "bg-[#fdecec] text-[#b31412] dark:bg-[#3f1417] dark:text-[#fca5a5]",
  orange: "bg-[#fff3e0] text-[#9a3412] dark:bg-[#3d230a] dark:text-[#fdba74]",
  neutral: "bg-[#f2f2f7] text-[#3a3a3c] dark:bg-[#2c2c2e] dark:text-[#e5e5ea]",
};

const SUBMISSION_BANNER_TONE_CLASSES: Record<"blue" | "red", string> = {
  blue: "border-[#b6d4fe] bg-[#e8f2ff] text-[#0055b3] dark:border-[#1e4b7a] dark:bg-[#0d2847] dark:text-[#93c5fd]",
  red: "border-[#f5c2c7] bg-[#fdecec] text-[#b31412] dark:border-[#6e2228] dark:bg-[#3f1417] dark:text-[#fca5a5]",
};

function submissionBadgeToneClass(tone: SubmissionBadgeTone): string {
  return SUBMISSION_BADGE_TONE_CLASSES[tone];
}

function caseTileStyle(verdict: string): string {
  const tone = getSubmissionBadgeTone(verdict);
  if (tone === "green") return "border-[var(--apple-green)]/25 bg-[var(--apple-green-soft)]";
  if (tone === "red") return "border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)]";
  if (tone === "orange") return "border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)]";
  if (tone === "blue") return "border-[var(--apple-blue)]/25 bg-[var(--apple-blue-soft)]";
  return "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]";
}

export function SubmissionStatusPanel({
  phase,
  open,
  onToggleOpen,
  onDismiss,
  onInspectDetail,
  onReportDataIssue,
}: SubmissionStatusPanelProps) {
  if (phase.kind === "idle") {
    return null;
  }

  const finished = phase.kind === "finished" ? phase.result : null;
  const isBlindMasked = Boolean(finished?.blind_masked);
  const casesToShow: SubmissionCaseResult[] =
    finished !== null
      ? (finished.case_results ?? [])
      : phase.kind === "waiting"
        ? phase.liveCases
        : [];

  return (
    <section
      aria-label="提交评测状态"
      data-testid="submission-status-panel"
      className={`apple-glass-thick flex min-w-0 shrink-0 flex-col border-t ${open ? "lg:max-h-[44%]" : ""}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <AppleButton
            variant="secondary"
            size="sm"
            data-testid="submission-panel-toggle"
            aria-label={open ? "收起提交状态" : "展开提交状态"}
            onClick={onToggleOpen}
            className="!h-7 !px-2.5 !text-[12px]"
          >
            <ClipboardCheck className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>提交状态</span>
            {open ? (
              <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.8} />
            ) : (
              <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.8} />
            )}
          </AppleButton>

          {phase.kind === "submitting" ? (
            <span
              data-testid="submission-stage-badge"
              data-status="submitting"
              className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[12px] font-semibold ${submissionBadgeToneClass("blue")}`}
            >
              提交中...
            </span>
          ) : phase.kind === "waiting" ? (
            <>
              <span
                data-testid="submission-active-id"
                className="rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 py-0.5 font-mono text-[11.5px] font-semibold text-[var(--apple-ink)]"
              >
                #{phase.submissionId}
              </span>
              <span
                data-testid="submission-stage-badge"
                data-status={phase.status}
                className={`apple-tabular inline-flex items-center rounded-full px-2.5 py-0.5 text-[12px] font-semibold ${submissionBadgeToneClass(
                  getSubmissionBadgeTone(null, phase.status),
                )}`}
              >
                {formatStageProgressZh(phase.status, phase.judgedCases, phase.totalCases)}
              </span>
              <span
                data-testid="submission-transport"
                data-transport={phase.transport}
                className="rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 py-0.5 text-[11px] font-medium text-[var(--apple-ink-secondary)]"
              >
                {phase.transport === "sse" ? "实时推送" : "轮询更新"}
              </span>
            </>
          ) : phase.kind === "finished" ? (
            <>
              <span
                data-testid="submission-active-id"
                className="rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 py-0.5 font-mono text-[11.5px] font-semibold text-[var(--apple-ink)]"
              >
                #{phase.result.id}
              </span>
              {isBlindMasked ? (
                <span
                  data-testid="submission-blind-badge"
                  data-blind-masked="true"
                  className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[12px] font-semibold ${submissionBadgeToneClass("blue")}`}
                >
                  已记录（OI 赛制隐藏）
                </span>
              ) : (
                <>
                  <span
                    data-testid="submission-verdict-badge"
                    data-verdict={phase.result.verdict ?? ""}
                    className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[12px] font-semibold ${submissionBadgeToneClass(
                      getSubmissionBadgeTone(phase.result.verdict, phase.result.status),
                    )}`}
                  >
                    {formatSubmissionStatusZh(phase.result.verdict, phase.result.status)}
                  </span>
                  {phase.result.raw_score !== null && phase.result.max_score !== null ? (
                    <AppleBadge
                      tone="neutral"
                      data-testid="submission-score"
                      className="font-mono !bg-[#f2f2f7] !text-[#3a3a3c] dark:!bg-[#2c2c2e] dark:!text-[#e5e5ea]"
                    >
                      {phase.result.raw_score} / {phase.result.max_score}
                    </AppleBadge>
                  ) : null}
                </>
              )}
              <span
                data-testid="submission-transport"
                data-transport={phase.transport}
                className="rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 py-0.5 text-[11px] font-medium text-[var(--apple-ink-secondary)]"
              >
                {phase.transport === "sse" ? "实时推送" : "轮询更新"}
              </span>
              {!isBlindMasked ? (
                <div className="apple-tabular flex flex-wrap items-center gap-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                  <span data-testid="submission-time-ms">
                    {phase.result.time_ms !== null ? `${phase.result.time_ms} ms` : "—"}
                  </span>
                  <span data-testid="submission-memory-kb">
                    {formatSubmissionMemoryKb(phase.result.memory_kb)}
                  </span>
                  <span data-testid="submission-cases-ratio">
                    {phase.result.passed_cases ?? 0}/{phase.result.total_cases} 通过
                  </span>
                </div>
              ) : null}
            </>
          ) : (
            <span
              data-testid="submission-stage-badge"
              data-status="error"
              className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[12px] font-semibold ${submissionBadgeToneClass("red")}`}
            >
              提交失败
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {finished && onReportDataIssue ? (
            <AppleButton
              variant="secondary"
              size="sm"
              data-testid="submission-panel-report-btn"
              onClick={() => onReportDataIssue(finished)}
              className="!h-7 !px-2.5 !text-[12px]"
            >
              <Flag className="h-3.5 w-3.5 text-[var(--apple-orange)]" strokeWidth={1.8} />
              <span>数据报错</span>
            </AppleButton>
          ) : null}
          {finished && onInspectDetail ? (
            <AppleButton
              variant="secondary"
              size="sm"
              data-testid="submission-open-detail-btn"
              onClick={() => onInspectDetail(finished)}
              className="!h-7 !px-2.5 !text-[12px]"
            >
              <Eye className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>查看详情</span>
            </AppleButton>
          ) : null}
          <AppleButton
            variant="ghost"
            size="sm"
            data-testid="submission-panel-dismiss"
            aria-label="关闭提交状态面板"
            onClick={onDismiss}
            className="!h-7 !px-2 !text-[12px]"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>
      </div>

      <AnimatePresence initial={false}>
        {open ? (
          <motion.div
            key="submission-panel-body"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={APPLE_SPRING_DEFAULT}
            className="overflow-hidden border-t border-[var(--apple-glass-border)]"
          >
            <div className="max-h-[280px] space-y-3 overflow-y-auto bg-[var(--apple-canvas)]/70 p-3.5">
              {phase.kind === "error" ? (
                <div
                  role="alert"
                  data-testid="submission-error"
                  className={`rounded-xl border px-3.5 py-2.5 text-[12.5px] font-medium ${SUBMISSION_BANNER_TONE_CLASSES.red}`}
                >
                  {phase.message}
                </div>
              ) : null}

              {phase.kind === "submitting" ? (
                <div
                  data-testid="submission-waiting"
                  className={`rounded-xl border px-3.5 py-2.5 text-[13px] font-medium ${SUBMISSION_BANNER_TONE_CLASSES.blue}`}
                >
                  正在保存工作区代码并提交评测...
                </div>
              ) : null}

              {phase.kind === "waiting" && casesToShow.length === 0 ? (
                <div
                  data-testid="submission-waiting"
                  className={`rounded-xl border px-3.5 py-2.5 text-[13px] font-medium ${SUBMISSION_BANNER_TONE_CLASSES.blue}`}
                >
                  提交 #{phase.submissionId}{" "}
                  {formatStageProgressZh(phase.status, phase.judgedCases, phase.totalCases)}...
                </div>
              ) : null}

              {finished && isBlindMasked ? (
                <div
                  data-testid="submission-blind-notice"
                  className={`rounded-xl border px-3.5 py-2.5 text-[13px] font-medium ${SUBMISSION_BANNER_TONE_CLASSES.blue}`}
                >
                  本场 OI 比赛处于盲测模式，提交已记录并在后台评测，比赛结束前隐藏结果与得分，仅以最后一次提交计分。
                </div>
              ) : null}

              {finished?.error_message ? (
                <div
                  role="alert"
                  data-testid="submission-system-error"
                  className={`rounded-xl border px-3.5 py-2.5 text-[12.5px] font-medium ${SUBMISSION_BANNER_TONE_CLASSES.red}`}
                >
                  {finished.error_message}
                </div>
              ) : null}

              {finished?.compile_output ? (
                <div className="space-y-1">
                  <div className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    编译输出
                  </div>
                  <pre
                    data-testid="submission-compile-output"
                    className="m-0 max-h-40 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-[var(--apple-ink)]"
                  >
                    {finished.compile_output}
                  </pre>
                </div>
              ) : null}

              {casesToShow.length > 0 ? (
                <div className="space-y-2">
                  <div className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    测试点详情
                  </div>
                  <div
                    data-testid="submission-case-grid"
                    className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4"
                  >
                    {casesToShow.map((tc) => (
                      <div
                        key={tc.case_id}
                        data-testid={`submission-case-${tc.case_id}`}
                        title={tc.checker_message || undefined}
                        className={`rounded-xl border px-3 py-2 ${caseTileStyle(tc.verdict)}`}
                      >
                        <div className="flex items-center justify-between gap-1.5 font-mono text-[12px]">
                          <span className="font-medium text-[var(--apple-ink-secondary)]">
                            #{tc.case_id}
                          </span>
                          {tc.subtask_id ? (
                            <span className="rounded bg-[var(--apple-surface)]/80 px-1.5 py-0.5 text-[10px] text-[var(--apple-ink-secondary)]">
                              {tc.subtask_id}
                            </span>
                          ) : null}
                          <strong className="text-[var(--apple-ink)]">
                            {formatSubmissionStatusZh(tc.verdict)}
                          </strong>
                        </div>
                        <div className="apple-tabular mt-1 flex items-center justify-between font-mono text-[11px] text-[var(--apple-ink-secondary)]">
                          <span>{tc.time_ms} ms</span>
                          <span>{formatSubmissionMemoryKb(tc.memory_kb)}</span>
                        </div>
                        {tc.checker_message ? (
                          <div className="mt-1 truncate text-[11px] text-[var(--apple-ink-secondary)]">
                            {tc.checker_message}
                          </div>
                        ) : null}
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
  );
}
