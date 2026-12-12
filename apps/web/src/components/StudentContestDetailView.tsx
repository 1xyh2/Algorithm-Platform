"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  ArrowLeft,
  CalendarClock,
  Code2,
  KeyRound,
  Lock,
  Megaphone,
  RefreshCw,
  ShieldAlert,
  Snowflake,
  Sparkles,
  Trophy,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  enterContest,
  fetchStudentContestDetail,
  fetchStudentContestSubmissions,
  registerStudentContest,
} from "@/lib/contest-api";
import {
  canStudentViewContestStandings,
  formatContestCountdownZh,
  formatContestTimestamp,
  isUpsolvingActive,
  parseUtcIsoMs,
  type ContestEnrollmentMode,
  type ContestScoringMode,
  type ContestStatus,
  type ContestSubmissionItem,
  type StudentContestDetail,
} from "@/lib/contest-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  type SubmissionDetail,
} from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";

interface StudentContestDetailViewProps {
  contestId: number;
}

const CONTEST_STATUS_ZH: Readonly<
  Record<ContestStatus, { label: string; tone: "neutral" | "blue" | "green" | "orange" | "purple" }>
> = {
  draft: { label: "草稿", tone: "neutral" },
  scheduled: { label: "即将开始", tone: "blue" },
  running: { label: "进行中", tone: "green" },
  ended: { label: "已结束", tone: "orange" },
  finalized: { label: "已终榜", tone: "purple" },
};

const SCORING_MODE_ZH: Readonly<
  Record<ContestScoringMode, { label: string; rule: string }>
> = {
  cf: { label: "CF（动态递减）", rule: "按用时线性衰减并计错误罚分，首次 AC 锁定成绩" },
  icpc: { label: "ICPC（过题与罚时）", rule: "按通过题数优先排序，同题数按总罚时排序" },
  oi: { label: "OI（赛时隐藏）", rule: "赛时隐藏评测结果，仅末次提交计入最终成绩" },
  ioi: { label: "IOI（实时最高分）", rule: "实时反馈部分分，每题取历史最高得分" },
};

const ENROLLMENT_MODE_ZH: Readonly<Record<ContestEnrollmentMode, string>> = {
  classes: "班级指定",
  org_open: "机构开放",
  whitelist: "白名单",
};

