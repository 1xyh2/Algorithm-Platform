"use client";

import { motion } from "motion/react";
import {
  ArrowLeft,
  CalendarClock,
  EyeOff,
  Lock,
  Radio,
  RefreshCw,
  Settings2,
  Snowflake,
  Trophy,
  Unlock,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchContestStandings, unfreezeTeachContest } from "@/lib/contest-api";
import {
  formatContestCountdownZh,
  formatContestTimestamp,
  parseUtcIsoMs,
  type ContestScoringMode,
  type ContestStandingsCell,
  type ContestStandingsResponse,
  type ContestStandingsViewScope,
  type ContestStatus,
  type StandingsCellDisplay,
} from "@/lib/contest-domain";
import { formatSubmissionStatusZh } from "@/lib/submission-status";

interface ContestStandingsViewProps {
  contestId: number;
}

const STANDINGS_POLL_INTERVAL_MS = 5000;

const CONTEST_STATUS_ZH: Readonly<
  Record<ContestStatus, { label: string; tone: "neutral" | "blue" | "green" | "orange" | "purple" }>
> = {
  draft: { label: "草稿", tone: "neutral" },
  scheduled: { label: "即将开始", tone: "blue" },
  running: { label: "进行中", tone: "green" },
  ended: { label: "已结束", tone: "orange" },
  finalized: { label: "已终榜", tone: "purple" },
};

const SCORING_MODE_LABEL_ZH: Readonly<Record<ContestScoringMode, string>> = {
  cf: "CF（动态递减）",
  icpc: "ICPC（过题与罚时）",
  oi: "OI（赛时隐藏）",
  ioi: "IOI（实时最高分）",
};

const VIEW_SCOPE_ZH: Readonly<
  Record<ContestStandingsViewScope, { label: string; tone: "green" | "blue" | "orange" }>
> = {
  live: { label: "实时视图", tone: "green" },
  frozen: { label: "封榜视图", tone: "blue" },
  oi_blind: { label: "OI 隐藏", tone: "orange" },
};

function formatStandingsCountdownZh(
  standings: Pick<
    ContestStandingsResponse,
    "effective_status" | "start_at" | "end_at" | "is_frozen" | "is_finalized"
  >,
  nowMs: number,
): string {
  if (standings.effective_status === "scheduled") {
    return `距开始 ${formatContestCountdownZh(standings.start_at, nowMs)}`;
  }
  if (standings.effective_status === "running") {
    const remaining = formatContestCountdownZh(standings.end_at, nowMs);
    return standings.is_frozen ? `封榜中 · 距结束 ${remaining}` : `距结束 ${remaining}`;
  }
  if (standings.is_finalized || standings.effective_status === "finalized") {
    return "已终榜";
  }
  return "已结束 · 结算中";
}

function formatStandingsCellDisplayZh(
  cell: ContestStandingsCell | undefined,
  scoringMode: ContestScoringMode,
  startAtIso: string,
): StandingsCellDisplay {
  if (!cell) {
    return { primary: "—", secondary: null, tone: "empty" };
  }
  if (cell.blind_masked) {
    if (cell.attempts > 0) {
      return {
        primary: "?",
        secondary: `${cell.attempts} 次提交`,
        tone: "blind",
      };
    }
    return { primary: "—", secondary: null, tone: "empty" };
  }

  const startMs = parseUtcIsoMs(startAtIso);
  const effMs = parseUtcIsoMs(cell.effective_at);
  const elapsedMin =
    !Number.isNaN(startMs) && !Number.isNaN(effMs)
      ? Math.max(0, Math.floor((effMs - startMs) / 60000))
      : null;

  if (cell.pending_after_freeze > 0) {
    if (cell.solved) {
      const base =
        scoringMode === "icpc"
          ? cell.wrong_before_ac && cell.wrong_before_ac > 0
            ? `+${cell.wrong_before_ac}`
            : "+"
          : String(cell.score ?? 0);
      return {
        primary: `${base} ?`,
        secondary: `+${cell.pending_after_freeze} 待揭晓`,
        tone: "pending",
      };
    }
    const prior =
      cell.wrong_before_ac && cell.wrong_before_ac > 0
        ? `-${cell.wrong_before_ac} · +${cell.pending_after_freeze}?`
        : `+${cell.pending_after_freeze} 待揭晓`;
    return {
      primary: "?",
      secondary: prior,
      tone: "pending",
    };
  }

  if (cell.solved) {
    if (scoringMode === "icpc") {
      const wrongs = cell.wrong_before_ac ?? 0;
      return {
        primary: wrongs > 0 ? `+${wrongs}` : "+",
        secondary: elapsedMin !== null ? `${elapsedMin} 分钟` : null,
        tone: "solved",
      };
    }
    return {
      primary: String(cell.score ?? 0),
      secondary: elapsedMin !== null ? `${elapsedMin} 分钟` : null,
      tone: "solved",
    };
  }

  if (cell.attempts > 0) {
    if (scoringMode === "icpc") {
      const count =
        cell.wrong_before_ac && cell.wrong_before_ac > 0 ? cell.wrong_before_ac : cell.attempts;
      return {
        primary: `-${count}`,
        secondary: cell.last_verdict ? formatSubmissionStatusZh(cell.last_verdict) : null,
        tone: "attempted",
      };
    }
    return {
      primary: String(cell.score ?? 0),
      secondary: cell.last_verdict
        ? `${formatSubmissionStatusZh(cell.last_verdict)}（${cell.attempts}）`
        : `${cell.attempts} 次尝试`,
      tone: "attempted",
    };
  }

  return { primary: "—", secondary: null, tone: "empty" };
}

