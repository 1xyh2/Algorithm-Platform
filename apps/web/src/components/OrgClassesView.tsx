"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  archiveOrgClass,
  assignOrgClassTeacher,
  createOrgClass,
  enrollOrgClassStudent,
  fetchOrgClasses,
  fetchOrgContext,
  fetchOrgMembers,
  isAbortError,
  removeOrgClassStudent,
  removeOrgClassTeacher,
  restoreOrgClass,
  updateOrgClass,
} from "@/lib/api-client";
import {
  ROLE_LABELS,
  type ClassDetail,
  type OrgContextResponse,
  type UserSummary,
} from "@/lib/types";

interface LoadedClassesState {
  scopeKey: string;
  context: OrgContextResponse;
  classes: ClassDetail[];
  members: UserSummary[];
}

export function OrgClassesView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedClassesState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [newClassName, setNewClassName] = useState("");
  const [newLeadTeacherId, setNewLeadTeacherId] = useState<string>("");

  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [assignTeacherId, setAssignTeacherId] = useState<string>("");
  const [assignAsLead, setAssignAsLead] = useState(false);
  const [enrollStudentId, setEnrollStudentId] = useState<string>("");

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const requestIdRef = useRef(0);
  const scopeEpochRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  const loadData = useCallback(
    async (signal?: AbortSignal) => {
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      setLoaded(null);
      setError(null);
      setLoading(true);

      try {
        const [ctxRes, classList, memberList] = await Promise.all([
          fetchOrgContext(targetOrgId, signal),
          fetchOrgClasses(targetOrgId, signal),
          fetchOrgMembers(targetOrgId, signal),
        ]);
        if (
          signal?.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({
          scopeKey,
          context: ctxRes,
          classes: classList,
          members: memberList,
        });
        setError(null);
        setLoading(false);
      } catch (err: unknown) {
        if (
          signal?.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(err instanceof ApiClientError ? err.message : "Failed to load classes");
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setNewClassName("");
    setNewLeadTeacherId("");
    setSelectedClassId(null);
    setRenameValue("");
    setAssignTeacherId("");
    setAssignAsLead(false);
    setEnrollStudentId("");
    setSubmitting(false);
    setActionError(null);
    setStatusMessage(null);
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => {
      scopeEpochRef.current += 1;
      controller.abort();
    };
  }, [loadData]);

  const currentData =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  const classes = currentData?.classes ?? [];
  const selectedClass =
    classes.find((c) => c.id === selectedClassId) ??
    classes.find((c) => c.status === "active") ??
    classes[0] ??
    null;

  useEffect(() => {
    if (selectedClass) {
      setSelectedClassId(selectedClass.id);
      setRenameValue(selectedClass.name);
    } else {
      setRenameValue("");
    }
  }, [selectedClass?.id, selectedClass?.name]);

  const assignableTeachers = (currentData?.members ?? []).filter(
    (m) => m.role === "teacher" || m.role === "org_admin",
  );
  const orgStudents = (currentData?.members ?? []).filter((m) => m.role === "student");

  const enrolledIds = new Set((selectedClass?.students ?? []).map((s) => s.user_id));
  const availableStudents = orgStudents.filter((s) => !enrolledIds.has(s.id));

  const updateClassInState = (updated: ClassDetail, expectedScopeKey: string) => {
    setLoaded((prev) => {
      if (!prev || prev.scopeKey !== expectedScopeKey) {
        return prev;
      }
      const exists = prev.classes.some((c) => c.id === updated.id);
      const nextClasses = exists
        ? prev.classes.map((c) => (c.id === updated.id ? updated : c))
        : [...prev.classes, updated];
      return { ...prev, classes: nextClasses };
    });
  };

  const handleCreateClass = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const leadId = newLeadTeacherId ? Number.parseInt(newLeadTeacherId, 10) : null;
      const created = await createOrgClass(
        {
          name: newClassName,
          lead_teacher_id: leadId && Number.isInteger(leadId) ? leadId : null,
        },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setNewClassName("");
      setNewLeadTeacherId("");
      updateClassInState(created, scopedScopeKey);
      setSelectedClassId(created.id);
      setStatusMessage(`Created class ${created.name}.`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to create class");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRenameClass = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await updateOrgClass(scopedClassId, { name: renameValue }, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage(`Renamed class to ${updated.name}.`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to rename class");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleToggleArchive = async (cls: ClassDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated =
        cls.status === "active"
          ? await archiveOrgClass(cls.id, scopedOrgId)
          : await restoreOrgClass(cls.id, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage(
        updated.status === "archived"
          ? `Archived class ${updated.name}. Historical records remain intact.`
          : `Restored class ${updated.name} to active status.`,
      );
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(
        err instanceof ApiClientError ? err.message : "Failed to change class status",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleAssignTeacher = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (
      waitingForInitialOrg ||
      switchingOrg ||
      needsActingOrg ||
      !selectedClass ||
      !assignTeacherId
    ) {
      return;
    }
    const tid = Number.parseInt(assignTeacherId, 10);
    if (!Number.isInteger(tid) || tid <= 0) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await assignOrgClassTeacher(
        scopedClassId,
        { teacher_id: tid, is_lead: assignAsLead },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setAssignTeacherId("");
      setAssignAsLead(false);
      setStatusMessage("Assigned teacher to class.");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to assign teacher");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleSetLead = async (teacherId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await assignOrgClassTeacher(
        scopedClassId,
        { teacher_id: teacherId, is_lead: true },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("Updated lead teacher.");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to set lead teacher");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRemoveTeacher = async (teacherId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await removeOrgClassTeacher(scopedClassId, teacherId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("Removed teacher assignment.");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to remove teacher");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleEnrollStudent = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (
      waitingForInitialOrg ||
      switchingOrg ||
      needsActingOrg ||
      !selectedClass ||
      !enrollStudentId
    ) {
      return;
    }
    const sid = Number.parseInt(enrollStudentId, 10);
    if (!Number.isInteger(sid) || sid <= 0) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await enrollOrgClassStudent(scopedClassId, sid, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setEnrollStudentId("");
      setStatusMessage("Enrolled student into class.");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to enroll student");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRemoveStudent = async (studentId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await removeOrgClassStudent(scopedClassId, studentId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("Removed student from class roster.");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to remove student");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Organization Admin · Classes</h1>
          <p className="page-subtitle">
            {currentData
              ? `Create classes, assign lead and co-teachers, enroll students, and soft-archive classes in ${currentData.context.organization.name}.`
              : "Manage classes and rosters in your organization."}
          </p>
        </div>
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="organization class administration" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : currentData ? (
        <>
          {actionError ? (
            <div className="alert alert-danger" role="alert">
              {actionError}
            </div>
          ) : null}

          {statusMessage ? (
            <div className="alert alert-success" role="status">
              {statusMessage}
            </div>
          ) : null}

          <section className="card" data-testid="create-class-card">
            <h2 className="section-heading">Create Class</h2>
            <form className="form-grid" onSubmit={(e) => void handleCreateClass(e)}>
              <div className="field">
                <label htmlFor="create-class-name">Class Name</label>
                <input
                  id="create-class-name"
                  className="input"
                  required
                  maxLength={128}
                  placeholder="e.g. NOIP 2026 Class A"
                  value={newClassName}
                  onChange={(e) => setNewClassName(e.target.value)}
                />
              </div>

              <div className="field">
                <label htmlFor="create-class-lead">Initial Lead Teacher (optional)</label>
                <select
                  id="create-class-lead"
                  className="select"
                  value={newLeadTeacherId}
                  onChange={(e) => setNewLeadTeacherId(e.target.value)}
                >
                  <option value="">Unassigned</option>
                  {assignableTeachers.map((t) => (
                    <option key={t.id} value={String(t.id)}>
                      {t.display_name} ({t.username} · {ROLE_LABELS[t.role]})
                    </option>
                  ))}
                </select>
              </div>

              <div className="field" style={{ justifyContent: "flex-end" }}>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting}
                  data-testid="create-class-submit"
                >
                  {submitting ? "Creating..." : "Create Class"}
                </button>
              </div>
            </form>
          </section>

          <div className="split-layout">
            <section className="card">
              <h2 className="section-heading">Classes ({classes.length})</h2>
              {classes.length === 0 ? (
                <p className="muted-note">No classes created yet.</p>
              ) : (
                <div className="form-stack" style={{ gap: 8 }}>
                  {classes.map((cls) => (
                    <button
                      key={cls.id}
                      type="button"
                      className={`class-list-item${selectedClass?.id === cls.id ? " active" : ""}`}
                      onClick={() => setSelectedClassId(cls.id)}
                      data-testid={`org-class-item-${cls.id}`}
                    >
                      <div className="card-header-row" style={{ marginBottom: 0, width: "100%" }}>
                        <strong>{cls.name}</strong>
                        <span
                          className={`badge ${cls.status === "active" ? "badge-success" : "badge-warning"}`}
                        >
                          {cls.status}
                        </span>
                      </div>
                      <span className="muted-note">
                        {cls.teacher_count} teacher(s) · {cls.student_count} student(s)
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </section>

            {selectedClass ? (
              <div className="section-stack">
                <section className="card">
                  <div className="card-header-row">
                    <div>
                      <h2 className="section-heading" style={{ marginBottom: 4 }}>
                        {selectedClass.name}
                      </h2>
                      <span
                        className={`badge ${selectedClass.status === "active" ? "badge-success" : "badge-warning"}`}
                      >
                        {selectedClass.status}
                      </span>
                    </div>
                    <button
                      type="button"
                      className={`btn btn-sm ${selectedClass.status === "active" ? "btn-danger" : "btn-primary"}`}
                      disabled={submitting}
                      onClick={() => void handleToggleArchive(selectedClass)}
                      data-testid="toggle-class-archive-btn"
                    >
                      {selectedClass.status === "active" ? "Archive Class" : "Restore Class"}
                    </button>
                  </div>

                  <form className="row-actions" onSubmit={(e) => void handleRenameClass(e)}>
                    <input
                      aria-label="Class name"
                      className="input"
                      style={{ maxWidth: 320 }}
                      required
                      maxLength={128}
                      value={renameValue}
                      onChange={(e) => setRenameValue(e.target.value)}
                    />
                    <button type="submit" className="btn btn-sm" disabled={submitting}>
                      Rename Class
                    </button>
                  </form>
                </section>

                <section className="card">
                  <h3 className="section-heading">
                    Assigned Teachers ({selectedClass.teachers.length})
                  </h3>

                  {selectedClass.status === "active" ? (
                    <form
                      className="row-actions"
                      style={{ marginBottom: 14 }}
                      onSubmit={(e) => void handleAssignTeacher(e)}
                    >
                      <select
                        aria-label="Select teacher to assign"
                        className="select"
                        style={{ maxWidth: 280 }}
                        value={assignTeacherId}
                        onChange={(e) => setAssignTeacherId(e.target.value)}
                      >
                        <option value="">Select teacher or Org Admin...</option>
                        {assignableTeachers.map((t) => (
                          <option key={t.id} value={String(t.id)}>
                            {t.display_name} ({t.username})
                          </option>
                        ))}
                      </select>
                      <label className="checkbox-row">
                        <input
                          type="checkbox"
                          checked={assignAsLead}
                          onChange={(e) => setAssignAsLead(e.target.checked)}
                        />
                        <span>Lead Teacher</span>
                      </label>
                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={submitting || !assignTeacherId}
                      >
                        Assign Teacher
                      </button>
                    </form>
                  ) : null}

                  {selectedClass.teachers.length === 0 ? (
                    <p className="muted-note">No teachers assigned to this class yet.</p>
                  ) : (
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Username</th>
                            <th>Display Name</th>
                            <th>Role</th>
                            <th>Assignment</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedClass.teachers.map((t) => (
                            <tr key={t.user_id}>
                              <td className="mono">{t.username}</td>
                              <td>{t.display_name}</td>
                              <td>{ROLE_LABELS[t.role]}</td>
                              <td>
                                <span
                                  className={`badge ${t.is_lead ? "badge-accent" : ""}`}
                                >
                                  {t.is_lead ? "Lead Teacher" : "Co-Teacher"}
                                </span>
                              </td>
                              <td>
                                <div className="row-actions">
                                  {!t.is_lead && selectedClass.status === "active" ? (
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      disabled={submitting}
                                      onClick={() => void handleSetLead(t.user_id)}
                                    >
                                      Make Lead
                                    </button>
                                  ) : null}
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-danger"
                                    disabled={submitting}
                                    onClick={() => void handleRemoveTeacher(t.user_id)}
                                  >
                                    Remove
                                  </button>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>

                <section className="card">
                  <h3 className="section-heading">
                    Enrolled Students ({selectedClass.students.length})
                  </h3>

                  {selectedClass.status === "active" ? (
                    <form
                      className="row-actions"
                      style={{ marginBottom: 14 }}
                      onSubmit={(e) => void handleEnrollStudent(e)}
                    >
                      <select
                        aria-label="Select student to enroll"
                        className="select"
                        style={{ maxWidth: 280 }}
                        value={enrollStudentId}
                        onChange={(e) => setEnrollStudentId(e.target.value)}
                      >
                        <option value="">Select org student...</option>
                        {availableStudents.map((s) => (
                          <option key={s.id} value={String(s.id)}>
                            {s.display_name} ({s.username})
                          </option>
                        ))}
                      </select>
                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={submitting || !enrollStudentId}
                      >
                        Enroll Student
                      </button>
                    </form>
                  ) : null}

                  {selectedClass.students.length === 0 ? (
                    <p className="muted-note">No students enrolled in this class yet.</p>
                  ) : (
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Username</th>
                            <th>Display Name</th>
                            <th>Status</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedClass.students.map((s) => (
                            <tr key={s.user_id}>
                              <td className="mono">{s.username}</td>
                              <td>{s.display_name}</td>
                              <td>
                                <span
                                  className={`badge ${s.status === "active" ? "badge-success" : "badge-danger"}`}
                                >
                                  {s.status}
                                </span>
                              </td>
                              <td>
                                <button
                                  type="button"
                                  className="btn btn-sm btn-danger"
                                  disabled={submitting}
                                  onClick={() => void handleRemoveStudent(s.user_id)}
                                >
                                  Remove
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              </div>
            ) : (
              <section className="card">
                <p className="muted-note">Create a class to assign teachers and enroll students.</p>
              </section>
            )}
          </div>
        </>
      ) : (
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      )}
    </div>
  );
}
