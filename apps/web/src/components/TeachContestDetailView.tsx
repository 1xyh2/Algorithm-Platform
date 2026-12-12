"use client";

import { motion } from "motion/react";
import {
  AlertTriangle,
  ArrowLeft,
  Bell,
  Clock,
  Lock,
  Megaphone,
  Pin,
  RefreshCw,
  RotateCcw,
  Save,
  Send,
  ShieldAlert,
  Trophy,
  Unlock,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { SectionLinks } from "@/components/ui/SectionLinks";
import { useActingOrg } from "@/components/AppShell";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  fetchTeachProblems,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import {
  acknowledgeParticipantProctorAlerts,
  extendTeachContest,
  fetchTeachContestDetail,
  fetchTeachContestProctor,
  fetchTeachContestRejudgeStatus,
  fetchTeachContestSubmissions,
  postTeachContestAnnouncement,
  publishTeachContest,
  replaceTeachContestProblems,
  replaceTeachContestTargetClasses,
  replaceTeachContestWhitelist,
  triggerTeachContestRejudge,
  unfreezeTeachContest,
  updateTeachContest,
} from "@/lib/contest-api";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_LINK_CLASS,
} from "@/lib/console-contrast";
import {
  defaultContestLabel,
  defaultWrongPenaltyForMode,
  formatContestTimestamp,
  type ContestConfigWarning,
  type ContestEnrollmentMode,
  type ContestParticipationStatus,
  type ContestRejudgeStatusResponse,
  type ContestScoringMode,
  type ContestStatus,
  type ContestSubmissionItem,
  type ProctorAlert,
  type TeachContestDetail,
  type TeachContestProctorResponse,
} from "@/lib/contest-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  type SubmissionDetail,
} from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";
import type { ClassDetail, OrgUserDetail, ProblemListItem, ProblemVisibility } from "@/lib/types";

interface TeachContestDetailViewProps {
  contestId: number;
}

interface EditableContestProblem {
  problem_id: number;
  problem_code: string;
  title: string;
  visibility: ProblemVisibility;
  label: string;
  max_score: number;
  wrong_penalty: number;
}

const SCORING_MODE_ZH: Readonly<Record<ContestScoringMode, string>> = {
  cf: "CF（时间衰减）",
  icpc: "ICPC（题数与罚时）",
  oi: "OI（赛时封评）",
  ioi: "IOI（实时最高分）",
};

const ENROLLMENT_MODE_ZH: Readonly<Record<ContestEnrollmentMode, string>> = {
  classes: "按班级参加",
  org_open: "机构内开放报名",
  whitelist: "指定白名单",
};

function contestStatusZh(status: ContestStatus): {
  label: string;
  tone: "green" | "blue" | "orange" | "purple" | "neutral";
} {
  switch (status) {
    case "draft":
      return { label: "草稿", tone: "orange" };
    case "scheduled":
      return { label: "即将开始", tone: "blue" };
    case "running":
      return { label: "进行中", tone: "green" };
    case "ended":
      return { label: "已结束", tone: "purple" };
    case "finalized":
      return { label: "已终榜", tone: "neutral" };
  }
}

function problemVisibilityZh(vis: ProblemVisibility): string {
  if (vis === "platform_public") return "平台公开";
  if (vis === "org_only") return "机构内公开";
  return "私有";
}

function formatContestConfigWarningZh(
  warning: ContestConfigWarning,
  isExamMode: boolean,
): string {
  if (warning.code === "NON_PRIVATE_PROBLEM_IN_CONTEST") {
    const kind = isExamMode ? "考试" : "比赛";
    return `题目 ${warning.label}（${warning.problem_code}）当前为「${problemVisibilityZh(warning.visibility)}」，可能在${kind}外已对学生可见。`;
  }
  return warning.message;
}

function participationStatusZh(status: ContestParticipationStatus): string {
  if (status === "active") return "已参赛";
  if (status === "absent") return "缺考";
  return "已报名";
}