function cellTileClasses(tone: StandingsCellDisplay["tone"]): string {
  switch (tone) {
    case "solved":
      return "bg-[var(--apple-green-soft)] text-[var(--apple-green)] border border-[var(--apple-green)]/20";
    case "pending":
      return "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)] border border-[var(--apple-blue)]/25";
    case "attempted":
      return "bg-[var(--apple-red-soft)] text-[var(--apple-red)] border border-[var(--apple-red)]/20";
    case "blind":
      return "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)] border border-[var(--apple-orange)]/25";
    default:
      return "text-[var(--apple-ink-tertiary)]";
  }
}

function rankBadgeClasses(rank: number | null, isAbsent: boolean): string {
  if (isAbsent || rank === null) {
    return "text-[var(--apple-ink-tertiary)]";
  }
  if (rank === 1) {
    return "inline-flex h-7 min-w-7 items-center justify-center rounded-full bg-[var(--apple-orange-soft)] px-2 font-bold text-[var(--apple-orange)]";
  }
  if (rank === 2) {
    return "inline-flex h-7 min-w-7 items-center justify-center rounded-full bg-[var(--apple-blue-soft)] px-2 font-bold text-[var(--apple-blue)]";
  }
  if (rank === 3) {
    return "inline-flex h-7 min-w-7 items-center justify-center rounded-full bg-[var(--apple-purple-soft)] px-2 font-bold text-[var(--apple-purple)]";
  }
  return "font-semibold text-[var(--apple-ink)]";
}

function localizeStandingsError(err: unknown, fallback: string): string {
  if (err instanceof ApiClientError) {
    if (err.code === "EXAM_STANDINGS_HIDDEN") {
      return "本场考试已设置隐藏排行榜，比赛结束前不对学生开放。";
    }
    if (err.status === 404) {
      return "未找到该比赛或您暂无权查看排行榜。";
    }
  }
  return getLocalizedApiError(err, fallback);
}

