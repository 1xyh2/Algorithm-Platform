"use client";

import { motion } from "motion/react";
import {
  ArrowRight,
  CalendarClock,
  Lock,
  RefreshCw,
  ShieldAlert,
  Snowflake,
  Sparkles,
  Trophy,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  AppleBadge,
  AppleButton,
  AppleCard,
  AppleSegmentedControl,
} from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchStudentContests } from "@/lib/contest-api";
import {
  SCORING_MODE_META,
  formatContestCountdownZh,
  formatContestTimestamp,
  isUpsolvingActive,
  parseUtcIsoMs,
  type ContestEnrollmentMode,
  type ContestStatus,
  type StudentContestSummary,
} from "@/lib/contest-domain";

type ContestFilter = "all" | "running" | "scheduled" | "ended";

const CONTEST_STATUS_ZH: Readonly<
  Record<ContestStatus, { label: string; tone: "neutral" | "blue" | "green" | "orange" | "purple" }>
> = {
  draft: { label: "草稿", tone: "neutral" },
  scheduled: { label: "即将开始", tone: "blue" },
  running: { label: "进行中", tone: "green" },
  ended: { label: "已结束", tone: "orange" },
  finalized: { label: "已终榜", tone: "purple" },
};

const ENROLLMENT_MODE_ZH: Readonly<Record<ContestEnrollmentMode, string>> = {
  classes: "班级指定",
  org_open: "机构开放",
  whitelist: "白名单",
};

const FILTER_OPTIONS = [
  { value: "all", label: "全部" },
  { value: "running", label: "进行中" },
  { value: "scheduled", label: "即将开始" },
  { value: "ended", label: "已结束" },
] as const;

