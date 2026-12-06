"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowUpRight, ClipboardCheck, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { LiveBadge } from "@/components/live/LiveBadge";
import {
  LIVE_BANNER_TONE_CLASSES,
  formatAttendanceStatusZh,
} from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { getLocalizedApiError } from "@/lib/api-client";
import { fetchTeachAttendanceSessionDetail } from "@/lib/attendance-api";
import type { AttendanceSessionDetail } from "@/lib/attendance-types";
import { createLinkedAttendanceSession } from "@/lib/live-session-api";

export interface LinkedAttendanceModalProps {
  open: boolean;
  liveSessionPublicId: string;
  liveSessionTitle: string | null;
  linkedAttendanceId: number | null;
  initialAttendance: AttendanceSessionDetail | null;
  actingOrgId?: number | null;
  onClose: () => void;
  onAttendanceCreated: (detail: AttendanceSessionDetail) => void;
}

export function LinkedAttendanceModal({
  open,
  liveSessionPublicId,
  liveSessionTitle,
  linkedAttendanceId,
  initialAttendance,
  actingOrgId,
  onClose,
  onAttendanceCreated,
}: LinkedAttendanceModalProps) {
  const [attendance, setAttendance] = useState<AttendanceSessionDetail | null>(initialAttendance);
  const [loading, setLoading] = useState(false);
  const [title, setTitle] = useState(liveSessionTitle ?? "");
  const [durationMinutes, setDurationMinutes] = useState("10");
  const [lateGraceMinutes, setLateGraceMinutes] = useState("2");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setAttendance(initialAttendance);
  }, [initialAttendance]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || initialAttendance || linkedAttendanceId === null) {
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    fetchTeachAttendanceSessionDetail(linkedAttendanceId, actingOrgId, controller.signal)
      .then((detail) => {
        if (!controller.signal.aborted) {
          setAttendance(detail);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(getLocalizedApiError(err, "加载课堂点名信息失败"));
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, [actingOrgId, initialAttendance, linkedAttendanceId, open]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const duration = Math.min(240, Math.max(1, Number.parseInt(durationMinutes, 10) || 10));
      const grace = Math.min(120, Math.max(0, Number.parseInt(lateGraceMinutes, 10) || 0));
      const created = await createLinkedAttendanceSession(
        liveSessionPublicId,
        {
          title: title.trim() || null,
          duration_minutes: duration,
          late_grace_minutes: grace,
        },
        actingOrgId,
      );
      setAttendance(created);
      onAttendanceCreated(created);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发起关联课堂点名失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const statusMeta = attendance ? formatAttendanceStatusZh(attendance.status) : null;

  return (
    <AnimatePresence>
      {open ? (
        <motion.div
          key="linked-attendance-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          role="dialog"
          aria-modal="true"
          aria-label="关联课堂点名"
          data-testid="linked-attendance-modal"
          onClick={onClose}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 6 }}
            transition={APPLE_SPRING_SNAPPY}
            onClick={(event) => event.stopPropagation()}
            className="apple-glass-thick flex w-full max-w-[480px] flex-col gap-4 rounded-[24px] border border-[var(--apple-glass-border)] p-6 shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span className="inline-flex h-9 w-9 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                  <ClipboardCheck className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  课堂点名
                </h2>
              </div>
              <AppleButton
                type="button"
                variant="secondary"
                size="sm"
                onClick={onClose}
              >
                <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>关闭</span>
              </AppleButton>
            </div>

            {error ? (
              <div
                role="alert"
                className={`rounded-2xl border px-4 py-3 text-[13px] font-medium ${LIVE_BANNER_TONE_CLASSES.red}`}
              >
                {error}
              </div>
            ) : null}

            {loading ? (
              <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[13.5px] text-[var(--apple-ink-secondary)]">
                正在加载点名状态...
              </div>
            ) : attendance && statusMeta ? (
              <div
                data-testid="linked-attendance-status"
                className="flex flex-col gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
              >
                <div className="flex items-center justify-between gap-2">
                  <strong className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                    {attendance.title || `点名 #${attendance.id}`}
                  </strong>
                  <LiveBadge tone={statusMeta.tone}>{statusMeta.label}</LiveBadge>
                </div>

                <div className="flex items-baseline justify-between gap-3 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5">
                  <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                    签到码
                  </span>
                  <strong
                    data-testid="linked-attendance-code"
                    className="apple-tabular font-mono text-[22px] font-bold tracking-[0.18em] text-[#0055b3] dark:text-[#93c5fd]"
                  >
                    {attendance.checkin_code}
                  </strong>
                </div>

                <div className="apple-tabular flex flex-wrap items-center gap-2 text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                  <LiveBadge tone="green">出勤 {attendance.counts.present}</LiveBadge>
                  <LiveBadge tone="orange">迟到 {attendance.counts.late}</LiveBadge>
                  <LiveBadge tone="blue">请假 {attendance.counts.excused}</LiveBadge>
                  <LiveBadge tone="red">缺勤 {attendance.counts.absent}</LiveBadge>
                  <LiveBadge tone="neutral">共 {attendance.counts.total_students} 人</LiveBadge>
                </div>

                <div>
                  <Link
                    href="/teach/attendance"
                    className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[12.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                  >
                    <span>查看完整点名册</span>
                    <ArrowUpRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                  </Link>
                </div>
              </div>
            ) : null}

            <form onSubmit={(event) => void handleSubmit(event)} className="flex flex-col gap-3.5">
              <label className="flex flex-col gap-1.5 text-[13px]">
                <span className="font-medium text-[var(--apple-ink-secondary)]">
                  点名标题（可选）
                </span>
                <input
                  type="text"
                  data-testid="attendance-title-input"
                  value={title}
                  placeholder="例如：课堂签到"
                  onChange={(event) => setTitle(event.target.value)}
                  className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
              </label>

              <div className="grid grid-cols-2 gap-3">
                <label className="flex flex-col gap-1.5 text-[13px]">
                  <span className="font-medium text-[var(--apple-ink-secondary)]">
                    有效时长（分钟）
                  </span>
                  <input
                    type="number"
                    min={1}
                    max={240}
                    data-testid="attendance-duration-input"
                    value={durationMinutes}
                    onChange={(event) => setDurationMinutes(event.target.value)}
                    className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                  />
                </label>

                <label className="flex flex-col gap-1.5 text-[13px]">
                  <span className="font-medium text-[var(--apple-ink-secondary)]">
                    迟到宽限（分钟）
                  </span>
                  <input
                    type="number"
                    min={0}
                    max={120}
                    data-testid="attendance-grace-input"
                    value={lateGraceMinutes}
                    onChange={(event) => setLateGraceMinutes(event.target.value)}
                    className="apple-tabular h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                  />
                </label>
              </div>

              <div className="mt-1 flex items-center justify-end gap-2">
                <AppleButton type="button" variant="secondary" size="md" onClick={onClose}>
                  取消
                </AppleButton>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  data-testid="create-linked-attendance-submit"
                  disabled={submitting}
                >
                  {submitting ? "正在发起..." : "发起课堂点名"}
                </AppleButton>
              </div>
            </form>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}
