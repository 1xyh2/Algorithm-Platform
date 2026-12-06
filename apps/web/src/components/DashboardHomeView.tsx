"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  BookOpen,
  CalendarClock,
  CheckCircle2,
  ClipboardCheck,
  Code2,
  Flame,
  Sparkles,
  Trophy,
  UserCheck,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { HomeActivityCards } from "@/components/HomeActivityCards";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import {
  AppleBadge,
  AppleButton,
  AppleCard,
  AppleSegmentedControl,
} from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  fetchDashboardHome,
  submitDailyCheckin,
  submitStudentAttendanceCheckin,
} from "@/lib/attendance-api";
import { formatUtcTimestamp, type DashboardHomeResponse } from "@/lib/attendance-types";
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import {
  SCORING_MODE_META,
  formatContestCountdown,
  parseUtcIsoMs,
  type ContestScoringMode,
} from "@/lib/contest-domain";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { computeProgressBarPercent } from "@/lib/profile-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  type SubmissionDetail,
} from "@/lib/submission-api";

interface LoadedDashboardState {
  scopeKey: string;
  data: DashboardHomeResponse;
}

type WorkbenchTab = "tasks" | "submissions" | "problems";

function difficultyMetaZh(difficulty: string): { label: string; tone: "green" | "orange" | "red" } {
  if (difficulty === "easy") return { label: "简单", tone: "green" };
  if (difficulty === "hard") return { label: "困难", tone: "red" };
  return { label: "中等", tone: "orange" };
}

function attendanceStatusZh(status: string): {
  label: string;
  tone: "green" | "orange" | "blue" | "red";
} {
  if (status === "present") return { label: "已出勤", tone: "green" };
  if (status === "late") return { label: "迟到", tone: "orange" };
  if (status === "excused") return { label: "请假", tone: "blue" };
  return { label: "待签到", tone: "red" };
}

function verdictTone(verdict: string | null | undefined): "green" | "red" | "orange" | "blue" | "neutral" {
  const v = (verdict ?? "").toUpperCase();
  if (v === "AC") return "green";
  if (v === "WA" || v === "RE" || v === "SE") return "red";
  if (v === "TLE" || v === "MLE" || v === "OLE" || v === "PE" || v === "CE") return "orange";
  if (v === "PENDING" || v === "JUDGING" || v === "COMPILING") return "blue";
  return "neutral";
}

