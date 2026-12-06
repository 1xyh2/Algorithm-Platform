"use client";

import { AnimatePresence, motion } from "motion/react";
import { Flag, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { createDataIssueReport, getLocalizedApiError } from "@/lib/api-client";
import type { SubmissionSummary } from "@/lib/submission-api";
import { formatSubmissionStatusZh } from "@/lib/submission-status";
import type { DataIssueReasonCategory, DataIssueReportCreateResponse } from "@/lib/types";

export interface DataIssueReportModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  submissions: SubmissionSummary[];
  initialSubmissionId?: number | null;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (result: DataIssueReportCreateResponse) => void;
}

const REASON_OPTIONS: readonly DataIssueReasonCategory[] = [
  "wrong_output",
  "invalid_input",
  "time_limit",
  "spj_needed",
  "other",
];

const REASON_LABELS_ZH: Readonly<Record<DataIssueReasonCategory, string>> = {
  wrong_output: "标准输出有误",
  invalid_input: "输入数据不合法",
  time_limit: "时间限制过紧",
  spj_needed: "需要 SPJ 自定义评测",
  other: "其他数据问题",
};

export function DataIssueReportModal({
  open,
  problemCode,
  problemTitle,
  submissions,
  initialSubmissionId = null,
  actingOrgId,
  onClose,
  onSubmitted,
}: DataIssueReportModalProps) {
  const [submissionIdInput, setSubmissionIdInput] = useState("");
  const [reasonCategory, setReasonCategory] = useState<DataIssueReasonCategory>("wrong_output");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setSubmissionIdInput(initialSubmissionId !== null ? String(initialSubmissionId) : "");
    setReasonCategory("wrong_output");
    setDescription("");
    setError(null);
  }, [initialSubmissionId, open]);

  useEffect(() => {
    if (!open || submissionIdInput) {
      return;
    }
    if (submissions.length > 0) {
      setSubmissionIdInput(String(submissions[0].id));
    }
  }, [open, submissionIdInput, submissions]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, submitting, onClose]);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsedSubId = Number.parseInt(submissionIdInput.trim(), 10);
    if (!Number.isInteger(parsedSubId) || parsedSubId <= 0) {
      setError("请选择或输入有效的提交 ID");
      return;
    }
    const cleanedDesc = description.trim();
    if (!cleanedDesc) {
      setError("请描述发现的测试数据问题");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await createDataIssueReport(
        problemCode,
        {
          submission_id: parsedSubId,
          reason_category: reasonCategory,
          description: cleanedDesc,
        },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "提交数据报错失败，请稍后重试"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          key="data-issue-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="数据报错"
          data-testid="data-issue-report-modal"
          onClick={(event) => {
            if (event.target === event.currentTarget && !submitting) {
              onClose();
            }
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 8 }}
            transition={APPLE_SPRING_DEFAULT}
            onClick={(event) => event.stopPropagation()}
            className="apple-glass-thick w-full max-w-[540px] overflow-hidden rounded-[24px] border shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex items-start justify-between gap-3 border-b border-[var(--apple-glass-border)] px-6 py-4">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <Flag className="h-4 w-4 text-[var(--apple-orange)]" strokeWidth={1.8} />
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    数据报错
                  </h2>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <AppleBadge tone="blue" className="font-mono">
                    {problemCode}
                  </AppleBadge>
                  <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                    {problemTitle}
                  </span>
                </div>
              </div>
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={submitting}
                aria-label="关闭数据报错窗口"
                onClick={onClose}
              >
                <X className="h-4 w-4" strokeWidth={1.8} />
                <span>关闭</span>
              </AppleButton>
            </div>

            <form
              className="space-y-4 px-6 py-5"
              onSubmit={(event) => void handleSubmit(event)}
            >
              {error ? (
                <div
                  role="alert"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {error}
                </div>
              ) : null}

              <div className="space-y-1.5">
                <label
                  htmlFor="data-issue-submission-id"
                  className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                >
                  关联提交记录
                </label>
                {submissions.length > 0 ? (
                  <select
                    id="data-issue-submission-id"
                    data-testid="data-issue-submission-select"
                    value={submissionIdInput}
                    onChange={(event) => setSubmissionIdInput(event.target.value)}
                    className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 font-mono text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  >
                    {submissions.map((sub) => (
                      <option key={sub.id} value={String(sub.id)}>
                        #{sub.id} · {formatSubmissionStatusZh(sub.verdict, sub.status)} ·{" "}
                        {sub.language}（数据包 v{sub.bundle_version}）
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    id="data-issue-submission-id"
                    inputMode="numeric"
                    placeholder="请输入关联的提交 ID"
                    data-testid="data-issue-submission-input"
                    value={submissionIdInput}
                    onChange={(event) => setSubmissionIdInput(event.target.value)}
                    className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  />
                )}
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="data-issue-reason"
                  className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                >
                  问题类型
                </label>
                <select
                  id="data-issue-reason"
                  data-testid="data-issue-reason-select"
                  value={reasonCategory}
                  onChange={(event) =>
                    setReasonCategory(event.target.value as DataIssueReasonCategory)
                  }
                  className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                >
                  {REASON_OPTIONS.map((cat) => (
                    <option key={cat} value={cat}>
                      {REASON_LABELS_ZH[cat]}
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="data-issue-description"
                  className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                >
                  详细说明
                </label>
                <textarea
                  id="data-issue-description"
                  rows={4}
                  placeholder="请说明异常测试点、数据范围冲突或预期输出差异"
                  data-testid="data-issue-description-input"
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                  className="w-full resize-y rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                />
              </div>

              <div className="flex items-center justify-end gap-2 pt-2">
                <AppleButton variant="secondary" disabled={submitting} onClick={onClose}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  disabled={submitting}
                  data-testid="data-issue-submit-btn"
                >
                  {submitting ? "正在提交..." : "提交报错"}
                </AppleButton>
              </div>
            </form>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
