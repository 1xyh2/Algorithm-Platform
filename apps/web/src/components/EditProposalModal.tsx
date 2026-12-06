"use client";

import { AnimatePresence, motion } from "motion/react";
import { FilePenLine, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { createTeachEditProposal, getLocalizedApiError } from "@/lib/api-client";
import type { EditProposalItem, EditProposalType, ProblemDifficulty } from "@/lib/types";

export interface EditProposalModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  initialTimeLimitMs?: number;
  initialMemoryLimitKb?: number;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (proposal: EditProposalItem) => void;
}

const PROPOSAL_TYPES: readonly EditProposalType[] = [
  "statement",
  "limits",
  "testdata_note",
  "general",
];

const PROPOSAL_TYPE_LABELS_ZH: Readonly<Record<EditProposalType, string>> = {
  statement: "题面修订",
  limits: "时空限制调整",
  tags: "题目标签",
  testdata_note: "测试数据备注",
  general: "常规属性修订",
};

export function EditProposalModal({
  open,
  problemCode,
  problemTitle,
  initialTimeLimitMs = 1000,
  initialMemoryLimitKb = 262144,
  actingOrgId,
  onClose,
  onSubmitted,
}: EditProposalModalProps) {
  const [proposalType, setProposalType] = useState<EditProposalType>("statement");
  const [summary, setSummary] = useState("");
  const [lang, setLang] = useState("zh");
  const [title, setTitle] = useState("");
  const [descriptionMd, setDescriptionMd] = useState("");
  const [timeLimitMs, setTimeLimitMs] = useState(String(initialTimeLimitMs));
  const [memoryLimitKb, setMemoryLimitKb] = useState(String(initialMemoryLimitKb));
  const [note, setNote] = useState("");
  const [difficulty, setDifficulty] = useState<ProblemDifficulty | "">("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setProposalType("statement");
    setSummary("");
    setLang("zh");
    setTitle(problemTitle);
    setDescriptionMd("");
    setTimeLimitMs(String(initialTimeLimitMs));
    setMemoryLimitKb(String(initialMemoryLimitKb));
    setNote("");
    setDifficulty("");
    setError(null);
  }, [initialMemoryLimitKb, initialTimeLimitMs, open, problemTitle]);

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
    const cleanedSummary = summary.trim();
    if (!cleanedSummary) {
      setError("请填写修订摘要");
      return;
    }

    let patchJson: Record<string, unknown>;
    if (proposalType === "statement") {
      patchJson = { lang: lang.trim().toLowerCase() || "zh" };
      if (title.trim()) {
        patchJson.title = title.trim();
      }
      if (descriptionMd.trim()) {
        patchJson.description_md = descriptionMd;
      }
      if (Object.keys(patchJson).length <= 1) {
        setError("请填写修订后的标题或题目描述");
        return;
      }
    } else if (proposalType === "limits") {
      const parsedTime = Number.parseInt(timeLimitMs.trim(), 10);
      const parsedMem = Number.parseInt(memoryLimitKb.trim(), 10);
      if (!Number.isInteger(parsedTime) || parsedTime < 100 || parsedTime > 30000) {
        setError("时间限制需在 100 至 30000 ms 之间");
        return;
      }
      if (!Number.isInteger(parsedMem) || parsedMem < 16384 || parsedMem > 2097152) {
        setError("内存限制需在 16384 至 2097152 KiB 之间");
        return;
      }
      patchJson = { time_limit_ms: parsedTime, memory_limit_kb: parsedMem };
    } else if (proposalType === "testdata_note") {
      if (!note.trim()) {
        setError("请填写测试数据备注内容");
        return;
      }
      patchJson = { note: note.trim() };
    } else {
      patchJson = {};
      if (note.trim()) {
        patchJson.note = note.trim();
      }
      if (difficulty) {
        patchJson.difficulty = difficulty;
      }
      if (Object.keys(patchJson).length === 0) {
        setError("请填写备注说明或选择新的难度");
        return;
      }
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await createTeachEditProposal(
        problemCode,
        {
          proposal_type: proposalType,
          summary: cleanedSummary,
          patch_json: patchJson,
        },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "提交修订建议失败，请稍后重试"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          key="edit-proposal-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="提交修订建议"
          data-testid="edit-proposal-modal"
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
            className="apple-glass-thick flex max-h-[90vh] w-full max-w-[600px] flex-col overflow-hidden rounded-[24px] border shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex items-start justify-between gap-3 border-b border-[var(--apple-glass-border)] px-6 py-4">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <FilePenLine className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    提交公开题目修订建议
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
                aria-label="关闭修订建议窗口"
                onClick={onClose}
              >
                <X className="h-4 w-4" strokeWidth={1.8} />
                <span>关闭</span>
              </AppleButton>
            </div>

            <form
              className="space-y-4 overflow-y-auto px-6 py-5"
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

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label
                    htmlFor="proposal-type"
                    className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                  >
                    修订类型
                  </label>
                  <select
                    id="proposal-type"
                    data-testid="edit-proposal-type-select"
                    value={proposalType}
                    onChange={(event) => setProposalType(event.target.value as EditProposalType)}
                    className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  >
                    {PROPOSAL_TYPES.map((t) => (
                      <option key={t} value={t}>
                        {PROPOSAL_TYPE_LABELS_ZH[t]}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="proposal-summary"
                    className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                  >
                    变更摘要
                  </label>
                  <input
                    id="proposal-summary"
                    maxLength={255}
                    placeholder="例如：修正数据范围笔误"
                    data-testid="edit-proposal-summary-input"
                    value={summary}
                    onChange={(event) => setSummary(event.target.value)}
                    className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  />
                </div>
              </div>

              {proposalType === "statement" ? (
                <>
                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <label
                        htmlFor="proposal-lang"
                        className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                      >
                        题面语言
                      </label>
                      <select
                        id="proposal-lang"
                        value={lang}
                        onChange={(event) => setLang(event.target.value)}
                        className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                      >
                        <option value="zh">中文 (ZH)</option>
                        <option value="en">英文 (EN)</option>
                        <option value="ja">日文 (JA)</option>
                      </select>
                    </div>

                    <div className="space-y-1.5">
                      <label
                        htmlFor="proposal-title"
                        className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                      >
                        修订后标题
                      </label>
                      <input
                        id="proposal-title"
                        data-testid="edit-proposal-title-input"
                        value={title}
                        onChange={(event) => setTitle(event.target.value)}
                        className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                      />
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="proposal-desc"
                      className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                    >
                      修订后题目描述（选填）
                    </label>
                    <textarea
                      id="proposal-desc"
                      rows={5}
                      placeholder="留空则保持当前题目描述不变"
                      data-testid="edit-proposal-description-input"
                      value={descriptionMd}
                      onChange={(event) => setDescriptionMd(event.target.value)}
                      className="w-full resize-y rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 font-mono text-[13px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </div>
                </>
              ) : proposalType === "limits" ? (
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="proposal-time-ms"
                      className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                    >
                      时间限制 (ms)
                    </label>
                    <input
                      id="proposal-time-ms"
                      inputMode="numeric"
                      data-testid="edit-proposal-time-input"
                      value={timeLimitMs}
                      onChange={(event) => setTimeLimitMs(event.target.value)}
                      className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="proposal-mem-kb"
                      className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                    >
                      内存限制 (KiB)
                    </label>
                    <input
                      id="proposal-mem-kb"
                      inputMode="numeric"
                      data-testid="edit-proposal-memory-input"
                      value={memoryLimitKb}
                      onChange={(event) => setMemoryLimitKb(event.target.value)}
                      className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </div>
                </div>
              ) : proposalType === "testdata_note" ? (
                <div className="space-y-1.5">
                  <label
                    htmlFor="proposal-note"
                    className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                  >
                    测试数据调整说明
                  </label>
                  <textarea
                    id="proposal-note"
                    rows={4}
                    placeholder="请向超级管理员说明建议调整的测试数据细节"
                    data-testid="edit-proposal-note-input"
                    value={note}
                    onChange={(event) => setNote(event.target.value)}
                    className="w-full resize-y rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  />
                </div>
              ) : (
                <>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="proposal-difficulty"
                      className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                    >
                      建议难度（选填）
                    </label>
                    <select
                      id="proposal-difficulty"
                      value={difficulty}
                      onChange={(event) => setDifficulty(event.target.value as ProblemDifficulty | "")}
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    >
                      <option value="">保持不变</option>
                      <option value="easy">简单</option>
                      <option value="medium">中等</option>
                      <option value="hard">困难</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="proposal-general-note"
                      className="block text-[13px] font-semibold text-[var(--apple-ink)]"
                    >
                      补充说明
                    </label>
                    <textarea
                      id="proposal-general-note"
                      rows={3}
                      placeholder="填写具体修订建议"
                      value={note}
                      onChange={(event) => setNote(event.target.value)}
                      className="w-full resize-y rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </div>
                </>
              )}

              <div className="flex items-center justify-end gap-2 pt-2">
                <AppleButton variant="secondary" disabled={submitting} onClick={onClose}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  disabled={submitting}
                  data-testid="edit-proposal-submit-btn"
                >
                  {submitting ? "正在提交..." : "提交修订建议"}
                </AppleButton>
              </div>
            </form>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