function localizeContestError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "INVALID_ACCESS_CODE") {
      return "比赛邀请码不正确，请重新核对";
    }
    if (err.code === "CONTEST_ENDED") {
      return "比赛已结束，无法继续提交或报名";
    }
    if (err.status === 404) {
      return "未找到该比赛或当前账号尚未报名";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function StudentContestDetailView({ contestId }: StudentContestDetailViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [contest, setContest] = useState<StudentContestDetail | null>(null);
  const [submissions, setSubmissions] = useState<ContestSubmissionItem[]>([]);
  const [activeTab, setActiveTab] = useState<"problems" | "submissions">("problems");
  const [accessCode, setAccessCode] = useState("");
  const [registering, setRegistering] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [selectedSub, setSelectedSub] = useState<SubmissionDetail | null>(null);
  const [loadingSub, setLoadingSub] = useState(false);
  const [subError, setSubError] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadContest = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const detail = await fetchStudentContestDetail(contestId, targetOrgId, controller.signal);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      setContest(detail);
      const srv = parseUtcIsoMs(detail.server_time_utc);
      if (!Number.isNaN(srv)) {
        setClockOffsetMs(srv - Date.now());
        setNowMs(srv);
      }
      if (detail.is_enrolled) {
        if (
          user.role === "student" &&
          detail.is_exam_mode &&
          detail.effective_status === "running"
        ) {
          await enterContest(contestId, targetOrgId).catch(() => undefined);
          if (controller.signal.aborted || reqId !== reqRef.current) {
            return;
          }
        }
        const subResp = await fetchStudentContestSubmissions(
          contestId,
          { page: 1, pageSize: 50 },
          targetOrgId,
          controller.signal,
        );
        if (!controller.signal.aborted && reqId === reqRef.current) {
          setSubmissions(subResp.items);
        }
      } else {
        setSubmissions([]);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(localizeContestError(err, "比赛信息加载失败"));
      setLoading(false);
    }
  }, [contestId, targetOrgId, user.role]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg) {
      return;
    }
    void loadContest();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, loadContest]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const handleRegister = async (event: FormEvent) => {
    event.preventDefault();
    setRegistering(true);
    setError(null);
    setFeedback(null);
    try {
      const updated = await registerStudentContest(
        contestId,
        accessCode.trim() || null,
        targetOrgId,
      );
      setContest(updated);
      setFeedback("报名成功，欢迎参赛。");
      setAccessCode("");
    } catch (err: unknown) {
      setError(localizeContestError(err, "报名失败，请稍后重试"));
    } finally {
      setRegistering(false);
    }
  };

  const handleOpenSubmission = async (submissionId: number) => {
    setLoadingSub(true);
    setSubError(null);
    setSelectedSub(null);
    try {
      const detail = await fetchSubmissionDetail(submissionId, targetOrgId);
      setSelectedSub(detail);
    } catch (err: unknown) {
      setSubError(getLocalizedApiError(err, "提交详情加载失败"));
    } finally {
      setLoadingSub(false);
    }
  };

  if (loading) {
    return (
      <div data-testid="student-contest-detail-view">
        <AppleCard>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载比赛详情...</div>
        </AppleCard>
      </div>
    );
  }

  if (!contest) {
    return (
      <div data-testid="student-contest-detail-view">
        <AppleCard className="max-w-[560px] space-y-4">
          <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
            比赛不可访问
          </h1>
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
          >
            {error ?? "未找到该比赛或您暂无访问权限。"}
          </div>
          <div>
            <Link
              href="/contests"
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回比赛列表</span>
            </Link>
          </div>
        </AppleCard>
      </div>
    );
  }

  const statusMeta = CONTEST_STATUS_ZH[contest.effective_status];
  const modeMeta = SCORING_MODE_ZH[contest.scoring_mode];
  const enrollLabel = ENROLLMENT_MODE_ZH[contest.enrollment_mode];
  const upsolvingOpen = isUpsolvingActive(contest.effective_status, contest.upsolving_enabled);
  const canViewStandings = canStudentViewContestStandings(contest, user.role);
  const isRunning = contest.effective_status === "running";
  const countdownText =
    contest.effective_status === "scheduled"
      ? `距开始 ${formatContestCountdownZh(contest.start_at, nowMs)}`
      : isRunning
        ? `距结束 ${formatContestCountdownZh(contest.end_at, nowMs)}`
        : contest.effective_status === "finalized"
          ? "已终榜"
          : "已结束";

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="student-contest-detail-view"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2.5">
          <Link
            href="/contests"
            className="inline-flex items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-1 text-[13px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>全部比赛</span>
          </Link>

          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            {contest.title}
          </h1>

          <div className="flex flex-wrap items-center gap-1.5">
            <AppleBadge tone={statusMeta.tone} data-testid="student-contest-status-badge">
              {statusMeta.label}
            </AppleBadge>
            <AppleBadge tone="neutral" data-testid="student-contest-scoring-mode">
              {modeMeta.label}
            </AppleBadge>
            <AppleBadge tone="neutral">{enrollLabel}</AppleBadge>
            {contest.is_exam_mode ? (
              <AppleBadge tone="red">
                <ShieldAlert className="h-3 w-3" strokeWidth={2} />
                <span>考试模式</span>
              </AppleBadge>
            ) : null}
            {contest.freeze_minutes_before_end > 0 ? (
              <AppleBadge tone="blue">
                <Snowflake className="h-3 w-3" strokeWidth={2} />
                <span>封榜 {contest.freeze_minutes_before_end} 分钟</span>
              </AppleBadge>
            ) : null}
            {upsolvingOpen ? (
              <AppleBadge tone="purple" data-testid="contest-upsolving-badge">
                <Sparkles className="h-3 w-3" strokeWidth={2} />
                <span>赛后补题</span>
              </AppleBadge>
            ) : null}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            data-testid="student-contest-countdown"
            className={`apple-tabular inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 font-mono text-[13px] font-semibold ${
              isRunning
                ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                : contest.effective_status === "scheduled"
                  ? "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                  : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]"
            }`}
          >
            <CalendarClock className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>{countdownText}</span>
          </span>
          {canViewStandings ? (
            <Link
              href={`/contests/${contest.id}/standings`}
              data-testid="student-open-standings-btn"
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.22)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <Trophy className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>排行榜</span>
            </Link>
          ) : null}
          <AppleButton variant="secondary" size="sm" onClick={() => void loadContest()}>
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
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
      {feedback ? (
        <div
          role="status"
          className="rounded-2xl bg-[var(--apple-green-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-green)]"
        >
          {feedback}
        </div>
      ) : null}

      <AppleCard className="space-y-3">
        <div className="grid gap-y-3 sm:grid-cols-[1.1fr_1fr_0.8fr] sm:divide-x sm:divide-[var(--apple-glass-border)]">
          <div className="sm:px-5 sm:first:pl-0 sm:last:pr-0">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">比赛时间</div>
            <div className="apple-tabular mt-1 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
              {formatContestTimestamp(contest.start_at, tz)} —{" "}
              {formatContestTimestamp(contest.end_at, tz)}
            </div>
          </div>
          <div className="sm:px-5 sm:first:pl-0 sm:last:pr-0">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">赛制规则</div>
            <div className="mt-1 text-[13px] font-semibold text-[var(--apple-ink)]">
              {modeMeta.rule}
            </div>
          </div>
          <div className="sm:px-5 sm:first:pl-0 sm:last:pr-0">
            <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">题目与封榜</div>
            <div className="apple-tabular mt-1 text-[13px] font-semibold text-[var(--apple-ink)]">
              共 {contest.problem_count} 题
              {contest.freeze_minutes_before_end > 0
                ? ` · 结束前 ${contest.freeze_minutes_before_end} 分钟封榜`
                : " · 不封榜"}
            </div>
          </div>
        </div>
        {contest.description ? (
          <p className="border-t border-[var(--apple-glass-border)] pt-3 text-[14px] leading-relaxed [overflow-wrap:anywhere] text-[var(--apple-ink-secondary)]">
            {contest.description}
          </p>
        ) : null}
      </AppleCard>

      {contest.is_exam_mode && isRunning ? (
        <div
          data-testid="student-exam-mode-banner"
          className="flex items-start gap-3 rounded-2xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-3.5 text-[14px] text-[var(--apple-red)]"
        >
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.8} />
          <div className="leading-relaxed">
            <strong className="font-semibold">考试模式进行中：</strong>
            {contest.lock_workspace_tree ? "比赛期间外部在线编程文件树已锁定。" : ""}
            {contest.single_device_lock
              ? "已启用单设备会话锁，在其他设备登录将自动踢出原会话并向监考教师发出告警。"
              : ""}
            考试期间排行榜对学生隐藏。
          </div>
        </div>
      ) : null}

      {upsolvingOpen ? (
        <div
          data-testid="student-contest-upsolving-banner"
          className="flex items-start gap-3 rounded-2xl border border-[var(--apple-purple)]/25 bg-[var(--apple-purple-soft)] px-4 py-3.5 text-[14px] text-[var(--apple-purple)]"
        >
          <Sparkles className="mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.8} />
          <div className="leading-relaxed">
            <strong className="font-semibold">赛后补题已开启：</strong>
            比赛已结束，当前提交将计入个人练习进度，不影响已终榜的正式比赛排名。
          </div>
        </div>
      ) : null}

      {contest.announcements.length > 0 ? (
        <AppleCard data-testid="contest-announcements" className="space-y-3">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Megaphone className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              比赛公告
            </h2>
          </div>
          <div className="space-y-2.5">
            {contest.announcements.map((ann) => (
              <div
                key={ann.id}
                className="rounded-2xl border-l-3 border-[var(--apple-blue)] bg-[var(--apple-blue-soft)]/50 px-4 py-3"
              >
                <div className="flex flex-wrap items-center gap-2 text-[13px] font-semibold text-[var(--apple-ink)]">
                  <span>{ann.author_name}</span>
                  <span className="apple-tabular font-mono font-normal text-[var(--apple-ink-secondary)]">
                    {formatContestTimestamp(ann.created_at, tz)}
                  </span>
                </div>
                <div className="mt-1.5 whitespace-pre-wrap text-[14px] leading-relaxed text-[var(--apple-ink)]">
                  {ann.content}
                </div>
              </div>
            ))}
          </div>
        </AppleCard>
      ) : null}

      {!contest.is_enrolled ? (
        <AppleCard data-testid="contest-register-card" className="space-y-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <KeyRound className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
              报名参赛
            </h2>
          </div>
          <form
            onSubmit={(event) => void handleRegister(event)}
            className="flex flex-wrap items-center gap-3"
          >
            {contest.requires_access_code ? (
              <input
                type="text"
                placeholder="输入比赛邀请码"
                aria-label="比赛邀请码"
                value={accessCode}
                onChange={(event) => setAccessCode(event.target.value)}
                data-testid="contest-access-code-input"
                required
                className="h-10 min-w-[220px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] sm:max-w-[320px]"
              />
            ) : null}
            <AppleButton
              type="submit"
              variant="primary"
              size="md"
              disabled={registering}
              data-testid="contest-register-btn"
            >
              {registering ? "正在报名..." : "立即报名"}
            </AppleButton>
          </form>
        </AppleCard>
      ) : (
        <div className="space-y-4">
          <div
            role="tablist"
            aria-label="比赛内容切换"
            className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "problems"}
              data-testid="student-contest-tab-problems"
              onClick={() => setActiveTab("problems")}
              className={`relative z-10 cursor-pointer rounded-full px-4 py-1.5 text-[13px] font-medium whitespace-nowrap transition-colors ${
                activeTab === "problems"
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {activeTab === "problems" ? (
                <motion.span
                  layoutId="student-contest-detail-tab"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              题目列表（{contest.problem_count}）
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "submissions"}
              data-testid="student-contest-tab-submissions"
              onClick={() => setActiveTab("submissions")}
              className={`relative z-10 cursor-pointer rounded-full px-4 py-1.5 text-[13px] font-medium whitespace-nowrap transition-colors ${
                activeTab === "submissions"
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {activeTab === "submissions" ? (
                <motion.span
                  layoutId="student-contest-detail-tab"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              我的提交（{submissions.length}）
            </button>
          </div>

          <AnimatePresence mode="wait">
            <motion.div
              key={activeTab}
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              transition={APPLE_SPRING_SNAPPY}
            >
              {activeTab === "problems" ? (
                contest.effective_status === "scheduled" ? (
                  <AppleCard data-testid="contest-locked-before-start" className="space-y-2.5">
                    <div className="flex items-center gap-2.5">
                      <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                        <Lock className="h-4 w-4" strokeWidth={1.8} />
                      </span>
                      <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                        题目将在开赛后解锁
                      </h2>
                    </div>
                    <div className="apple-tabular text-[14px] text-[var(--apple-ink-secondary)]">
                      本场比赛共 {contest.problem_count} 题，将于{" "}
                      <span className="font-mono font-semibold text-[var(--apple-ink)]">
                        {formatContestTimestamp(contest.start_at, tz)}
                      </span>{" "}
                      自动开放题面。
                    </div>
                  </AppleCard>
                ) : (
                  <AppleCard
                    data-testid="student-contest-problems-table"
                    className="overflow-hidden p-0!"
                  >
                    <div className="@container/records overflow-x-auto">
                      <table data-records="standard" className="w-full border-collapse text-left">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/70 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="w-20 px-5 py-3.5">题号</th>
                            <th className="px-4 py-3.5">题目</th>
                            <th className="px-4 py-3.5">满分</th>
                            <th className="px-4 py-3.5">我的状态</th>
                            <th className="px-5 py-3.5 text-right">操作</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--apple-glass-border)]">
                          {contest.problems.map((prob) => (
                            <tr
                              key={prob.label}
                              data-testid={`contest-problem-row-${prob.label}`}
                              className="transition-colors hover:bg-[var(--apple-surface-secondary)]/50"
                            >
                              <td className="apple-tabular px-5 py-3.5 font-mono text-[15px] font-bold text-[var(--apple-blue)]">
                                {prob.label}
                              </td>
                              <td data-cell="title" className="px-4 py-3.5 text-[14px] font-semibold text-[var(--apple-ink)]">
                                {prob.title}
                              </td>
                              <td data-label="满分" className="apple-tabular px-4 py-3.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                                {prob.max_score}
                              </td>
                              <td className="px-4 py-3.5">
                                {prob.blind_masked ? (
                                  prob.my_attempts > 0 ? (
                                    <AppleBadge tone="blue">
                                      已提交 {prob.my_attempts} 次 · OI 隐藏
                                    </AppleBadge>
                                  ) : (
                                    <AppleBadge tone="neutral">未提交</AppleBadge>
                                  )
                                ) : prob.my_solved ? (
                                  <AppleBadge tone="green">AC（{prob.my_score} 分）</AppleBadge>
                                ) : prob.my_attempts > 0 ? (
                                  <AppleBadge tone={getSubmissionBadgeTone(prob.my_last_verdict)}>
                                    {prob.my_last_verdict
                                      ? formatSubmissionStatusZh(prob.my_last_verdict)
                                      : "已尝试"}
                                    （{prob.my_score ?? 0} 分）
                                  </AppleBadge>
                                ) : (
                                  <AppleBadge tone="neutral">未尝试</AppleBadge>
                                )}
                              </td>
                              <td data-cell="actions" className="px-5 py-3.5 text-right">
                                <Link
                                  href={`/contests/${contest.id}/problems/${prob.label}`}
                                  data-testid={`open-contest-problem-${prob.label}`}
                                  className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                                >
                                  <Code2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>{upsolvingOpen ? "去补题" : "去解题"}</span>
                                </Link>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </AppleCard>
                )
              ) : (
                <AppleCard
                  data-testid="student-contest-submissions-panel"
                  className={submissions.length === 0 ? "" : "overflow-hidden p-0!"}
                >
                  {submissions.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="rounded-2xl bg-[var(--apple-surface-secondary)] px-5 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                    >
                      暂无本场提交记录
                    </div>
                  ) : (
                    <div className="@container/records overflow-x-auto">
                      <table data-records="wide" className="w-full border-collapse text-left">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/70 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="px-5 py-3.5">编号</th>
                            <th className="px-4 py-3.5">题目</th>
                            <th className="px-4 py-3.5">评测结果</th>
                            <th className="px-4 py-3.5">得分</th>
                            <th className="px-4 py-3.5">语言</th>
                            <th className="px-4 py-3.5">耗时 / 内存</th>
                            <th className="px-5 py-3.5 text-right">提交时间</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--apple-glass-border)]">
                          {submissions.map((sub) => (
                            <tr
                              key={sub.id}
                              onClick={() => void handleOpenSubmission(sub.id)}
                              data-testid={`contest-submission-row-${sub.id}`}
                              className="cursor-pointer transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                            >
                              <td data-label="编号" className="apple-tabular px-5 py-3.5 font-mono text-[13px] font-medium text-[var(--apple-ink)]">
                                <span className="inline-flex items-center gap-1.5">
                                  <span>#{sub.id}</span>
                                  {sub.context_type === "upsolving" ? (
                                    <AppleBadge tone="purple">赛后补题</AppleBadge>
                                  ) : null}
                                </span>
                              </td>
                              <td data-cell="title" className="apple-tabular px-4 py-3.5 font-mono text-[13px] font-semibold text-[var(--apple-blue)]">
                                {sub.label ?? sub.problem_code ?? "—"}
                              </td>
                              <td data-label="结果" className="px-4 py-3.5">
                                {sub.blind_masked ? (
                                  <AppleBadge tone="blue">OI 隐藏</AppleBadge>
                                ) : (
                                  <AppleBadge
                                    tone={getSubmissionBadgeTone(sub.verdict, sub.status)}
                                  >
                                    {formatSubmissionStatusZh(sub.verdict, sub.status)}
                                  </AppleBadge>
                                )}
                              </td>
                              <td data-label="得分" className="apple-tabular px-4 py-3.5 font-mono text-[13px] text-[var(--apple-ink)]">
                                {sub.blind_masked
                                  ? "已隐藏"
                                  : sub.raw_score !== null && sub.max_score !== null
                                    ? `${sub.raw_score}/${sub.max_score}`
                                    : `${sub.passed_cases ?? 0}/${sub.total_cases}`}
                              </td>
                              <td data-label="语言" className="px-4 py-3.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                                {sub.language}
                              </td>
                              <td data-label="耗时/内存" className="apple-tabular px-4 py-3.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                                {sub.blind_masked
                                  ? "已隐藏"
                                  : `${sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} / ${formatSubmissionMemoryKb(sub.memory_kb)}`}
                              </td>
                              <td data-label="时间" className="apple-tabular px-5 py-3.5 text-right font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                {formatContestTimestamp(sub.created_at, tz)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </AppleCard>
              )}
            </motion.div>
          </AnimatePresence>
        </div>
      )}

      <SubmissionDetailDrawer
        submission={selectedSub}
        loading={loadingSub}
        error={subError}
        onClose={() => {
          setSelectedSub(null);
          setLoadingSub(false);
          setSubError(null);
        }}
      />
    </motion.div>
  );
}
