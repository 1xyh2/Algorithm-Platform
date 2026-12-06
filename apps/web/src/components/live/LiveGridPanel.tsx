"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  Hand,
  Monitor,
  Radio,
  Square,
  UserPlus,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { CodeHighlightLines } from "@/components/live/CodeHighlightLines";
import { LiveBadge } from "@/components/live/LiveBadge";
import { LIVE_DANGER_SOFT_BUTTON_CLASS } from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  formatSubmissionStatusZh,
  getSubmissionBadgeTone,
} from "@/lib/submission-status";
import type {
  GridFilterMode,
  GridViewResult,
  LiveAnnotation,
  LiveBroadcastStage,
  LiveCodeSnapshot,
  LiveRosterShare,
} from "@/lib/live-session-domain";
import type { ClassStudentMember } from "@/lib/types";

export interface LiveGridPanelProps {
  gridView: GridViewResult;
  filter: GridFilterMode;
  focusedStudentId: number | null;
  stage: LiveBroadcastStage;
  codeByStudentId: Readonly<Record<number, LiveCodeSnapshot>>;
  annotationsByStudentId: Readonly<Record<number, LiveAnnotation[]>>;
  classStudents: readonly ClassStudentMember[];
  onFilterChange: (next: GridFilterMode) => void;
  onPageChange: (nextPage: number) => void;
  onFocusStudent: (studentId: number) => void;
  onShowcaseStudent: (studentId: number, anonymous: boolean) => void;
  onForceStopStudent: (studentId: number) => void;
  onInviteStudent: (studentId: number, message?: string) => void;
}

const GRID_COLUMNS_CLASS: Record<GridViewResult["scaleMode"], string> = {
  empty: "grid-cols-1",
  single: "grid-cols-1",
  grid_3x2: "grid-cols-1 md:grid-cols-2 xl:grid-cols-3",
  grid_4x3: "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4",
};

const PREVIEW_HEIGHT_CLASS: Record<GridViewResult["scaleMode"], string> = {
  empty: "min-h-[140px] max-h-[180px] text-[11.5px]",
  single: "min-h-[300px] max-h-[460px] overflow-auto text-[12.5px]",
  grid_3x2: "min-h-[132px] max-h-[164px] overflow-hidden text-[11.5px]",
  grid_4x3: "min-h-[98px] max-h-[116px] overflow-hidden text-[11px]",
};

