"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  Archive,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Download,
  GripVertical,
  RefreshCw,
  Save,
  Send,
  Trash2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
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
  downloadTeachAssignmentMatrixCsv,
  fetchTeachAssignmentCellSubmissions,
  fetchTeachAssignmentDetail,
  fetchTeachAssignmentMatrix,
  publishTeachAssignment,
  putTeachAssignmentProblems,
  putTeachAssignmentTargets,
  updateTeachAssignment,
} from "@/lib/assignment-api";
import {
  formatAssignmentTimestamp,
  formatCompletionPercent,
  fromDateTimeLocalValue,
  reorderProblemList,
  toDateTimeLocalValue,
  type AssignmentCellStatus,
  type AssignmentCellSubmissionsResponse,
  type AssignmentMatrixResponse,
  type AssignmentProblemItem,
  type AssignmentStatus,
  type AssignmentSubmissionItem,
  type TeachAssignmentDetail,
} from "@/lib/assignment-domain";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_KPI_TEXT_TONES,
  CONSOLE_LINK_CLASS,
  CONSOLE_SELECTED_CARD_CLASS,
} from "@/lib/console-contrast";
import { formatSubmissionMemoryKb } from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";
import type { ClassDetail, OrgUserDetail, ProblemDifficulty, ProblemListItem } from "@/lib/types";

interface TeachAssignmentDetailViewProps {
  assignmentId: string;
}

const CELL_LEGEND_ORDER: readonly AssignmentCellStatus[] = [
  "pre_assigned_ac",
  "on_time_ac",
  "late_ac",
  "attempted",
  "not_started",
];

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

function cellMetaZh(status: AssignmentCellStatus): {
  label: string;
  shortLabel: string;
  tone: "blue" | "green" | "orange" | "red" | "neutral";
} {
  switch (status) {
    case "pre_assigned_ac":
      return { label: "发布前 AC", shortLabel: "前置 AC", tone: "blue" };
    case "on_time_ac":
      return { label: "按时 AC", shortLabel: "按时 AC", tone: "green" };
    case "late_ac":
      return { label: "补交 AC", shortLabel: "补交 AC", tone: "orange" };
    case "attempted":
      return { label: "尝试未过", shortLabel: "未通过", tone: "red" };
    case "not_started":
      return { label: "未开始", shortLabel: "—", tone: "neutral" };
  }
}

function contextTypeZh(ctx: string): string {
  if (ctx === "contest") return "比赛提交";
  if (ctx === "upsolving") return "赛后补题";
  return "题库练习";
}

