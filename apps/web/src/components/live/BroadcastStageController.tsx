"use client";

import { AnimatePresence, motion } from "motion/react";
import { ChevronDown, ChevronUp, Radio, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  formatStageAuthorLabelZh,
  formatStageModeShortZh,
  formatStageModeZh,
} from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY, APPLE_TAP_SCALE } from "@/components/ui/motion-presets";
import type {
  LiveBroadcastStage,
  LiveRosterShare,
  StageMode,
} from "@/lib/live-session-domain";

export interface BroadcastStageControllerProps {
  stage: LiveBroadcastStage;
  roster: readonly LiveRosterShare[];
  focusedStudentId: number | null;
  onSetStage: (
    mode: StageMode,
    options?: { studentId?: number | null; anonymous?: boolean },
  ) => void;
}

export function BroadcastStageController({
  stage,
  roster,
  focusedStudentId,
  onSetStage,
}: BroadcastStageControllerProps) {
  const [open, setOpen] = useState(false);
  const [selectedStudentId, setSelectedStudentId] = useState<number | null>(
    stage.student_id ?? focusedStudentId ?? roster[0]?.student_id ?? null,
  );
  const [anonymous, setAnonymous] = useState<boolean>(stage.anonymous);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setAnonymous(stage.anonymous);
  }, [stage.anonymous]);

  useEffect(() => {
    if (stage.student_id !== null) {
      setSelectedStudentId(stage.student_id);
      return;
    }
    if (
      selectedStudentId !== null &&
      roster.some((item) => item.student_id === selectedStudentId)
    ) {
      return;
    }
    if (
      focusedStudentId !== null &&
      roster.some((item) => item.student_id === focusedStudentId)
    ) {
      setSelectedStudentId(focusedStudentId);
      return;
    }
    setSelectedStudentId(roster[0]?.student_id ?? null);
  }, [focusedStudentId, roster, selectedStudentId, stage.student_id]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onPointerDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const isOnAir = stage.mode !== "idle";
  const resolvedTargetId =
    selectedStudentId ?? stage.student_id ?? focusedStudentId ?? roster[0]?.student_id ?? null;

  const handleSelectMode = (nextMode: StageMode) => {
    if (nextMode === "showcase_code" || nextMode === "split") {
      if (resolvedTargetId === null) {
        return;
      }
      onSetStage(nextMode, { studentId: resolvedTargetId, anonymous });
      return;
    }
    onSetStage(nextMode);
  };

  const handleToggleAnonymous = (nextAnonymous: boolean) => {
    setAnonymous(nextAnonymous);
    if (
      (stage.mode === "showcase_code" || stage.mode === "split") &&
      stage.student_id !== null
    ) {
      onSetStage(stage.mode, {
        studentId: stage.student_id,
        anonymous: nextAnonymous,
      });
    }
  };

  return (
    <div className="relative" ref={wrapRef}>
      <motion.button
        type="button"
        whileTap={APPLE_TAP_SCALE}
        transition={APPLE_SPRING_SNAPPY}
        data-testid="broadcast-stage-pill"
        data-stage-mode={stage.mode}
        data-stage-anonymous={stage.anonymous ? "true" : "false"}
        onClick={() => setOpen((prev) => !prev)}
        className={`inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full border px-3 text-[13px] font-medium whitespace-nowrap transition-colors ${
          isOnAir
            ? "border-[#be123c] bg-[#be123c] text-white shadow-[0_2px_10px_rgba(190,18,60,0.3)] hover:bg-[#9f1239]"
            : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
        }`}
      >
        {isOnAir ? (
          <span className="h-2 w-2 rounded-full bg-white shadow-[0_0_0_2px_rgba(255,255,255,0.35)]" />
        ) : (
          <Radio className="h-3.5 w-3.5 text-[var(--apple-ink-secondary)]" strokeWidth={1.8} />
        )}
        <span>
          广播舞台：{formatStageModeShortZh(stage.mode)}
          {stage.anonymous && (stage.mode === "showcase_code" || stage.mode === "split")
            ? "（匿名）"
            : ""}
        </span>
        {open ? (
          <ChevronUp className="h-3.5 w-3.5 opacity-80" strokeWidth={2} />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 opacity-80" strokeWidth={2} />
        )}
      </motion.button>

      <AnimatePresence>
        {open ? (
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: -6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={APPLE_SPRING_SNAPPY}
            style={{ transformOrigin: "top right" }}
            role="dialog"
            aria-label="广播舞台控制"
            data-testid="broadcast-stage-popover"
            className="apple-glass absolute right-0 z-40 mt-2 flex w-[340px] max-w-[calc(100vw-2rem)] flex-col gap-3 rounded-2xl p-4 shadow-[var(--apple-shadow-float)]"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[14px] font-semibold text-[var(--apple-ink)]">
                <Radio className="h-4 w-4 text-[#be123c] dark:text-[#fb7185]" strokeWidth={1.8} />
                <span>广播舞台（全班视图）</span>
              </div>
              <AppleButton
                type="button"
                variant="ghost"
                size="sm"
                aria-label="关闭广播舞台控制"
                onClick={() => setOpen(false)}
                className="!h-7 !px-2"
              >
                <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>关闭</span>
              </AppleButton>
            </div>

            <div
              data-testid="broadcast-stage-summary"
              className="rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2 text-[12.5px] text-[var(--apple-ink-secondary)]"
            >
              学生端当前画面：
              <strong className="font-semibold text-[var(--apple-ink)]">
                {formatStageModeZh(stage.mode)}
                {stage.mode === "showcase_code" || stage.mode === "split"
                  ? ` · ${formatStageAuthorLabelZh(stage)}`
                  : ""}
              </strong>
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              {(["idle", "whiteboard", "showcase_code", "split"] as const).map((mode) => {
                const needsStudent = mode === "showcase_code" || mode === "split";
                const disabled = needsStudent && resolvedTargetId === null;
                const active = stage.mode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    data-testid={`broadcast-mode-${mode}`}
                    disabled={disabled}
                    onClick={() => handleSelectMode(mode)}
                    className={`cursor-pointer rounded-xl border px-3 py-2 text-[12.5px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                      active
                        ? mode === "idle"
                          ? "border-transparent bg-[var(--apple-blue-solid)] text-white shadow-[0_2px_8px_rgba(0,113,227,0.25)] hover:bg-[var(--apple-blue-solid-hover)]"
                          : "border-transparent bg-[#be123c] text-white shadow-[0_2px_8px_rgba(190,18,60,0.28)] hover:bg-[#9f1239]"
                        : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                    }`}
                  >
                    {formatStageModeZh(mode)}
                  </button>
                );
              })}
            </div>

            <label className="flex flex-col gap-1.5 text-[12.5px]">
              <span className="font-medium text-[var(--apple-ink-secondary)]">演示学生</span>
              <select
                data-testid="broadcast-student-select"
                value={resolvedTargetId !== null ? String(resolvedTargetId) : ""}
                disabled={roster.length === 0}
                onChange={(event) => {
                  const nextId = Number.parseInt(event.target.value, 10);
                  if (Number.isInteger(nextId) && nextId > 0) {
                    setSelectedStudentId(nextId);
                    if (stage.mode === "showcase_code" || stage.mode === "split") {
                      onSetStage(stage.mode, { studentId: nextId, anonymous });
                    }
                  }
                }}
                className="h-9 w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {roster.length === 0 ? (
                  <option value="">暂无共享代码的学生</option>
                ) : (
                  roster.map((item) => (
                    <option key={item.student_id} value={String(item.student_id)}>
                      {item.display_name} ({item.username})
                    </option>
                  ))
                )}
              </select>
            </label>

            <label className="flex cursor-pointer items-center justify-between gap-2 border-t border-[var(--apple-glass-border)] pt-3 text-[13px] font-medium text-[var(--apple-ink)]">
              <span>匿名演示（隐藏学生身份）</span>
              <input
                type="checkbox"
                data-testid="broadcast-anonymous-toggle"
                checked={anonymous}
                onChange={(event) => handleToggleAnonymous(event.target.checked)}
                className="h-4 w-4 accent-[var(--apple-blue)]"
              />
            </label>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}
