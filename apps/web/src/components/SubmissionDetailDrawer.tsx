"use client";

import { AnimatePresence, motion } from "motion/react";
import { Check, Copy, Flag, X } from "lucide-react";
import { useEffect, useState } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { localizeApiError } from "@/lib/error-messages-zh";
import { formatSubmissionMemoryKb, type SubmissionDetail } from "@/lib/submission-api";

export interface SubmissionDetailDrawerProps {
  submission: SubmissionDetail | null;
  loading?: boolean;
  error?: string | null;
  onClose: () => void;
  onReportDataIssue?: (submission: SubmissionDetail) => void;
}

function verdictTone(verdict: string | null | undefined): "green" | "red" | "orange" | "blue" | "neutral" {
  const v = (verdict ?? "").toUpperCase();
  if (v === "AC") return "green";
  if (v === "WA" || v === "RE" || v === "SE") return "red";
  if (v === "TLE" || v === "MLE" || v === "OLE" || v === "PE" || v === "CE") return "orange";
  if (v === "PENDING" || v === "JUDGING" || v === "COMPILING") return "blue";
  return "neutral";
}

function caseTileStyle(verdict: string): string {
  const tone = verdictTone(verdict);
  if (tone === "green") return "border-[var(--apple-green)]/25 bg-[var(--apple-green-soft)]";
  if (tone === "red") return "border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)]";
  if (tone === "orange") return "border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)]";
  if (tone === "blue") return "border-[var(--apple-blue)]/25 bg-[var(--apple-blue-soft)]";
  return "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]";
}

