"use client";

import { motion } from "motion/react";
import {
  AlertTriangle,
  BookOpen,
  Building2,
  ClipboardCheck,
  FilePenLine,
  Trophy,
  UserCheck,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchTeachHome } from "@/lib/attendance-api";
import {
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceSessionStatus,
  type TeachHomeResponse,
} from "@/lib/attendance-types";
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import { SCORING_MODE_META, type ContestScoringMode } from "@/lib/contest-domain";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import { computeProgressBarPercent } from "@/lib/profile-domain";

interface LoadedTeachHomeState {
  scopeKey: string;
  classFilter: number | null;
  data: TeachHomeResponse;
}

interface ScopedClassSelection {
  scopeKey: string;
  classId: number | null;
}

function attendanceSessionStatusMetaZh(
  status: AttendanceSessionStatus,
  isActiveWindow: boolean,
): { label: string; tone: "green" | "orange" | "neutral" } {
  if (status === "closed") {
    return { label: "已结束", tone: "neutral" };
  }
  return isActiveWindow
    ? { label: "进行中", tone: "green" }
    : { label: "已截止", tone: "orange" };
}

function problemStatusMetaZh(status: string): {
  label: string;
  tone: "orange" | "green" | "neutral";
} {
  if (status === "draft") {
    return { label: "草稿", tone: "orange" };
  }
  if (status === "published") {
    return { label: "已发布", tone: "green" };
  }
  if (status === "archived") {
    return { label: "已归档", tone: "neutral" };
  }
  return { label: "待完善", tone: "orange" };
}