function formatAlertIpTransitionZh(alert: ProctorAlert): string {
  const fromIp = alert.old_ip?.trim() || "未知地址";
  const toIp = alert.new_ip?.trim() || "未知地址";
  return `${fromIp} -> ${toIp}`;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachContestDetailView({ contestId }: TeachContestDetailViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const [contest, setContest] = useState<TeachContestDetail | null>(null);
  const [proctor, setProctor] = useState<TeachContestProctorResponse | null>(null);
  const [submissions, setSubmissions] = useState<ContestSubmissionItem[]>([]);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [editableProblems, setEditableProblems] = useState<EditableContestProblem[]>([]);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedWhitelistIds, setSelectedWhitelistIds] = useState<number[]>([]);
  const [problemSearch, setProblemSearch] = useState("");

  const [extendMinutes, setExtendMinutes] = useState("15");
  const [extendReason, setExtendReason] = useState("");
  const [announcementText, setAnnouncementText] = useState("");

  const [rejudgeScope, setRejudgeScope] = useState<"contest" | "problem" | "submissions">(
    "contest",
  );
  const [rejudgeProblemId, setRejudgeProblemId] = useState<string>("");
  const [selectedRejudgeSubIds, setSelectedRejudgeSubIds] = useState<number[]>([]);
  const [upgradePinnedBundle, setUpgradePinnedBundle] = useState(false);
  const [rejudgeStatus, setRejudgeStatus] = useState<ContestRejudgeStatusResponse | null>(null);

  const [selectedSub, setSelectedSub] = useState<SubmissionDetail | null>(null);
  const [loadingSub, setLoadingSub] = useState(false);
  const [subError, setSubError] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const syncFromDetail = useCallback((detail: TeachContestDetail) => {
    setContest(detail);
    setEditableProblems(
      detail.problems.map((p) => ({
        problem_id: p.problem_id,
        problem_code: p.problem_code,
        title: p.title,
        visibility: p.visibility,
        label: p.label,
        max_score: p.max_score,
        wrong_penalty: p.wrong_penalty,
      })),
    );
    setSelectedClassIds(detail.target_classes.map((tc) => tc.class_id));
    setSelectedWhitelistIds(detail.whitelist_users.map((u) => u.user_id));
  }, []);

  const loadAll = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const [
        detail,
        subResp,
        classList,
        studentList,
        teachProbResp,
        browseProbResp,
        rjStatus,
        proctorResp,
      ] = await Promise.all([
        fetchTeachContestDetail(contestId, targetOrgId, controller.signal),
        fetchTeachContestSubmissions(
          contestId,
          { page: 1, pageSize: 100 },
          targetOrgId,
          controller.signal,
        ),
        fetchTeachClasses(targetOrgId, controller.signal),
        fetchTeachOrgStudents(targetOrgId, controller.signal),
        fetchTeachProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        fetchProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        fetchTeachContestRejudgeStatus(contestId, targetOrgId, controller.signal).catch(
          () => null,
        ),
        fetchTeachContestProctor(contestId, targetOrgId, controller.signal).catch(() => null),
      ]);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      const merged = new Map<number, ProblemListItem>();
      for (const item of teachProbResp.items) {
        if (item.status !== "archived") {
          merged.set(item.id, item);
        }
      }
      for (const item of browseProbResp.items) {
        if (item.status !== "archived" && !merged.has(item.id)) {
          merged.set(item.id, item);
        }
      }
      syncFromDetail(detail);
      setSubmissions(subResp.items);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(Array.from(merged.values()));
      setRejudgeStatus(rjStatus);
      setProctor(proctorResp);
      setRejudgeProblemId((prev) =>
        prev || detail.problems.length === 0 ? prev : String(detail.problems[0].problem_id),
      );
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载比赛控制台失败"));
      setLoading(false);
    }
  }, [contestId, syncFromDetail, targetOrgId]);

  useEffect(() => {
    if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
      return;
    }
    void loadAll();
    return () => controllerRef.current?.abort();
  }, [isSuperAdmin, loadingOrgs, switchingOrg, loadAll]);

  useEffect(() => {
    if (!rejudgeStatus?.in_progress) {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchTeachContestRejudgeStatus(contestId, targetOrgId)
        .then((nextStatus) => {
          setRejudgeStatus(nextStatus);
          if (!nextStatus.in_progress) {
            void loadAll();
          }
        })
        .catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [contestId, loadAll, rejudgeStatus?.in_progress, targetOrgId]);

  useEffect(() => {
    if (!contest || (contest.effective_status !== "running" && !contest.is_exam_mode)) {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchTeachContestProctor(contestId, targetOrgId)
        .then((nextProctor) => setProctor(nextProctor))
        .catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [contest, contestId, targetOrgId]);

  const handleToggleExamSetting = async (
    field: "lock_workspace_tree" | "single_device_lock" | "disclose_exam_rank_to_students",
  ) => {
    if (!contest) {
      return;
    }
    setBusyAction(field);
    setError(null);
    setFeedback(null);
    try {
      const nextVal = !contest[field];
      const updated = await updateTeachContest(contestId, { [field]: nextVal }, targetOrgId);
      syncFromDetail(updated);
      const refreshedProctor = await fetchTeachContestProctor(contestId, targetOrgId).catch(
        () => null,
      );
      if (refreshedProctor) {
        setProctor(refreshedProctor);
      }
      const labels: Record<typeof field, string> = {
        lock_workspace_tree: nextVal ? "已开启外部在线编程锁定。" : "已关闭外部在线编程锁定。",
        single_device_lock: nextVal ? "已开启单设备会话锁。" : "已关闭单设备会话锁。",
        disclose_exam_rank_to_students: nextVal
          ? "已开启赛后向学生公开排名。"
          : "已关闭赛后向学生公开排名。",
      };
      setFeedback(labels[field]);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "更新考试模式配置失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleAcknowledgeAlerts = async (userId: number) => {
    setBusyAction(`ack-${userId}`);
    setError(null);
    setFeedback(null);
    try {
      const res = await acknowledgeParticipantProctorAlerts(contestId, userId, targetOrgId);
      const nextProctor = await fetchTeachContestProctor(contestId, targetOrgId).catch(() => null);
      if (nextProctor) {
        setProctor(nextProctor);
      }
      setFeedback(`已确认 ${res.acknowledged_count} 条监考告警。`);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "确认监考告警失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handlePublish = async () => {
    setBusyAction("publish");
    setError(null);
    setFeedback(null);
    try {
      const updated = await publishTeachContest(contestId, targetOrgId);
      syncFromDetail(updated);
      setFeedback("比赛已发布并排期。");
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发布比赛失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveProblems = async () => {
    setBusyAction("problems");
    setError(null);
    setFeedback(null);
    try {
      const updated = await replaceTeachContestProblems(
        contestId,
        editableProblems.map((p, idx) => ({
          problem_id: p.problem_id,
          label: p.label,
          sort_order: idx,
          max_score: p.max_score,
          wrong_penalty: p.wrong_penalty,
        })),
        targetOrgId,
      );
      syncFromDetail(updated);
      setFeedback("比赛题目配置已保存。");
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存比赛题目失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveTargets = async () => {
    if (!contest) {
      return;
    }
    setBusyAction("targets");
    setError(null);
    setFeedback(null);
    try {
      const updated =
        contest.enrollment_mode === "classes"
          ? await replaceTeachContestTargetClasses(contestId, selectedClassIds, targetOrgId)
          : await replaceTeachContestWhitelist(contestId, selectedWhitelistIds, targetOrgId);
      syncFromDetail(updated);
      setFeedback("参赛名单配置已保存。");
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存参赛名单失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleExtend = async (event: FormEvent) => {
    event.preventDefault();
    const mins = Number.parseInt(extendMinutes, 10);
    if (!Number.isInteger(mins) || mins <= 0) {
      setError("延长时间须为正整数分钟");
      return;
    }
    setBusyAction("extend");
    setError(null);
    setFeedback(null);
    try {
      const updated = await extendTeachContest(
        contestId,
        { add_minutes: mins, reason: extendReason.trim() || null },
        targetOrgId,
      );
      syncFromDetail(updated);
      setExtendReason("");
      setFeedback(`已将比赛延长 ${mins} 分钟并记入审计日志。`);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "延长比赛时间失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handlePostAnnouncement = async (event: FormEvent) => {
    event.preventDefault();
    if (!announcementText.trim()) {
      return;
    }
    setBusyAction("announce");
    setError(null);
    setFeedback(null);
    try {
      const updated = await postTeachContestAnnouncement(
        contestId,
        announcementText.trim(),
        targetOrgId,
      );
      syncFromDetail(updated);
      setAnnouncementText("");
      setFeedback("已向全体参赛选手发布公告。");
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发布比赛公告失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleUnfreeze = async () => {
    setBusyAction("unfreeze");
    setError(null);
    setFeedback(null);
    try {
      const updated = await unfreezeTeachContest(contestId, targetOrgId);
      syncFromDetail(updated);
      setFeedback("排行榜已解封并刷新。");
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "解封排行榜失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleToggleUpsolving = async () => {
    if (!contest) {
      return;
    }
    setBusyAction("upsolving");
    setError(null);
    setFeedback(null);
    try {
      const nextVal = !contest.upsolving_enabled;
      const updated = await updateTeachContest(
        contestId,
        { upsolving_enabled: nextVal },
        targetOrgId,
      );
      syncFromDetail(updated);
      setFeedback(
        nextVal
          ? "已开启赛后补题，补题提交不会影响最终排名。"
          : "已关闭赛后补题。",
      );
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "切换赛后补题状态失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleTriggerRejudge = async (event: FormEvent) => {
    event.preventDefault();
    if (!contest) {
      return;
    }
    const payload: {
      problem_id?: number;
      submission_ids?: number[];
      upgrade_pinned_bundle: boolean;
    } = {
      upgrade_pinned_bundle: upgradePinnedBundle,
    };
    if (rejudgeScope === "problem") {
      const pid = Number.parseInt(rejudgeProblemId, 10);
      if (!Number.isInteger(pid) || pid <= 0) {
        setError("请选择要重测的比赛题目");
        return;
      }
      payload.problem_id = pid;
    } else if (rejudgeScope === "submissions") {
      if (selectedRejudgeSubIds.length === 0) {
        setError("请先在下方提交列表中勾选至少一条提交记录");
        return;
      }
      payload.submission_ids = selectedRejudgeSubIds;
    }

    setBusyAction("rejudge");
    setError(null);
    setFeedback(null);
    try {
      const res = await triggerTeachContestRejudge(contestId, payload, targetOrgId);
      setFeedback(
        `已排队重测 ${res.queued_count} 条提交` +
          (res.upgraded_problem_ids.length > 0
            ? `（并已升级 ${res.upgraded_problem_ids.length} 道题的锁定测试数据包）。`
            : "。"),
      );
      setSelectedRejudgeSubIds([]);
      const nextStatus = await fetchTeachContestRejudgeStatus(contestId, targetOrgId).catch(
        () => null,
      );
      setRejudgeStatus(nextStatus);
      await loadAll();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发起比赛重测失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleOpenSub = async (submissionId: number) => {
    setLoadingSub(true);
    setSubError(null);
    setSelectedSub(null);
    try {
      const snap = await fetchSubmissionDetail(submissionId, targetOrgId);
      setSelectedSub(snap);
    } catch (err: unknown) {
      setSubError(getLocalizedApiError(err, "加载提交详情失败"));
    } finally {
      setLoadingSub(false);
    }
  };

  if (loading) {
    return (
      <div data-testid="teach-contest-detail-view">
        <AppleCard>正在加载比赛控制台...</AppleCard>
      </div>
    );
  }

  if (!contest) {
    return (
      <div data-testid="teach-contest-detail-view">
        <AppleCard className="space-y-3">
          <h1 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
            未找到比赛
          </h1>
          <div role="alert" className={`text-[14px] ${CONSOLE_ERROR_TEXT_CLASS}`}>
            {error ?? "无法加载该比赛。"}
          </div>
          <div>
            <Link
              href="/teach/assignments?tab=contests"
              className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
              <span>返回比赛列表</span>
            </Link>
          </div>
        </AppleCard>
      </div>
    );
  }

  const statusMeta = contestStatusZh(contest.effective_status);
  const showRejudge = contest.effective_status !== "draft" && contest.effective_status !== "scheduled";
  const showProctor = contest.status !== "draft" || contest.is_exam_mode;
  const problemsEditable =
    contest.effective_status === "draft" || contest.effective_status === "scheduled";

  const filteredAddProblems = availableProblems.filter((p) => {
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      p.problem_code.toLowerCase().includes(q) ||
      p.title.toLowerCase().includes(q) ||
      p.visibility.toLowerCase().includes(q)
    );
  });

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="teach-contest-detail-view"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2">
          <Link
            href="/teach/assignments?tab=contests"
            className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[13px] ${CONSOLE_LINK_CLASS}`}
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>返回比赛列表</span>
          </Link>
          <h1 className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]">
            {contest.title}
          </h1>
          <div className="flex flex-wrap items-center gap-1.5">
            <AppleBadge tone={statusMeta.tone} data-testid="contest-status-badge">
              {statusMeta.label}
            </AppleBadge>
            <AppleBadge tone="neutral">{SCORING_MODE_ZH[contest.scoring_mode]}</AppleBadge>
            <AppleBadge tone="neutral">{ENROLLMENT_MODE_ZH[contest.enrollment_mode]}</AppleBadge>
            {contest.is_exam_mode ? <AppleBadge tone="red">考试模式</AppleBadge> : null}
            {contest.is_exam_mode && contest.lock_workspace_tree ? (
              <AppleBadge tone="orange" data-testid="contest-workspace-lock-pill">
                <Lock className="h-3 w-3" strokeWidth={1.8} />
                <span>外部编程已锁</span>
              </AppleBadge>
            ) : null}
            {contest.is_exam_mode && contest.single_device_lock ? (
              <AppleBadge tone="purple" data-testid="contest-single-device-pill">
                单设备锁
              </AppleBadge>
            ) : null}
            {contest.is_exam_mode && contest.disclose_exam_rank_to_students ? (
              <AppleBadge tone="blue" data-testid="contest-rank-disclosed-pill">
                赛后公开排名
              </AppleBadge>
            ) : null}
            {contest.access_code ? (
              <AppleBadge tone="blue" className="font-mono">
                口令：{contest.access_code}
              </AppleBadge>
            ) : null}
          </div>
          <div
            data-ui-meta=""
            className="apple-tabular font-mono text-[12.5px] text-[var(--apple-ink-secondary)]"
          >
            {formatContestTimestamp(contest.start_at, tz)} →{" "}
            {formatContestTimestamp(contest.end_at, tz)} · 封榜 {contest.freeze_minutes_before_end}{" "}
            分钟
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {contest.status !== "draft" ? (
            <Link
              href={`/contests/${contest.id}/standings`}
              data-testid="teach-open-standings-btn"
              className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
            >
              <Trophy
                className="h-3.5 w-3.5 text-[#9a3412] dark:text-[#fdba74]"
                strokeWidth={1.8}
              />
              <span>排行榜</span>
            </Link>
          ) : null}
          {contest.freeze_minutes_before_end > 0 &&
          !contest.unfrozen_at &&
          contest.status !== "draft" ? (
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={busyAction === "unfreeze"}
              onClick={() => void handleUnfreeze()}
              data-testid="teach-unfreeze-btn"
            >
              <Unlock className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{busyAction === "unfreeze" ? "解封中..." : "解封排行榜"}</span>
            </AppleButton>
          ) : null}
          {contest.is_exam_mode &&
          contest.effective_status !== "ended" &&
          contest.effective_status !== "finalized" ? (
            <>
              <AppleButton
                variant={contest.lock_workspace_tree ? "primary" : "secondary"}
                size="sm"
                disabled={busyAction === "lock_workspace_tree"}
                onClick={() => void handleToggleExamSetting("lock_workspace_tree")}
                data-testid="contest-lock-workspace-toggle-btn"
              >
                外部编程锁定：{contest.lock_workspace_tree ? "开启" : "关闭"}
              </AppleButton>
              <AppleButton
                variant={contest.single_device_lock ? "primary" : "secondary"}
                size="sm"
                disabled={busyAction === "single_device_lock"}
                onClick={() => void handleToggleExamSetting("single_device_lock")}
                data-testid="contest-single-device-toggle-btn"
              >
                单设备锁：{contest.single_device_lock ? "开启" : "关闭"}
              </AppleButton>
            </>
          ) : null}
          {contest.is_exam_mode ? (
            <AppleButton
              variant={contest.disclose_exam_rank_to_students ? "primary" : "secondary"}
              size="sm"
              disabled={busyAction === "disclose_exam_rank_to_students"}
              onClick={() => void handleToggleExamSetting("disclose_exam_rank_to_students")}
              data-testid="contest-disclose-rank-toggle-btn"
            >
              赛后公开排名：{contest.disclose_exam_rank_to_students ? "开启" : "关闭"}
            </AppleButton>
          ) : null}
          {contest.status !== "draft" ? (
            <AppleButton
              variant={contest.upsolving_enabled ? "primary" : "secondary"}
              size="sm"
              disabled={busyAction === "upsolving"}
              onClick={() => void handleToggleUpsolving()}
              data-testid="contest-upsolving-toggle-btn"
            >
              {busyAction === "upsolving"
                ? "更新中..."
                : contest.upsolving_enabled
                  ? "赛后补题：开启"
                  : "赛后补题：关闭"}
            </AppleButton>
          ) : null}
          <AppleButton variant="secondary" size="sm" onClick={() => void loadAll()}>
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
          {contest.status === "draft" ? (
            <AppleButton
              variant="primary"
              size="md"
              disabled={busyAction === "publish"}
              onClick={() => void handlePublish()}
              data-testid="contest-publish-btn"
            >
              <Send className="h-4 w-4" strokeWidth={1.8} />
              <span>{busyAction === "publish" ? "发布中..." : "发布比赛"}</span>
            </AppleButton>
          ) : null}
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="contest-detail-error"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div
          role="status"
          data-testid="contest-detail-feedback"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      {contest.warnings.length > 0 ? (
        <div
          role="status"
          data-testid="contest-detail-warnings"
          className={`rounded-2xl px-4 py-3 text-[13.5px] ${CONSOLE_BANNER_TONES.orange}`}
        >
          <div className="flex items-center gap-1.5 font-semibold">
            <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
            <span>配置提醒</span>
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {contest.warnings.map((w) => (
              <li key={`${w.problem_id}-${w.label}`}>
                {formatContestConfigWarningZh(w, contest.is_exam_mode)}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <SectionLinks
        label="比赛管理区"
        items={[
          { id: "contest-problems", label: "比赛题目" },
          { id: "contest-targets", label: "参赛范围", visible: contest.enrollment_mode !== "org_open" },
          { id: "contest-operations", label: "延时与公告" },
          { id: "contest-rejudge", label: "重测", visible: showRejudge },
          { id: "contest-proctor", label: "监考", visible: Boolean(proctor && showProctor) },
          { id: "contest-submissions", label: `提交记录（${submissions.length}）` },
        ]}
      />

      <AppleCard id="contest-problems" className="scroll-mt-20 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <Pin className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              比赛题目与测试数据包锁定
            </h2>
          </div>
          {problemsEditable ? (
            <AppleButton
              variant="primary"
              size="sm"
              disabled={busyAction === "problems"}
              onClick={() => void handleSaveProblems()}
              data-testid="save-contest-problems-btn"
            >
              <Save className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{busyAction === "problems" ? "保存中..." : "保存题目"}</span>
            </AppleButton>
          ) : null}
        </div>

        <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
          <table data-records="wide" className="w-full min-w-[780px] border-collapse text-left text-[13px]">
            <thead>
              <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                <th className="whitespace-nowrap px-3.5 py-2.5">题标</th>
                <th className="whitespace-nowrap px-3.5 py-2.5">题目</th>
                <th className="whitespace-nowrap px-3.5 py-2.5">可见范围</th>
                <th className="whitespace-nowrap px-3.5 py-2.5">满分</th>
                <th className="whitespace-nowrap px-3.5 py-2.5">罚分/罚时</th>
                <th className="whitespace-nowrap px-3.5 py-2.5">锁定测试数据包</th>
                {problemsEditable ? (
                  <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                ) : null}
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--apple-glass-border)]">
              {contest.problems.map((p) => (
                <tr key={p.problem_id} data-testid={`teach-contest-problem-${p.label}`}>
                  <td data-label="题标" className="px-3.5 py-2.5 font-mono font-bold text-[var(--apple-ink)]">
                    {p.label}
                  </td>
                  <td data-cell="title" className="px-3.5 py-2.5">
                    <strong className="font-mono">{p.problem_code}</strong> · {p.title}
                  </td>
                  <td data-label="可见范围" className="px-3.5 py-2.5">
                    <AppleBadge tone="neutral">{problemVisibilityZh(p.visibility)}</AppleBadge>
                  </td>
                  <td data-label="满分" className="apple-tabular px-3.5 py-2.5 font-mono">{p.max_score}</td>
                  <td data-label="罚分/罚时" className="apple-tabular px-3.5 py-2.5 font-mono">{p.wrong_penalty}</td>
                  <td data-label="测试数据包" className="px-3.5 py-2.5">
                    {p.pinned_bundle_id ? (
                      <div className="flex flex-wrap items-center gap-1.5">
                        <AppleBadge
                          tone="blue"
                          className="font-mono"
                          data-testid={`pinned-bundle-${p.label}`}
                        >
                          {p.pinned_bundle_id} v{p.pinned_bundle_version} ({p.pinned_time_limit_ms}{" "}
                          ms)
                        </AppleBadge>
                        {p.update_available ? (
                          <AppleBadge
                            tone="orange"
                            data-testid={`bundle-update-available-${p.label}`}
                          >
                            有新版本 (v{p.latest_bundle_version})
                          </AppleBadge>
                        ) : null}
                      </div>
                    ) : (
                      <span className="font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        未锁定（当前：{p.active_bundle_id ?? "无"}
                        {p.active_bundle_version ? ` v${p.active_bundle_version}` : ""}）
                      </span>
                    )}
                  </td>
                  {problemsEditable ? (
                    <td data-cell="actions" className="whitespace-nowrap px-3.5 py-2.5 text-right">
                      <AppleButton
                        variant="danger"
                        size="sm"
                        className={CONSOLE_DANGER_BTN_CLASS}
                        onClick={() =>
                          setEditableProblems((prev) =>
                            prev
                              .filter((item) => item.problem_id !== p.problem_id)
                              .map((item, idx) => ({
                                ...item,
                                label: defaultContestLabel(idx),
                              })),
                          )
                        }
                      >
                        移除
                      </AppleButton>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {problemsEditable ? (
          <div className="space-y-2.5">
            <input
              type="search"
              placeholder="按题号或标题添加比赛题目..."
              value={problemSearch}
              onChange={(event) => setProblemSearch(event.target.value)}
              className={INPUT_CLASS}
            />
            <div className="max-h-52 divide-y divide-[var(--apple-glass-border)] overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/50">
              {filteredAddProblems.slice(0, 20).map((prob) => {
                const exists = editableProblems.some((p) => p.problem_id === prob.id);
                return (
                  <div
                    key={prob.id}
                    className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-[13.5px]"
                  >
                    <div className="flex min-w-0 items-center gap-2">
                      <strong className="font-mono text-[var(--apple-ink)]">
                        {prob.problem_code}
                      </strong>
                      <span className="truncate text-[var(--apple-ink)]">{prob.title}</span>
                      <AppleBadge tone="neutral">{problemVisibilityZh(prob.visibility)}</AppleBadge>
                    </div>
                    <AppleButton
                      variant={exists ? "ghost" : "secondary"}
                      size="sm"
                      disabled={exists}
                      onClick={() =>
                        setEditableProblems((prev) => [
                          ...prev,
                          {
                            problem_id: prob.id,
                            problem_code: prob.problem_code,
                            title: prob.title,
                            visibility: prob.visibility,
                            label: defaultContestLabel(prev.length),
                            max_score: contest.scoring_mode === "cf" ? 500 : 100,
                            wrong_penalty: defaultWrongPenaltyForMode(contest.scoring_mode),
                          },
                        ])
                      }
                    >
                      {exists ? "已添加" : "+ 添加"}
                    </AppleButton>
                  </div>
                );
              })}
            </div>
          </div>
        ) : null}
      </AppleCard>

      {contest.enrollment_mode !== "org_open" ? (
        <AppleCard id="contest-targets" className="scroll-mt-20 space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              {contest.enrollment_mode === "classes" ? "参赛班级" : "学生白名单"}
            </h2>
            <AppleButton
              variant="primary"
              size="sm"
              disabled={busyAction === "targets"}
              onClick={() => void handleSaveTargets()}
              data-testid="save-contest-targets-btn"
            >
              <Save className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{busyAction === "targets" ? "保存中..." : "保存参赛名单"}</span>
            </AppleButton>
          </div>

          {contest.enrollment_mode === "classes" ? (
            <div className="flex flex-wrap gap-2">
              {classes.map((cls) => (
                <label
                  key={cls.id}
                  className="flex cursor-pointer items-center gap-2 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-1.5 text-[13.5px] text-[var(--apple-ink)]"
                >
                  <input
                    type="checkbox"
                    checked={selectedClassIds.includes(cls.id)}
                    onChange={() =>
                      setSelectedClassIds((prev) =>
                        prev.includes(cls.id)
                          ? prev.filter((id) => id !== cls.id)
                          : [...prev, cls.id],
                      )
                    }
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>{cls.name}</span>
                </label>
              ))}
            </div>
          ) : (
            <div className="max-h-48 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
              {students.map((stu) => (
                <label
                  key={stu.id}
                  className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                >
                  <input
                    type="checkbox"
                    checked={selectedWhitelistIds.includes(stu.id)}
                    onChange={() =>
                      setSelectedWhitelistIds((prev) =>
                        prev.includes(stu.id)
                          ? prev.filter((id) => id !== stu.id)
                          : [...prev, stu.id],
                      )
                    }
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>
                    {stu.display_name}（{stu.username}）
                  </span>
                </label>
              ))}
            </div>
          )}
        </AppleCard>
      ) : null}

      <div id="contest-operations" className="grid scroll-mt-20 grid-cols-1 gap-5 lg:grid-cols-2">
        <AppleCard data-testid="contest-extend-panel" className="space-y-4">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
            >
              <Clock className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              赛时控制 · 延长比赛时间
            </h2>
          </div>

          <form onSubmit={(event) => void handleExtend(event)} className="space-y-3.5">
            <div className="space-y-1.5">
              <label
                htmlFor="extend-minutes"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                延长时长（分钟）
              </label>
              <input
                id="extend-minutes"
                type="number"
                min={1}
                max={1440}
                value={extendMinutes}
                onChange={(event) => setExtendMinutes(event.target.value)}
                data-testid="contest-extend-minutes-input"
                className={`${INPUT_CLASS} apple-tabular font-mono`}
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="extend-reason"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                延长原因（记入审计日志）
              </label>
              <input
                id="extend-reason"
                type="text"
                placeholder="如：评测队列拥堵补时"
                value={extendReason}
                onChange={(event) => setExtendReason(event.target.value)}
                data-testid="contest-extend-reason-input"
                className={INPUT_CLASS}
              />
            </div>
            <AppleButton
              type="submit"
              variant="primary"
              size="sm"
              disabled={contest.status === "draft" || busyAction === "extend"}
              data-testid="contest-extend-submit-btn"
            >
              {busyAction === "extend" ? "延长中..." : "确认延长时间"}
            </AppleButton>
          </form>
        </AppleCard>

        <AppleCard data-testid="contest-announcement-panel" className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
              >
                <Megaphone className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                赛时公告
              </h2>
            </div>
            <AppleBadge tone="neutral">{contest.announcements.length}</AppleBadge>
          </div>

          <form onSubmit={(event) => void handlePostAnnouncement(event)} className="space-y-3">
            <textarea
              rows={3}
              placeholder="输入面向全体参赛学生的题面澄清或广播通知..."
              value={announcementText}
              onChange={(event) => setAnnouncementText(event.target.value)}
              data-testid="contest-announcement-input"
              className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
            />
            <AppleButton
              type="submit"
              variant="primary"
              size="sm"
              disabled={!announcementText.trim() || busyAction === "announce"}
              data-testid="contest-announcement-submit-btn"
            >
              <Bell className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{busyAction === "announce" ? "发送中..." : "发布公告"}</span>
            </AppleButton>
          </form>

          {contest.announcements.length > 0 ? (
            <div className="space-y-2">
              {contest.announcements.map((ann) => (
                <div
                  key={ann.id}
                  className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5 text-[13.5px]"
                >
                  <div
                    data-ui-meta=""
                    className="apple-tabular font-mono text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                  >
                    {ann.author_name} · {formatContestTimestamp(ann.created_at, tz)}
                  </div>
                  <div className="mt-1 text-[var(--apple-ink)]">{ann.content}</div>
                </div>
              ))}
            </div>
          ) : null}
        </AppleCard>
      </div>

      {showRejudge ? (
        <AppleCard id="contest-rejudge" data-testid="contest-rejudge-panel" className="scroll-mt-20 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
              >
                <RotateCcw className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                比赛范围重测队列
              </h2>
            </div>
            {rejudgeStatus ? (
              <AppleBadge
                tone={rejudgeStatus.in_progress ? "orange" : "neutral"}
                className="font-mono"
                data-testid="contest-rejudge-status"
              >
                {rejudgeStatus.in_progress
                  ? `重测中：待完成 ${rejudgeStatus.pending_count}（运行 ${rejudgeStatus.running_count}，排队 ${rejudgeStatus.queued_count}）`
                  : `空闲 · 共 ${rejudgeStatus.total_submissions} 条提交`}
              </AppleBadge>
            ) : null}
          </div>

          <form onSubmit={(event) => void handleTriggerRejudge(event)} className="space-y-4">
            <div className="flex flex-wrap items-center gap-4 text-[13.5px] font-medium text-[var(--apple-ink)]">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "contest"}
                  onChange={() => setRejudgeScope("contest")}
                  data-testid="rejudge-scope-contest"
                  className="accent-[var(--apple-blue)]"
                />
                <span>整场比赛</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "problem"}
                  onChange={() => setRejudgeScope("problem")}
                  data-testid="rejudge-scope-problem"
                  className="accent-[var(--apple-blue)]"
                />
                <span>指定单题</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "submissions"}
                  onChange={() => setRejudgeScope("submissions")}
                  data-testid="rejudge-scope-submissions"
                  className="accent-[var(--apple-blue)]"
                />
                <span>已勾选提交（{selectedRejudgeSubIds.length}）</span>
              </label>
            </div>

            {rejudgeScope === "problem" ? (
              <div className="max-w-sm space-y-1.5">
                <label
                  htmlFor="rejudge-problem-select"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  目标题目
                </label>
                <select
                  id="rejudge-problem-select"
                  value={rejudgeProblemId}
                  onChange={(event) => setRejudgeProblemId(event.target.value)}
                  data-testid="rejudge-problem-select"
                  className={INPUT_CLASS}
                >
                  {contest.problems.map((p) => (
                    <option key={p.problem_id} value={String(p.problem_id)}>
                      {p.label} — {p.problem_code}（{p.title}）
                    </option>
                  ))}
                </select>
              </div>
            ) : null}

            <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
              <input
                type="checkbox"
                checked={upgradePinnedBundle}
                onChange={(event) => setUpgradePinnedBundle(event.target.checked)}
                data-testid="rejudge-upgrade-bundle-checkbox"
                className="h-4 w-4 rounded accent-[var(--apple-blue)]"
              />
              <span>重测前将锁定测试数据包升级至最新已发布版本（记入审计日志）</span>
            </label>

            <div>
              <AppleButton
                type="submit"
                variant="primary"
                size="sm"
                disabled={busyAction === "rejudge"}
                data-testid="contest-rejudge-submit-btn"
              >
                <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{busyAction === "rejudge" ? "排队重测中..." : "发起重测"}</span>
              </AppleButton>
            </div>
          </form>
        </AppleCard>
      ) : null}

      {proctor && showProctor ? (
        <AppleCard id="contest-proctor" data-testid="teach-contest-proctor-panel" className="scroll-mt-20 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.red}`}
              >
                <ShieldAlert className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                实时监考面板（在线 {proctor.active_participants}/{proctor.total_participants}）
              </h2>
            </div>
            <AppleBadge
              tone={proctor.unacknowledged_alerts === 0 ? "green" : "red"}
              data-testid="proctor-unacknowledged-count"
            >
              {proctor.unacknowledged_alerts} 条未确认告警
            </AppleBadge>
          </div>

          {proctor.participants.length === 0 ? (
            <div
              data-ui-state="empty"
              className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
            >
              暂无参赛学生
            </div>
          ) : (
            <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
              <table data-records="standard" className="w-full min-w-[820px] border-collapse text-left text-[13px]">
                <thead>
                  <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    <th className="whitespace-nowrap px-3.5 py-2.5">学生</th>
                    <th className="whitespace-nowrap px-3.5 py-2.5">参赛状态</th>
                    <th className="whitespace-nowrap px-3.5 py-2.5">活跃设备</th>
                    <th className="whitespace-nowrap px-3.5 py-2.5">实时成绩与评测结果</th>
                    <th className="whitespace-nowrap px-3.5 py-2.5">换设备告警</th>
                    <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--apple-glass-border)]">
                  {proctor.participants.map((p) => {
                    const problemEntries = Object.entries(p.problem_states ?? {});
                    return (
                      <tr key={p.user_id} data-testid={`proctor-participant-row-${p.user_id}`}>
                        <td data-cell="title" className="px-3.5 py-2.5">
                          <div className="font-semibold text-[var(--apple-ink)]">
                            {p.display_name}
                          </div>
                          <div
                            data-ui-meta=""
                            className="font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                          >
                            {p.username}
                          </div>
                        </td>
                        <td data-label="参赛状态" className="apple-tabular px-3.5 py-2.5">
                          {participationStatusZh(p.participation_status)} · {p.submission_count} 次提交
                        </td>
                        <td data-label="活跃设备"
                          className="px-3.5 py-2.5 font-mono text-[12px]"
                          data-testid={`proctor-device-${p.user_id}`}
                        >
                          {p.active_exam_ip || p.active_exam_session_prefix ? (
                            <div>
                              <div className="text-[var(--apple-ink)]">
                                {p.active_exam_ip ?? "未知地址"}
                              </div>
                              {p.active_exam_session_prefix ? (
                                <div
                                  data-ui-meta=""
                                  className="text-[11px] text-[var(--apple-ink-secondary)]"
                                >
                                  会话 {p.active_exam_session_prefix}…
                                </div>
                              ) : null}
                            </div>
                          ) : (
                            <span className="text-[var(--apple-ink-secondary)]">—</span>
                          )}
                        </td>
                        <td data-label="成绩" className="px-3.5 py-2.5">
                          <div className="apple-tabular mb-1 font-mono font-semibold text-[var(--apple-ink)]">
                            {p.score} 分 · 通过 {p.solved_count} 题
                          </div>
                          {problemEntries.length > 0 ? (
                            <div className="flex flex-wrap gap-1.5">
                              {problemEntries.map(([lbl, st]) => {
                                const solved = Boolean(st?.solved);
                                const lastVerdict =
                                  typeof st?.last_verdict === "string" ? st.last_verdict : null;
                                const pScore = typeof st?.score === "number" ? st.score : 0;
                                const attempts = typeof st?.attempts === "number" ? st.attempts : 0;
                                const displayVerdict = lastVerdict
                                  ? formatSubmissionStatusZh(lastVerdict)
                                  : solved
                                    ? "AC"
                                    : "—";
                                return (
                                  <AppleBadge
                                    key={lbl}
                                    tone={solved ? "green" : attempts > 0 ? "orange" : "neutral"}
                                    className="font-mono"
                                    data-testid={`proctor-verdict-${p.user_id}-${lbl}`}
                                  >
                                    {lbl}: {displayVerdict} ({pScore})
                                  </AppleBadge>
                                );
                              })}
                            </div>
                          ) : (
                            <span className="text-[12.5px] text-[var(--apple-ink-secondary)]">
                              暂无提交
                            </span>
                          )}
                        </td>
                        <td data-label="告警" className="px-3.5 py-2.5">
                          {p.proctor_alerts.length === 0 ? (
                            <span className="text-[var(--apple-ink-secondary)]">无</span>
                          ) : (
                            <div className="space-y-1.5">
                              <AppleBadge
                                tone={p.unacknowledged_alert_count === 0 ? "neutral" : "red"}
                                data-testid={`proctor-alert-badge-${p.user_id}`}
                              >
                                {p.unacknowledged_alert_count > 0
                                  ? `${p.unacknowledged_alert_count} 次换设备告警`
                                  : `${p.proctor_alerts.length} 次换设备（已确认）`}
                              </AppleBadge>
                              <div className="space-y-1">
                                {p.proctor_alerts.map((alert, idx) => (
                                  <div
                                    key={`${alert.switched_at}-${idx}`}
                                    data-testid={`proctor-alert-item-${p.user_id}-${idx}`}
                                    className={`rounded-xl px-2.5 py-1.5 font-mono text-[11.5px] ${
                                      alert.acknowledged_at
                                        ? "border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)]"
                                        : CONSOLE_BANNER_TONES.red
                                    }`}
                                  >
                                    <div>{formatAlertIpTransitionZh(alert)}</div>
                                    <div className="apple-tabular">
                                      {formatContestTimestamp(alert.switched_at, tz)}
                                      {alert.acknowledged_at ? " · 已确认" : " · 待确认"}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </td>
                        <td data-cell="actions" className="whitespace-nowrap px-3.5 py-2.5 text-right">
                          {p.unacknowledged_alert_count > 0 ? (
                            <AppleButton
                              variant="primary"
                              size="sm"
                              disabled={busyAction === `ack-${p.user_id}`}
                              onClick={() => void handleAcknowledgeAlerts(p.user_id)}
                              data-testid={`proctor-ack-btn-${p.user_id}`}
                            >
                              {busyAction === `ack-${p.user_id}` ? "确认中..." : "确认告警"}
                            </AppleButton>
                          ) : (
                            <span className="text-[var(--apple-ink-secondary)]">—</span>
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
      ) : null}

      <AppleCard id="contest-submissions" data-testid="teach-contest-submissions-panel" className="scroll-mt-20 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            赛时实时提交记录
          </h2>
          <AppleBadge tone="neutral">{submissions.length}</AppleBadge>
        </div>

        {submissions.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无比赛提交记录
          </div>
        ) : (
          <div className="@container/records max-h-[65dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table data-records="wide" className="w-full min-w-[840px] border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="w-10 whitespace-nowrap px-3 py-2.5">选</th>
                  <th className="whitespace-nowrap px-3 py-2.5">编号</th>
                  <th className="whitespace-nowrap px-3 py-2.5">学生</th>
                  <th className="whitespace-nowrap px-3 py-2.5">题目</th>
                  <th className="whitespace-nowrap px-3 py-2.5">评测结果</th>
                  <th className="whitespace-nowrap px-3 py-2.5">得分</th>
                  <th className="whitespace-nowrap px-3 py-2.5">语言</th>
                  <th className="whitespace-nowrap px-3 py-2.5">耗时 / 内存</th>
                  <th className="whitespace-nowrap px-3 py-2.5">提交时间</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {submissions.map((sub) => (
                  <tr
                    key={sub.id}
                    onClick={() => void handleOpenSub(sub.id)}
                    data-testid={`teach-contest-sub-row-${sub.id}`}
                    className="cursor-pointer transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                  >
                    <td className="px-3 py-2.5" onClick={(event) => event.stopPropagation()}>
                      <input
                        type="checkbox"
                        aria-label={`选择提交 #${sub.id}`}
                        checked={selectedRejudgeSubIds.includes(sub.id)}
                        onChange={() =>
                          setSelectedRejudgeSubIds((prev) =>
                            prev.includes(sub.id)
                              ? prev.filter((id) => id !== sub.id)
                              : [...prev, sub.id],
                          )
                        }
                        data-testid={`rejudge-select-sub-${sub.id}`}
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      />
                    </td>
                    <td data-label="编号" className="apple-tabular px-3 py-2.5 font-mono">#{sub.id}</td>
                    <td data-cell="title" className="px-3 py-2.5 font-medium text-[var(--apple-ink)]">
                      {sub.display_name || sub.username || `#${sub.user_id}`}
                    </td>
                    <td data-label="题目" className="px-3 py-2.5 font-mono">{sub.label ?? sub.problem_code ?? "—"}</td>
                    <td data-label="评测结果" className="px-3 py-2.5">
                      <AppleBadge tone={getSubmissionBadgeTone(sub.verdict, sub.status)}>
                        {formatSubmissionStatusZh(sub.verdict, sub.status)}
                      </AppleBadge>
                    </td>
                    <td data-label="得分" className="apple-tabular px-3 py-2.5 font-mono">
                      {sub.raw_score !== null && sub.max_score !== null
                        ? `${sub.raw_score}/${sub.max_score}`
                        : `${sub.passed_cases ?? 0}/${sub.total_cases}`}
                    </td>
                    <td data-label="语言" className="px-3 py-2.5 font-mono">{sub.language}</td>
                    <td data-label="耗时 / 内存" className="apple-tabular px-3 py-2.5 font-mono text-[12.5px]">
                      {sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} /{" "}
                      {formatSubmissionMemoryKb(sub.memory_kb)}
                    </td>
                    <td data-label="时间" className="apple-tabular px-3 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                      {formatContestTimestamp(sub.created_at, tz)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>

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
