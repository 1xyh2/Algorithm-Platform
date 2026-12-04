"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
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
  ASSIGNMENT_CELL_META,
  ASSIGNMENT_STATUS_META,
  formatAssignmentTimestamp,
  formatCompletionPercent,
  fromDateTimeLocalValue,
  reorderProblemList,
  toDateTimeLocalValue,
  type AssignmentCellStatus,
  type AssignmentCellSubmissionsResponse,
  type AssignmentMatrixResponse,
  type AssignmentProblemItem,
  type AssignmentSubmissionItem,
  type TeachAssignmentDetail,
} from "@/lib/assignment-domain";
import { formatSubmissionMemoryKb, verdictToneClass } from "@/lib/submission-api";
import type { ClassDetail, OrgUserDetail, ProblemListItem } from "@/lib/types";
import "./assignments.css";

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
        setError(err instanceof ApiClientError ? err.message : "Failed to load completion matrix");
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
      setError(err instanceof ApiClientError ? err.message : "Failed to load assignment");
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
      setFeedback("Assignment settings saved.");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save settings");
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
      setFeedback("Problem list and ordering saved.");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save problems");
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
      setFeedback("Assignment targets updated.");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update targets");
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
      setFeedback("Assignment published.");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to publish assignment");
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
      setFeedback("Assignment archived.");
      await loadMatrixOnly(matrixClassFilter);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to archive assignment");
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
      setFeedback(`Exported ${result.filename}.`);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to export CSV");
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
      setDrillError(
        err instanceof ApiClientError ? err.message : "Failed to load student submissions",
      );
    } finally {
      setLoadingDrill(false);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Assignment Matrix & Editor" />;
  }

  if (loading && !detail) {
    return (
      <div className="card">
        <p className="muted-note">Loading assignment...</p>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="card error-card" data-testid="teach-assignment-not-found">
        <h2 className="section-heading">Assignment unavailable</h2>
        <p className="muted-note">{error ?? "The requested assignment could not be loaded."}</p>
        <div style={{ marginTop: 14 }}>
          <Link href="/teach/assignments" className="btn">
            Back to Assignments
          </Link>
        </div>
      </div>
    );
  }

  const isArchived = detail.status === "archived";
  const statusMeta = ASSIGNMENT_STATUS_META[detail.status];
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
    <div className="section-stack" data-testid="teach-assignment-detail-view">
      <div className="page-header">
        <div>
          <div className="row-actions" style={{ marginBottom: 6 }}>
            <Link href="/teach/assignments" className="text-link">
              ← All Assignments
            </Link>
            <span className={statusMeta.badgeClass} data-testid="assignment-status-badge">
              {statusMeta.label}
            </span>
            <span className={detail.hard_deadline ? "badge badge-danger" : "badge"}>
              {detail.hard_deadline ? "Hard Deadline" : "Soft Deadline"}
            </span>
          </div>
          <h1 className="page-title" data-testid="assignment-detail-title">
            {detail.title}
          </h1>
          <p className="page-subtitle">
            Due: {formatAssignmentTimestamp(detail.due_at, tz)}
            {detail.published_at
              ? ` · Published: ${formatAssignmentTimestamp(detail.published_at, tz)}`
              : " · Not published yet"}
          </p>
        </div>

        <div className="row-actions">
          {detail.status === "draft" ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={busyAction !== null}
              onClick={() => void handlePublish()}
              data-testid="assignment-publish-btn"
            >
              {busyAction === "publish" ? "Publishing..." : "Publish Assignment"}
            </button>
          ) : null}
          {!isArchived ? (
            <button
              type="button"
              className="btn"
              disabled={busyAction !== null}
              onClick={() => void handleArchive()}
              data-testid="assignment-archive-btn"
            >
              {busyAction === "archive" ? "Archiving..." : "Archive"}
            </button>
          ) : null}
          <button
            type="button"
            className="btn"
            disabled={busyAction !== null}
            onClick={() => void handleExportCsv()}
            data-testid="assignment-export-csv-btn"
          >
            {busyAction === "export-csv" ? "Exporting..." : "Export CSV"}
          </button>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="assignment-detail-error">
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div className="alert alert-success" data-testid="assignment-detail-feedback">
          {feedback}
        </div>
      ) : null}

      <div className="row-actions" style={{ justifyContent: "space-between" }}>
        <div className="asgn-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "matrix"}
            className={`asgn-tab${activeTab === "matrix" ? " active" : ""}`}
            data-testid="assignment-tab-matrix"
            onClick={() => setActiveTab("matrix")}
          >
            Completion Matrix ({matrix?.summary.total_students ?? detail.resolved_student_count})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "editor"}
            className={`asgn-tab${activeTab === "editor" ? " active" : ""}`}
            data-testid="assignment-tab-editor"
            onClick={() => setActiveTab("editor")}
          >
            Edit Problems & Targets ({detail.problem_count})
          </button>
        </div>

        {activeTab === "matrix" ? (
          <div className="row-actions">
            <label htmlFor="matrix-class-filter" className="muted-note">
              Class Filter
            </label>
            <select
              id="matrix-class-filter"
              className="inline-input"
              value={matrixClassFilter}
              onChange={(event) => {
                const nextVal = event.target.value;
                setMatrixClassFilter(nextVal);
                void loadMatrixOnly(nextVal);
              }}
              data-testid="matrix-class-filter"
            >
              <option value="">All Targeted Students</option>
              {(matrix?.available_classes ?? detail.targets.classes).map((cls) => (
                <option key={cls.class_id} value={String(cls.class_id)}>
                  {cls.class_name}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-sm"
              disabled={loadingMatrix}
              onClick={() => void loadMatrixOnly(matrixClassFilter)}
              data-testid="matrix-refresh-btn"
            >
              {loadingMatrix ? "Refreshing..." : "Refresh"}
            </button>
          </div>
        ) : null}
      </div>

      {activeTab === "matrix" ? (
        <div className="section-stack">
          <div className="card-grid" style={{ marginBottom: 0 }}>
            <div className="card">
              <div className="stat-label">Target Students</div>
              <div className="stat-value" data-testid="matrix-total-students">
                {matrix?.summary.total_students ?? 0}
              </div>
              <div className="stat-meta">Resolved dynamically from active rosters</div>
            </div>
            <div className="card">
              <div className="stat-label">Assigned Problems</div>
              <div className="stat-value">{matrix?.summary.total_problems ?? 0}</div>
              <div className="stat-meta">Ordered by teacher sequence</div>
            </div>
            <div className="card">
              <div className="stat-label">Average Completion</div>
              <div className="stat-value" data-testid="matrix-avg-completion">
                {formatCompletionPercent(matrix?.summary.average_completion_rate ?? 0)}
              </div>
              <div className="stat-meta">Includes pre-assigned, on-time, and soft-late AC</div>
            </div>
          </div>

          <div className="card section-stack">
            <div className="card-header-row" style={{ marginBottom: 0 }}>
              <h2 className="section-heading" style={{ margin: 0 }}>
                Student × Problem Matrix
              </h2>
              <div className="asgn-legend">
                {CELL_LEGEND_ORDER.map((statusKey) => (
                  <span
                    key={statusKey}
                    className={ASSIGNMENT_CELL_META[statusKey].badgeClass}
                    title={ASSIGNMENT_CELL_META[statusKey].description}
                  >
                    {ASSIGNMENT_CELL_META[statusKey].label}
                  </span>
                ))}
              </div>
            </div>

            {!matrix || matrix.rows.length === 0 ? (
              <p className="muted-note" data-testid="matrix-empty-state">
                No active target students match this assignment filter yet. Add target classes or students in the editor tab.
              </p>
            ) : (
              <div className="asgn-matrix-wrap">
                <table className="asgn-matrix-table" data-testid="assignment-matrix-table">
                  <thead>
                    <tr>
                      <th className="asgn-matrix-sticky">Student</th>
                      {matrix.problems.map((prob, idx) => {
                        const probStat = matrix.summary.per_problem[idx];
                        return (
                          <th key={prob.problem_id}>
                            <Link
                              href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                              className="text-link mono"
                            >
                              {prob.problem_code}
                            </Link>
                            <div style={{ fontWeight: 500, maxWidth: 140 }}>{prob.title}</div>
                            {probStat ? (
                              <div className="asgn-matrix-cell-meta mono">
                                {probStat.completed_total}/{matrix.summary.total_students} (
                                {formatCompletionPercent(probStat.completion_rate)})
                              </div>
                            ) : null}
                          </th>
                        );
                      })}
                      <th>Progress</th>
                    </tr>
                  </thead>
                  <tbody>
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
                          <td className="asgn-matrix-sticky">
                            <div style={{ fontWeight: 700 }}>{row.display_name}</div>
                            <div className="muted-note mono">{row.username}</div>
                            {row.class_names.length > 0 ? (
                              <div className="muted-note">{row.class_names.join(", ")}</div>
                            ) : null}
                          </td>
                          {row.cells.map((cell) => {
                            const meta = ASSIGNMENT_CELL_META[cell.status];
                            return (
                              <td key={cell.problem_id}>
                                <button
                                  type="button"
                                  className="asgn-matrix-cell-btn"
                                  data-testid={`matrix-cell-${row.username}-${cell.problem_code}`}
                                  data-cell-status={cell.status}
                                  title={`${meta.label}${cell.first_ac_at ? ` · First AC: ${formatAssignmentTimestamp(cell.first_ac_at, tz)}` : ""}`}
                                  onClick={() =>
                                    void handleOpenCellDrawer(row.student_id, cell.problem_id)
                                  }
                                >
                                  <span className={meta.badgeClass}>{meta.shortLabel}</span>
                                  <span className="asgn-matrix-cell-meta mono">
                                    {cell.attempt_count > 0 ? `${cell.attempt_count} att` : "0 att"}
                                  </span>
                                </button>
                              </td>
                            );
                          })}
                          <td style={{ minWidth: 140 }}>
                            <div className="mono" style={{ fontWeight: 700, fontSize: 12.5 }}>
                              {formatCompletionPercent(row.completion_rate)} ({row.completed_total}/
                              {row.total_problems})
                            </div>
                            <div className="asgn-progress-bar" style={{ marginTop: 4 }}>
                              <div
                                className="asgn-progress-ontime"
                                style={{ width: `${onTimePct}%` }}
                              />
                              <div
                                className="asgn-progress-late"
                                style={{ width: `${latePct}%` }}
                              />
                            </div>
                            <div className="asgn-matrix-cell-meta">
                              {row.completed_on_time} on-time · {row.completed_late} late
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="section-stack">
          <form
            className="card section-stack"
            onSubmit={(event) => void handleSaveMetadata(event)}
          >
            <h2 className="section-heading">Assignment Settings</h2>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="edit-asgn-title">Title</label>
                <input
                  id="edit-asgn-title"
                  className="input"
                  type="text"
                  required
                  disabled={isArchived}
                  value={titleInput}
                  onChange={(event) => setTitleInput(event.target.value)}
                  data-testid="edit-assignment-title-input"
                />
              </div>
              <div className="field">
                <label htmlFor="edit-asgn-due">Due Date</label>
                <div className="row-actions">
                  <input
                    id="edit-asgn-due"
                    className="input"
                    style={{ flex: 1 }}
                    type="datetime-local"
                    disabled={isArchived}
                    value={dueAtLocalInput}
                    onChange={(event) => setDueAtLocalInput(event.target.value)}
                    data-testid="edit-assignment-due-at-input"
                  />
                  {dueAtLocalInput && !isArchived ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setDueAtLocalInput("")}
                    >
                      Clear
                    </button>
                  ) : null}
                </div>
              </div>
            </div>
            <div className="field">
              <label htmlFor="edit-asgn-desc">Description</label>
              <textarea
                id="edit-asgn-desc"
                className="input"
                rows={2}
                disabled={isArchived}
                value={descriptionInput}
                onChange={(event) => setDescriptionInput(event.target.value)}
                data-testid="edit-assignment-description-input"
              />
            </div>
            <label className="checkbox-row">
              <input
                type="checkbox"
                disabled={isArchived}
                checked={hardDeadlineInput}
                onChange={(event) => setHardDeadlineInput(event.target.checked)}
                data-testid="edit-assignment-hard-deadline-checkbox"
              />
              <span>Hard deadline (post-deadline ACs receive no completion credit)</span>
            </label>
            {!isArchived ? (
              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busyAction !== null}
                  data-testid="save-assignment-meta-btn"
                >
                  {busyAction === "save-meta" ? "Saving..." : "Save Settings"}
                </button>
              </div>
            ) : null}
          </form>

          <div className="card section-stack">
            <div className="card-header-row" style={{ marginBottom: 0 }}>
              <div>
                <h2 className="section-heading" style={{ margin: 0 }}>
                  Ordered Problem Set ({orderedProblems.length})
                </h2>
                <p className="muted-note">
                  Drag rows or use Up/Down buttons to set problem order, then save.
                </p>
              </div>
              {!isArchived ? (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyAction !== null}
                  onClick={() => void handleSaveProblems()}
                  data-testid="save-assignment-problems-btn"
                >
                  {busyAction === "save-problems" ? "Saving..." : "Save Problem Order"}
                </button>
              ) : null}
            </div>

            <div className="asgn-reorder-list" data-testid="assignment-problem-order-list">
              {orderedProblems.length === 0 ? (
                <p className="muted-note">No problems added yet. Add at least one published problem below.</p>
              ) : (
                orderedProblems.map((prob, index) => (
                  <div
                    key={prob.problem_id}
                    draggable={!isArchived}
                    onDragStart={() => handleDragStart(index)}
                    onDragOver={(event) => handleDragOver(event, index)}
                    onDragLeave={() => setDragOverIndex(null)}
                    onDrop={(event) => handleDrop(event, index)}
                    className={`asgn-reorder-item${dragOverIndex === index ? " drag-over" : ""}`}
                    data-testid={`order-problem-row-${prob.problem_code}`}
                  >
                    <div className="row-actions">
                      <span className="asgn-drag-handle" aria-hidden="true">
                        ::
                      </span>
                      <span className="badge mono">#{index + 1}</span>
                      <strong className="mono">{prob.problem_code}</strong>
                      <span>{prob.title}</span>
                      <span className="badge">{prob.difficulty}</span>
                      {prob.status !== "published" ? (
                        <span className="badge badge-danger">{prob.status}</span>
                      ) : null}
                    </div>
                    {!isArchived ? (
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={index === 0}
                          onClick={() => handleMoveProblem(index, index - 1)}
                          data-testid={`order-up-${prob.problem_code}`}
                        >
                          Up
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={index === orderedProblems.length - 1}
                          onClick={() => handleMoveProblem(index, index + 1)}
                          data-testid={`order-down-${prob.problem_code}`}
                        >
                          Down
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          onClick={() => handleRemoveProblem(prob.problem_id)}
                          data-testid={`order-remove-${prob.problem_code}`}
                        >
                          Remove
                        </button>
                      </div>
                    ) : null}
                  </div>
                ))
              )}
            </div>

            {!isArchived ? (
              <div className="field">
                <label htmlFor="picker-problem-search">Add Published Problem</label>
                <input
                  id="picker-problem-search"
                  type="text"
                  className="inline-input"
                  placeholder="Search by problem code or title..."
                  value={problemSearch}
                  onChange={(event) => setProblemSearch(event.target.value)}
                  data-testid="problem-picker-search"
                />
                <div className="asgn-picker-list">
                  {filteredProblems.slice(0, 30).map((prob) => (
                    <div key={prob.id} className="asgn-picker-row">
                      <span>
                        <strong className="mono">{prob.problem_code}</strong> · {prob.title}{" "}
                        <span className="badge">{prob.difficulty}</span>
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        data-testid={`picker-add-problem-${prob.problem_code}`}
                        onClick={() => handleAddProblem(prob)}
                      >
                        Add
                      </button>
                    </div>
                  ))}
                  {filteredProblems.length === 0 ? (
                    <p className="muted-note">No more matching published problems.</p>
                  ) : null}
                </div>
              </div>
            ) : null}
          </div>

          <div className="card section-stack">
            <div className="card-header-row" style={{ marginBottom: 0 }}>
              <div>
                <h2 className="section-heading" style={{ margin: 0 }}>
                  Target Classes & Students
                </h2>
                <p className="muted-note">
                  Class rosters resolve dynamically as students enroll or leave.
                </p>
              </div>
              {!isArchived ? (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busyAction !== null}
                  onClick={() => void handleSaveTargets()}
                  data-testid="save-assignment-targets-btn"
                >
                  {busyAction === "save-targets" ? "Saving..." : "Save Targets"}
                </button>
              ) : null}
            </div>

            <div className="form-grid">
              <div className="field">
                <label>Classes ({selectedClassIds.length} selected)</label>
                <div className="asgn-picker-list">
                  {activeClasses.map((cls) => (
                    <label key={cls.id} className="checkbox-row">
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
                      />
                      <span>
                        {cls.name} ({cls.student_count} students)
                      </span>
                    </label>
                  ))}
                  {activeClasses.length === 0 ? (
                    <p className="muted-note">No active classes available.</p>
                  ) : null}
                </div>
              </div>

              <div className="field">
                <label>Individual Students ({selectedStudentIds.length} selected)</label>
                <input
                  type="text"
                  className="inline-input"
                  placeholder="Filter students..."
                  value={studentSearch}
                  onChange={(event) => setStudentSearch(event.target.value)}
                />
                <div className="asgn-picker-list">
                  {filteredStudents.map((stu) => (
                    <label key={stu.id} className="checkbox-row">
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
                      />
                      <span>
                        {stu.display_name} <span className="mono">({stu.username})</span>
                      </span>
                    </label>
                  ))}
                  {filteredStudents.length === 0 ? (
                    <p className="muted-note">No matching active students.</p>
                  ) : null}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {drawerOpen ? (
        <div
          className="asgn-drawer-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Student submission drill-down"
          data-testid="assignment-cell-drawer"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              setDrawerOpen(false);
            }
          }}
        >
          <div className="asgn-drawer-panel">
            <div className="asgn-drawer-head">
              <div>
                <h2 className="section-heading" style={{ margin: 0 }}>
                  {drillData
                    ? `${drillData.display_name} (${drillData.username}) · ${drillData.problem_code}`
                    : "Submission Drill-Down"}
                </h2>
                {drillData ? (
                  <div className="row-actions" style={{ marginTop: 6 }}>
                    <span className={ASSIGNMENT_CELL_META[drillData.cell_status].badgeClass}>
                      {ASSIGNMENT_CELL_META[drillData.cell_status].label}
                    </span>
                    <span className="muted-note">{drillData.problem_title}</span>
                  </div>
                ) : null}
              </div>
              <button
                type="button"
                className="btn btn-sm"
                data-testid="assignment-cell-drawer-close"
                onClick={() => setDrawerOpen(false)}
              >
                Close
              </button>
            </div>

            <div className="asgn-drawer-body">
              {loadingDrill ? (
                <p className="muted-note">Loading submissions...</p>
              ) : drillError ? (
                <div className="alert alert-danger" role="alert">
                  {drillError}
                </div>
              ) : drillData && drillData.items.length === 0 ? (
                <p className="muted-note" data-testid="cell-drawer-empty">
                  No visible submissions for this student on {drillData.problem_code}.
                </p>
              ) : drillData ? (
                <>
                  <div className="asgn-sub-list">
                    {drillData.items.map((sub) => (
                      <button
                        key={sub.id}
                        type="button"
                        className={`asgn-sub-btn${activeSubmission?.id === sub.id ? " active" : ""}`}
                        data-testid={`cell-submission-item-${sub.id}`}
                        onClick={() => setSelectedSubmissionId(sub.id)}
                      >
                        <div className="row-actions">
                          <span
                            className={`badge ${verdictToneClass(sub.verdict ?? sub.status)}`}
                          >
                            {sub.verdict ?? sub.status}
                          </span>
                          <span className="mono">#{sub.id}</span>
                          <span className="mono">{sub.language}</span>
                          <span className="muted-note mono">
                            {sub.passed_cases}/{sub.total_cases} cases
                          </span>
                        </div>
                        <span className="muted-note mono">
                          {formatAssignmentTimestamp(sub.created_at, tz)}
                        </span>
                      </button>
                    ))}
                  </div>

                  {activeSubmission ? (
                    <div className="section-stack" style={{ gap: 12 }}>
                      <div className="row-actions">
                        <span className="badge mono">
                          Time:{" "}
                          {activeSubmission.time_ms !== null
                            ? `${activeSubmission.time_ms} ms`
                            : "-"}
                        </span>
                        <span className="badge mono">
                          Memory: {formatSubmissionMemoryKb(activeSubmission.memory_kb)}
                        </span>
                        <span className="badge mono">Context: {activeSubmission.context_type}</span>
                      </div>

                      {activeSubmission.compile_output ? (
                        <div>
                          <div className="stat-label" style={{ marginBottom: 4 }}>
                            Compiler Output
                          </div>
                          <pre className="asgn-code-pre">{activeSubmission.compile_output}</pre>
                        </div>
                      ) : null}

                      <div>
                        <div className="stat-label" style={{ marginBottom: 4 }}>
                          Submitted Source Code
                        </div>
                        <pre
                          className="asgn-code-pre"
                          data-testid="cell-drawer-source-code"
                        >
                          {activeSubmission.source_code}
                        </pre>
                      </div>
                    </div>
                  ) : null}
                </>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
