"use client";

import { AlertTriangle, Plus, Send, ShieldAlert, SlidersHorizontal, Trophy, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import {
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  fetchTeachProblems,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import { fromDateTimeLocalValue, toDateTimeLocalValue } from "@/lib/assignment-domain";
import {
  createTeachContest,
  fetchTeachContests,
  publishTeachContest,
} from "@/lib/contest-api";
import {
  applyExamModePreset,
  defaultContestLabel,
  defaultWrongPenaltyForMode,
  formatContestTimestamp,
  parseUtcIsoMs,
  type ContestEnrollmentMode,
  type ContestScoringMode,
  type ContestStatus,
  type TeachContestSummary,
} from "@/lib/contest-domain";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
} from "@/lib/console-contrast";
import type { ClassDetail, OrgUserDetail, ProblemListItem, ProblemVisibility } from "@/lib/types";

interface DraftContestProblem {
  problem: ProblemListItem;
  label: string;
  maxScore: number;
  wrongPenalty: number;
}

const SCORING_MODE_ZH: Readonly<Record<ContestScoringMode, { label: string; shortLabel: string }>> =
  {
    cf: { label: "CF（时间衰减计分）", shortLabel: "CF" },
    icpc: { label: "ICPC（过题数与罚时）", shortLabel: "ICPC" },
    oi: { label: "OI（赛时封评，末次计分）", shortLabel: "OI" },
    ioi: { label: "IOI（实时子任务最高分）", shortLabel: "IOI" },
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

function validateContestWindowZh(
  startIso: string | null,
  endIso: string | null,
  freezeMinutes: number,
): string | null {
  if (!startIso || !endIso) {
    return "请填写比赛开始时间与结束时间";
  }
  const startMs = parseUtcIsoMs(startIso);
  const endMs = parseUtcIsoMs(endIso);
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
    return "开始时间或结束时间格式无效";
  }
  if (endMs <= startMs) {
    return "结束时间必须晚于开始时间";
  }
  const durationMinutes = (endMs - startMs) / 60000;
  if (freezeMinutes < 0 || freezeMinutes >= durationMinutes) {
    return "封榜时长须大于等于 0 且小于比赛总时长";
  }
  return null;
}

function defaultStartEndLocal(): { start: string; end: string } {
  const now = new Date();
  const start = new Date(now.getTime() + 10 * 60 * 1000);
  const end = new Date(start.getTime() + 120 * 60 * 1000);
  return {
    start: toDateTimeLocalValue(start.toISOString()),
    end: toDateTimeLocalValue(end.toISOString()),
  };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachContestsPanel({
  initialOpenCreate = false,
}: {
  initialOpenCreate?: boolean;
}) {
  const router = useRouter();
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [contests, setContests] = useState<TeachContestSummary[]>([]);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [statusFilter, setStatusFilter] = useState<ContestStatus | "">("");
  const [modeFilter, setModeFilter] = useState<ContestScoringMode | "">("");

  const [showCreateForm, setShowCreateForm] = useState(initialOpenCreate);
  const initialTimes = useMemo(() => defaultStartEndLocal(), []);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [scoringMode, setScoringMode] = useState<ContestScoringMode>("icpc");
  const [enrollmentMode, setEnrollmentMode] = useState<ContestEnrollmentMode>("classes");
  const [accessCode, setAccessCode] = useState("");
  const [startAtLocal, setStartAtLocal] = useState(initialTimes.start);
  const [endAtLocal, setEndAtLocal] = useState(initialTimes.end);
  const [freezeMinutes, setFreezeMinutes] = useState("0");
  const [isExamMode, setIsExamMode] = useState(false);
  const [hideStandings, setHideStandings] = useState(false);
  const [lockWorkspaceTree, setLockWorkspaceTree] = useState(false);
  const [singleDeviceLock, setSingleDeviceLock] = useState(false);
  const [discloseExamRank, setDiscloseExamRank] = useState(false);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedStudentIds, setSelectedStudentIds] = useState<number[]>([]);
  const [selectedProblems, setSelectedProblems] = useState<DraftContestProblem[]>([]);
  const [problemSearch, setProblemSearch] = useState("");

  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadWorkspace = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const [contestResp, classList, studentList, teachProbResp, browseProbResp] =
        await Promise.all([
          fetchTeachContests(
            { status: statusFilter, scoringMode: modeFilter },
            targetOrgId,
            controller.signal,
          ),
          fetchTeachClasses(targetOrgId, controller.signal),
          fetchTeachOrgStudents(targetOrgId, controller.signal),
          fetchTeachProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
          fetchProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        ]);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      const mergedMap = new Map<number, ProblemListItem>();
      for (const item of teachProbResp.items) {
        if (item.status !== "archived") {
          mergedMap.set(item.id, item);
        }
      }
      for (const item of browseProbResp.items) {
        if (item.status !== "archived" && !mergedMap.has(item.id)) {
          mergedMap.set(item.id, item);
        }
      }
      setContests(contestResp.items);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(Array.from(mergedMap.values()));
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载比赛列表失败"));
      setLoading(false);
    }
  }, [modeFilter, statusFilter, targetOrgId]);

  useEffect(() => {
    if (initialOpenCreate) {
      setShowCreateForm(true);
    }
  }, [initialOpenCreate]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }
    void loadWorkspace();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, loadWorkspace]);

  const handleScoringModeChange = (nextMode: ContestScoringMode) => {
    setScoringMode(nextMode);
    const defaultPen = defaultWrongPenaltyForMode(nextMode);
    setSelectedProblems((prev) =>
      prev.map((item) => ({
        ...item,
        wrongPenalty: defaultPen,
      })),
    );
  };

  const handleToggleExamMode = (checked: boolean) => {
    const next = applyExamModePreset(
      {
        isExamMode,
        enrollmentMode,
        accessCode,
        hideStandingsFromStudents: hideStandings,
        lockWorkspaceTree,
        singleDeviceLock,
        discloseExamRankToStudents: discloseExamRank,
      },
      checked,
    );
    setIsExamMode(next.isExamMode);
    setEnrollmentMode(next.enrollmentMode);
    setAccessCode(next.accessCode);
    setHideStandings(next.hideStandingsFromStudents);
    setLockWorkspaceTree(next.lockWorkspaceTree);
    setSingleDeviceLock(next.singleDeviceLock);
    setDiscloseExamRank(next.discloseExamRankToStudents);
  };

  const addProblem = (prob: ProblemListItem) => {
    setSelectedProblems((prev) => {
      if (prev.some((p) => p.problem.id === prob.id)) {
        return prev;
      }
      return [
        ...prev,
        {
          problem: prob,
          label: defaultContestLabel(prev.length),
          maxScore: scoringMode === "cf" ? 500 : 100,
          wrongPenalty: defaultWrongPenaltyForMode(scoringMode),
        },
      ];
    });
  };

  const removeProblem = (problemId: number) => {
    setSelectedProblems((prev) =>
      prev
        .filter((p) => p.problem.id !== problemId)
        .map((item, idx) => ({ ...item, label: defaultContestLabel(idx) })),
    );
  };

  const toggleClassId = (classId: number) => {
    setSelectedClassIds((prev) =>
      prev.includes(classId) ? prev.filter((id) => id !== classId) : [...prev, classId],
    );
  };

  const toggleStudentId = (studentId: number) => {
    setSelectedStudentIds((prev) =>
      prev.includes(studentId) ? prev.filter((id) => id !== studentId) : [...prev, studentId],
    );
  };

  const previewWarnings = useMemo(() => {
    const kind = isExamMode ? "考试" : "比赛";
    return selectedProblems
      .filter(
        (item) =>
          item.problem.visibility === "platform_public" || item.problem.visibility === "org_only",
      )
      .map(
        (item) =>
          `题目 ${item.label}（${item.problem.problem_code}）当前为「${problemVisibilityZh(item.problem.visibility)}」，可能在${kind}外已对学生可见。`,
      );
  }, [isExamMode, selectedProblems]);

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setFeedback(null);

    const startIso = fromDateTimeLocalValue(startAtLocal);
    const endIso = fromDateTimeLocalValue(endAtLocal);
    const freezeVal = Number.parseInt(freezeMinutes || "0", 10) || 0;
    const winErr = validateContestWindowZh(startIso, endIso, freezeVal);
    if (winErr) {
      setError(winErr);
      return;
    }
    if (!startIso || !endIso) {
      return;
    }

    setBusyAction("create");
    try {
      const created = await createTeachContest(
        {
          title: title.trim(),
          description: description.trim() || null,
          scoring_mode: scoringMode,
          enrollment_mode: enrollmentMode,
          access_code: enrollmentMode === "org_open" ? accessCode.trim() || null : null,
          start_at: startIso,
          end_at: endIso,
          freeze_minutes_before_end: freezeVal,
          is_exam_mode: isExamMode,
          hide_standings_from_students: isExamMode ? true : hideStandings,
          lock_workspace_tree: isExamMode ? lockWorkspaceTree : false,
          single_device_lock: isExamMode ? singleDeviceLock : false,
          disclose_exam_rank_to_students: isExamMode ? discloseExamRank : false,
          problems: selectedProblems.map((item, idx) => ({
            problem_id: item.problem.id,
            label: item.label,
            sort_order: idx,
            max_score: item.maxScore,
            wrong_penalty: item.wrongPenalty,
          })),
          class_ids: enrollmentMode === "classes" ? selectedClassIds : undefined,
          whitelist_user_ids: enrollmentMode === "whitelist" ? selectedStudentIds : undefined,
        },
        targetOrgId,
      );
      router.push(`/teach/contests/${created.id}`);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "创建比赛失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuickPublish = async (contestId: number) => {
    setBusyAction(`publish-${contestId}`);
    setError(null);
    setFeedback(null);
    try {
      await publishTeachContest(contestId, targetOrgId);
      setFeedback(`已发布比赛 #${contestId}。`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发布比赛失败"));
    } finally {
      setBusyAction(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="比赛管理" />;
  }

  const filteredProblems = availableProblems.filter((prob) => {
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      prob.problem_code.toLowerCase().includes(q) ||
      prob.title.toLowerCase().includes(q) ||
      prob.visibility.toLowerCase().includes(q)
    );
  });

  return (
    <div className="space-y-5" data-testid="teach-contests-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          比赛管理
        </h1>
        <AppleButton
          variant={showCreateForm ? "secondary" : "primary"}
          size="md"
          data-testid="contest-create-toggle-btn"
          onClick={() => setShowCreateForm((prev) => !prev)}
        >
          {showCreateForm ? (
            <>
              <X className="h-4 w-4" strokeWidth={1.8} />
              <span>取消新建</span>
            </>
          ) : (
            <>
              <Plus className="h-4 w-4" strokeWidth={1.8} />
              <span>新建比赛</span>
            </>
          )}
        </AppleButton>
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="teach-contests-error"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div
          role="status"
          data-testid="teach-contests-feedback"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      {showCreateForm ? (
        <AppleCard>
          <form
            className="space-y-4"
            data-testid="contest-create-form"
            onSubmit={(event) => void handleCreate(event)}
          >
            <div className="flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
              >
                <Trophy className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                创建新比赛
              </h2>
            </div>

            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-title"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  比赛标题
                </label>
                <input
                  id="create-contest-title"
                  type="text"
                  required
                  maxLength={200}
                  placeholder="如：第 5 周 OI 模拟赛"
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                  data-testid="contest-title-input"
                  className={INPUT_CLASS}
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-mode"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  赛制模式
                </label>
                <select
                  id="create-contest-mode"
                  value={scoringMode}
                  onChange={(event) =>
                    handleScoringModeChange(event.target.value as ContestScoringMode)
                  }
                  data-testid="contest-scoring-mode-select"
                  className={INPUT_CLASS}
                >
                  {(Object.keys(SCORING_MODE_ZH) as ContestScoringMode[]).map((mode) => (
                    <option key={mode} value={mode}>
                      {SCORING_MODE_ZH[mode].label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-enroll"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  参赛方式
                </label>
                <select
                  id="create-contest-enroll"
                  value={enrollmentMode}
                  onChange={(event) =>
                    setEnrollmentMode(event.target.value as ContestEnrollmentMode)
                  }
                  data-testid="contest-enrollment-mode-select"
                  className={INPUT_CLASS}
                >
                  <option value="classes">{ENROLLMENT_MODE_ZH.classes}</option>
                  <option value="org_open" disabled={isExamMode}>
                    {ENROLLMENT_MODE_ZH.org_open}
                  </option>
                  <option value="whitelist">{ENROLLMENT_MODE_ZH.whitelist}</option>
                </select>
              </div>

              {enrollmentMode === "org_open" ? (
                <div className="space-y-1.5">
                  <label
                    htmlFor="create-contest-code"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    参赛口令（可选）
                  </label>
                  <input
                    id="create-contest-code"
                    type="text"
                    maxLength={64}
                    placeholder="留空表示免密报名"
                    value={accessCode}
                    onChange={(event) => setAccessCode(event.target.value)}
                    data-testid="contest-access-code-input"
                    className={INPUT_CLASS}
                  />
                </div>
              ) : null}

              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-start"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  开始时间
                </label>
                <input
                  id="create-contest-start"
                  type="datetime-local"
                  required
                  value={startAtLocal}
                  onChange={(event) => setStartAtLocal(event.target.value)}
                  data-testid="contest-start-at-input"
                  className={INPUT_CLASS}
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-end"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  结束时间
                </label>
                <input
                  id="create-contest-end"
                  type="datetime-local"
                  required
                  value={endAtLocal}
                  onChange={(event) => setEndAtLocal(event.target.value)}
                  data-testid="contest-end-at-input"
                  className={INPUT_CLASS}
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="create-contest-freeze"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  封榜时长（赛前分钟数）
                </label>
                <input
                  id="create-contest-freeze"
                  type="number"
                  min={0}
                  value={freezeMinutes}
                  onChange={(event) => setFreezeMinutes(event.target.value)}
                  data-testid="contest-freeze-input"
                  className={`${INPUT_CLASS} apple-tabular font-mono`}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="create-contest-desc"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                比赛说明（可选）
              </label>
              <textarea
                id="create-contest-desc"
                rows={2}
                placeholder="填写赛前须知或规则说明..."
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                data-testid="contest-description-input"
                className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              />
            </div>

            <div className="space-y-2.5 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-4">
              <div className="flex flex-wrap items-center gap-x-6 gap-y-2.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
                <label className="flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    checked={isExamMode}
                    onChange={(event) => handleToggleExamMode(event.target.checked)}
                    data-testid="contest-exam-mode-checkbox"
                    className="h-4 w-4 rounded accent-[var(--apple-red)]"
                  />
                  <span>考试模式预设（限班级/白名单、隐藏榜单、默认锁定在线编程）</span>
                </label>
                <label className="flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    checked={isExamMode ? true : hideStandings}
                    disabled={isExamMode}
                    onChange={(event) => setHideStandings(event.target.checked)}
                    data-testid="contest-hide-standings-checkbox"
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>对学生隐藏排行榜</span>
                </label>
                {isExamMode ? (
                  <>
                    <label className="flex cursor-pointer items-center gap-2">
                      <input
                        type="checkbox"
                        checked={lockWorkspaceTree}
                        onChange={(event) => setLockWorkspaceTree(event.target.checked)}
                        data-testid="contest-lock-workspace-checkbox"
                        className="h-4 w-4 rounded accent-[var(--apple-red)]"
                      />
                      <span>锁定外部在线编程文件树</span>
                    </label>
                    <label className="flex cursor-pointer items-center gap-2">
                      <input
                        type="checkbox"
                        checked={singleDeviceLock}
                        onChange={(event) => setSingleDeviceLock(event.target.checked)}
                        data-testid="contest-single-device-checkbox"
                        className="h-4 w-4 rounded accent-[var(--apple-red)]"
                      />
                      <span>单设备会话锁与切设备告警</span>
                    </label>
                    <label className="flex cursor-pointer items-center gap-2">
                      <input
                        type="checkbox"
                        checked={discloseExamRank}
                        onChange={(event) => setDiscloseExamRank(event.target.checked)}
                        data-testid="contest-disclose-rank-checkbox"
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      />
                      <span>考试结束后公开排名</span>
                    </label>
                  </>
                ) : null}
              </div>
            </div>

            {enrollmentMode === "classes" ? (
              <div className="space-y-2">
                <span className="block text-[13px] font-medium text-[var(--apple-ink)]">
                  参赛班级
                </span>
                <div className="flex flex-wrap gap-2 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                  {classes
                    .filter((c) => c.status === "active")
                    .map((cls) => (
                      <label
                        key={cls.id}
                        className="flex cursor-pointer items-center gap-2 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-1.5 text-[13px] text-[var(--apple-ink)]"
                      >
                        <input
                          type="checkbox"
                          checked={selectedClassIds.includes(cls.id)}
                          onChange={() => toggleClassId(cls.id)}
                          data-testid={`contest-target-class-${cls.id}`}
                          className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                        />
                        <span>{cls.name}</span>
                      </label>
                    ))}
                </div>
              </div>
            ) : null}

            {enrollmentMode === "whitelist" ? (
              <div className="space-y-2">
                <span className="block text-[13px] font-medium text-[var(--apple-ink)]">
                  白名单学生
                </span>
                <div className="max-h-44 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                  {students.map((stu) => (
                    <label
                      key={stu.id}
                      className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                    >
                      <input
                        type="checkbox"
                        checked={selectedStudentIds.includes(stu.id)}
                        onChange={() => toggleStudentId(stu.id)}
                        data-testid={`contest-whitelist-student-${stu.id}`}
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      />
                      <span>
                        {stu.display_name}（{stu.username}）
                      </span>
                    </label>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <span className="text-[13.5px] font-semibold text-[var(--apple-ink)]">比赛题目</span>
                <AppleBadge tone="blue">已选 {selectedProblems.length} 题</AppleBadge>
              </div>

              {previewWarnings.length > 0 ? (
                <div
                  role="status"
                  data-testid="contest-create-visibility-warning"
                  className={`rounded-2xl px-4 py-3 text-[13px] ${CONSOLE_BANNER_TONES.orange}`}
                >
                  <div className="flex items-center gap-1.5 font-semibold">
                    <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
                    <span>题目可见性提醒</span>
                  </div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-5">
                    {previewWarnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {selectedProblems.length > 0 ? (
                <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                  <table className="w-full min-w-[680px] border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="whitespace-nowrap px-3.5 py-2">题标</th>
                        <th className="whitespace-nowrap px-3.5 py-2">题目</th>
                        <th className="whitespace-nowrap px-3.5 py-2">可见范围</th>
                        <th className="whitespace-nowrap px-3.5 py-2">满分</th>
                        <th className="whitespace-nowrap px-3.5 py-2">罚分/罚时</th>
                        <th className="whitespace-nowrap px-3.5 py-2 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--apple-glass-border)]">
                      {selectedProblems.map((item) => (
                        <tr key={item.problem.id}>
                          <td className="px-3.5 py-2 font-mono font-bold text-[var(--apple-ink)]">
                            {item.label}
                          </td>
                          <td className="px-3.5 py-2">
                            <span className="font-mono font-medium">
                              {item.problem.problem_code}
                            </span>{" "}
                            · {item.problem.title}
                          </td>
                          <td className="px-3.5 py-2">
                            <AppleBadge tone="neutral">
                              {problemVisibilityZh(item.problem.visibility)}
                            </AppleBadge>
                          </td>
                          <td className="px-3.5 py-2">
                            <input
                              type="number"
                              min={1}
                              value={item.maxScore}
                              aria-label={`${item.label} 满分`}
                              onChange={(e) => {
                                const val = Number.parseInt(e.target.value, 10) || 100;
                                setSelectedProblems((prev) =>
                                  prev.map((p) =>
                                    p.problem.id === item.problem.id
                                      ? { ...p, maxScore: val }
                                      : p,
                                  ),
                                );
                              }}
                              className="apple-tabular h-8 w-24 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)]"
                            />
                          </td>
                          <td className="px-3.5 py-2">
                            <input
                              type="number"
                              min={0}
                              value={item.wrongPenalty}
                              aria-label={`${item.label} 罚分`}
                              onChange={(e) => {
                                const val = Number.parseInt(e.target.value, 10) || 0;
                                setSelectedProblems((prev) =>
                                  prev.map((p) =>
                                    p.problem.id === item.problem.id
                                      ? { ...p, wrongPenalty: val }
                                      : p,
                                  ),
                                );
                              }}
                              className="apple-tabular h-8 w-24 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)]"
                            />
                          </td>
                          <td className="whitespace-nowrap px-3.5 py-2 text-right">
                            <AppleButton
                              variant="danger"
                              size="sm"
                              className={CONSOLE_DANGER_BTN_CLASS}
                              onClick={() => removeProblem(item.problem.id)}
                            >
                              移除
                            </AppleButton>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}

              <input
                type="search"
                placeholder="按题号或标题筛选可用题目..."
                value={problemSearch}
                onChange={(event) => setProblemSearch(event.target.value)}
                className={INPUT_CLASS}
              />

              <div className="max-h-56 divide-y divide-[var(--apple-glass-border)] overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/50">
                {filteredProblems.slice(0, 40).map((prob) => {
                  const alreadyAdded = selectedProblems.some((p) => p.problem.id === prob.id);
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
                        <AppleBadge tone="neutral">
                          {problemVisibilityZh(prob.visibility)}
                        </AppleBadge>
                      </div>
                      <AppleButton
                        variant={alreadyAdded ? "ghost" : "secondary"}
                        size="sm"
                        disabled={alreadyAdded}
                        data-testid={`contest-add-problem-${prob.problem_code}`}
                        onClick={() => addProblem(prob)}
                      >
                        {alreadyAdded ? "已添加" : "+ 添加"}
                      </AppleButton>
                    </div>
                  );
                })}
              </div>
            </div>

            <div>
              <AppleButton
                type="submit"
                variant="primary"
                size="md"
                disabled={busyAction === "create"}
                data-testid="contest-create-submit-btn"
              >
                {busyAction === "create" ? "创建中..." : "创建草稿比赛"}
              </AppleButton>
            </div>
          </form>
        </AppleCard>
      ) : null}

      <AppleCard className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <SlidersHorizontal
              className="h-4 w-4 text-[var(--apple-ink-secondary)]"
              strokeWidth={1.8}
            />
            <select
              aria-label="按比赛状态筛选"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value as ContestStatus | "")}
              className="h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            >
              <option value="">全部状态</option>
              <option value="draft">草稿</option>
              <option value="scheduled">即将开始</option>
              <option value="running">进行中</option>
              <option value="ended">已结束</option>
              <option value="finalized">已终榜</option>
            </select>
          </div>
          <select
            aria-label="按赛制筛选"
            value={modeFilter}
            onChange={(event) => setModeFilter(event.target.value as ContestScoringMode | "")}
            className="h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
          >
            <option value="">全部赛制</option>
            <option value="cf">CF</option>
            <option value="icpc">ICPC</option>
            <option value="oi">OI</option>
            <option value="ioi">IOI</option>
          </select>
        </div>

        {loading ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载比赛列表...</div>
        ) : contests.length === 0 ? (
          <div
            data-ui-state="empty"
            data-testid="teach-contests-empty"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            <span>暂无比赛记录</span>
            <AppleButton variant="primary" size="sm" onClick={() => setShowCreateForm(true)}>
              新建比赛
            </AppleButton>
          </div>
        ) : (
          <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table
              data-testid="teach-contests-table"
              className="w-full min-w-[820px] border-collapse text-left text-[13.5px]"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="whitespace-nowrap px-4 py-2.5">比赛名称</th>
                  <th className="whitespace-nowrap px-4 py-2.5">赛制</th>
                  <th className="whitespace-nowrap px-4 py-2.5">状态</th>
                  <th className="whitespace-nowrap px-4 py-2.5">起止时间</th>
                  <th className="whitespace-nowrap px-4 py-2.5">题数</th>
                  <th className="whitespace-nowrap px-4 py-2.5">参赛人数</th>
                  <th className="whitespace-nowrap px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {contests.map((contest) => {
                  const statusMeta = contestStatusZh(contest.effective_status);
                  const modeMeta = SCORING_MODE_ZH[contest.scoring_mode];
                  return (
                    <tr
                      key={contest.id}
                      data-testid={`teach-contest-row-${contest.id}`}
                      className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Link
                            href={`/teach/contests/${contest.id}`}
                            className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                          >
                            {contest.title}
                          </Link>
                          {contest.is_exam_mode ? (
                            <AppleBadge tone="red">考试模式</AppleBadge>
                          ) : null}
                          {(contest.unacknowledged_alert_count ?? 0) > 0 ? (
                            <AppleBadge
                              tone="red"
                              data-testid={`teach-contest-alert-count-${contest.id}`}
                            >
                              <ShieldAlert className="h-3 w-3" strokeWidth={1.8} />
                              <span>{contest.unacknowledged_alert_count} 条告警</span>
                            </AppleBadge>
                          ) : null}
                        </div>
                      </td>
                      <td className="px-4 py-3 font-mono font-medium">{modeMeta.shortLabel}</td>
                      <td className="px-4 py-3">
                        <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                      </td>
                      <td className="apple-tabular px-4 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {formatContestTimestamp(contest.start_at, tz)} →{" "}
                        {formatContestTimestamp(contest.end_at, tz)}
                      </td>
                      <td className="apple-tabular px-4 py-3 font-mono">{contest.problem_count}</td>
                      <td className="apple-tabular px-4 py-3 font-mono">
                        {contest.active_participant_count}/{contest.participant_count}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3">
                        <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                          <Link
                            href={`/teach/contests/${contest.id}`}
                            data-testid={`manage-contest-${contest.id}`}
                            className="inline-flex h-8 shrink-0 items-center whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                          >
                            管理
                          </Link>
                          {contest.status === "draft" ? (
                            <AppleButton
                              variant="primary"
                              size="sm"
                              disabled={busyAction === `publish-${contest.id}`}
                              onClick={() => void handleQuickPublish(contest.id)}
                            >
                              <Send className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>发布</span>
                            </AppleButton>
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
    </div>
  );
}