export function LiveGridPanel({
  gridView,
  filter,
  focusedStudentId,
  stage,
  codeByStudentId,
  annotationsByStudentId,
  classStudents,
  onFilterChange,
  onPageChange,
  onFocusStudent,
  onShowcaseStudent,
  onForceStopStudent,
  onInviteStudent,
}: LiveGridPanelProps) {
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteMessage, setInviteMessage] = useState("");
  const [recentlyInvitedIds, setRecentlyInvitedIds] = useState<Record<number, boolean>>({});
  const inviteWrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!inviteOpen) {
      return;
    }
    const onPointerDown = (event: MouseEvent) => {
      if (inviteWrapRef.current && !inviteWrapRef.current.contains(event.target as Node)) {
        setInviteOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setInviteOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [inviteOpen]);

  const sharingIds = new Set(gridView.filtered.map((item) => item.student_id));
  for (const item of gridView.visibleItems) {
    sharingIds.add(item.student_id);
  }
  const activeClassStudents = classStudents.filter((stu) => stu.status === "active");
  const previewMaxLines =
    gridView.scaleMode === "single" ? 18 : gridView.scaleMode === "grid_4x3" ? 6 : 9;

  const handleInvite = (studentId: number) => {
    onInviteStudent(studentId, inviteMessage.trim() || undefined);
    setRecentlyInvitedIds((prev) => ({ ...prev, [studentId]: true }));
  };

  const filterTabs: Array<{ value: GridFilterMode; label: string }> = [
    { value: "all", label: `全部（${gridView.counts.all}）` },
    { value: "hand_raised", label: `已举手（${gridView.counts.hand_raised}）` },
    { value: "not_ac", label: `未 AC（${gridView.counts.not_ac}）` },
    { value: "typing", label: `输入中（${gridView.counts.typing}）` },
  ];

  return (
    <div
      className="relative flex min-h-0 flex-1 flex-col lg:overflow-hidden"
      data-testid="live-grid-panel"
    >
      <div className="apple-glass-thick flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-glass-border)] px-4 py-2">
        <div className="flex flex-wrap items-center gap-2.5">
          <div
            role="tablist"
            aria-label="学生代码筛选"
            className="inline-flex flex-wrap items-center gap-0.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
          >
            {filterTabs.map((tab) => {
              const active = filter === tab.value;
              return (
                <button
                  key={tab.value}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`grid-filter-${tab.value}`}
                  onClick={() => onFilterChange(tab.value)}
                  className={`apple-tabular cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                    active
                      ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                      : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>
          <LiveBadge tone="neutral">已订阅 {gridView.visibleStudentIds.length}/12</LiveBadge>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {gridView.totalPages > 1 ? (
            <div className="flex items-center gap-1.5" data-testid="grid-pagination">
              <span className="apple-tabular text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                第 {gridView.page} / {gridView.totalPages} 页
              </span>
              <AppleButton
                type="button"
                variant="secondary"
                size="sm"
                data-testid="grid-page-prev"
                disabled={gridView.page <= 1}
                onClick={() => onPageChange(gridView.page - 1)}
                className="!h-7 !px-2.5"
              >
                <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>上一页</span>
              </AppleButton>
              <AppleButton
                type="button"
                variant="secondary"
                size="sm"
                data-testid="grid-page-next"
                disabled={gridView.page >= gridView.totalPages}
                onClick={() => onPageChange(gridView.page + 1)}
                className="!h-7 !px-2.5"
              >
                <span>下一页</span>
                <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.8} />
              </AppleButton>
            </div>
          ) : null}

          <div className="relative" ref={inviteWrapRef}>
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              data-testid="grid-invite-menu-btn"
              onClick={() => setInviteOpen((prev) => !prev)}
            >
              <UserPlus className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>邀请共享（{activeClassStudents.length}）</span>
            </AppleButton>

            <AnimatePresence>
              {inviteOpen ? (
                <motion.div
                  initial={{ opacity: 0, scale: 0.95, y: -6 }}
                  animate={{ opacity: 1, scale: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.96, y: -4 }}
                  transition={APPLE_SPRING_SNAPPY}
                  style={{ transformOrigin: "top right" }}
                  role="dialog"
                  aria-label="邀请学生共享代码"
                  data-testid="grid-invite-popover"
                  className="apple-glass absolute right-0 z-30 mt-2 flex max-h-[340px] w-[320px] max-w-[calc(100vw-2rem)] flex-col gap-2.5 overflow-y-auto rounded-2xl p-3.5 shadow-[var(--apple-shadow-float)]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <strong className="text-[13.5px] font-semibold text-[var(--apple-ink)]">
                      邀请班级学生
                    </strong>
                    <AppleButton
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label="关闭邀请窗口"
                      onClick={() => setInviteOpen(false)}
                      className="!h-7 !px-2"
                    >
                      <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                      <span>关闭</span>
                    </AppleButton>
                  </div>

                  <input
                    type="text"
                    placeholder="附言（可选，例如：请分享一下思路）"
                    data-testid="grid-invite-message-input"
                    value={inviteMessage}
                    onChange={(event) => setInviteMessage(event.target.value)}
                    className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                  />

                  {activeClassStudents.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-4 text-center text-[13px] text-[var(--apple-ink-secondary)]"
                    >
                      当前班级暂无在校学生
                    </div>
                  ) : (
                    <div className="flex flex-col divide-y divide-[var(--apple-glass-border)]">
                      {activeClassStudents.map((stu) => {
                        const alreadySharing = sharingIds.has(stu.user_id);
                        const invited = Boolean(recentlyInvitedIds[stu.user_id]);
                        return (
                          <div
                            key={stu.user_id}
                            className="flex items-center justify-between gap-2 py-2"
                          >
                            <div className="min-w-0">
                              <div className="truncate text-[13px] font-semibold text-[var(--apple-ink)]">
                                {stu.display_name}
                              </div>
                              <div
                                data-ui-meta
                                className="truncate font-mono text-[11px] text-[var(--apple-ink-secondary)]"
                              >
                                {stu.username}
                              </div>
                            </div>
                            <AppleButton
                              type="button"
                              variant={alreadySharing ? "secondary" : "primary"}
                              size="sm"
                              data-testid={`invite-student-btn-${stu.user_id}`}
                              disabled={alreadySharing}
                              onClick={() => handleInvite(stu.user_id)}
                              className="!h-7 !px-2.5 !text-[12px]"
                            >
                              {alreadySharing ? "共享中" : invited ? "已邀请" : "邀请"}
                            </AppleButton>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </motion.div>
              ) : null}
            </AnimatePresence>
          </div>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {gridView.visibleItems.length === 0 ? (
          <div
            data-testid="live-grid-empty"
            data-ui-state="empty"
            className="apple-glass mx-auto flex min-h-[280px] max-w-[520px] flex-col items-center justify-center gap-4 rounded-[24px] p-8 text-center"
          >
            <span className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Monitor className="h-6 w-6" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              {gridView.counts.all === 0 ? "等待学生主动共享代码" : "当前筛选条件下暂无学生"}
            </h2>
            {gridView.counts.all === 0 && activeClassStudents.length > 0 ? (
              <AppleButton
                type="button"
                variant="primary"
                size="md"
                onClick={() => setInviteOpen(true)}
              >
                <UserPlus className="h-4 w-4" strokeWidth={1.8} />
                <span>邀请学生共享</span>
              </AppleButton>
            ) : gridView.counts.all > 0 ? (
              <AppleButton
                type="button"
                variant="secondary"
                size="md"
                onClick={() => onFilterChange("all")}
              >
                查看全部学生
              </AppleButton>
            ) : null}
          </div>
        ) : (
          <div
            className={`grid gap-3.5 ${GRID_COLUMNS_CLASS[gridView.scaleMode]}`}
            data-testid="live-student-grid"
            data-grid-scale={gridView.scaleMode}
          >
            {gridView.visibleItems.map((student: LiveRosterShare) => {
              const snapshot = codeByStudentId[student.student_id];
              const anns = annotationsByStudentId[student.student_id] ?? [];
              const isFocused = focusedStudentId === student.student_id;
              const isOnStage =
                (stage.mode === "showcase_code" || stage.mode === "split") &&
                stage.student_id === student.student_id;
              const isReconnecting = student.status === "reconnecting";

              const cardRing = isOnStage
                ? "border-[#e11d48] ring-2 ring-[#e11d48]/20"
                : isFocused
                  ? "border-[var(--apple-blue)] ring-2 ring-[var(--apple-blue)]/20"
                  : student.hand_raised
                    ? "border-[var(--apple-red)]/60"
                    : "border-[var(--apple-glass-border)] hover:border-[var(--apple-blue)]/60";

              return (
                <article
                  key={student.student_id}
                  data-testid={`live-grid-card-${student.student_id}`}
                  data-share-status={student.status}
                  data-hand-raised={student.hand_raised ? "true" : "false"}
                  onClick={() => onFocusStudent(student.student_id)}
                  className={`flex cursor-pointer flex-col overflow-hidden rounded-[18px] border-[1.5px] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-card)] transition-all ${cardRing} ${
                    isReconnecting ? "border-dashed opacity-70" : ""
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span className="truncate text-[13px] font-semibold text-[var(--apple-ink)]">
                        {student.display_name}
                      </span>
                      <span className="rounded-md bg-[var(--apple-surface-secondary)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--apple-ink-secondary)]">
                        {student.username}
                      </span>
                      {isOnStage ? (
                        <LiveBadge tone="onair">
                          <Radio className="h-3 w-3" strokeWidth={2} />
                          <span>广播中{stage.anonymous ? "（匿名）" : ""}</span>
                        </LiveBadge>
                      ) : null}
                      {student.takeover ? (
                        <LiveBadge tone="orange">
                          接管：{student.takeover.teacher_name}
                        </LiveBadge>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap items-center gap-1">
                      {student.latest_verdict ? (
                        <LiveBadge tone={getSubmissionBadgeTone(student.latest_verdict)}>
                          {formatSubmissionStatusZh(student.latest_verdict)}
                        </LiveBadge>
                      ) : null}
                      {student.hand_raised ? (
                        <LiveBadge tone="red">
                          <Hand className="h-3 w-3" strokeWidth={2} />
                          <span>已举手</span>
                        </LiveBadge>
                      ) : null}
                      {isReconnecting ? (
                        <LiveBadge tone="neutral">重连中</LiveBadge>
                      ) : null}
                    </div>
                  </div>

                  <div
                    className={`bg-[#15171c] px-2.5 py-2 font-mono leading-relaxed text-slate-200 ${PREVIEW_HEIGHT_CLASS[gridView.scaleMode]}`}
                  >
                    {snapshot ? (
                      <CodeHighlightLines
                        code={snapshot.code}
                        language={snapshot.language}
                        maxLines={previewMaxLines}
                      />
                    ) : (
                      <div data-ui-state="empty" className="py-2 text-[13px] text-slate-400">
                        正在加载代码快照...
                      </div>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/65 px-3 py-2">
                    <span
                      data-ui-meta
                      className="apple-tabular truncate font-mono text-[11.5px] text-[var(--apple-ink-secondary)]"
                    >
                      {student.file_name ?? `${student.language} 草稿`}
                      {student.problem_code ? ` · ${student.problem_code}` : ""}
                      {anns.length > 0 ? ` · ${anns.length} 条批注` : ""}
                    </span>
                    <div
                      className="flex flex-wrap items-center gap-1"
                      onClick={(event) => event.stopPropagation()}
                    >
                      <AppleButton
                        type="button"
                        variant="secondary"
                        size="sm"
                        data-testid={`card-focus-btn-${student.student_id}`}
                        onClick={() => onFocusStudent(student.student_id)}
                        className="!h-7 !px-2.5 !text-[12px]"
                      >
                        <Eye className="h-3 w-3" strokeWidth={1.8} />
                        <span>巡视</span>
                      </AppleButton>
                      <AppleButton
                        type="button"
                        variant="secondary"
                        size="sm"
                        data-testid={`card-showcase-anon-btn-${student.student_id}`}
                        onClick={() => onShowcaseStudent(student.student_id, true)}
                        className={`!h-7 !px-2.5 !text-[12px] ${LIVE_DANGER_SOFT_BUTTON_CLASS}`}
                      >
                        <EyeOff className="h-3 w-3" strokeWidth={1.8} />
                        <span>匿名上台</span>
                      </AppleButton>
                      <AppleButton
                        type="button"
                        variant="danger"
                        size="sm"
                        data-testid={`card-force-stop-btn-${student.student_id}`}
                        onClick={() => onForceStopStudent(student.student_id)}
                        className={`!h-7 !px-2.5 !text-[12px] ${LIVE_DANGER_SOFT_BUTTON_CLASS}`}
                      >
                        <Square className="h-3 w-3" strokeWidth={2} />
                        <span>停止共享</span>
                      </AppleButton>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