function formatDueAtZh(iso: string | null, tz: string): string {
  return iso ? formatAssignmentTimestamp(iso, tz) : "不限截止";
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachAssignmentDetailView({ assignmentId }: TeachAssignmentDetailViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [detail, setDetail] = useState<TeachAssignmentDetail | null>(null);
  const [matrix, setMatrix] = useState<AssignmentMatrixResponse | null>(null);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [activeTab, setActiveTab] = useState<"matrix" | "editor">("matrix");
  const [tabInitialized, setTabInitialized] = useState(false);
  const [matrixClassFilter, setMatrixClassFilter] = useState<string>("");

  const [titleInput, setTitleInput] = useState("");
  const [descriptionInput, setDescriptionInput] = useState("");
  const [dueAtLocalInput, setDueAtLocalInput] = useState("");
  const [hardDeadlineInput, setHardDeadlineInput] = useState(false);
  const [orderedProblems, setOrderedProblems] = useState<AssignmentProblemItem[]>([]);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedStudentIds, setSelectedStudentIds] = useState<number[]>([]);
  const [problemSearch, setProblemSearch] = useState("");
  const [studentSearch, setStudentSearch] = useState("");

  const [drillData, setDrillData] = useState<AssignmentCellSubmissionsResponse | null>(null);
  const [selectedSubmissionId, setSelectedSubmissionId] = useState<number | null>(null);
  const [loadingDrill, setLoadingDrill] = useState(false);
  const [drillError, setDrillError] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);

  const [loading, setLoading] = useState(true);
  const [loadingMatrix, setLoadingMatrix] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqRef = useRef(0);
  const matrixReqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const matrixControllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const syncEditorFromDetail = useCallback((nextDetail: TeachAssignmentDetail) => {
    setTitleInput(nextDetail.title);
    setDescriptionInput(nextDetail.description ?? "");
    setDueAtLocalInput(toDateTimeLocalValue(nextDetail.due_at));
    setHardDeadlineInput(nextDetail.hard_deadline);
    setOrderedProblems(nextDetail.problems);
    setSelectedClassIds(nextDetail.targets.classes.map((c) => c.class_id));
    setSelectedStudentIds(nextDetail.targets.students.map((s) => s.student_id));
  }, []);

  const loadMatrixOnly = useCallback(
    async (classIdStr: string) => {
      matrixControllerRef.current?.abort();
      const controller = new AbortController();
      matrixControllerRef.current = controller;
      const reqId = ++matrixReqRef.current;

      setLoadingMatrix(true);
      try {
        const parsedClassId = classIdStr ? Number.parseInt(classIdStr, 10) : null;
        const nextMatrix = await fetchTeachAssignmentMatrix(
          assignmentId,
          Number.isInteger(parsedClassId) ? parsedClassId : null,
          targetOrgId,
          controller.signal,
        );
        if (controller.signal.aborted || reqId !== matrixReqRef.current) {
          return;
        }
        setMatrix(nextMatrix);
      } catch (err: unknown) {
        if (controller.signal.aborted || reqId !== matrixReqRef.current || isAbortError(err)) {
          return;
        }
        setError(getLocalizedApiError(err, "加载完成矩阵失败"));
      } finally {
        if (reqId === matrixReqRef.current) {
          setLoadingMatrix(false);
        }
      }
    },
    [assignmentId, targetOrgId],
  );

  const loadAll = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const parsedClassId = matrixClassFilter ? Number.parseInt(matrixClassFilter, 10) : null;
      const [detailData, matrixData, classList, studentList, problemList] = await Promise.all([
        fetchTeachAssignmentDetail(assignmentId, targetOrgId, controller.signal),
        fetchTeachAssignmentMatrix(
          assignmentId,
          Number.isInteger(parsedClassId) ? parsedClassId : null,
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
      setDetail(detailData);
      setMatrix(matrixData);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(problemList.items);
      syncEditorFromDetail(detailData);
      if (!tabInitialized) {
        setActiveTab(detailData.status === "draft" ? "editor" : "matrix");
        setTabInitialized(true);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载作业详情失败"));
      setLoading(false);
    }
  }, [assignmentId, matrixClassFilter, syncEditorFromDetail, tabInitialized, targetOrgId]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }
    void loadAll();
    return () => {
      controllerRef.current?.abort();
      matrixControllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, loadAll]);

  useEffect(() => {
    if (!drawerOpen) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen]);

  const handleSaveMetadata = async (event: FormEvent) => {
    event.preventDefault();
    setBusyAction("save-meta");
    setError(null);
    setFeedback(null);
    try {
      const updated = await updateTeachAssignment(
        assignmentId,
        {
          title: titleInput.trim(),
          description: descriptionInput.trim() || null,
          due_at: fromDateTimeLocalValue(dueAtLocalInput),
          hard_deadline: hardDeadlineInput,
        },
        targetOrgId,
      );
      setDetail(updated);
      syncEditorFromDetail(updated);
      setFeedback("作业设置已保存。");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存作业设置失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleAddProblem = (prob: ProblemListItem) => {
    setOrderedProblems((prev) => {
      if (prev.some((item) => item.problem_id === prob.id)) {
        return prev;
      }
      return [
        ...prev,
        {
          problem_id: prob.id,
          problem_code: prob.problem_code,
          title: prob.title,
          difficulty: prob.difficulty,
          status: prob.status,
          visibility: prob.visibility,
          sort_order: prev.length,
        },
      ];
    });
  };

  const handleRemoveProblem = (problemId: number) => {
    setOrderedProblems((prev) => prev.filter((item) => item.problem_id !== problemId));
  };

  const handleMoveProblem = (fromIndex: number, toIndex: number) => {
    setOrderedProblems((prev) => reorderProblemList(prev, fromIndex, toIndex));
  };

  const handleDragStart = (index: number) => {
    setDragIndex(index);
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>, index: number) => {
    event.preventDefault();
    if (dragOverIndex !== index) {
      setDragOverIndex(index);
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>, dropIndex: number) => {
    event.preventDefault();
    if (dragIndex !== null && dragIndex !== dropIndex) {
      handleMoveProblem(dragIndex, dropIndex);
    }
    setDragIndex(null);
    setDragOverIndex(null);
  };

  const handleSaveProblems = async () => {
    setBusyAction("save-problems");
    setError(null);
    setFeedback(null);
    try {
      const updated = await putTeachAssignmentProblems(
        assignmentId,
        orderedProblems.map((item) => item.problem_id),
        targetOrgId,
      );
      setDetail(updated);
      syncEditorFromDetail(updated);
      setFeedback("题目列表与排序已保存。");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存题目列表失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveTargets = async () => {
    setBusyAction("save-targets");
    setError(null);
    setFeedback(null);
    try {
      const updated = await putTeachAssignmentTargets(
        assignmentId,
        { class_ids: selectedClassIds, student_ids: selectedStudentIds },
        targetOrgId,
      );
      setDetail(updated);
      syncEditorFromDetail(updated);
      setFeedback("布置对象已更新。");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "保存布置对象失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handlePublish = async () => {
    setBusyAction("publish");
    setError(null);
    setFeedback(null);
    try {
      const updated = await publishTeachAssignment(assignmentId, targetOrgId);
      setDetail(updated);
      syncEditorFromDetail(updated);
      setActiveTab("matrix");
      setFeedback("作业已发布。");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "发布作业失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleArchive = async () => {
    setBusyAction("archive");
    setError(null);
    setFeedback(null);
    try {
      const updated = await archiveTeachAssignment(assignmentId, targetOrgId);
      setDetail(updated);
      syncEditorFromDetail(updated);
      setFeedback("作业已归档。");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "归档作业失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleExportCsv = async () => {
    setBusyAction("export-csv");
    setError(null);
    setFeedback(null);
    try {
      const parsedClassId = matrixClassFilter ? Number.parseInt(matrixClassFilter, 10) : null;
      const result = await downloadTeachAssignmentMatrixCsv(
        assignmentId,
        Number.isInteger(parsedClassId) ? parsedClassId : null,
        targetOrgId,
      );
      setFeedback(`已导出完成矩阵表（${result.filename}）。`);
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "导出完成矩阵失败"));
    } finally {
      setBusyAction(null);
    }
  };

  const handleOpenCellDrawer = async (studentId: number, problemId: number) => {
    setDrawerOpen(true);
    setLoadingDrill(true);
    setDrillError(null);
    setDrillData(null);
    setSelectedSubmissionId(null);
    try {
      const resp = await fetchTeachAssignmentCellSubmissions(
        assignmentId,
        studentId,
        problemId,
        targetOrgId,
      );
      setDrillData(resp);
      setSelectedSubmissionId(resp.items[0]?.id ?? null);
    } catch (err: unknown) {
      setDrillError(getLocalizedApiError(err, "加载学生提交记录失败"));
    } finally {
      setLoadingDrill(false);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="作业详情与矩阵" />;
  }

  if (loading && !detail) {
    return <AppleCard>正在加载作业详情...</AppleCard>;
  }

  if (!detail) {
    return (
      <AppleCard data-testid="teach-assignment-not-found" className="space-y-3">
        <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
          作业不可用
        </h2>
        <div role="alert" className={`text-[14px] ${CONSOLE_ERROR_TEXT_CLASS}`}>
          {error ?? "未能加载该作业。"}
        </div>
        <div>
          <Link
            href="/teach/assignments"
            className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)]"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
            <span>返回作业列表</span>
          </Link>
        </div>
      </AppleCard>
    );
  }

  const isArchived = detail.status === "archived";
  const statusMeta = assignmentStatusZh(detail.status);
  const activeClasses = classes.filter((c) => c.status === "active");
  const activeStudents = students.filter((s) => s.status === "active");
  const filteredProblems = availableProblems.filter((prob) => {
    if (orderedProblems.some((item) => item.problem_id === prob.id)) {
      return false;
    }
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return prob.problem_code.toLowerCase().includes(q) || prob.title.toLowerCase().includes(q);
  });
  const filteredStudents = activeStudents.filter((stu) => {
    const q = studentSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return stu.username.toLowerCase().includes(q) || stu.display_name.toLowerCase().includes(q);
  });

  const activeSubmission: AssignmentSubmissionItem | null =
    drillData?.items.find((item) => item.id === selectedSubmissionId) ??
    drillData?.items[0] ??
    null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="teach-assignment-detail-view"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href="/teach/assignments"
              className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[13px] ${CONSOLE_LINK_CLASS}`}
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回作业列表</span>
            </Link>
            <AppleBadge tone={statusMeta.tone} data-testid="assignment-status-badge">
              {statusMeta.label}
            </AppleBadge>
            <AppleBadge tone={detail.hard_deadline ? "red" : "blue"}>
              {detail.hard_deadline ? "硬截止" : "软截止"}
            </AppleBadge>
          </div>
          <h1
            className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]"
            data-testid="assignment-detail-title"
          >
            {detail.title}
          </h1>
          <div
            data-ui-meta=""
            className="apple-tabular font-mono text-[12.5px] text-[var(--apple-ink-secondary)]"
          >
            截止：{formatDueAtZh(detail.due_at, tz)}
            {detail.published_at
              ? ` · 发布：${formatAssignmentTimestamp(detail.published_at, tz)}`
              : " · 尚未发布"}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {detail.status === "draft" ? (
            <AppleButton
              variant="primary"
              size="md"
              disabled={busyAction !== null}
              onClick={() => void handlePublish()}
              data-testid="assignment-publish-btn"
            >
              <Send className="h-4 w-4" strokeWidth={1.8} />
              <span>{busyAction === "publish" ? "发布中..." : "发布作业"}</span>
            </AppleButton>
          ) : null}
          {!isArchived ? (
            <AppleButton
              variant="secondary"
              size="md"
              disabled={busyAction !== null}
              onClick={() => void handleArchive()}
              data-testid="assignment-archive-btn"
            >
              <Archive className="h-4 w-4" strokeWidth={1.8} />
              <span>{busyAction === "archive" ? "归档中..." : "归档"}</span>
            </AppleButton>
          ) : null}
          <AppleButton
            variant="secondary"
            size="md"
            disabled={busyAction !== null}
            onClick={() => void handleExportCsv()}
            data-testid="assignment-export-csv-btn"
          >
            <Download className="h-4 w-4" strokeWidth={1.8} />
            <span>{busyAction === "export-csv" ? "导出中..." : "导出矩阵表"}</span>
          </AppleButton>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="assignment-detail-error"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div
          role="status"
          data-testid="assignment-detail-feedback"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="作业视图切换"
          className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
        >
          {(
            [
              {
                value: "matrix",
                label: `完成矩阵（${matrix?.summary.total_students ?? detail.resolved_student_count}）`,
                testId: "assignment-tab-matrix",
              },
              {
                value: "editor",
                label: `题目与对象（${detail.problem_count}）`,
                testId: "assignment-tab-editor",
              },
            ] as const
          ).map((tab) => {
            const active = activeTab === tab.value;
            return (
              <button
                key={tab.value}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={tab.testId}
                onClick={() => setActiveTab(tab.value)}
                className={`relative z-10 cursor-pointer rounded-full px-4 py-1.5 text-[13px] font-medium transition-colors whitespace-nowrap ${
                  active
                    ? "text-[var(--apple-ink)]"
                    : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
                }`}
              >
                {active ? (
                  <motion.span
                    layoutId="assignment-detail-tabs"
                    transition={APPLE_SPRING_SNAPPY}
                    className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                  />
                ) : null}
                {tab.label}
              </button>
            );
          })}
        </div>

        {activeTab === "matrix" ? (
          <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2.5">
            <select
              id="matrix-class-filter"
              aria-label="按班级筛选矩阵"
              value={matrixClassFilter}
              onChange={(event) => {
                const nextVal = event.target.value;
                setMatrixClassFilter(nextVal);
                void loadMatrixOnly(nextVal);
              }}
              data-testid="matrix-class-filter"
              className="h-9 min-w-0 max-w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            >
              <option value="">全部目标学生</option>
              {(matrix?.available_classes ?? detail.targets.classes).map((cls) => (
                <option key={cls.class_id} value={String(cls.class_id)}>
                  {cls.class_name}
                </option>
              ))}
            </select>
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={loadingMatrix}
              onClick={() => void loadMatrixOnly(matrixClassFilter)}
              data-testid="matrix-refresh-btn"
            >
              <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{loadingMatrix ? "刷新中..." : "刷新"}</span>
            </AppleButton>
          </div>
        ) : null}
      </div>

      {activeTab === "matrix" ? (
        <div className="space-y-5">
          <AppleCard className="grid grid-cols-3 divide-x divide-[var(--apple-glass-border)] text-center">
            <div className="min-w-0 px-1">
              <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                目标学生数
              </div>
              <div
                className="apple-tabular mt-1.5 font-mono text-[19px] sm:text-[26px] font-semibold text-[var(--apple-ink)]"
                data-testid="matrix-total-students"
              >
                {matrix?.summary.total_students ?? 0}
              </div>
            </div>
            <div className="min-w-0 px-1">
              <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                题目数量
              </div>
              <div className="apple-tabular mt-1.5 font-mono text-[19px] sm:text-[26px] font-semibold text-[var(--apple-ink)]">
                {matrix?.summary.total_problems ?? 0}
              </div>
            </div>
            <div className="min-w-0 px-1">
              <div className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                平均完成率
              </div>
              <div
                className={`apple-tabular mt-1.5 font-mono text-[19px] sm:text-[26px] font-bold ${CONSOLE_KPI_TEXT_TONES.green}`}
                data-testid="matrix-avg-completion"
              >
                {formatCompletionPercent(matrix?.summary.average_completion_rate ?? 0)}
              </div>
            </div>
          </AppleCard>

          <AppleCard className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                学生完成矩阵
              </h2>
              <div className="flex flex-wrap items-center gap-1.5">
                {CELL_LEGEND_ORDER.map((statusKey) => {
                  const meta = cellMetaZh(statusKey);
                  return (
                    <AppleBadge key={statusKey} tone={meta.tone}>
                      {meta.label}
                    </AppleBadge>
                  );
                })}
              </div>
            </div>

            {!matrix || matrix.rows.length === 0 ? (
              <div
                data-ui-state="empty"
                data-testid="matrix-empty-state"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
              >
                当前筛选下暂无目标学生
              </div>
            ) : (
              <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                <table
                  data-testid="assignment-matrix-table"
                  className="w-full border-collapse text-left text-[13px]"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="sticky left-0 z-10 w-[126px] min-w-[126px] whitespace-nowrap bg-[var(--apple-surface-secondary)] px-2 py-3 sm:w-[200px] sm:min-w-[160px] sm:px-3">
                        学生
                      </th>
                      {matrix.problems.map((prob, idx) => {
                        const probStat = matrix.summary.per_problem[idx];
                        return (
                          <th key={prob.problem_id} className="min-w-[120px] px-3 py-3">
                            <Link
                              href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                              className={`font-mono font-semibold ${CONSOLE_LINK_CLASS}`}
                            >
                              {prob.problem_code}
                            </Link>
                            <div className="mt-0.5 max-w-[140px] truncate font-medium text-[var(--apple-ink)]">
                              {prob.title}
                            </div>
                            {probStat ? (
                              <div
                                data-ui-meta=""
                                className="apple-tabular mt-0.5 font-mono text-[11px] font-normal text-[var(--apple-ink-secondary)]"
                              >
                                {probStat.completed_total}/{matrix.summary.total_students} (
                                {formatCompletionPercent(probStat.completion_rate)})
                              </div>
                            ) : null}
                          </th>
                        );
                      })}
                      <th className="min-w-[128px] px-3 py-3">完成进度</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {matrix.rows.map((row) => {
                      const onTimePct =
                        row.total_problems > 0
                          ? (row.completed_on_time / row.total_problems) * 100
                          : 0;
                      const latePct =
                        row.total_problems > 0
                          ? (row.completed_late / row.total_problems) * 100
                          : 0;
                      return (
                        <tr key={row.student_id} data-testid={`matrix-row-${row.username}`}>
                          <td className="sticky left-0 z-10 max-w-[126px] bg-[var(--apple-surface)] px-2 py-3 [overflow-wrap:anywhere] sm:max-w-[200px] sm:px-3">
                            <div className="font-semibold text-[var(--apple-ink)]">
                              {row.display_name}
                            </div>
                            <div
                              data-ui-meta=""
                              className="font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                            >
                              {row.username}
                            </div>
                            {row.class_names.length > 0 ? (
                              <div
                                data-ui-meta=""
                                className="text-[11.5px] text-[var(--apple-ink-secondary)]"
                              >
                                {row.class_names.join("、")}
                              </div>
                            ) : null}
                          </td>
                          {row.cells.map((cell) => {
                            const meta = cellMetaZh(cell.status);
                            return (
                              <td key={cell.problem_id} className="px-2.5 py-2.5">
                                <button
                                  type="button"
                                  data-testid={`matrix-cell-${row.username}-${cell.problem_code}`}
                                  data-cell-status={cell.status}
                                  title={`${meta.label}${cell.first_ac_at ? ` · 首次 AC：${formatAssignmentTimestamp(cell.first_ac_at, tz)}` : ""}`}
                                  onClick={() =>
                                    void handleOpenCellDrawer(row.student_id, cell.problem_id)
                                  }
                                  className="flex w-full cursor-pointer flex-col items-center gap-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/50 px-2 py-2 transition-colors hover:border-[var(--apple-blue)]/40 hover:bg-[var(--apple-surface-secondary)]"
                                >
                                  <AppleBadge tone={meta.tone}>{meta.shortLabel}</AppleBadge>
                                  <span className="apple-tabular font-mono text-[11px] text-[var(--apple-ink-secondary)]">
                                    {cell.attempt_count} 次提交
                                  </span>
                                </button>
                              </td>
                            );
                          })}
                          <td className="px-4 py-3">
                            <div className="apple-tabular font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                              {formatCompletionPercent(row.completion_rate)} ({row.completed_total}/
                              {row.total_problems})
                            </div>
                            <div className="mt-1.5 flex h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                              <div
                                className="h-full bg-[var(--apple-green)]"
                                style={{ width: `${onTimePct}%` }}
                              />
                              <div
                                className="h-full bg-[var(--apple-orange)]"
                                style={{ width: `${latePct}%` }}
                              />
                            </div>
                            <div
                              data-ui-meta=""
                              className="apple-tabular mt-1 text-[11.5px] text-[var(--apple-ink-secondary)]"
                            >
                              按时 {row.completed_on_time} · 补交 {row.completed_late}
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
      ) : (
        <div className="space-y-5">
          <AppleCard>
            <form className="space-y-4" onSubmit={(event) => void handleSaveMetadata(event)}>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                基本设置
              </h2>

              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label
                    htmlFor="edit-asgn-title"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    作业标题
                  </label>
                  <input
                    id="edit-asgn-title"
                    type="text"
                    required
                    disabled={isArchived}
                    value={titleInput}
                    onChange={(event) => setTitleInput(event.target.value)}
                    data-testid="edit-assignment-title-input"
                    className={INPUT_CLASS}
                  />
                </div>
                <div className="space-y-1.5">
                  <label
                    htmlFor="edit-asgn-due"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    截止时间
                  </label>
                  <div className="flex items-center gap-2">
                    <input
                      id="edit-asgn-due"
                      type="datetime-local"
                      disabled={isArchived}
                      value={dueAtLocalInput}
                      onChange={(event) => setDueAtLocalInput(event.target.value)}
                      data-testid="edit-assignment-due-at-input"
                      className="h-10 min-w-0 flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50"
                    />
                    {dueAtLocalInput && !isArchived ? (
                      <AppleButton
                        variant="secondary"
                        size="sm"
                        className="shrink-0 whitespace-nowrap"
                        onClick={() => setDueAtLocalInput("")}
                      >
                        清空
                      </AppleButton>
                    ) : null}
                  </div>
                </div>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="edit-asgn-desc"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  作业说明
                </label>
                <textarea
                  id="edit-asgn-desc"
                  rows={2}
                  disabled={isArchived}
                  value={descriptionInput}
                  onChange={(event) => setDescriptionInput(event.target.value)}
                  data-testid="edit-assignment-description-input"
                  className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] disabled:opacity-50"
                />
              </div>

              <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
                <input
                  type="checkbox"
                  disabled={isArchived}
                  checked={hardDeadlineInput}
                  onChange={(event) => setHardDeadlineInput(event.target.checked)}
                  data-testid="edit-assignment-hard-deadline-checkbox"
                  className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                />
                <span>启用硬截止（逾期后的 AC 不计入完成进度）</span>
              </label>

              {!isArchived ? (
                <div>
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={busyAction !== null}
                    data-testid="save-assignment-meta-btn"
                  >
                    <Save className="h-4 w-4" strokeWidth={1.8} />
                    <span>{busyAction === "save-meta" ? "保存中..." : "保存设置"}</span>
                  </AppleButton>
                </div>
              ) : null}
            </form>
          </AppleCard>

          <AppleCard className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  题目顺序列表
                </h2>
                <AppleBadge tone="neutral">{orderedProblems.length}</AppleBadge>
              </div>
              {!isArchived ? (
                <AppleButton
                  variant="primary"
                  size="md"
                  disabled={busyAction !== null}
                  onClick={() => void handleSaveProblems()}
                  data-testid="save-assignment-problems-btn"
                >
                  <Save className="h-4 w-4" strokeWidth={1.8} />
                  <span>{busyAction === "save-problems" ? "保存中..." : "保存题目排序"}</span>
                </AppleButton>
              ) : null}
            </div>

            <div className="space-y-2" data-testid="assignment-problem-order-list">
              {orderedProblems.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  尚未添加题目，请从下方搜索添加已发布题目
                </div>
              ) : (
                orderedProblems.map((prob, index) => {
                  const diff = difficultyZh(prob.difficulty);
                  return (
                    <div
                      key={prob.problem_id}
                      draggable={!isArchived}
                      onDragStart={() => handleDragStart(index)}
                      onDragOver={(event) => handleDragOver(event, index)}
                      onDragLeave={() => setDragOverIndex(null)}
                      onDrop={(event) => handleDrop(event, index)}
                      data-testid={`order-problem-row-${prob.problem_code}`}
                      className={`flex flex-wrap items-center justify-between gap-3 rounded-2xl border px-3.5 py-2.5 transition-colors ${
                        dragOverIndex === index
                          ? CONSOLE_SELECTED_CARD_CLASS
                          : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60"
                      }`}
                    >
                      <div className="flex flex-wrap items-center gap-2 text-[13.5px]">
                        <GripVertical
                          className="h-4 w-4 text-[var(--apple-ink-secondary)]"
                          strokeWidth={1.8}
                        />
                        <AppleBadge tone="neutral" className="font-mono">
                          #{index + 1}
                        </AppleBadge>
                        <strong className="font-mono text-[var(--apple-ink)]">
                          {prob.problem_code}
                        </strong>
                        <span className="font-medium text-[var(--apple-ink)]">{prob.title}</span>
                        <AppleBadge tone={diff.tone}>{diff.label}</AppleBadge>
                        {prob.status !== "published" ? (
                          <AppleBadge tone="red">未发布</AppleBadge>
                        ) : null}
                      </div>
                      {!isArchived ? (
                        <div className="flex items-center gap-1.5">
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={index === 0}
                            onClick={() => handleMoveProblem(index, index - 1)}
                            data-testid={`order-up-${prob.problem_code}`}
                          >
                            <ArrowUp className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>上移</span>
                          </AppleButton>
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={index === orderedProblems.length - 1}
                            onClick={() => handleMoveProblem(index, index + 1)}
                            data-testid={`order-down-${prob.problem_code}`}
                          >
                            <ArrowDown className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>下移</span>
                          </AppleButton>
                          <AppleButton
                            variant="danger"
                            size="sm"
                            className={CONSOLE_DANGER_BTN_CLASS}
                            onClick={() => handleRemoveProblem(prob.problem_id)}
                            data-testid={`order-remove-${prob.problem_code}`}
                          >
                            <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>移除</span>
                          </AppleButton>
                        </div>
                      ) : null}
                    </div>
                  );
                })
              )}
            </div>

            {!isArchived ? (
              <div className="space-y-2.5 border-t border-[var(--apple-glass-border)] pt-4">
                <label
                  htmlFor="picker-problem-search"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  添加已发布题目
                </label>
                <input
                  id="picker-problem-search"
                  type="text"
                  placeholder="按题号或标题搜索..."
                  value={problemSearch}
                  onChange={(event) => setProblemSearch(event.target.value)}
                  data-testid="problem-picker-search"
                  className={INPUT_CLASS}
                />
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
                          data-testid={`picker-add-problem-${prob.problem_code}`}
                          onClick={() => handleAddProblem(prob)}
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
                      暂无更多匹配题目
                    </div>
                  ) : null}
                </div>
              </div>
            ) : null}
          </AppleCard>

          <AppleCard className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                目标班级与学生
              </h2>
              {!isArchived ? (
                <AppleButton
                  variant="primary"
                  size="md"
                  disabled={busyAction !== null}
                  onClick={() => void handleSaveTargets()}
                  data-testid="save-assignment-targets-btn"
                >
                  <Save className="h-4 w-4" strokeWidth={1.8} />
                  <span>{busyAction === "save-targets" ? "保存中..." : "保存布置对象"}</span>
                </AppleButton>
              ) : null}
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[13px] font-medium text-[var(--apple-ink)]">目标班级</span>
                  <AppleBadge tone="blue">已选 {selectedClassIds.length}</AppleBadge>
                </div>
                <div className="max-h-48 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                  {activeClasses.map((cls) => (
                    <label
                      key={cls.id}
                      className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                    >
                      <input
                        type="checkbox"
                        disabled={isArchived}
                        checked={selectedClassIds.includes(cls.id)}
                        onChange={() =>
                          setSelectedClassIds((prev) =>
                            prev.includes(cls.id)
                              ? prev.filter((id) => id !== cls.id)
                              : [...prev, cls.id],
                          )
                        }
                        data-testid={`edit-target-class-${cls.id}`}
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      />
                      <span>
                        {cls.name}（{cls.student_count} 人）
                      </span>
                    </label>
                  ))}
                  {activeClasses.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="text-[13px] text-[var(--apple-ink-secondary)]"
                    >
                      暂无可用进行中班级
                    </div>
                  ) : null}
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[13px] font-medium text-[var(--apple-ink)]">个别学生</span>
                  <AppleBadge tone="blue">已选 {selectedStudentIds.length}</AppleBadge>
                </div>
                <input
                  type="text"
                  placeholder="按姓名或用户名筛选学生..."
                  value={studentSearch}
                  onChange={(event) => setStudentSearch(event.target.value)}
                  className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
                <div className="max-h-40 space-y-1.5 overflow-y-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-3">
                  {filteredStudents.map((stu) => (
                    <label
                      key={stu.id}
                      className="flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[13.5px] text-[var(--apple-ink)] hover:bg-[var(--apple-surface)]"
                    >
                      <input
                        type="checkbox"
                        disabled={isArchived}
                        checked={selectedStudentIds.includes(stu.id)}
                        onChange={() =>
                          setSelectedStudentIds((prev) =>
                            prev.includes(stu.id)
                              ? prev.filter((id) => id !== stu.id)
                              : [...prev, stu.id],
                          )
                        }
                        data-testid={`edit-target-student-${stu.id}`}
                        className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                      />
                      <span>
                        {stu.display_name}{" "}
                        <span className="font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                          ({stu.username})
                        </span>
                      </span>
                    </label>
                  ))}
                  {filteredStudents.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="text-[13px] text-[var(--apple-ink-secondary)]"
                    >
                      无匹配在读学生
                    </div>
                  ) : null}
                </div>
              </div>
            </div>
          </AppleCard>
        </div>
      )}

      <AnimatePresence>
        {drawerOpen ? (
          <motion.div
            key="cell-drawer-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="学生单题提交详情"
            data-testid="assignment-cell-drawer"
            onClick={(event) => {
              if (event.target === event.currentTarget) {
                setDrawerOpen(false);
              }
            }}
            className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-sm"
          >
            <motion.div
              initial={{ x: "100%" }}
              animate={{ x: 0 }}
              exit={{ x: "100%" }}
              transition={APPLE_SPRING_DEFAULT}
              onClick={(e) => e.stopPropagation()}
              className="flex h-full w-full max-w-[680px] flex-col border-l border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-float)]"
            >
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--apple-glass-border)] px-6 py-4">
                <div className="space-y-1.5">
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    {drillData
                      ? `${drillData.display_name}（${drillData.username}）· ${drillData.problem_code}`
                      : "提交记录详情"}
                  </h2>
                  {drillData ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <AppleBadge tone={cellMetaZh(drillData.cell_status).tone}>
                        {cellMetaZh(drillData.cell_status).label}
                      </AppleBadge>
                      <span className="text-[13px] text-[var(--apple-ink-secondary)]">
                        {drillData.problem_title}
                      </span>
                    </div>
                  ) : null}
                </div>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="assignment-cell-drawer-close"
                  onClick={() => setDrawerOpen(false)}
                >
                  <X className="h-4 w-4" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>

              <div className="flex-1 space-y-4 overflow-y-auto px-6 py-5">
                {loadingDrill ? (
                  <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                    正在加载提交记录...
                  </div>
                ) : drillError ? (
                  <div
                    role="alert"
                    className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
                  >
                    {drillError}
                  </div>
                ) : drillData && drillData.items.length === 0 ? (
                  <div
                    data-ui-state="empty"
                    data-testid="cell-drawer-empty"
                    className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    该学生在 {drillData.problem_code} 暂无提交记录
                  </div>
                ) : drillData ? (
                  <>
                    <div className="flex flex-col gap-2">
                      {drillData.items.map((sub) => {
                        const active = activeSubmission?.id === sub.id;
                        return (
                          <button
                            key={sub.id}
                            type="button"
                            data-testid={`cell-submission-item-${sub.id}`}
                            onClick={() => setSelectedSubmissionId(sub.id)}
                            className={`flex w-full cursor-pointer flex-wrap items-center justify-between gap-2 rounded-2xl border px-3.5 py-2.5 text-left transition-colors ${
                              active
                                ? CONSOLE_SELECTED_CARD_CLASS
                                : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                            }`}
                          >
                            <div className="flex flex-wrap items-center gap-2 text-[13px]">
                              <AppleBadge
                                tone={getSubmissionBadgeTone(sub.verdict, sub.status)}
                              >
                                {formatSubmissionStatusZh(sub.verdict, sub.status)}
                              </AppleBadge>
                              <span className="apple-tabular font-mono font-medium text-[var(--apple-ink)]">
                                #{sub.id}
                              </span>
                              <span className="font-mono text-[var(--apple-ink-secondary)]">
                                {sub.language}
                              </span>
                              <span className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                {sub.passed_cases}/{sub.total_cases} 点
                              </span>
                            </div>
                            <span className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                              {formatAssignmentTimestamp(sub.created_at, tz)}
                            </span>
                          </button>
                        );
                      })}
                    </div>

                    {activeSubmission ? (
                      <div className="space-y-4">
                        <div className="flex flex-wrap items-center gap-2">
                          <AppleBadge tone="neutral" className="font-mono">
                            耗时：
                            {activeSubmission.time_ms !== null
                              ? `${activeSubmission.time_ms} ms`
                              : "—"}
                          </AppleBadge>
                          <AppleBadge tone="neutral" className="font-mono">
                            内存：{formatSubmissionMemoryKb(activeSubmission.memory_kb)}
                          </AppleBadge>
                          <AppleBadge tone="blue">
                            来源：{contextTypeZh(activeSubmission.context_type)}
                          </AppleBadge>
                        </div>

                        {activeSubmission.compile_output ? (
                          <div className="space-y-1.5">
                            <div className="text-[13px] font-semibold text-[var(--apple-ink)]">
                              编译输出
                            </div>
                            <pre className="max-h-52 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]">
                              {activeSubmission.compile_output}
                            </pre>
                          </div>
                        ) : null}

                        <div className="space-y-1.5">
                          <div className="text-[13px] font-semibold text-[var(--apple-ink)]">
                            提交源码
                          </div>
                          <pre
                            data-testid="cell-drawer-source-code"
                            className="max-h-96 overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]"
                          >
                            {activeSubmission.source_code}
                          </pre>
                        </div>
                      </div>
                    ) : null}
                  </>
                ) : null}
              </div>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