export function TeachHomeView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [classSelection, setClassSelection] = useState<ScopedClassSelection>({
    scopeKey: "",
    classId: null,
  });
  const [loaded, setLoaded] = useState<LoadedTeachHomeState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;
  const selectedClassId = classSelection.scopeKey === scopeKey ? classSelection.classId : null;

  useEffect(() => {
    scopeEpochRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    setClassSelection({ scopeKey, classId: null });
    setLoaded(null);
    setError(null);
    setLoading(false);
    return () => {
      scopeEpochRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, [scopeKey, switchingOrg]);

  useEffect(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    const epoch = scopeEpochRef.current;
    const requestId = ++requestIdRef.current;

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    setError(null);
    setLoaded((prev) => (prev && prev.scopeKey === scopeKey ? prev : null));
    setLoading(true);

    fetchTeachHome(selectedClassId, targetOrgId, controller.signal)
      .then((res) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, classFilter: selectedClassId, data: res });
        setError(null);
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(getLocalizedApiError(err, "教学总览加载失败"));
      })
      .finally(() => {
        if (
          !controller.signal.aborted &&
          requestId === requestIdRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoading(false);
        }
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      });

    return () => {
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey, selectedClassId]);

  const current =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="min-w-0 max-w-full space-y-5"
    >
      <div className="flex min-w-0 max-w-full flex-wrap items-center justify-between gap-4">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          教学总览
        </h1>

        {current ? (
          <div className="flex w-full min-w-0 max-w-full flex-wrap items-center gap-2 sm:w-auto">
            <select
              id="teach-home-class-filter"
              aria-label="按班级筛选"
              data-testid="teach-home-class-filter"
              value={selectedClassId !== null ? String(selectedClassId) : ""}
              onChange={(e) => {
                const raw = e.target.value;
                setClassSelection({
                  scopeKey,
                  classId: raw ? Number.parseInt(raw, 10) : null,
                });
              }}
              className="h-9 w-full min-w-0 max-w-full cursor-pointer truncate rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] font-medium text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] sm:w-auto sm:min-w-[180px] sm:max-w-[280px]"
            >
              <option value="">全部班级（{current.classes.length}）</option>
              {current.classes.map((cls) => (
                <option key={cls.id} value={String(cls.id)}>
                  {cls.name}（{cls.student_count} 人）
                </option>
              ))}
            </select>

            <Link
              href="/teach/attendance"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.24)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <UserCheck className="h-4 w-4" strokeWidth={1.8} />
              <span>课堂点名</span>
            </Link>

            {isFeatureEnabled("assignmentsAndContests") ? (
              <>
                <Link
                  href="/teach/assignments?create=1"
                  data-testid="teach-quick-create-assignment"
                  className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
                >
                  <ClipboardCheck className="h-4 w-4" strokeWidth={1.8} />
                  <span>布置作业</span>
                </Link>
                <Link
                  href="/teach/assignments?tab=contests&create=1"
                  data-testid="teach-quick-create-contest"
                  className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
                >
                  <Trophy className="h-4 w-4" strokeWidth={1.8} />
                  <span>创建比赛</span>
                </Link>
              </>
            ) : null}

            <Link
              href="/teach/classes"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
            >
              <Users className="h-4 w-4" strokeWidth={1.8} />
              <span>班级</span>
            </Link>

            <Link
              href="/teach/problems"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
            >
              <BookOpen className="h-4 w-4" strokeWidth={1.8} />
              <span>题库管理</span>
            </Link>
          </div>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard
          data-testid="teach-context-loading"
          className="text-[14px] text-[var(--apple-ink-secondary)]"
        >
          正在加载教学总览...
        </AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard />
      ) : error ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : current ? (
        <>
          <div className="grid min-w-0 max-w-full grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <AppleCard className="min-w-0 max-w-full">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  当前机构
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                  <Building2 className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="truncate text-[20px] font-semibold text-[var(--apple-ink)]">
                {current.organization.name}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-2">
                <AppleBadge tone="blue">{ROLE_LABELS_ZH[current.actor_role]}</AppleBadge>
                <span className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                  {current.today_local_date}
                </span>
              </div>
            </AppleCard>

            <AppleCard data-testid="teach-today-attendance-card" className="min-w-0 max-w-full">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  今日课堂点名
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
                  <UserCheck className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {formatAttendanceRate(current.today_attendance.attendance_rate)}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <AppleBadge tone={current.today_attendance.open_sessions > 0 ? "green" : "neutral"}>
                  {current.today_attendance.sessions_today} 场 ·{" "}
                  {current.today_attendance.open_sessions} 进行中
                </AppleBadge>
                <span
                  data-ui-meta
                  className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]"
                >
                  到 {current.today_attendance.present_count} / 迟{" "}
                  {current.today_attendance.late_count} / 假{" "}
                  {current.today_attendance.excused_count} / 缺{" "}
                  {current.today_attendance.absent_count}
                </span>
              </div>
            </AppleCard>

            <AppleCard className="min-w-0 max-w-full">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  待完善题目
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
                  <FilePenLine className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {current.problem_queue.draft_count}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <AppleBadge
                  tone={current.problem_queue.missing_test_data_count > 0 ? "orange" : "neutral"}
                >
                  缺测试数据包 {current.problem_queue.missing_test_data_count}
                </AppleBadge>
              </div>
            </AppleCard>

            <AppleCard className="min-w-0 max-w-full">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  待关注学生
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-red-soft)] text-[var(--apple-red)]">
                  <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {current.students_needing_attention.length}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <AppleBadge
                  tone={current.students_needing_attention.length > 0 ? "red" : "green"}
                >
                  {current.students_needing_attention.length > 0 ? "需跟进" : "状态良好"}
                </AppleBadge>
              </div>
            </AppleCard>
          </div>

          <HomeActivityCards key={scopeKey} classId={selectedClassId} />

          {isFeatureEnabled("assignmentsAndContests") ? (
            <div className="grid min-w-0 max-w-full grid-cols-1 gap-5 xl:grid-cols-12">
              <AppleCard
                data-testid="teach-ongoing-assignments-card"
                className="min-w-0 max-w-full xl:col-span-6"
              >
                <div className="mb-4 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
                      <ClipboardCheck className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      进行中作业
                    </h2>
                  </div>
                  <Link
                    href="/teach/assignments"
                    className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                  >
                    管理作业
                  </Link>
                </div>

                {(current.ongoing_assignments ?? []).length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    <span>当前范围暂无进行中作业</span>
                    <Link
                      href="/teach/assignments?create=1"
                      className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                    >
                      布置作业
                    </Link>
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          <th className="pb-2.5 pr-3 font-medium">作业</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">截止时间</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">人数</th>
                          <th className="pb-2.5 font-medium whitespace-nowrap">平均完成率</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {(current.ongoing_assignments ?? []).map((asgn) => (
                          <tr
                            key={asgn.assignment_id}
                            data-testid={`teach-assignment-row-${asgn.assignment_id}`}
                          >
                            <td className="py-3 pr-3 align-top">
                              <Link
                                href="/teach/assignments"
                                className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                              >
                                {asgn.title}
                              </Link>
                              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                <AppleBadge tone="neutral">{asgn.problem_count} 题</AppleBadge>
                                <AppleBadge tone={asgn.hard_deadline ? "red" : "blue"}>
                                  {asgn.hard_deadline ? "硬截止" : "软截止"}
                                </AppleBadge>
                              </div>
                            </td>
                            <td className="apple-tabular py-3 pr-3 align-top font-mono text-[12px] whitespace-nowrap text-[var(--apple-ink-secondary)]">
                              {asgn.due_at
                                ? formatAssignmentTimestamp(
                                    asgn.due_at,
                                    current.organization.timezone,
                                  )
                                : "无截止时间"}
                            </td>
                            <td className="apple-tabular py-3 pr-3 align-top font-mono text-[var(--apple-ink)]">
                              {asgn.target_student_count}
                            </td>
                            <td className="min-w-[120px] py-3 align-top">
                              <div className="apple-tabular font-mono text-[12px] font-medium text-[var(--apple-ink)]">
                                {formatCompletionPercent(asgn.avg_completion_rate)}
                              </div>
                              <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                                <div
                                  className="h-full rounded-full bg-[var(--apple-green)] transition-all"
                                  style={{
                                    width: `${computeProgressBarPercent(asgn.avg_completion_rate)}%`,
                                  }}
                                />
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </AppleCard>

              <AppleCard
                data-testid="teach-active-contests-card"
                className="min-w-0 max-w-full xl:col-span-6"
              >
                <div className="mb-4 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
                      <Trophy className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      近期比赛
                    </h2>
                  </div>
                  <Link
                    href="/teach/assignments?tab=contests"
                    className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                  >
                    管理比赛
                  </Link>
                </div>

                {(current.active_contests ?? []).length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    <span>当前范围暂无近期比赛</span>
                    <Link
                      href="/teach/assignments?tab=contests&create=1"
                      className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                    >
                      创建比赛
                    </Link>
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          <th className="pb-2.5 pr-3 font-medium">比赛</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">状态</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">参赛</th>
                          <th className="pb-2.5 font-medium whitespace-nowrap">告警</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {(current.active_contests ?? []).map((contest) => {
                          const isRunning = contest.effective_phase === "running";
                          const modeMeta =
                            SCORING_MODE_META[contest.scoring_mode as ContestScoringMode] ?? null;
                          return (
                            <tr
                              key={contest.contest_id}
                              data-testid={`teach-contest-row-${contest.contest_id}`}
                            >
                              <td className="py-3 pr-3 align-top">
                                <Link
                                  href="/teach/assignments?tab=contests"
                                  className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                                >
                                  {contest.title}
                                </Link>
                                <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                  <AppleBadge tone="neutral">
                                    {modeMeta
                                      ? modeMeta.shortLabel
                                      : contest.scoring_mode.toUpperCase()}
                                  </AppleBadge>
                                  {contest.is_exam_mode ? (
                                    <AppleBadge tone="red">考试模式</AppleBadge>
                                  ) : null}
                                </div>
                              </td>
                              <td className="py-3 pr-3 align-top whitespace-nowrap">
                                <AppleBadge tone={isRunning ? "green" : "blue"}>
                                  {isRunning ? "进行中" : "即将开始"}
                                </AppleBadge>
                                <div
                                  data-ui-meta
                                  className="apple-tabular mt-1 font-mono text-[11px] text-[var(--apple-ink-secondary)]"
                                >
                                  {formatUtcTimestamp(
                                    contest.start_at,
                                    current.organization.timezone,
                                  )}
                                </div>
                              </td>
                              <td className="apple-tabular py-3 pr-3 align-top font-mono text-[var(--apple-ink)]">
                                {contest.participant_count}
                              </td>
                              <td className="apple-tabular py-3 align-top font-mono">
                                {contest.unacknowledged_alert_count > 0 ? (
                                  <AppleBadge
                                    tone="red"
                                    data-testid={`teach-contest-alerts-badge-${contest.contest_id}`}
                                  >
                                    {contest.unacknowledged_alert_count} 条告警
                                  </AppleBadge>
                                ) : (
                                  <span className="text-[var(--apple-ink-tertiary)]">0</span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </AppleCard>
            </div>
          ) : null}

          <div className="grid min-w-0 max-w-full grid-cols-1 gap-5 xl:grid-cols-12">
            <AppleCard
              data-testid="teach-attention-card"
              className="min-w-0 max-w-full xl:col-span-7"
            >
              <div className="mb-4 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-red-soft)] text-[var(--apple-red)]">
                    <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    待关注学生
                  </h2>
                </div>
                {loading ? (
                  <AppleBadge tone="blue">刷新中...</AppleBadge>
                ) : (
                  <AppleBadge tone="neutral">
                    {current.students_needing_attention.length} 人
                  </AppleBadge>
                )}
              </div>

              {current.students_needing_attention.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  当前范围暂无待关注学生
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                        <th className="pb-2.5 pr-3 font-medium">学生</th>
                        <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">班级</th>
                        <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">近 7 日提交</th>
                        <th className="pb-2.5 font-medium">信号</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--apple-glass-border)]">
                      {current.students_needing_attention.map((student) => (
                        <tr
                          key={`${student.student_id}-${student.class_id}`}
                          data-testid={`attention-student-${student.username}`}
                        >
                          <td className="py-3 pr-3 align-top">
                            <Link
                              href={`/profile/${encodeURIComponent(student.username)}`}
                              className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                            >
                              {student.display_name}
                            </Link>
                            <div
                              data-ui-meta
                              className="mt-0.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                            >
                              {student.username}
                            </div>
                          </td>
                          <td className="py-3 pr-3 align-top break-words text-[var(--apple-ink)]">
                            {student.class_name}
                          </td>
                          <td className="apple-tabular py-3 pr-3 align-top font-mono text-[var(--apple-ink)]">
                            {student.recent_submissions_7d}
                          </td>
                          <td className="py-3 align-top">
                            <div className="flex flex-wrap gap-1.5">
                              {student.absent_latest_closed_session ? (
                                <AppleBadge tone="red">最近缺勤</AppleBadge>
                              ) : null}
                              {student.reasons.includes("overdue_incomplete_assignment") ||
                              (student.overdue_assignment_count ?? 0) > 0 ? (
                                <AppleBadge
                                  tone="red"
                                  data-testid={`attention-overdue-badge-${student.username}`}
                                >
                                  逾期作业 {student.overdue_assignment_count ?? 1}
                                </AppleBadge>
                              ) : null}
                              {student.recent_submissions_7d === 0 ? (
                                <AppleBadge tone="orange">7 日 0 提交</AppleBadge>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </AppleCard>

            <div className="min-w-0 max-w-full space-y-5 xl:col-span-5">
              <AppleCard data-testid="teach-problem-queue-card" className="min-w-0 max-w-full">
                <div className="mb-4 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
                      <BookOpen className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      待完善题目队列
                    </h2>
                  </div>
                  <Link
                    href="/teach/problems"
                    className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                  >
                    题库管理
                  </Link>
                </div>

                {current.problem_queue.items.length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    暂无草稿或缺测试数据包的题目
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          <th className="pb-2.5 pr-3 font-medium">题号</th>
                          <th className="pb-2.5 pr-3 font-medium">题目</th>
                          <th className="pb-2.5 font-medium">状态</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {current.problem_queue.items.map((prob) => {
                          const statusMeta = problemStatusMetaZh(prob.status);
                          return (
                            <tr key={prob.id}>
                              <td className="py-3 pr-3 align-top font-mono">
                                <Link
                                  href={`/problems/${prob.problem_code}`}
                                  className="font-medium text-[var(--apple-blue)] hover:underline"
                                >
                                  {prob.problem_code}
                                </Link>
                              </td>
                              <td className="py-3 pr-3 align-top text-[var(--apple-ink)]">
                                {prob.title}
                              </td>
                              <td className="py-3 align-top">
                                <div className="flex flex-wrap gap-1.5">
                                  <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                                  {!prob.has_test_bundle ? (
                                    <AppleBadge tone="red">缺测试数据包</AppleBadge>
                                  ) : null}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </AppleCard>

              <AppleCard className="min-w-0 max-w-full">
                <div className="mb-4 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                      <UserCheck className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      近期课堂点名
                    </h2>
                  </div>
                  <Link
                    href="/teach/attendance"
                    className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                  >
                    打开点名台
                  </Link>
                </div>

                {current.today_attendance.recent_sessions.length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    暂无课堂点名记录
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          <th className="pb-2.5 pr-3 font-medium">班级</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">发起时间</th>
                          <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">状态</th>
                          <th className="pb-2.5 font-medium whitespace-nowrap">出勤</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {current.today_attendance.recent_sessions.map((sess) => {
                          const statusMeta = attendanceSessionStatusMetaZh(
                            sess.status,
                            sess.is_active_window,
                          );
                          return (
                            <tr key={sess.id}>
                              <td className="py-3 pr-3 align-top">
                                <div className="break-words font-semibold text-[var(--apple-ink)]">
                                  {sess.class_name}
                                </div>
                                {sess.title ? (
                                  <div
                                    data-ui-meta
                                    className="mt-0.5 break-words text-[12px] text-[var(--apple-ink-secondary)]"
                                  >
                                    {sess.title}
                                  </div>
                                ) : null}
                              </td>
                              <td className="apple-tabular py-3 pr-3 align-top font-mono text-[12px] whitespace-nowrap text-[var(--apple-ink-secondary)]">
                                {formatUtcTimestamp(sess.opens_at, current.organization.timezone)}
                              </td>
                              <td className="py-3 pr-3 align-top whitespace-nowrap">
                                <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                              </td>
                              <td className="apple-tabular py-3 align-top font-mono whitespace-nowrap text-[var(--apple-ink)]">
                                {sess.present_count + sess.late_count}/{sess.total_students}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </AppleCard>
            </div>
          </div>
        </>
      ) : (
        <AppleCard
          data-testid="teach-context-loading"
          className="text-[14px] text-[var(--apple-ink-secondary)]"
        >
          正在加载教学总览...
        </AppleCard>
      )}
    </motion.div>
  );
}