export function SubmissionDetailDrawer({
  submission,
  loading = false,
  error = null,
  onClose,
  onReportDataIssue,
}: SubmissionDetailDrawerProps) {
  const [copied, setCopied] = useState(false);
  const visible = Boolean(submission || loading || error);

  useEffect(() => {
    if (!visible) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [visible, onClose]);

  const handleCopyCode = async () => {
    if (!submission) {
      return;
    }
    try {
      await navigator.clipboard.writeText(submission.source_code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <AnimatePresence>
      {visible ? (
        <motion.div
          key="submission-drawer-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="提交详情"
          data-testid="submission-detail-drawer"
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
            className="apple-glass-thick flex h-full w-full max-w-[680px] flex-col border-l shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--apple-glass-border)] px-6 py-4">
              <div className="flex flex-wrap items-center gap-2.5">
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  {submission ? `提交 #${submission.id}` : "提交详情"}
                </h2>
                {submission ? (
                  <AppleBadge
                    tone={submission.blind_masked ? "blue" : verdictTone(submission.verdict ?? submission.status)}
                    data-testid="submission-detail-verdict"
                  >
                    {submission.blind_masked
                      ? "OI 赛制隐藏"
                      : (submission.verdict ?? submission.status)}
                  </AppleBadge>
                ) : null}
                {submission?.raw_score !== null &&
                submission?.raw_score !== undefined &&
                submission.max_score !== null ? (
                  <AppleBadge tone="neutral" data-testid="submission-detail-score">
                    得分 {submission.raw_score} / {submission.max_score}
                  </AppleBadge>
                ) : null}
              </div>

              <div className="flex items-center gap-2">
                {submission && onReportDataIssue ? (
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    data-testid="submission-report-data-issue-btn"
                    onClick={() => onReportDataIssue(submission)}
                  >
                    <Flag className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>数据报错</span>
                  </AppleButton>
                ) : null}
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="submission-detail-close"
                  aria-label="关闭提交详情"
                  onClick={onClose}
                >
                  <X className="h-4 w-4" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>
            </div>

            <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
              {loading ? (
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载提交详情...
                </div>
              ) : error ? (
                <div
                  role="alert"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
                >
                  {localizeApiError(error, "加载提交详情失败")}
                </div>
              ) : submission ? (
                <>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">题目</div>
                      <div className="mt-1 truncate font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {submission.problem_code ?? `#${submission.problem_id}`}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">语言</div>
                      <div className="mt-1 truncate font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {submission.language}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">耗时</div>
                      <div className="apple-tabular mt-1 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {submission.time_ms !== null ? `${submission.time_ms} ms` : "—"}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">内存</div>
                      <div className="apple-tabular mt-1 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {formatSubmissionMemoryKb(submission.memory_kb)}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">通过测试点</div>
                      <div className="apple-tabular mt-1 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {submission.blind_masked
                          ? "已隐藏"
                          : `${submission.passed_cases ?? 0} / ${submission.total_cases}`}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">测试数据包</div>
                      <div className="mt-1 truncate font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {submission.bundle_id} v{submission.bundle_version}
                      </div>
                    </div>
                    <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                      <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">提交时间</div>
                      <div className="apple-tabular mt-1 text-[12px] font-medium text-[var(--apple-ink)]">
                        {new Date(submission.created_at).toLocaleString("zh-CN")}
                      </div>
                    </div>
                    {submission.username ? (
                      <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-2.5">
                        <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">提交者</div>
                        <div className="mt-1 truncate text-[13px] font-semibold text-[var(--apple-ink)]">
                          {submission.display_name || submission.username}
                        </div>
                      </div>
                    ) : null}
                  </div>

                  {submission.blind_masked ? (
                    <div
                      data-testid="submission-detail-blind-notice"
                      className="rounded-2xl bg-[var(--apple-blue-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-blue)]"
                    >
                      本场 OI 比赛结束前暂不公开评测结果、得分、耗时、内存及测试点详情。
                    </div>
                  ) : null}

                  {submission.error_message ? (
                    <div
                      role="alert"
                      className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
                    >
                      {submission.error_message}
                    </div>
                  ) : null}

                  {submission.compile_output ? (
                    <div className="space-y-2">
                      <div className="text-[13px] font-semibold text-[var(--apple-ink)]">编译输出</div>
                      <pre
                        data-testid="submission-detail-compile-output"
                        className="max-h-56 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]"
                      >
                        {submission.compile_output}
                      </pre>
                    </div>
                  ) : null}

                  {(submission.case_results ?? []).length > 0 ? (
                    <div className="space-y-2.5">
                      <div className="text-[13px] font-semibold text-[var(--apple-ink)]">测试点详情</div>
                      <div
                        data-testid="submission-detail-case-grid"
                        className="grid grid-cols-2 gap-2.5 sm:grid-cols-3"
                      >
                        {(submission.case_results ?? []).map((tc) => (
                          <div
                            key={tc.case_id}
                            data-testid={`submission-detail-case-${tc.case_id}`}
                            className={`rounded-2xl border p-3 ${caseTileStyle(tc.verdict)}`}
                          >
                            <div className="flex items-center justify-between gap-2 font-mono text-[12px]">
                              <span className="font-medium text-[var(--apple-ink-secondary)]">
                                #{tc.case_id}
                              </span>
                              {tc.subtask_id ? (
                                <span className="rounded bg-[var(--apple-surface)]/80 px-1.5 py-0.5 text-[10px] text-[var(--apple-ink-secondary)]">
                                  {tc.subtask_id}
                                </span>
                              ) : null}
                              <strong className="text-[var(--apple-ink)]">{tc.verdict}</strong>
                            </div>
                            <div className="apple-tabular mt-1.5 flex items-center justify-between font-mono text-[11px] text-[var(--apple-ink-secondary)]">
                              <span>{tc.time_ms} ms</span>
                              <span>{formatSubmissionMemoryKb(tc.memory_kb)}</span>
                            </div>
                            {tc.checker_message ? (
                              <div className="mt-1.5 truncate text-[11px] text-[var(--apple-ink-secondary)]">
                                {tc.checker_message}
                              </div>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  <div className="space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <div className="text-[13px] font-semibold text-[var(--apple-ink)]">提交源码</div>
                      <AppleButton
                        variant="secondary"
                        size="sm"
                        onClick={() => void handleCopyCode()}
                      >
                        {copied ? (
                          <Check className="h-3.5 w-3.5 text-[var(--apple-green)]" strokeWidth={1.8} />
                        ) : (
                          <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
                        )}
                        <span>{copied ? "已复制" : "复制代码"}</span>
                      </AppleButton>
                    </div>
                    <pre
                      data-testid="submission-detail-source-code"
                      className="max-h-96 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
                    >
                      {submission.source_code}
                    </pre>
                  </div>
                </>
              ) : null}
            </div>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
