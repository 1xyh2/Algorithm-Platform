"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowUpRight, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { ApiClientError, createTeachPromotionRequest, getLocalizedApiError } from "@/lib/api-client";
import { CONSOLE_BANNER_TONES, CONSOLE_ICON_TONES } from "@/lib/console-contrast";
import type { PromotionRequestItem } from "@/lib/types";

export interface PromotionRequestModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (request: PromotionRequestItem) => void;
}

export function PromotionRequestModal({
  open,
  problemCode,
  problemTitle,
  actingOrgId,
  onClose,
  onSubmitted,
}: PromotionRequestModalProps) {
  const [requestNote, setRequestNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setRequestNote("");
    setError(null);
  }, [open, problemCode]);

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
    setSubmitting(true);
    setError(null);
    try {
      const created = await createTeachPromotionRequest(
        problemCode,
        { request_note: requestNote.trim() || null },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      const baseMsg = getLocalizedApiError(err, "提交公开题库审核申请失败");
      setError(err instanceof ApiClientError && err.code ? `${baseMsg} (${err.code})` : baseMsg);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          key="promotion-modal-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="提交公开题库审核"
          data-testid="promotion-request-modal"
          onClick={(event) => {
            if (event.target === event.currentTarget && !submitting) {
              onClose();
            }
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-sm"
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: 12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 8 }}
            transition={APPLE_SPRING_DEFAULT}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-[500px] rounded-[24px] border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] p-6 shadow-[var(--apple-shadow-float)]"
          >
            <div className="mb-4 flex items-start justify-between gap-3">
              <div className="space-y-1.5">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <ArrowUpRight className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    提交公开题库审核
                  </h2>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <AppleBadge tone="blue" className="font-mono">
                    {problemCode}
                  </AppleBadge>
                  <span className="text-[13.5px] font-medium text-[var(--apple-ink-secondary)]">
                    {problemTitle}
                  </span>
                </div>
              </div>
              <AppleButton
                variant="ghost"
                size="sm"
                disabled={submitting}
                aria-label="关闭窗口"
                onClick={onClose}
              >
                <X className="h-4 w-4" strokeWidth={1.8} />
              </AppleButton>
            </div>

            {error ? (
              <div
                role="alert"
                className={`mb-4 rounded-2xl px-4 py-3 text-[13.5px] font-medium ${CONSOLE_BANNER_TONES.red}`}
              >
                {error}
              </div>
            ) : null}

            <form className="space-y-4" onSubmit={(event) => void handleSubmit(event)}>
              <div className="space-y-1.5">
                <label
                  htmlFor="promotion-request-note"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  审核备注（可选）
                </label>
                <textarea
                  id="promotion-request-note"
                  rows={3}
                  placeholder="补充题目来源、难度说明或数据校验情况"
                  data-testid="promotion-request-note-input"
                  value={requestNote}
                  onChange={(event) => setRequestNote(event.target.value)}
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]"
                />
              </div>

              <div className="flex items-center justify-end gap-2.5">
                <AppleButton variant="secondary" size="md" disabled={submitting} onClick={onClose}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={submitting}
                  data-testid="promotion-request-submit-btn"
                >
                  {submitting ? "提交中..." : "提交审核"}
                </AppleButton>
              </div>
            </form>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
