"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { TeachContestsPanel } from "@/components/TeachContestsPanel";
import {
  ApiClientError,
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  isAbortError,
} from "@/lib/api-client";
import {
  archiveTeachAssignment,
  createTeachAssignment,
  fetchTeachAssignments,
  publishTeachAssignment,
} from "@/lib/assignment-api";
import {
  ASSIGNMENT_STATUS_META,
  formatAssignmentTimestamp,
  fromDateTimeLocalValue,
  type AssignmentStatus,
  type TeachAssignmentSummary,
} from "@/lib/assignment-domain";
import type { ClassDetail, OrgUserDetail, ProblemListItem } from "@/lib/types";
import "./assignments.css";
import "./contests.css";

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
      setError(err instanceof ApiClientError ? err.message : "Failed to load assignments");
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
      setError("Assignment title is required");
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
      setError(err instanceof ApiClientError ? err.message : "Failed to create assignment");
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
      setFeedback(`Published assignment "${updated.title}".`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to publish assignment");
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
      setFeedback(`Archived assignment "${updated.title}".`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to archive assignment");
    } finally {
      setBusyAction(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Teaching Assignments" />;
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
    <div className="section-stack" data-testid="teach-assignments-view">
      <div className="contest-tabs-bar" role="tablist" aria-label="Assignments and Contests">
        <button
          type="button"
          role="tab"
          aria-selected={sectionTab === "assignments"}
          className={`btn btn-sm ${sectionTab === "assignments" ? "btn-primary" : ""}`}
          data-testid="teach-tab-assignments"
          onClick={() => setSectionTab("assignments")}
        >
          Assignments
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={sectionTab === "contests"}
          className={`btn btn-sm ${sectionTab === "contests" ? "btn-primary" : ""}`}
          data-testid="teach-tab-contests"
          onClick={() => setSectionTab("contests")}
        >
          Contests
        </button>
      </div>

      {sectionTab === "contests" ? (
        <TeachContestsPanel initialOpenCreate={initialTab === "contests" && initialCreate} />
      ) : (
        <>
          <div className="page-header">
        <div>
          <h1 className="page-title">Assignments</h1>
          <p className="page-subtitle">
            Curate ordered practice sets, target classes or individual students, and inspect real-time completion matrices.
          </p>
        </div>
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-primary"
            data-testid="assignment-create-toggle-btn"
            onClick={() => setShowCreateForm((prev) => !prev)}
          >
            {showCreateForm ? "Cancel New Assignment" : "+ New Assignment"}
          </button>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="teach-assignments-error">
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div className="alert alert-success" data-testid="teach-assignments-feedback">
          {feedback}
        </div>
      ) : null}

      {showCreateForm ? (
        <form
          className="card section-stack"
          data-testid="assignment-create-form"
          onSubmit={(event) => void handleCreate(event)}
        >
          <h2 className="section-heading">Create Assignment</h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="create-asgn-title">Title</label>
              <input
                id="create-asgn-title"
                className="input"
                type="text"
                required
                maxLength={200}
                placeholder="e.g. Week 3 Graph Theory Practice"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                data-testid="assignment-title-input"
              />
            </div>
            <div className="field">
              <label htmlFor="create-asgn-due">Due Date (optional)</label>
              <input
                id="create-asgn-due"
                className="input"
                type="datetime-local"
                value={dueAtLocal}
                onChange={(event) => setDueAtLocal(event.target.value)}
                data-testid="assignment-due-at-input"
              />
            </div>
          </div>

          <div className="field">
            <label htmlFor="create-asgn-desc">Description (optional)</label>
            <textarea
              id="create-asgn-desc"
              className="input"
              rows={2}
              placeholder="Goals, hints, or grading expectations..."
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              data-testid="assignment-description-input"
            />
          </div>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={hardDeadline}
              onChange={(event) => setHardDeadline(event.target.checked)}
              data-testid="assignment-hard-deadline-checkbox"
            />
            <span>Hard deadline (post-deadline ACs do not receive completion credit)</span>
          </label>

          <div className="form-grid">
            <div className="field">
              <label>Target Classes ({selectedClassIds.length} selected)</label>
              <div className="asgn-picker-list">
                {activeClasses.length === 0 ? (
                  <p className="muted-note">No active assigned classes found.</p>
                ) : (
                  activeClasses.map((cls) => (
                    <label key={cls.id} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={selectedClassIds.includes(cls.id)}
                        onChange={() => toggleClassId(cls.id)}
                        data-testid={`create-target-class-${cls.id}`}
                      />
                      <span>
                        {cls.name} ({cls.student_count} students)
                      </span>
                    </label>
                  ))
                )}
              </div>
            </div>

            <div className="field">
              <label>Target Individual Students ({selectedStudentIds.length} selected)</label>
              <input
                type="text"
                className="inline-input"
                placeholder="Filter students..."
                value={studentSearch}
                onChange={(event) => setStudentSearch(event.target.value)}
              />
              <div className="asgn-picker-list">
                {filteredStudents.length === 0 ? (
                  <p className="muted-note">No matching students.</p>
                ) : (
                  filteredStudents.map((stu) => (
                    <label key={stu.id} className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={selectedStudentIds.includes(stu.id)}
                        onChange={() => toggleStudentId(stu.id)}
                        data-testid={`create-target-student-${stu.id}`}
                      />
                      <span>
                        {stu.display_name} <span className="mono">({stu.username})</span>
                      </span>
                    </label>
                  ))
                )}
              </div>
            </div>
          </div>

          <div className="field">
            <label>Initial Problems ({selectedProblems.length} selected)</label>
            <input
              type="text"
              className="inline-input"
              placeholder="Search published problems by code or title..."
              value={problemSearch}
              onChange={(event) => setProblemSearch(event.target.value)}
              data-testid="create-problem-search-input"
            />
            {selectedProblems.length > 0 ? (
              <div className="row-actions" style={{ marginTop: 6 }}>
                {selectedProblems.map((prob, index) => (
                  <span key={prob.id} className="badge badge-accent">
                    #{index + 1} {prob.problem_code} · {prob.title}
                    <button
                      type="button"
                      className="btn-ghost"
                      style={{ padding: "0 4px", border: "none", cursor: "pointer" }}
                      onClick={() => removeProblemFromDraft(prob.id)}
                      aria-label={`Remove ${prob.problem_code}`}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            ) : null}
            <div className="asgn-picker-list" style={{ marginTop: 6 }}>
              {filteredProblems.slice(0, 30).map((prob) => (
                <div key={prob.id} className="asgn-picker-row">
                  <span>
                    <strong className="mono">{prob.problem_code}</strong> · {prob.title}{" "}
                    <span className="badge">{prob.difficulty}</span>
                  </span>
                  <button
                    type="button"
                    className="btn btn-sm"
                    data-testid={`create-add-problem-${prob.problem_code}`}
                    onClick={() => addProblemToDraft(prob)}
                  >
                    Add
                  </button>
                </div>
              ))}
              {filteredProblems.length === 0 ? (
                <p className="muted-note">No additional published problems match.</p>
              ) : null}
            </div>
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={busyAction === "create"}
              data-testid="assignment-create-submit-btn"
            >
              {busyAction === "create" ? "Creating..." : "Create Draft Assignment"}
            </button>
          </div>
        </form>
      ) : null}

      <div className="card section-stack">
        <div className="problem-filter-bar">
          <div className="field" style={{ minWidth: 160 }}>
            <label htmlFor="asgn-status-filter">Status</label>
            <select
              id="asgn-status-filter"
              className="select"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value as AssignmentStatus | "")}
              data-testid="teach-assignments-status-filter"
            >
              <option value="">All Statuses</option>
              <option value="draft">Draft</option>
              <option value="published">Published</option>
              <option value="archived">Archived</option>
            </select>
          </div>

          <div className="field" style={{ minWidth: 200 }}>
            <label htmlFor="asgn-class-filter">Target Class</label>
            <select
              id="asgn-class-filter"
              className="select"
              value={classFilter}
              onChange={(event) => setClassFilter(event.target.value)}
              data-testid="teach-assignments-class-filter"
            >
              <option value="">All Classes</option>
              {classes.map((cls) => (
                <option key={cls.id} value={String(cls.id)}>
                  {cls.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        {loading ? (
          <p className="muted-note">Loading assignments...</p>
        ) : assignments.length === 0 ? (
          <p className="muted-note" data-testid="teach-assignments-empty">
            No assignments yet. Click &quot;+ New Assignment&quot; to create one.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Status</th>
                  <th>Due Date</th>
                  <th>Problems</th>
                  <th>Targets</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {assignments.map((asgn) => {
                  const statusMeta = ASSIGNMENT_STATUS_META[asgn.status];
                  return (
                    <tr key={asgn.id} data-testid={`teach-assignment-row-${asgn.id}`}>
                      <td>
                        <Link
                          href={`/teach/assignments/${asgn.id}`}
                          className="text-link"
                          style={{ fontWeight: 700 }}
                          data-testid={`open-assignment-${asgn.id}`}
                        >
                          {asgn.title}
                        </Link>
                        <div className="muted-note">
                          By {asgn.created_by_display_name} ({asgn.created_by_username})
                        </div>
                      </td>
                      <td>
                        <span className={statusMeta.badgeClass}>{statusMeta.label}</span>
                      </td>
                      <td>
                        <div>{formatAssignmentTimestamp(asgn.due_at, tz)}</div>
                        <span className={asgn.hard_deadline ? "badge badge-danger" : "badge"}>
                          {asgn.hard_deadline ? "Hard Deadline" : "Soft Deadline"}
                        </span>
                      </td>
                      <td className="mono">{asgn.problem_count}</td>
                      <td>
                        <div>
                          {asgn.target_classes.length > 0
                            ? asgn.target_classes.map((c) => c.class_name).join(", ")
                            : "No classes"}
                          {asgn.target_student_count > 0
                            ? ` + ${asgn.target_student_count} student(s)`
                            : ""}
                        </div>
                        <div className="muted-note">{asgn.resolved_student_count} active student(s)</div>
                      </td>
                      <td>
                        <div className="row-actions">
                          <Link
                            href={`/teach/assignments/${asgn.id}`}
                            className="btn btn-sm"
                          >
                            Matrix & Editor
                          </Link>
                          {asgn.status === "draft" ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              disabled={busyAction !== null}
                              onClick={() => void handleQuickPublish(asgn.id)}
                              data-testid={`quick-publish-${asgn.id}`}
                            >
                              Publish
                            </button>
                          ) : null}
                          {asgn.status !== "archived" ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={busyAction !== null}
                              onClick={() => void handleQuickArchive(asgn.id)}
                              data-testid={`quick-archive-${asgn.id}`}
                            >
                              Archive
                            </button>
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
      </div>
        </>
      )}
    </div>
  );
}
