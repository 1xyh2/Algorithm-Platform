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
      className="space-y-5"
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
          <Link
            href="/org/classes"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <Users className="h-4 w-4" strokeWidth={1.8} />
            <span>班级</span>
          </Link>
          <Link
            href="/org/teachers"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <GraduationCap className="h-4 w-4" strokeWidth={1.8} />
            <span>教师</span>
          </Link>
          <Link
            href="/org/students"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <Users className="h-4 w-4" strokeWidth={1.8} />
            <span>学生</span>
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
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <AppleCard data-testid="org-identity-card">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  当前机构
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                  <Building2 className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="truncate text-[20px] font-semibold text-[var(--apple-ink)]">
                {currentData.home.organization.name}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-2.5 truncate font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                {currentData.home.organization.slug} · {currentData.home.organization.timezone}
              </div>
            </AppleCard>

            <AppleCard data-testid="org-classes-stat">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  活跃班级
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
                  <Users className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {currentData.home.active_class_count}
              </div>
              <div className="mt-2.5">
                <AppleBadge tone="neutral">
                  共 {currentData.home.total_class_count} 个班级
                </AppleBadge>
              </div>
            </AppleCard>

            <AppleCard data-testid="org-roster-stat">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  教师 / 学生
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                  <GraduationCap className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {currentData.home.active_teacher_count} / {currentData.home.active_student_count}
              </div>
              <div className="mt-2.5">
                <AppleBadge tone="neutral">共 {currentData.home.member_count} 名成员</AppleBadge>
              </div>
            </AppleCard>

            <AppleCard data-testid="org-attendance-stat">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                  课堂出勤率
                </span>
                <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
                  <UserCheck className="h-4 w-4" strokeWidth={1.8} />
                </span>
              </div>
              <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
                {formatAttendanceRate(currentData.home.attendance_summary.attendance_rate)}
              </div>
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <AppleBadge
                  tone={
                    currentData.home.attendance_summary.open_sessions > 0 ? "green" : "neutral"
                  }
                >
                  今日 {currentData.home.attendance_summary.sessions_today} · 进行中{" "}
                  {currentData.home.attendance_summary.open_sessions}
                </AppleBadge>
                <span
                  data-ui-meta
                  className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]"
                >
                  共 {currentData.home.attendance_summary.total_sessions} 场
                </span>
              </div>
            </AppleCard>
          </div>

          <HomeActivityCards key={scopeKey} orgOverview />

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
                <table className="w-full border-collapse text-left text-[13px]">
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
                          <td className="py-3 pr-3 align-top">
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
                          <td className="apple-tabular py-3 pr-3 align-top font-mono text-[12px] whitespace-nowrap text-[var(--apple-ink-secondary)]">
                            {formatUtcTimestamp(sess.opens_at, currentData.home.organization.timezone)}
                          </td>
                          <td className="py-3 pr-3 align-top whitespace-nowrap">
                            <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                          </td>
                          <td className="apple-tabular py-3 align-top font-mono whitespace-nowrap text-[var(--apple-ink)]">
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
                <table className="w-full border-collapse text-left text-[13px]">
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
                          <td className="apple-tabular py-3 pr-3 font-mono text-[var(--apple-ink-secondary)]">
                            {member.id}
                          </td>
                          <td className="py-3 pr-3 font-mono text-[var(--apple-ink)]">
                            {member.username}
                          </td>
                          <td className="py-3 pr-3 font-medium text-[var(--apple-ink)]">
                            {member.display_name}
                          </td>
                          <td className="py-3 pr-3">
                            <AppleBadge tone="blue">{ROLE_LABELS_ZH[member.role]}</AppleBadge>
                          </td>
                          <td className="py-3">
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