export function StudentContestsView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [contests, setContests] = useState<StudentContestSummary[]>([]);
  const [filter, setFilter] = useState<ContestFilter>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadContests = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const resp = await fetchStudentContests(targetOrgId, controller.signal);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      setContests(resp.items);
      if (resp.items.length > 0) {
        const srv = parseUtcIsoMs(resp.items[0].server_time_utc);
        if (!Number.isNaN(srv)) {
          setClockOffsetMs(srv - Date.now());
          setNowMs(srv);
        }
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "比赛列表加载失败"));
      setLoading(false);
    }
  }, [targetOrgId]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }
    void loadContests();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, loadContests]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const filteredContests = useMemo(() => {
    if (filter === "all") {
      return contests;
    }
    if (filter === "ended") {
      return contests.filter(
        (item) => item.effective_status === "ended" || item.effective_status === "finalized",
      );
    }
    return contests.filter((item) => item.effective_status === filter);
  }, [contests, filter]);

  if (needsActingOrg) {
    return (
      <div data-testid="student-contests-view">
        <ActingOrgRequiredCard scopeLabel="比赛" />
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="student-contests-view"
    >
      <div className="flex flex-wrap items-center gap-3">
        <div className="mr-auto flex items-center gap-3">
          <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
            <Trophy className="h-5 w-5" strokeWidth={1.8} />
          </span>
          <div className="flex items-center gap-2.5">
            <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
              比赛
            </h1>
            {!loading ? <AppleBadge tone="neutral">{contests.length} 场</AppleBadge> : null}
          </div>
        </div>

        {contests.length > 0 ? (
          <AppleSegmentedControl
            className="order-last w-full max-sm:[&>button]:flex-1 max-sm:[&>button]:px-2 sm:order-none sm:w-auto"
            ariaLabel="比赛状态筛选"
            layoutId="student-contests-filter"
            options={FILTER_OPTIONS}
            value={filter}
            onChange={setFilter}
          />
        ) : null}
        <AppleButton
          variant="secondary"
          size="sm"
          onClick={() => void loadContests()}
          disabled={loading}
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} strokeWidth={1.8} />
          <span>刷新</span>
        </AppleButton>
      </div>

      {error ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : null}

      {loading ? (
        <AppleCard>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载比赛列表...</div>
        </AppleCard>
      ) : contests.length === 0 ? (
        <AppleCard data-testid="student-contests-empty">
          <div
            data-ui-state="empty"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-5 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <span>当前暂无可参加的比赛</span>
            <Link
              href="/problems"
              className="inline-flex items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 py-1.5 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <span>去题库练习</span>
              <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.8} />
            </Link>
          </div>
        </AppleCard>
      ) : filteredContests.length === 0 ? (
        <AppleCard>
          <div
            data-ui-state="empty"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-5 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <span>当前筛选条件下暂无比赛</span>
            <AppleButton variant="secondary" size="sm" onClick={() => setFilter("all")}>
              查看全部
            </AppleButton>
          </div>
        </AppleCard>
      ) : (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,450px),1fr))] gap-4" data-testid="student-contests-list">
          {filteredContests.map((contest) => {
            const statusMeta = CONTEST_STATUS_ZH[contest.effective_status];
            const modeMeta = SCORING_MODE_META[contest.scoring_mode];
            const enrollLabel = ENROLLMENT_MODE_ZH[contest.enrollment_mode];
            const isRunning = contest.effective_status === "running";
            const upsolvingOpen = isUpsolvingActive(
              contest.effective_status,
              contest.upsolving_enabled,
            );
            const countdownLabel =
              contest.effective_status === "scheduled"
                ? `距开始 ${formatContestCountdownZh(contest.start_at, nowMs)}`
                : isRunning
                  ? `距结束 ${formatContestCountdownZh(contest.end_at, nowMs)}`
                  : null;

            return (
              <article
                key={contest.id}
                data-testid={`student-contest-card-${contest.id}`}
                className={`flex min-w-0 flex-col gap-4 rounded-[18px] border p-4 shadow-[var(--apple-shadow-card)] transition-shadow hover:shadow-[var(--apple-shadow-float)] sm:p-5 ${
                  isRunning
                    ? "border-[var(--apple-green)]/30 bg-[var(--apple-surface)]"
                    : "border-[var(--apple-glass-border)] bg-[var(--apple-surface)]"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-[1_1_245px] space-y-2.5">
                    <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                      <Link href={`/contests/${contest.id}`} className="transition-colors hover:text-[var(--apple-blue)]">
                        {contest.title}
                      </Link>
                    </h2>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                      <span className="text-[13px] text-[var(--apple-ink-secondary)]">
                        {modeMeta.shortLabel} · {enrollLabel}
                      </span>
                      {contest.is_exam_mode ? (
                        <AppleBadge tone="red">
                          <ShieldAlert className="h-3 w-3" strokeWidth={2} />
                          <span>考试模式</span>
                        </AppleBadge>
                      ) : null}
                      {contest.freeze_minutes_before_end > 0 ? (
                        <AppleBadge tone="blue">
                          <Snowflake className="h-3 w-3" strokeWidth={2} />
                          <span>封榜</span>
                        </AppleBadge>
                      ) : null}
                      {upsolvingOpen ? (
                        <AppleBadge tone="purple">
                          <Sparkles className="h-3 w-3" strokeWidth={2} />
                          <span>赛后补题</span>
                        </AppleBadge>
                      ) : null}
                      {contest.is_enrolled ? (
                        <AppleBadge tone="green">已报名</AppleBadge>
                      ) : contest.requires_access_code ? (
                        <AppleBadge tone="orange">
                          <Lock className="h-3 w-3" strokeWidth={2} />
                          <span>需邀请码</span>
                        </AppleBadge>
                      ) : (
                        <AppleBadge tone="blue">开放报名</AppleBadge>
                      )}
                    </div>
                  </div>

                  {countdownLabel ? (
                    <span
                      className={`apple-tabular inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-1.5 font-mono text-[13px] font-semibold ${
                        isRunning
                          ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                          : "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                      }`}
                    >
                      <CalendarClock className="h-3.5 w-3.5" strokeWidth={1.8} />
                      <span>{countdownLabel}</span>
                    </span>
                  ) : null}
                </div>

                {contest.description ? (
                  <p className="line-clamp-3 text-[14px] leading-relaxed [overflow-wrap:anywhere] text-[var(--apple-ink-secondary)]">
                    {contest.description}
                  </p>
                ) : null}

                <div className="mt-auto flex flex-wrap items-center justify-between gap-3 border-t border-[var(--apple-glass-border)] pt-3.5">
                  <span className="apple-tabular font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                    {formatContestTimestamp(contest.start_at, tz)} —{" "}
                    {formatContestTimestamp(contest.end_at, tz)} · 共 {contest.problem_count} 题
                  </span>
                  <Link
                    href={`/contests/${contest.id}`}
                    data-testid={`student-open-contest-${contest.id}`}
                    className={`ml-auto inline-flex h-9 items-center gap-1.5 rounded-xl px-4 text-[13px] font-medium transition-colors ${
                      isRunning || !contest.is_enrolled
                        ? "bg-[var(--apple-blue-solid)] text-white shadow-[0_2px_10px_rgba(0,113,227,0.22)] hover:bg-[var(--apple-blue-solid-hover)]"
                        : "border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                    }`}
                  >
                    <span>{contest.is_enrolled ? "进入比赛" : "查看并报名"}</span>
                    <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                  </Link>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </motion.div>
  );
}
