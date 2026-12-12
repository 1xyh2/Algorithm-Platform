"use client";

import { motion } from "motion/react";
import {
  Building2,
  ClipboardCheck,
  GraduationCap,
  Presentation,
  UserCheck,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleCard } from "@/components/ui/ApplePrimitives";
import { Metric, OverviewMetrics } from "@/components/ui/OverviewMetrics";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { fetchOrgMembers, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchOrgHome } from "@/lib/attendance-api";
import {
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceSessionStatus,
  type OrgHomeResponse,
} from "@/lib/attendance-types";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import type { UserSummary } from "@/lib/types";

interface LoadedOrgHomeState {
  scopeKey: string;
  home: OrgHomeResponse;
  members: UserSummary[];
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

function memberStatusMetaZh(status: UserSummary["status"]): {
  label: string;
  tone: "green" | "red";
} {
  return status === "active"
    ? { label: "正常", tone: "green" }
    : { label: "已停用", tone: "red" };
}

export function OrgHomeView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedOrgHomeState | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    const epoch = scopeEpochRef.current;
    const requestId = ++requestIdRef.current;

    setLoaded(null);
    setError(null);

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    const targetOrgId = isSuperAdmin ? actingOrgId : undefined;

    setLoading(true);

    Promise.all([
      fetchOrgHome(targetOrgId, controller.signal),
      fetchOrgMembers(targetOrgId, controller.signal),
    ])
      .then(([homeRes, memberList]) => {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, home: homeRes, members: memberList });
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
        setError(getLocalizedApiError(err, "机构总览加载失败"));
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
      scopeEpochRef.current += 1;
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [isSuperAdmin, actingOrgId, waitingForInitialOrg, switchingOrg, needsActingOrg, scopeKey]);

  const currentData =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="@container/records space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          机构总览
        </h1>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/teach"
            data-testid="org-switch-teach-btn"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.24)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <Presentation className="h-4 w-4" strokeWidth={1.8} />
            <span>切换至教学空间</span>
          </Link>
        </div>
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard
          data-testid="org-context-loading"
          className="text-[14px] text-[var(--apple-ink-secondary)]"
        >
          正在加载机构总览...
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
      ) : currentData ? (
        <>
          <OverviewMetrics>
            <Metric
              icon={Building2}
              label="当前机构"
              data-testid="org-identity-card"
              value={<span className="text-[18px]">{currentData.home.organization.name}</span>}
            >
              {currentData.home.organization.slug} · {currentData.home.organization.timezone}
            </Metric>
            <Metric
              icon={Users}
              label="活跃班级"
              data-testid="org-classes-stat"
              value={currentData.home.active_class_count}
            >
              <Link href="/org/classes" className="hover:text-[var(--apple-blue)] hover:underline">
                共 {currentData.home.total_class_count} 个班级
              </Link>
            </Metric>
            <Metric
              icon={GraduationCap}
              label="教师 / 学生"
              data-testid="org-roster-stat"
              value={`${currentData.home.active_teacher_count} / ${currentData.home.active_student_count}`}
            >
              共 {currentData.home.member_count} 名成员
            </Metric>
            <Metric
              icon={UserCheck}
              label="课堂出勤率"
              data-testid="org-attendance-stat"
              value={formatAttendanceRate(currentData.home.attendance_summary.attendance_rate)}
            >
              今日 {currentData.home.attendance_summary.sessions_today} · 进行中{" "}
              {currentData.home.attendance_summary.open_sessions} · 共 {currentData.home.attendance_summary.total_sessions} 场
            </Metric>
          </OverviewMetrics>

          {isFeatureEnabled("assignmentsAndContests") ? (
            <AppleCard data-testid="org-phase2-summary-card">
              <div className="mb-4 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
                    <ClipboardCheck className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    作业与比赛概览
                  </h2>
                </div>
                <Link
                  href="/teach/assignments"
                  className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                >
                  查看作业与比赛
                </Link>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5">
                  <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                    已发布作业
                  </div>
                  <div
                    data-testid="org-active-assignments-count"
                    className="apple-tabular mt-1.5 text-[24px] font-semibold text-[var(--apple-ink)]"
                  >
                    {currentData.home.active_assignments_count ?? 0}
                  </div>
                </div>
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5">
                  <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                    活跃比赛
                  </div>
                  <div
                    data-testid="org-active-contests-count"
                    className="apple-tabular mt-1.5 text-[24px] font-semibold text-[var(--apple-ink)]"
                  >
                    {currentData.home.active_contests_count ?? 0}
                  </div>
                </div>
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5">
                  <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                    进行中比赛
                  </div>
                  <div
                    data-testid="org-running-contests-count"
                    className="apple-tabular mt-1.5 text-[24px] font-semibold text-[var(--apple-green)]"
                  >
                    {currentData.home.running_contests_count ?? 0}
                  </div>
                </div>
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5">
                  <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                    已结束比赛
                  </div>
                  <div
                    data-testid="org-finalized-contests-count"
                    className="apple-tabular mt-1.5 text-[24px] font-semibold text-[var(--apple-ink)]"
                  >
                    {currentData.home.finalized_contests_count ?? 0}
                  </div>
                </div>
              </div>
            </AppleCard>
          ) : null}

          <div className="grid min-w-0 items-start gap-5 xl:grid-cols-2">
            <AppleCard data-testid="org-recent-attendance-card">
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

              {currentData.home.attendance_summary.recent_sessions.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  本机构暂无课堂点名记录
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                        <th className="pb-2.5 pr-3 font-medium">班级</th>
                        <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">发起时间</th>
                        <th className="pb-2.5 pr-3 font-medium whitespace-nowrap">状态</th>
                        <th className="pb-2.5 font-medium whitespace-nowrap">
                          出勤 / 迟到 / 请假 / 缺勤
                        </th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--apple-glass-border)]">
                      {currentData.home.attendance_summary.recent_sessions.map((sess) => {
                        const statusMeta = attendanceSessionStatusMetaZh(
                          sess.status,
                          sess.is_active_window,
                        );
                        return (
                          <tr key={sess.id}>
                            <td data-cell="title" className="py-3 pr-3 align-top">
                              <div className="font-semibold text-[var(--apple-ink)]">
                                {sess.class_name}
                              </div>
                              {sess.title ? (
                                <div
                                  data-ui-meta
                                  className="mt-0.5 text-[12px] text-[var(--apple-ink-secondary)]"
                                >
                                  {sess.title}
                                </div>
                              ) : null}
                            </td>
                            <td data-label="发起时间" className="apple-tabular py-3 pr-3 align-top font-mono text-[12px] whitespace-nowrap text-[var(--apple-ink-secondary)]">
                              {formatUtcTimestamp(sess.opens_at, currentData.home.organization.timezone)}
                            </td>
                            <td data-label="状态" className="py-3 pr-3 align-top whitespace-nowrap">
                              <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                            </td>
                            <td data-label="出勤/迟到/请假/缺勤" className="apple-tabular py-3 align-top font-mono whitespace-nowrap text-[var(--apple-ink)]">
                              {sess.present_count} / {sess.late_count} / {sess.excused_count} /{" "}
                              {sess.absent_count}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </AppleCard>

            <AppleCard>
              <div className="mb-4 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)]">
                    <Users className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    机构成员
                  </h2>
                </div>
                <AppleBadge tone="neutral">{currentData.members.length} 人</AppleBadge>
              </div>

              {currentData.members.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂无机构成员
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                        <th className="pb-2.5 pr-3 font-medium">ID</th>
                        <th className="pb-2.5 pr-3 font-medium">用户名</th>
                        <th className="pb-2.5 pr-3 font-medium">姓名</th>
                        <th className="pb-2.5 pr-3 font-medium">角色</th>
                        <th className="pb-2.5 font-medium">状态</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--apple-glass-border)]">
                      {currentData.members.map((member) => {
                        const statusMeta = memberStatusMetaZh(member.status);
                        return (
                          <tr key={member.id}>
                            <td data-label="ID" className="apple-tabular py-3 pr-3 font-mono text-[var(--apple-ink-secondary)]">
                              {member.id}
                            </td>
                            <td data-label="账号" className="py-3 pr-3 font-mono text-[var(--apple-ink)]">
                              {member.username}
                            </td>
                            <td data-cell="title" className="py-3 pr-3 font-medium text-[var(--apple-ink)]">
                              {member.display_name}
                            </td>
                            <td data-label="角色" className="py-3 pr-3">
                              <AppleBadge tone="blue">{ROLE_LABELS_ZH[member.role]}</AppleBadge>
                            </td>
                            <td data-label="状态" className="py-3">
                              <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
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

          <HomeActivityCards key={scopeKey} orgOverview />
        </>
      ) : (
        <AppleCard
          data-testid="org-context-loading"
          className="text-[14px] text-[var(--apple-ink-secondary)]"
        >
          正在加载机构总览...
        </AppleCard>
      )}
    </motion.div>
  );
}