export function DashboardHomeView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedDashboardState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<WorkbenchTab>("tasks");

  const [checkingInDaily, setCheckingInDaily] = useState(false);
  const [dailyError, setDailyError] = useState<string | null>(null);

  const [codeInputs, setCodeInputs] = useState<Record<number, string>>({});
  const [submittingSessionId, setSubmittingSessionId] = useState<number | null>(null);
  const [sessionFeedback, setSessionFeedback] = useState<
    Record<number, { type: "success" | "danger"; message: string }>
  >({});

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerLoading, setDrawerLoading] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const [drawerDetail, setDrawerDetail] = useState<SubmissionDetail | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [tickMs, setTickMs] = useState(() => Date.now());

  const scopeEpochRef = useRef(0);
  const requestIdRef = useRef(0);
  const dailyReqRef = useRef(0);
  const checkinReqRef = useRef(0);
  const dashboardControllerRef = useRef<AbortController | null>(null);
  const dailyControllerRef = useRef<AbortController | null>(null);
  const checkinControllerRef = useRef<AbortController | null>(null);
  const drawerControllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.id}:${user.org_id ?? "none"}`;

  const abortAllRequests = useCallback(() => {
    dashboardControllerRef.current?.abort();
    dashboardControllerRef.current = null;
    dailyControllerRef.current?.abort();
    dailyControllerRef.current = null;
    checkinControllerRef.current?.abort();
    checkinControllerRef.current = null;
    drawerControllerRef.current?.abort();
    drawerControllerRef.current = null;
  }, []);

  const loadDashboard = useCallback(
    async (silent = false) => {
      dashboardControllerRef.current?.abort();
      dashboardControllerRef.current = null;
      const epoch = scopeEpochRef.current;
      const requestId = ++requestIdRef.current;
      if (waitingForInitialOrg || switchingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(true);
        return;
      }
      const controller = new AbortController();
      dashboardControllerRef.current = controller;
      if (!silent) {
        setLoaded((prev) => (prev && prev.scopeKey === scopeKey ? prev : null));
        setLoading(true);
      }
      try {
        const res = await fetchDashboardHome(targetOrgId, controller.signal);
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, data: res });
        setError(null);
        const srvMs = parseUtcIsoMs(res.server_time_utc);
        if (!Number.isNaN(srvMs)) {
          setClockOffsetMs(srvMs - Date.now());
          setTickMs(Date.now());
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(getLocalizedApiError(err, "首页数据加载失败"));
      } finally {
        if (
          !controller.signal.aborted &&
          requestId === requestIdRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoading(false);
        }
        if (dashboardControllerRef.current === controller) {
          dashboardControllerRef.current = null;
        }
      }
    },
    [waitingForInitialOrg, switchingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    dailyReqRef.current += 1;
    checkinReqRef.current += 1;
    abortAllRequests();
    setCheckingInDaily(false);
    setSubmittingSessionId(null);
    setCodeInputs({});
    setDailyError(null);
    setSessionFeedback({});
    void loadDashboard(false);
    return () => {
      scopeEpochRef.current += 1;
      abortAllRequests();
    };
  }, [loadDashboard, abortAllRequests]);

  useEffect(() => {
    const timer = window.setInterval(() => setTickMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const handleDailyCheckin = async () => {
    dailyControllerRef.current?.abort();
    const controller = new AbortController();
    dailyControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const reqId = ++dailyReqRef.current;
    const expectedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setCheckingInDaily(true);
    setDailyError(null);
    try {
      const result = await submitDailyCheckin(scopedOrgId, controller.signal);
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== dailyReqRef.current
      ) {
        return;
      }
      setLoaded((prev) =>
        prev && prev.scopeKey === expectedScopeKey
          ? {
              scopeKey: prev.scopeKey,
              data: {
                ...prev.data,
                daily_checkin: {
                  checked_in: result.checked_in,
                  checkin_date: result.checkin_date,
                  timezone: result.timezone,
                  streak: result.streak,
                  total_checkins: result.total_checkins,
                  checked_in_at: result.checked_in_at,
                  fortune: result.fortune,
                },
              },
            }
          : prev,
      );
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== dailyReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setDailyError(getLocalizedApiError(err, "今日打卡失败"));
    } finally {
      if (epoch === scopeEpochRef.current && reqId === dailyReqRef.current) {
        setCheckingInDaily(false);
      }
      if (dailyControllerRef.current === controller) {
        dailyControllerRef.current = null;
      }
    }
  };

  const handleAttendanceSubmit = async (sessionId: number, event: FormEvent) => {
    event.preventDefault();
    const code = (codeInputs[sessionId] || "").trim();
    if (!code) {
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: { type: "danger", message: "请输入 6 位签到码" },
      }));
      return;
    }

    checkinControllerRef.current?.abort();
    const controller = new AbortController();
    checkinControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const reqId = ++checkinReqRef.current;
    const scopedOrgId = targetOrgId;
    setSubmittingSessionId(sessionId);
    setSessionFeedback((prev) => {
      const next = { ...prev };
      delete next[sessionId];
      return next;
    });
    try {
      const res = await submitStudentAttendanceCheckin(
        sessionId,
        code,
        scopedOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== checkinReqRef.current
      ) {
        return;
      }
      setCodeInputs((prev) => ({ ...prev, [sessionId]: "" }));
      const statusLabel = attendanceStatusZh(res.status).label;
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: {
          type: "success",
          message: res.already_checked_in
            ? `已记录：${statusLabel}`
            : `签到成功（${statusLabel}）`,
        },
      }));
      await loadDashboard(true);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        reqId !== checkinReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setSessionFeedback((prev) => ({
        ...prev,
        [sessionId]: {
          type: "danger",
          message: getLocalizedApiError(err, "签到失败，请核对签到码"),
        },
      }));
    } finally {
      if (epoch === scopeEpochRef.current && reqId === checkinReqRef.current) {
        setSubmittingSessionId(null);
      }
      if (checkinControllerRef.current === controller) {
        checkinControllerRef.current = null;
      }
    }
  };

  const handleOpenSubmissionDetail = async (submissionId: number) => {
    drawerControllerRef.current?.abort();
    const controller = new AbortController();
    drawerControllerRef.current = controller;
    setDrawerOpen(true);
    setDrawerLoading(true);
    setDrawerError(null);
    setDrawerDetail(null);
    try {
      const detail = await fetchSubmissionDetail(submissionId, targetOrgId, controller.signal);
      if (controller.signal.aborted) {
        return;
      }
      setDrawerDetail(detail);
    } catch (err: unknown) {
      if (controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setDrawerError(getLocalizedApiError(err, "提交详情加载失败"));
    } finally {
      if (!controller.signal.aborted) {
        setDrawerLoading(false);
      }
    }
  };

  const closeDrawer = () => {
    drawerControllerRef.current?.abort();
    setDrawerOpen(false);
    setDrawerDetail(null);
    setDrawerError(null);
  };

  const data =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;
  const daily = data?.daily_checkin ?? null;
  const activeSessions = data?.active_attendance_sessions ?? [];
  const recentProblems = data?.recent_problems ?? [];
  const upcomingAssignments = data?.upcoming_assignments ?? [];
  const upcomingContests = data?.upcoming_contests ?? [];
  const recentSubmissions = data?.recent_submissions ?? [];
  const nowServerMs = tickMs + clockOffsetMs;
  const practiceSummary = data?.practice_summary ?? {
    distinct_ac_count: 0,
    attempted_count: 0,
    total_submissions: 0,
    difficulty_breakdown: { easy: 0, medium: 0, hard: 0 },
  };
  const tz = daily?.timezone ?? actingOrg?.timezone ?? "Asia/Shanghai";

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          {user.display_name} 的学习台
        </h1>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/problems"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue)] px-3.5 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.24)] transition-colors hover:bg-[var(--apple-blue-hover)]"
          >
            <BookOpen className="h-4 w-4" strokeWidth={1.8} />
            <span>题库</span>
          </Link>
          <Link
            href="/workspace"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <Code2 className="h-4 w-4" strokeWidth={1.8} />
            <span>在线编程</span>
          </Link>
          <Link
            href={`/profile/${encodeURIComponent(user.username)}`}
            data-testid="dashboard-my-profile-link"
            className="inline-flex h-9 items-center rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            个人主页
          </Link>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : null}

      {loading && !data ? (
        <AppleCard data-testid="dashboard-loading">正在加载...</AppleCard>
      ) : (
        <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
          <div className="space-y-5 xl:col-span-8">
            {user.role === "student" ? (
              <AppleCard data-testid="dashboard-active-attendance">
                <div className="mb-4 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                      <UserCheck className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      课堂点名
                    </h2>
                  </div>
                  <AppleBadge tone={activeSessions.length > 0 ? "blue" : "neutral"}>
                    {activeSessions.length} 场进行中
                  </AppleBadge>
                </div>

                {activeSessions.length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="flex items-center justify-between rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    <span>当前暂无进行中的课堂点名</span>
                    <Link
                      href="/problems"
                      className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                    >
                      去刷题
                    </Link>
                  </div>
                ) : (
                  <div className="flex flex-col gap-3">
                    {activeSessions.map((sess) => {
                      const fb = sessionFeedback[sess.session_id];
                      const canSubmit = sess.my_status === "absent";
                      const statusMeta = attendanceStatusZh(sess.my_status);

                      return (
                        <div
                          key={sess.session_id}
                          data-testid={`active-attendance-session-${sess.session_id}`}
                          className={`rounded-2xl border p-4 ${
                            canSubmit
                              ? "border-[var(--apple-blue)]/30 bg-[var(--apple-blue-soft)]/50"
                              : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <div className="font-semibold text-[var(--apple-ink)]">
                                {sess.class_name}
                                {sess.title ? ` · ${sess.title}` : ""}
                              </div>
                              <div className="apple-tabular mt-0.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                截止 {formatUtcTimestamp(sess.closes_at, tz)}
                              </div>
                            </div>
                            <div className="flex items-center gap-1.5">
                              <AppleBadge tone={sess.is_late_window ? "orange" : "green"}>
                                {sess.is_late_window ? "迟到窗口" : "准点签到"}
                              </AppleBadge>
                              <AppleBadge
                                tone={statusMeta.tone}
                                data-testid={`active-attendance-status-${sess.session_id}`}
                              >
                                {statusMeta.label}
                              </AppleBadge>
                            </div>
                          </div>

                          {canSubmit ? (
                            <form
                              className="mt-3 flex flex-wrap items-center gap-2.5"
                              onSubmit={(e) => void handleAttendanceSubmit(sess.session_id, e)}
                            >
                              <input
                                type="text"
                                inputMode="numeric"
                                placeholder="输入 6 位签到码"
                                aria-label={`${sess.class_name} 签到码`}
                                data-testid={`attendance-code-input-${sess.session_id}`}
                                value={codeInputs[sess.session_id] ?? ""}
                                onChange={(e) =>
                                  setCodeInputs((prev) => ({
                                    ...prev,
                                    [sess.session_id]: e.target.value,
                                  }))
                                }
                                className="h-10 w-44 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]"
                              />
                              <AppleButton
                                type="submit"
                                variant="primary"
                                size="md"
                                disabled={submittingSessionId === sess.session_id}
                                data-testid={`attendance-checkin-submit-${sess.session_id}`}
                              >
                                {submittingSessionId === sess.session_id ? "签到中..." : "立即签到"}
                              </AppleButton>
                            </form>
                          ) : (
                            <div className="mt-2.5 flex items-center gap-1.5 text-[13px] font-medium text-[var(--apple-green)]">
                              <CheckCircle2 className="h-4 w-4" strokeWidth={1.8} />
                              <span>
                                {statusMeta.label}
                                {sess.checked_in_at
                                  ? ` · ${formatUtcTimestamp(sess.checked_in_at, tz)}`
                                  : ""}
                              </span>
                            </div>
                          )}

                          {fb ? (
                            <div
                              role="alert"
                              className={`mt-2.5 rounded-xl px-3 py-2 text-[13px] font-medium ${
                                fb.type === "success"
                                  ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                                  : "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
                              }`}
                            >
                              {fb.message}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                )}
              </AppleCard>
            ) : null}

            <div className="flex items-center justify-between">
              <AppleSegmentedControl
                ariaLabel="学习视图切换"
                layoutId="dashboard-workbench-tabs"
                options={[
                  { value: "tasks", label: "作业与比赛" },
                  { value: "submissions", label: "最近提交" },
                  { value: "problems", label: "最新题目" },
                ]}
                value={activeTab}
                onChange={setActiveTab}
              />
            </div>

            <AnimatePresence mode="wait">
              <motion.div
                key={activeTab}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={APPLE_SPRING_SNAPPY}
                className="space-y-5"
              >
                {activeTab === "tasks" ? (
                  <>
                    {isFeatureEnabled("assignmentsAndContests") && user.role === "student" ? (
                      <AppleCard data-testid="dashboard-upcoming-assignments">
                        <div className="mb-4 flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2.5">
                            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
                              <ClipboardCheck className="h-4 w-4" strokeWidth={1.8} />
                            </span>
                            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                              待完成作业
                            </h2>
                          </div>
                          <Link
                            href="/assignments"
                            className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                          >
                            全部作业
                          </Link>
                        </div>

                        {upcomingAssignments.length === 0 ? (
                          <div
                            data-ui-state="empty"
                            className="flex items-center justify-between rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                          >
                            <span>暂无待完成作业</span>
                            <Link
                              href="/assignments"
                              className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                            >
                              查看历史作业
                            </Link>
                          </div>
                        ) : (
                          <div className="space-y-3">
                            {upcomingAssignments.map((asgn) => {
                              const completedTotal = asgn.completed_on_time + asgn.completed_late;
                              const pctWidth = computeProgressBarPercent(asgn.completion_rate);
                              return (
                                <div
                                  key={asgn.assignment_id}
                                  data-testid={`dashboard-assignment-item-${asgn.assignment_id}`}
                                  className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3.5"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <Link
                                      href={`/assignments/${asgn.assignment_id}`}
                                      className="truncate text-[14px] font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                                    >
                                      {asgn.title}
                                    </Link>
                                    <div className="flex items-center gap-1.5">
                                      <AppleBadge tone={asgn.hard_deadline ? "red" : "blue"}>
                                        {asgn.hard_deadline ? "硬截止" : "软截止"}
                                      </AppleBadge>
                                      {asgn.is_overdue ? (
                                        <AppleBadge tone="red">已逾期</AppleBadge>
                                      ) : null}
                                    </div>
                                  </div>
                                  <div className="apple-tabular mt-2 flex items-center justify-between font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                    <span>截止 {formatAssignmentTimestamp(asgn.due_at, tz)}</span>
                                    <span>
                                      {completedTotal}/{asgn.total_problems} ·{" "}
                                      {formatCompletionPercent(asgn.completion_rate)}
                                    </span>
                                  </div>
                                  <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                                    <div
                                      className="h-full rounded-full bg-[var(--apple-green)] transition-all"
                                      style={{ width: `${pctWidth}%` }}
                                    />
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </AppleCard>
                    ) : null}

                    {isFeatureEnabled("assignmentsAndContests") ? (
                      <AppleCard data-testid="dashboard-upcoming-contests">
                        <div className="mb-4 flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2.5">
                            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
                              <Trophy className="h-4 w-4" strokeWidth={1.8} />
                            </span>
                            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                              近期比赛
                            </h2>
                          </div>
                          <Link
                            href="/contests"
                            className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                          >
                            全部比赛
                          </Link>
                        </div>

                        {upcomingContests.length === 0 ? (
                          <div
                            data-ui-state="empty"
                            className="flex items-center justify-between rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                          >
                            <span>暂无近期比赛</span>
                            <Link
                              href="/contests"
                              className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                            >
                              浏览历史比赛
                            </Link>
                          </div>
                        ) : (
                          <div className="space-y-3">
                            {upcomingContests.map((contest) => {
                              const isRunning = contest.effective_phase === "running";
                              const modeMeta =
                                SCORING_MODE_META[contest.scoring_mode as ContestScoringMode] ?? null;
                              const countdownText = isRunning
                                ? `距结束 ${formatContestCountdown(contest.end_at, nowServerMs)}`
                                : `距开始 ${formatContestCountdown(contest.start_at, nowServerMs)}`;
                              return (
                                <div
                                  key={contest.contest_id}
                                  data-testid={`dashboard-contest-item-${contest.contest_id}`}
                                  className={`rounded-2xl border p-3.5 ${
                                    isRunning
                                      ? "border-[var(--apple-green)]/30 bg-[var(--apple-green-soft)]/50"
                                      : "border-transparent bg-[var(--apple-surface-secondary)]"
                                  }`}
                                >
                                  <div className="flex items-center justify-between gap-3">
                                    <div className="min-w-0">
                                      <div className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                                        {contest.title}
                                      </div>
                                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                                        <AppleBadge tone="neutral">
                                          {modeMeta
                                            ? modeMeta.shortLabel
                                            : contest.scoring_mode.toUpperCase()}
                                        </AppleBadge>
                                        <AppleBadge tone={isRunning ? "green" : "blue"}>
                                          {isRunning ? "进行中" : "即将开始"}
                                        </AppleBadge>
                                        {contest.is_exam_mode ? (
                                          <AppleBadge
                                            tone="red"
                                            data-testid={`dashboard-contest-exam-badge-${contest.contest_id}`}
                                          >
                                            考试模式
                                          </AppleBadge>
                                        ) : null}
                                        {contest.is_enrolled ? (
                                          <AppleBadge tone="green">已报名</AppleBadge>
                                        ) : null}
                                      </div>
                                    </div>
                                    <Link
                                      href={`/contests/${contest.contest_id}`}
                                      data-testid={`dashboard-contest-enter-${contest.contest_id}`}
                                      className={`shrink-0 rounded-full px-3.5 py-1.5 text-[13px] font-medium transition-colors ${
                                        isRunning
                                          ? "bg-[var(--apple-blue)] text-white hover:bg-[var(--apple-blue-hover)]"
                                          : "border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                                      }`}
                                    >
                                      {isRunning ? "立即进入" : "查看"}
                                    </Link>
                                  </div>
                                  <div className="apple-tabular mt-2 flex items-center gap-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                    <CalendarClock className="h-3.5 w-3.5" strokeWidth={1.8} />
                                    <span>{countdownText}</span>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </AppleCard>
                    ) : null}
                  </>
                ) : null}

                {activeTab === "submissions" ? (
                  <AppleCard data-testid="dashboard-recent-submissions">
                    <div className="mb-4 flex items-center justify-between gap-2">
                      <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                        最近提交
                      </h2>
                      <Link
                        href={`/profile/${encodeURIComponent(user.username)}`}
                        className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                      >
                        全部记录
                      </Link>
                    </div>

                    {recentSubmissions.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="flex items-center justify-between rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                      >
                        <span>还没有提交记录</span>
                        <Link
                          href="/problems"
                          className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                        >
                          做第一道题
                        </Link>
                      </div>
                    ) : (
                      <div className="divide-y divide-[var(--apple-glass-border)]">
                        {recentSubmissions.map((sub) => (
                          <div
                            key={sub.submission_id}
                            data-testid={`dashboard-submission-row-${sub.submission_id}`}
                            className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                          >
                            <div className="min-w-0">
                              {sub.can_view_problem_statement ? (
                                <Link
                                  href={`/problems/${encodeURIComponent(sub.problem_code)}`}
                                  className="block truncate text-[14px] font-medium text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                                >
                                  <span className="font-mono text-[var(--apple-ink-secondary)]">
                                    {sub.problem_code}
                                  </span>{" "}
                                  {sub.problem_title}
                                </Link>
                              ) : (
                                <div className="truncate text-[14px] font-medium text-[var(--apple-ink)]">
                                  <span className="font-mono text-[var(--apple-ink-secondary)]">
                                    {sub.problem_code}
                                  </span>{" "}
                                  {sub.problem_title}
                                </div>
                              )}
                            </div>

                            <div className="flex shrink-0 items-center gap-2.5">
                              <AppleBadge tone={verdictTone(sub.verdict ?? sub.status)}>
                                {sub.verdict ?? sub.status}
                              </AppleBadge>
                              <span className="apple-tabular hidden font-mono text-[12px] text-[var(--apple-ink-secondary)] sm:inline">
                                {sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} ·{" "}
                                {formatSubmissionMemoryKb(sub.memory_kb)}
                              </span>
                              <AppleButton
                                size="sm"
                                variant="secondary"
                                onClick={() => void handleOpenSubmissionDetail(sub.submission_id)}
                              >
                                查看
                              </AppleButton>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </AppleCard>
                ) : null}

                {activeTab === "problems" ? (
                  <AppleCard data-testid="dashboard-recent-problems">
                    <div className="mb-4 flex items-center justify-between gap-2">
                      <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                        最新题目
                      </h2>
                      <Link
                        href="/problems"
                        className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                      >
                        进入题库
                      </Link>
                    </div>

                    {recentProblems.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                      >
                        暂无已发布题目
                      </div>
                    ) : (
                      <div className="divide-y divide-[var(--apple-glass-border)]">
                        {recentProblems.map((prob) => {
                          const diff = difficultyMetaZh(prob.difficulty);
                          return (
                            <Link
                              key={prob.id}
                              href={`/problems/${prob.problem_code}`}
                              className="flex items-center justify-between gap-3 py-3 transition-colors first:pt-0 last:pb-0 hover:text-[var(--apple-blue)]"
                            >
                              <div className="min-w-0 truncate text-[14px] font-medium text-[var(--apple-ink)]">
                                <span className="mr-2 font-mono text-[var(--apple-ink-secondary)]">
                                  {prob.problem_code}
                                </span>
                                {prob.title}
                              </div>
                              <AppleBadge tone={diff.tone}>{diff.label}</AppleBadge>
                            </Link>
                          );
                        })}
                      </div>
                    )}
                  </AppleCard>
                ) : null}
              </motion.div>
            </AnimatePresence>
          </div>

          <aside className="space-y-5 xl:col-span-4">
            <AppleCard data-testid="dashboard-daily-checkin">
              <div className="mb-4 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
                    <Flame className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    每日打卡
                  </h2>
                </div>
                {daily ? (
                  <AppleBadge tone="orange" data-testid="daily-checkin-streak">
                    连续 {daily.streak} 天
                  </AppleBadge>
                ) : null}
              </div>

              {dailyError ? (
                <div
                  role="alert"
                  className="mb-3 rounded-xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {dailyError}
                </div>
              ) : null}

              {daily ? (
                daily.checked_in && daily.fortune ? (
                  <div data-testid="daily-fortune-card" className="space-y-4">
                    <div className="flex items-center justify-between rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5">
                      <div>
                        <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          今日运势 · {daily.checkin_date}
                        </div>
                        <div
                          data-testid="daily-fortune-level"
                          className="apple-display mt-1 text-[26px] font-bold text-[var(--apple-blue)]"
                        >
                          {daily.fortune.level}
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                          累计打卡
                        </div>
                        <div className="apple-tabular mt-0.5 text-[22px] font-semibold text-[var(--apple-ink)]">
                          {daily.total_checkins}
                        </div>
                      </div>
                    </div>

                    <div className="grid grid-cols-2 gap-2.5">
                      <div
                        data-testid="daily-fortune-good"
                        className="rounded-2xl bg-[var(--apple-green-soft)] p-3"
                      >
                        <div className="mb-2 text-[12px] font-bold text-[var(--apple-green)]">宜</div>
                        <div className="space-y-2">
                          {daily.fortune.good.map((item) => (
                            <div key={item.title}>
                              <div className="text-[13px] font-semibold text-[var(--apple-ink)]">
                                {item.title}
                              </div>
                              <div className="text-[11px] text-[var(--apple-ink-secondary)]">
                                {item.detail}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                      <div
                        data-testid="daily-fortune-bad"
                        className="rounded-2xl bg-[var(--apple-red-soft)] p-3"
                      >
                        <div className="mb-2 text-[12px] font-bold text-[var(--apple-red)]">忌</div>
                        <div className="space-y-2">
                          {daily.fortune.bad.map((item) => (
                            <div key={item.title}>
                              <div className="text-[13px] font-semibold text-[var(--apple-ink)]">
                                {item.title}
                              </div>
                              <div className="text-[11px] text-[var(--apple-ink-secondary)]">
                                {item.detail}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="flex items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] p-4">
                    <div>
                      <div className="apple-tabular text-[20px] font-semibold text-[var(--apple-ink)]">
                        累计 {daily.total_checkins} 天
                      </div>
                      <div className="mt-0.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {daily.checkin_date}
                      </div>
                    </div>
                    <AppleButton
                      variant="primary"
                      size="md"
                      disabled={checkingInDaily}
                      data-testid="daily-checkin-btn"
                      onClick={() => void handleDailyCheckin()}
                    >
                      <Sparkles className="h-4 w-4" strokeWidth={1.8} />
                      <span>{checkingInDaily ? "打卡中..." : "立即打卡"}</span>
                    </AppleButton>
                  </div>
                )
              ) : null}
            </AppleCard>

            <AppleCard data-testid="dashboard-practice-summary">
              <div className="mb-4 flex items-center justify-between gap-2">
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  刷题统计
                </h2>
                <Link
                  href={`/profile/${encodeURIComponent(user.username)}`}
                  className="text-[13px] font-medium text-[var(--apple-blue)] hover:underline"
                >
                  详细分析
                </Link>
              </div>

              <div className="grid grid-cols-3 gap-2.5">
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3 py-3 text-center">
                  <div
                    data-testid="dashboard-distinct-ac-count"
                    className="apple-tabular text-[22px] font-semibold text-[var(--apple-green)]"
                  >
                    {practiceSummary.distinct_ac_count}
                  </div>
                  <div className="mt-1 text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                    已通过 AC
                  </div>
                </div>
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3 py-3 text-center">
                  <div
                    data-testid="dashboard-attempted-count"
                    className="apple-tabular text-[22px] font-semibold text-[var(--apple-ink)]"
                  >
                    {practiceSummary.attempted_count}
                  </div>
                  <div className="mt-1 text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                    已尝试
                  </div>
                </div>
                <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3 py-3 text-center">
                  <div
                    data-testid="dashboard-total-submissions"
                    className="apple-tabular text-[22px] font-semibold text-[var(--apple-ink)]"
                  >
                    {practiceSummary.total_submissions}
                  </div>
                  <div className="mt-1 text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                    总提交
                  </div>
                </div>
              </div>

              <div className="mt-4 flex flex-wrap gap-2">
                <AppleBadge tone="green">简单 {practiceSummary.difficulty_breakdown.easy}</AppleBadge>
                <AppleBadge tone="orange">中等 {practiceSummary.difficulty_breakdown.medium}</AppleBadge>
                <AppleBadge tone="red">困难 {practiceSummary.difficulty_breakdown.hard}</AppleBadge>
              </div>
            </AppleCard>

            {data && (!isSuperAdmin || actingOrgId !== null) ? (
              <HomeActivityCards key={scopeKey} compact />
            ) : null}
          </aside>
        </div>
      )}

      {drawerOpen ? (
        <SubmissionDetailDrawer
          submission={drawerDetail}
          loading={drawerLoading}
          error={drawerError}
          onClose={closeDrawer}
        />
      ) : null}
    </motion.div>
  );
}