export function ContestStandingsView({ contestId }: ContestStandingsViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isStaff =
    user.role === "teacher" || user.role === "org_admin" || user.role === "super_admin";
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const [staffView, setStaffView] = useState<"live" | "frozen">("live");
  const [standings, setStandings] = useState<ContestStandingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [unfreezing, setUnfreezing] = useState(false);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [lastPollStatus, setLastPollStatus] = useState<"idle" | "updated" | "unchanged">("idle");

  const etagRef = useRef<string | null>(null);
  const inflightRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  const reqSeqRef = useRef(0);

  const pollStandings = useCallback(
    async (opts: { forceFresh?: boolean; initialLoad?: boolean } = {}) => {
      if (inflightRef.current && !opts.forceFresh) {
        return;
      }
      if (opts.forceFresh) {
        controllerRef.current?.abort();
        etagRef.current = null;
      }
      const controller = new AbortController();
      controllerRef.current = controller;
      const reqId = ++reqSeqRef.current;
      inflightRef.current = true;
      if (opts.initialLoad) {
        setLoading(true);
      }

      try {
        const res = await fetchContestStandings(contestId, {
          view: isStaff ? staffView : null,
          etag: opts.forceFresh ? null : etagRef.current,
          actingOrgId: targetOrgId,
          signal: controller.signal,
        });
        if (controller.signal.aborted || reqId !== reqSeqRef.current) {
          return;
        }
        setError(null);
        setErrorCode(null);
        if (res.etag) {
          etagRef.current = res.etag;
        }
        if (res.notModified) {
          setLastPollStatus("unchanged");
        } else if (res.data) {
          setStandings(res.data);
          setLastPollStatus("updated");
          const srv = parseUtcIsoMs(res.data.server_time_utc);
          if (!Number.isNaN(srv)) {
            setClockOffsetMs(srv - Date.now());
            setNowMs(srv);
          }
        }
        setLoading(false);
      } catch (err: unknown) {
        if (controller.signal.aborted || reqId !== reqSeqRef.current || isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError) {
          setErrorCode(err.code);
        } else {
          setErrorCode(null);
        }
        setError(localizeStandingsError(err, "排行榜加载失败"));
        setLoading(false);
      } finally {
        if (reqId === reqSeqRef.current) {
          inflightRef.current = false;
        }
      }
    },
    [contestId, isStaff, staffView, targetOrgId],
  );

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg) {
      return;
    }
    etagRef.current = null;
    void pollStandings({ forceFresh: true, initialLoad: true });

    const intervalId = window.setInterval(() => {
      void pollStandings({ forceFresh: false, initialLoad: false });
    }, STANDINGS_POLL_INTERVAL_MS);

    return () => {
      window.clearInterval(intervalId);
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, pollStandings]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now() + clockOffsetMs);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [clockOffsetMs]);

  const handleManualUnfreeze = async () => {
    setUnfreezing(true);
    setError(null);
    setFeedback(null);
    try {
      await unfreezeTeachContest(contestId, targetOrgId);
      setStaffView("live");
      setFeedback("榜单已解封，所有参赛者现可查看实时排名。");
      await pollStandings({ forceFresh: true, initialLoad: false });
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "解封榜单失败"));
    } finally {
      setUnfreezing(false);
    }
  };

  if (loading && !standings) {
    return (
      <div data-testid="contest-standings-view">
        <AppleCard>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载比赛排行榜...</div>
        </AppleCard>
      </div>
    );
  }

  if (!standings) {
    return (
      <div data-testid="contest-standings-view">
        <AppleCard data-testid="standings-unavailable-card" className="max-w-[560px] space-y-4">
          <div className="flex items-center gap-3">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
              <Lock className="h-5 w-5" strokeWidth={1.8} />
            </span>
            <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
              {errorCode === "EXAM_STANDINGS_HIDDEN" ? "排行榜已隐藏" : "排行榜暂不可用"}
            </h1>
          </div>
          <div
            role="alert"
            className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
          >
            {error ?? "无法加载本场比赛的排行榜。"}
          </div>
          <div>
            <Link
              href={`/contests/${contestId}`}
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-[var(--apple-blue-solid)] px-4 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回比赛</span>
            </Link>
          </div>
        </AppleCard>
      </div>
    );
  }

  const statusMeta = CONTEST_STATUS_ZH[standings.effective_status];
  const modeLabel = SCORING_MODE_LABEL_ZH[standings.scoring_mode];
  const viewScopeMeta = VIEW_SCOPE_ZH[standings.view_scope];
  const countdownText = formatStandingsCountdownZh(standings, nowMs);
  const canUnfreeze =
    isStaff &&
    standings.freeze_minutes_before_end > 0 &&
    !standings.unfrozen_at &&
    standings.status !== "draft";

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="contest-standings-view"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href={`/contests/${contestId}`}
              className="inline-flex items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-1 text-[13px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回比赛</span>
            </Link>
            {isStaff ? (
              <Link
                href={`/teach/contests/${contestId}`}
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-1 text-[13px] font-medium text-[var(--apple-blue)] transition-colors hover:bg-[var(--apple-blue-soft)]"
              >
                <Settings2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>教师管理台</span>
              </Link>
            ) : null}
          </div>

          <div className="flex items-center gap-3">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Trophy className="h-5 w-5" strokeWidth={1.8} />
            </span>
            <h1 className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]">
              {standings.contest_title} · 排行榜
            </h1>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <AppleBadge tone={statusMeta.tone} data-testid="standings-status-badge">
              {statusMeta.label}
            </AppleBadge>
            <AppleBadge tone="neutral">{modeLabel}</AppleBadge>
            <span
              data-testid="standings-view-scope"
              data-view-scope={standings.view_scope}
              className="inline-flex"
            >
              <AppleBadge tone={viewScopeMeta.tone}>{viewScopeMeta.label}</AppleBadge>
            </span>
            <AppleBadge tone="neutral" data-testid="standings-version-badge">
              v{standings.standings_version}
            </AppleBadge>
            <span
              data-testid="standings-poll-indicator"
              data-poll-status={lastPollStatus}
              className="apple-tabular inline-flex items-center gap-1 rounded-full bg-[var(--apple-surface-secondary)] px-2.5 py-0.5 font-mono text-[12px] font-medium text-[var(--apple-ink-secondary)]"
            >
              <Radio className="h-3 w-3 text-[var(--apple-green)]" strokeWidth={2} />
              <span>
                5 秒同步 · {lastPollStatus === "unchanged" ? "304 已同步" : "实时更新"}
              </span>
            </span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            data-testid="standings-countdown"
            className={`apple-tabular inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 font-mono text-[13px] font-semibold ${
              standings.effective_status === "running"
                ? standings.is_frozen
                  ? "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                  : "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]"
            }`}
          >
            <CalendarClock className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>{countdownText}</span>
          </span>

          {isStaff ? (
            <div
              role="group"
              aria-label="教师榜单视图切换"
              className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
            >
              <button
                type="button"
                data-testid="standings-view-live-btn"
                onClick={() => setStaffView("live")}
                className={`relative z-10 cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                  staffView === "live"
                    ? "text-[var(--apple-ink)]"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                {staffView === "live" ? (
                  <motion.span
                    layoutId="standings-staff-view-pill"
                    transition={APPLE_SPRING_SNAPPY}
                    className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                  />
                ) : null}
                实时视图
              </button>
              <button
                type="button"
                data-testid="standings-view-frozen-btn"
                onClick={() => setStaffView("frozen")}
                className={`relative z-10 cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium whitespace-nowrap transition-colors ${
                  staffView === "frozen"
                    ? "text-[var(--apple-ink)]"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                {staffView === "frozen" ? (
                  <motion.span
                    layoutId="standings-staff-view-pill"
                    transition={APPLE_SPRING_SNAPPY}
                    className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                  />
                ) : null}
                封榜预览
              </button>
            </div>
          ) : null}

          {canUnfreeze ? (
            <AppleButton
              variant="primary"
              size="sm"
              disabled={unfreezing}
              onClick={() => void handleManualUnfreeze()}
              data-testid="standings-unfreeze-btn"
            >
              <Unlock className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{unfreezing ? "解封中..." : "立即解封"}</span>
            </AppleButton>
          ) : null}

          <AppleButton
            variant="secondary"
            size="sm"
            onClick={() => void pollStandings({ forceFresh: true, initialLoad: false })}
            data-testid="standings-refresh-btn"
          >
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

      {standings.view_scope === "frozen" ? (
        <div
          data-testid="standings-freeze-banner"
          className="flex items-start gap-3 rounded-2xl border border-[var(--apple-blue)]/25 bg-[var(--apple-blue-soft)] px-4 py-3.5 text-[14px] text-[var(--apple-blue)]"
        >
          <Snowflake className="mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.8} />
          <div className="leading-relaxed">
            <strong className="font-semibold">封榜进行中：</strong>
            自{" "}
            <span className="apple-tabular font-mono font-semibold">
              {formatContestTimestamp(standings.freeze_at, tz)}
            </span>{" "}
            起的提交将标记为 <span className="font-mono font-bold">?</span>
            ，解封前不更新公开排名。
          </div>
        </div>
      ) : null}

      {standings.blind_masked ? (
        <div
          data-testid="standings-oi-blind-banner"
          className="flex items-start gap-3 rounded-2xl border border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)] px-4 py-3.5 text-[14px] text-[var(--apple-orange)]"
        >
          <EyeOff className="mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.8} />
          <div className="leading-relaxed">
            <strong className="font-semibold">OI 赛制隐藏模式：</strong>
            实时得分与排名将在{" "}
            <span className="apple-tabular font-mono font-semibold">
              {formatContestTimestamp(standings.end_at, tz)}
            </span>{" "}
            比赛结束后统一揭晓。
          </div>
        </div>
      ) : null}

      <AppleCard data-testid="standings-table-card" className="overflow-hidden p-0!">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-5 py-3.5">
          <span
            data-testid="standings-participant-count"
            className="apple-tabular font-mono text-[13px] font-medium text-[var(--apple-ink-secondary)]"
          >
            有效参赛：{standings.total_participants} 人
            {standings.is_finalized && standings.finalized_at
              ? ` · 终榜于 ${formatContestTimestamp(standings.finalized_at, tz)}`
              : ""}
          </span>
          {standings.unfrozen_at ? (
            <span
              data-testid="standings-unfrozen-note"
              className="apple-tabular font-mono text-[13px] font-medium text-[var(--apple-green)]"
            >
              已解封 · {formatContestTimestamp(standings.unfrozen_at, tz)}
            </span>
          ) : null}
        </div>

        {standings.rows.length === 0 ? (
          <div
            data-ui-state="empty"
            className="px-5 py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无参赛记录
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table
              className="w-full border-collapse text-left"
              data-testid="standings-table"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/75 text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="w-16 px-4 py-3.5 text-center whitespace-nowrap">排名</th>
                  <th className="sticky left-0 z-10 min-w-[128px] bg-[var(--apple-surface-secondary)] px-3 py-3.5 sm:min-w-[168px]">参赛者</th>
                  <th className="w-20 px-3 py-3.5 text-center">
                    {standings.scoring_mode === "icpc" ? "过题" : "总分"}
                  </th>
                  {standings.scoring_mode === "icpc" ? (
                    <th className="w-20 px-3 py-3.5 text-center">罚时</th>
                  ) : null}
                  {standings.problems.map((col) => (
                    <th
                      key={col.label}
                      className="apple-tabular min-w-[88px] px-2.5 py-3 text-center font-mono"
                    >
                      <div className="text-[13px] font-bold text-[var(--apple-ink)]">
                        {col.label}
                      </div>
                      {standings.scoring_mode !== "icpc" ? (
                        <span className="text-[11px] font-normal text-[var(--apple-ink-secondary)]">
                          {col.max_score}
                        </span>
                      ) : null}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {standings.rows.map((row) => {
                  const isAbsent = row.participation_status === "absent";
                  return (
                    <tr
                      key={row.user_id}
                      data-testid={`standings-row-${row.user_id}`}
                      className={`transition-colors hover:bg-[var(--apple-surface-secondary)]/50 ${
                        isAbsent ? "opacity-65" : ""
                      }`}
                    >
                      <td className="apple-tabular px-4 py-3 text-center font-mono text-[14px]">
                        <span
                          data-testid={`standings-rank-${row.user_id}`}
                          className={rankBadgeClasses(row.rank, isAbsent)}
                        >
                          {row.rank !== null ? row.rank : "—"}
                        </span>
                      </td>
                      <td className="sticky left-0 z-10 max-w-[200px] bg-[var(--apple-surface)] px-3 py-3 [overflow-wrap:anywhere]">
                        <div className="flex items-center gap-1.5 text-[14px] font-semibold text-[var(--apple-ink)]">
                          <span className="truncate">{row.display_name}</span>
                          {isAbsent ? <AppleBadge tone="neutral">缺席</AppleBadge> : null}
                        </div>
                        <span className="font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                          {row.username}
                        </span>
                      </td>
                      <td
                        className="apple-tabular px-3 py-3 text-center font-mono text-[15px] font-bold text-[var(--apple-ink)]"
                        data-testid={`standings-total-${row.user_id}`}
                      >
                        {row.blind_masked
                          ? "已隐藏"
                          : standings.scoring_mode === "icpc"
                            ? row.solved_count ?? 0
                            : row.score ?? 0}
                      </td>
                      {standings.scoring_mode === "icpc" ? (
                        <td
                          className="apple-tabular px-3 py-3 text-center font-mono text-[13px] text-[var(--apple-ink-secondary)]"
                          data-testid={`standings-penalty-${row.user_id}`}
                        >
                          {row.blind_masked ? "已隐藏" : row.penalty ?? 0}
                        </td>
                      ) : null}
                      {standings.problems.map((col) => {
                        const cell = row.problems[col.label];
                        const display = formatStandingsCellDisplayZh(
                          cell,
                          standings.scoring_mode,
                          standings.start_at,
                        );
                        return (
                          <td
                            key={col.label}
                            className="apple-tabular px-1.5 py-2 text-center font-mono"
                            data-testid={`standings-cell-${row.user_id}-${col.label}`}
                          >
                            <div
                              className={`mx-auto flex min-h-[44px] min-w-[72px] flex-col items-center justify-center rounded-xl px-2 py-1 ${cellTileClasses(display.tone)}`}
                            >
                              <span className="text-[13px] font-bold leading-tight">
                                {display.primary}
                              </span>
                              {display.secondary ? (
                                <span className="mt-0.5 text-[11px] leading-tight opacity-85">
                                  {display.secondary}
                                </span>
                              ) : null}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>
    </motion.div>
  );
}
