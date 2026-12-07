"use client";

import { motion } from "motion/react";
import { Archive, ClipboardList, Plus, Send, SlidersHorizontal, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { TeachContestsPanel } from "@/components/TeachContestsPanel";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import {
  archiveTeachAssignment,
  createTeachAssignment,
  fetchTeachAssignments,
  publishTeachAssignment,
} from "@/lib/assignment-api";
import {
  formatAssignmentTimestamp,
  fromDateTimeLocalValue,
  type AssignmentStatus,
  type TeachAssignmentSummary,
} from "@/lib/assignment-domain";
import {
  CONSOLE_BADGE_TONES,
  CONSOLE_BANNER_TONES,
  CONSOLE_ICON_TONES,
} from "@/lib/console-contrast";
import type { ClassDetail, OrgUserDetail, ProblemDifficulty, ProblemListItem } from "@/lib/types";

function assignmentStatusZh(status: AssignmentStatus): {
  label: string;
  tone: "green" | "orange" | "neutral";
} {
  if (status === "published") return { label: "已发布", tone: "green" };
  if (status === "draft") return { label: "草稿", tone: "orange" };
  return { label: "已归档", tone: "neutral" };
}

function difficultyZh(difficulty: ProblemDifficulty): {
  label: string;
  tone: "green" | "orange" | "red";
} {
  if (difficulty === "easy") return { label: "简单", tone: "green" };
  if (difficulty === "hard") return { label: "困难", tone: "red" };
  return { label: "中等", tone: "orange" };
}

function formatDueAtZh(iso: string | null, tz: string): string {
  return iso ? formatAssignmentTimestamp(iso, tz) : "不限截止";
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachAssignmentsView() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const initialTab = searchParams.get("tab") === "contests" ? "contests" : "assignments";
  const initialCreate = searchParams.get("create") === "1";
  const [sectionTab, setSectionTab] = useState<"assignments" | "contests">(initialTab);
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [assignments, setAssignments] = useState<TeachAssignmentSummary[]>([]);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [statusFilter, setStatusFilter] = useState<AssignmentStatus | "">("");
  const [classFilter, setClassFilter] = useState<string>("");

  const [showCreateForm, setShowCreateForm] = useState(
    initialTab === "assignments" && initialCreate,
  );
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [dueAtLocal, setDueAtLocal] = useState("");
  const [hardDeadline, setHardDeadline] = useState(false);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedStudentIds, setSelectedStudentIds] = useState<number[]>([]);
  const [selectedProblems, setSelectedProblems] = useState<ProblemListItem[]>([]);
  const [problemSearch, setProblemSearch] = useState("");
  const [studentSearch, setStudentSearch] = useState("");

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
      const parsedClassId = classFilter ? Number.parseInt(classFilter, 10) : null;
      const [asgnResp, classList, studentList, problemResp] = await Promise.all([
        fetchTeachAssignments(
          {
            status: statusFilter,
            classId: Number.isInteger(parsedClassId) ? parsedClassId : null,
          },
          targetOrgId,
          controller.signal,
        ),
        fetchTeachClasses(targetOrgId, controller.signal),
        fetchTeachOrgStudents(targetOrgId, controller.signal),
        fetchProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
      ]);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      setAssignments(asgnResp.items);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(problemResp.items);
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载作业列表失败"));
      setLoading(false);
    }
  }, [classFilter, statusFilter, targetOrgId]);

  useEffect(() => {
    const tabParam = searchParams.get("tab");
    const createParam = searchParams.get("create") === "1";
    if (tabParam === "contests") {
      setSectionTab("contests");
    } else if (tabParam === "assignments" || createParam) {
      setSectionTab("assignments");
      if (createParam) {
        setShowCreateForm(true);
      }
    }
  }, [searchParams]);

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

  const addProblemToDraft = (prob: ProblemListItem) => {
    setSelectedProblems((prev) =>
      prev.some((item) => item.id === prob.id) ? prev : [...prev, prob],
    );
  };

  const removeProblemFromDraft = (problemId: number) => {
    setSelectedProblems((prev) => prev.filter((item) => item.id !== problemId));
  };

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    const trimmedTitle = title.trim();
    if (!trimmedTitle) {
      setError("请输入作业标题");
      return;
    }
    setBusyAction("create");
    setError(null);
    setFeedback(null);
    try {
      const created = await createTeachAssignment(
        {
          title: trimmedTitle,
          description: description.trim() || null,
          due_at: fromDateTimeLocalValue(dueAtLocal),
          hard_deadline: hardDeadline,
          problem_ids: selectedProblems.map((p) => p.id),
          class_ids: selectedClassIds,
          student_ids: selectedStudentIds,
        },
        targetOrgId,
      );
      setTitle("");
      setDescription("");
      setDueAtLocal("");
      setHardDeadline(false);
      setSelectedClassIds([]);
      setSelectedStudentIds([]);
      setSelectedProblems([]);
      setShowCreateForm(false);
      router.push(`/teach/assignments/${created.id}`);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "创建作业失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuickPublish = async (assignmentId: number) => {
    setBusyAction(`publish:${assignmentId}`);
    setError(null);
    setFeedback(null);
    try {
      const updated = await publishTeachAssignment(assignmentId, targetOrgId);
      setFeedback(`已发布作业「${updated.title}」。`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发布作业失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuickArchive = async (assignmentId: number) => {
    setBusyAction(`archive:${assignmentId}`);
    setError(null);
    setFeedback(null);
    try {
      const updated = await archiveTeachAssignment(assignmentId, targetOrgId);
      setFeedback(`已归档作业「${updated.title}」。`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "归档作业失败"));
    } finally {
      setBusyAction(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="作业与比赛管理" />;
  }

  const activeClasses = classes.filter((cls) => cls.status === "active");
  const activeStudents = students.filter((stu) => stu.status === "active");
  const filteredProblems = availableProblems.filter((prob) => {
    if (selectedProblems.some((p) => p.id === prob.id)) {
      return false;
    }
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      prob.problem_code.toLowerCase().includes(q) || prob.title.toLowerCase().includes(q)
    );
  });
  const filteredStudents = activeStudents.filter((stu) => {
    const q = studentSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      stu.username.toLowerCase().includes(q) || stu.display_name.toLowerCase().includes(q)
    );
  });

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="teach-assignments-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="作业与比赛切换"
          className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
        >
          {(
            [
              { value: "assignments", label: "作业管理", testId: "teach-tab-assignments" },
              { value: "contests", label: "比赛管理", testId: "teach-tab-contests" },
            ] as const
          ).map((tab) => {
            const active = sectionTab === tab.value;
            return (
              <button
                key={tab.value}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={tab.testId}
                onClick={() => setSectionTab(tab.value)}
                className={`relative z-10 cursor-pointer rounded-full px-4 py-1.5 text-[13.5px] font-medium transition-colors whitespace-nowrap ${
                  active
                    ? "text-[var(--apple-ink)]"
                    : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
                }`}
              >
                {active ? (
                  <motion.span
                    layoutId="teach-assignments-section-tabs"
                    transition={APPLE_SPRING_SNAPPY}
                    className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                  />
                ) : null}
                {tab.label}
              </button>
            );
          })}
        </div>
      </div>

      {sectionTab === "contests" ? (
        <TeachContestsPanel initialOpenCreate={initialTab === "contests" && initialCreate} />
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
              作业管理
            </h1>
            <AppleButton
              variant={showCreateForm ? "secondary" : "primary"}
              size="md"
              data-testid="assignment-create-toggle-btn"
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
                  <span>新建作业</span>
                </>
              )}
            </AppleButton>
          </div>

          {error ? (
            <div
              role="alert"
              data-testid="teach-assignments-error"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
            >
              {error}
            </div>
          ) : null}
          {feedback ? (
            <div
              role="status"
              data-testid="teach-assignments-feedback"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
            >
              {feedback}
            </div>
          ) : null}

          {showCreateForm ? (
            <AppleCard>
              <form
                className="space-y-4"
                data-testid="assignment-create-form"
                onSubmit={(event) => void handleCreate(event)}
              >
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <ClipboardList className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    创建新作业
                  </h2>
                </div>

                <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="create-asgn-title"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      作业标题
                    </label>
                    <input
                      id="create-asgn-title"
                      type="text"
                      required
                      maxLength={200}
                      placeholder="如：第 3 周图论专题练习"
                      value={title}
                      onChange={(event) => setTitle(event.target.value)}
                      data-testid="assignment-title-input"
                      className={INPUT_CLASS}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="create-asgn-due"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      截止时间（可选）
                    </label>
                    <input
                      id="create-asgn-due"
                      type="datetime-local"
                      value={dueAtLocal}
                      onChange={(event) => setDueAtLocal(event.target.value)}
                      data-testid="assignment-due-at-input"
                      className={INPUT_CLASS}
                    />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="create-asgn-desc"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    作业说明（可选）
                  </label>
                  <textarea
                    id="create-asgn-desc"
                    rows={2}
                    placeholder="填写训练目标、提示或要求..."
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                    data-testid="assignment-description-input"
                    className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                  />
                </div>

                <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
                  <input
                    type="checkbox"
                    checked={hardDeadline}
                    onChange={(event) => setHardDeadline(event.target.checked)}
                    data-testid="assignment-hard-deadline-checkbox"
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>启用硬截止（逾期后的 AC 不计入完成进度）</span>
                </label>

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                        目标班级
                      </span>
                      <AppleBadge tone="blue">已选 {selectedClassIds.length}</AppleBadge>
                    </div>
                    <div className="max-h-44 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                      {activeClasses.length === 0 ? (
                        <div
                          data-ui-state="empty"
                          className="text-[13px] text-[var(--apple-ink-secondary)]"
                        >
                          暂无可选进行中班级
                        </div>
                      ) : (
                        activeClasses.map((cls) => (
                          <label
                            key={cls.id}
                            className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                          >
                            <input
                              type="checkbox"
                              checked={selectedClassIds.includes(cls.id)}
                              onChange={() => toggleClassId(cls.id)}
                              data-testid={`create-target-class-${cls.id}`}
                              className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                            />
                            <span>
                              {cls.name}（{cls.student_count} 人）
                            </span>
                          </label>
                        ))
                      )}
                    </div>
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                        指定个别学生
                      </span>
                      <AppleBadge tone="blue">已选 {selectedStudentIds.length}</AppleBadge>
                    </div>
                    <input
                      type="text"
                      placeholder="按姓名或用户名筛选学生..."
                      value={studentSearch}
                      onChange={(event) => setStudentSearch(event.target.value)}
                      className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                    />
                    <div className="max-h-36 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                      {filteredStudents.length === 0 ? (
                        <div
                          data-ui-state="empty"
                          className="text-[13px] text-[var(--apple-ink-secondary)]"
                        >
                          无匹配学生
                        </div>
                      ) : (
                        filteredStudents.map((stu) => (
                          <label
                            key={stu.id}
                            className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                          >
                            <input
                              type="checkbox"
                              checked={selectedStudentIds.includes(stu.id)}
                              onChange={() => toggleStudentId(stu.id)}
                              data-testid={`create-target-student-${stu.id}`}
                              className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                            />
                            <span>
                              {stu.display_name}{" "}
                              <span className="font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                ({stu.username})
                              </span>
                            </span>
                          </label>
                        ))
                      )}
                    </div>
                  </div>
                </div>

                <div className="space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      初始题目列表
                    </span>
                    <AppleBadge tone="blue">已选 {selectedProblems.length} 题</AppleBadge>
                  </div>
                  <input
                    type="text"
                    placeholder="按题号或标题搜索已发布题目..."
                    value={problemSearch}
                    onChange={(event) => setProblemSearch(event.target.value)}
                    data-testid="create-problem-search-input"
                    className={INPUT_CLASS}
                  />

                  {selectedProblems.length > 0 ? (
                    <div className="flex flex-wrap gap-2">
                      {selectedProblems.map((prob, index) => (
                        <span
                          key={prob.id}
                          className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] font-medium ${CONSOLE_BADGE_TONES.blue}`}
                        >
                          <span className="apple-tabular font-mono">#{index + 1}</span>
                          <span className="font-mono">{prob.problem_code}</span>
                          <span>· {prob.title}</span>
                          <button
                            type="button"
                            onClick={() => removeProblemFromDraft(prob.id)}
                            aria-label={`移除 ${prob.problem_code}`}
                            className="shrink-0 cursor-pointer rounded-full p-0.5 hover:bg-[#0055b3]/15 dark:hover:bg-[#93c5fd]/20"
                          >
                            <X className="h-3 w-3" strokeWidth={2} />
                          </button>
                        </span>
                      ))}
                    </div>
                  ) : null}

                  <div className="max-h-56 divide-y divide-[var(--apple-glass-border)] overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/50">
                    {filteredProblems.slice(0, 30).map((prob) => {
                      const diff = difficultyZh(prob.difficulty);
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
                            <AppleBadge tone={diff.tone}>{diff.label}</AppleBadge>
                          </div>
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            data-testid={`create-add-problem-${prob.problem_code}`}
                            onClick={() => addProblemToDraft(prob)}
                          >
                            添加
                          </AppleButton>
                        </div>
                      );
                    })}
                    {filteredProblems.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="px-4 py-4 text-[13px] text-[var(--apple-ink-secondary)]"
                      >
                        暂无更多可添加的已发布题目
                      </div>
                    ) : null}
                  </div>
                </div>

                <div>
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={busyAction === "create"}
                    data-testid="assignment-create-submit-btn"
                  >
                    {busyAction === "create" ? "创建中..." : "创建草稿作业"}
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
                  id="asgn-status-filter"
                  aria-label="按作业状态筛选"
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value as AssignmentStatus | "")}
                  data-testid="teach-assignments-status-filter"
                  className="h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                >
                  <option value="">全部状态</option>
                  <option value="draft">草稿</option>
                  <option value="published">已发布</option>
                  <option value="archived">已归档</option>
                </select>
              </div>

              <select
                id="asgn-class-filter"
                aria-label="按目标班级筛选"
                value={classFilter}
                onChange={(event) => setClassFilter(event.target.value)}
                data-testid="teach-assignments-class-filter"
                className="h-9 min-w-0 max-w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] sm:min-w-[180px]"
              >
                <option value="">全部班级</option>
                {classes.map((cls) => (
                  <option key={cls.id} value={String(cls.id)}>
                    {cls.name}
                  </option>
                ))}
              </select>
            </div>

            {loading ? (
              <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载作业...</div>
            ) : assignments.length === 0 ? (
              <div
                data-ui-state="empty"
                data-testid="teach-assignments-empty"
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
              >
                <span>暂无作业记录</span>
                <AppleButton variant="primary" size="sm" onClick={() => setShowCreateForm(true)}>
                  新建作业
                </AppleButton>
              </div>
            ) : (
              <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                <table className="w-full min-w-[840px] border-collapse text-left text-[13.5px]">
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="whitespace-nowrap px-4 py-2.5">作业标题</th>
                      <th className="whitespace-nowrap px-4 py-2.5">状态</th>
                      <th className="whitespace-nowrap px-4 py-2.5">截止时间</th>
                      <th className="whitespace-nowrap px-4 py-2.5">题目数</th>
                      <th className="whitespace-nowrap px-4 py-2.5">布置范围</th>
                      <th className="whitespace-nowrap px-4 py-2.5 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {assignments.map((asgn) => {
                      const statusMeta = assignmentStatusZh(asgn.status);
                      return (
                        <tr
                          key={asgn.id}
                          data-testid={`teach-assignment-row-${asgn.id}`}
                          className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                        >
                          <td className="px-4 py-3">
                            <Link
                              href={`/teach/assignments/${asgn.id}`}
                              data-testid={`open-assignment-${asgn.id}`}
                              className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                            >
                              {asgn.title}
                            </Link>
                            <div
                              data-ui-meta=""
                              className="mt-0.5 text-[12px] text-[var(--apple-ink-secondary)]"
                            >
                              创建人：{asgn.created_by_display_name}（{asgn.created_by_username}）
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                          </td>
                          <td className="px-4 py-3">
                            <div className="apple-tabular font-mono text-[12.5px] text-[var(--apple-ink)]">
                              {formatDueAtZh(asgn.due_at, tz)}
                            </div>
                            <div className="mt-1">
                              <AppleBadge tone={asgn.hard_deadline ? "red" : "blue"}>
                                {asgn.hard_deadline ? "硬截止" : "软截止"}
                              </AppleBadge>
                            </div>
                          </td>
                          <td className="apple-tabular px-4 py-3 font-mono font-medium">
                            {asgn.problem_count}
                          </td>
                          <td className="px-4 py-3">
                            <div className="text-[13px] text-[var(--apple-ink)]">
                              {asgn.target_classes.length > 0
                                ? asgn.target_classes.map((c) => c.class_name).join("、")
                                : "未选班级"}
                              {asgn.target_student_count > 0
                                ? ` + ${asgn.target_student_count} 名学生`
                                : ""}
                            </div>
                            <div
                              data-ui-meta=""
                              className="apple-tabular mt-0.5 text-[12px] text-[var(--apple-ink-secondary)]"
                            >
                              共 {asgn.resolved_student_count} 名在读学生
                            </div>
                          </td>
                          <td className="min-w-[230px] whitespace-nowrap px-4 py-3">
                            <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                              <Link
                                href={`/teach/assignments/${asgn.id}`}
                                className="inline-flex h-8 shrink-0 items-center whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                              >
                                矩阵与编辑
                              </Link>
                              {asgn.status === "draft" ? (
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  disabled={busyAction !== null}
                                  onClick={() => void handleQuickPublish(asgn.id)}
                                  data-testid={`quick-publish-${asgn.id}`}
                                >
                                  <Send className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>发布</span>
                                </AppleButton>
                              ) : null}
                              {asgn.status !== "archived" ? (
                                <AppleButton
                                  variant="secondary"
                                  size="sm"
                                  disabled={busyAction !== null}
                                  onClick={() => void handleQuickArchive(asgn.id)}
                                  data-testid={`quick-archive-${asgn.id}`}
                                >
                                  <Archive className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>归档</span>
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
        </>
      )}
    </motion.div>
  );
}
