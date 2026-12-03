"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  CredentialReceiptPanel,
  type ReceiptPayload,
} from "@/components/CredentialReceiptPanel";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  bulkImportTeachClassStudents,
  createTeachClassStudent,
  enrollTeachClassStudent,
  fetchTeachClasses,
  fetchTeachContext,
  fetchTeachOrgStudents,
  isAbortError,
  removeTeachClassStudent,
  resetTeachClassStudentPassword,
} from "@/lib/api-client";
import type {
  BulkStudentImportResponse,
  ClassDetail,
  OrgUserDetail,
  TeachContextResponse,
} from "@/lib/types";

interface LoadedTeachClassesState {
  scopeKey: string;
  context: TeachContextResponse;
  classes: ClassDetail[];
  orgStudents: OrgUserDetail[];
}

export function TeachClassesView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedTeachClassesState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [enrollStudentId, setEnrollStudentId] = useState<string>("");

  const [newUsername, setNewUsername] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newInitialPassword, setNewInitialPassword] = useState("");

  const [importFile, setImportFile] = useState<File | null>(null);
  const [importSummary, setImportSummary] = useState<BulkStudentImportResponse | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<ReceiptPayload | null>(null);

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
    async (signal?: AbortSignal, options?: { preserveVisible?: boolean }) => {
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        const [ctxRes, classList, studentList] = await Promise.all([
          fetchTeachContext(targetOrgId, signal),
          fetchTeachClasses(targetOrgId, signal),
          fetchTeachOrgStudents(targetOrgId, signal),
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
          orgStudents: studentList,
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
        setError(err instanceof ApiClientError ? err.message : "Failed to load teaching classes");
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setSelectedClassId(null);
    setEnrollStudentId("");
    setNewUsername("");
    setNewDisplayName("");
    setNewInitialPassword("");
    setImportFile(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    setImportSummary(null);
    setSubmitting(false);
    setReceipt(null);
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
    if (selectedClass && selectedClass.id !== selectedClassId) {
      setSelectedClassId(selectedClass.id);
    }
  }, [selectedClass, selectedClassId]);

  const enrolledIds = new Set((selectedClass?.students ?? []).map((s) => s.user_id));
  const availableStudents = (currentData?.orgStudents ?? []).filter((s) => !enrolledIds.has(s.id));

  const updateClassInState = (updated: ClassDetail, expectedScopeKey: string) => {
    setLoaded((prev) => {
      if (!prev || prev.scopeKey !== expectedScopeKey) {
        return prev;
      }
      return {
        ...prev,
        classes: prev.classes.map((c) => (c.id === updated.id ? updated : c)),
      };
    });
  };

  const handleEnrollExisting = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass || !enrollStudentId) {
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
    setStatusMessage(null);
    try {
      const updated = await enrollTeachClassStudent(scopedClassId, sid, scopedOrgId);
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
    setStatusMessage(null);
    try {
      const updated = await removeTeachClassStudent(scopedClassId, studentId, scopedOrgId);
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

  const handleCreateSingleStudent = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    const scopedClassName = selectedClass.name;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createTeachClassStudent(
        scopedClassId,
        {
          username: newUsername,
          display_name: newDisplayName,
          initial_password: newInitialPassword || null,
        },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setNewUsername("");
      setNewDisplayName("");
      setNewInitialPassword("");
      setReceipt({
        title: `New student credentials for ${created.user.username}`,
        subtitle: `Created and enrolled into ${scopedClassName}.`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`Created and enrolled ${created.user.username} into ${scopedClassName}.`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to create student");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleResetStudentPassword = async (studentId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetTeachClassStudentPassword(
        scopedClassId,
        studentId,
        null,
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setReceipt({
        title: `Reset password receipt for ${reset.username}`,
        subtitle: `All ${reset.revoked_sessions} active session(s) revoked immediately.`,
        items: [
          {
            user_id: reset.user_id,
            username: reset.username,
            display_name: reset.display_name,
            role: reset.role,
            temporary_password: reset.temporary_password,
            must_change_password: reset.must_change_password,
          },
        ],
        csv: reset.credentials_csv,
        filename: `${reset.username}-reset-credentials.csv`,
      });
      setStatusMessage(`Reset password for ${reset.username}.`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to reset password");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleBulkImport = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    if (!selectedClass || !importFile) {
      setActionError("Select a .csv or .xlsx file before importing.");
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    const fileToUpload = importFile;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    setImportSummary(null);
    try {
      const result = await bulkImportTeachClassStudents(scopedClassId, fileToUpload, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setImportSummary(result);
      setImportFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      if (result.created_count > 0 && result.credentials_csv) {
        setReceipt({
          title: `Bulk import credentials for ${result.class_name} (${result.created_count} students)`,
          subtitle:
            "Download or copy this one-time CSV receipt now. Temporary passwords are not stored in plaintext.",
          items: result.created,
          csv: result.credentials_csv,
          filename: `class-${result.class_id}-student-credentials.csv`,
        });
      }
      setStatusMessage(
        `Processed ${result.total_rows} row(s): ${result.created_count} created and enrolled, ${result.failed_count} failed.`,
      );
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to import students");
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
          <h1 className="page-title">Teaching · Classes</h1>
          <p className="page-subtitle">
            {currentData
              ? `Managing class rosters and student onboarding in ${currentData.context.organization.name}.`
              : "Manage assigned classes, student enrollments, and CSV/Excel student imports."}
          </p>
        </div>
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching context...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="teaching class management" />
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

          {receipt ? (
            <CredentialReceiptPanel receipt={receipt} onDismiss={() => setReceipt(null)} />
          ) : null}

          <div className="split-layout">
            <section className="card">
              <h2 className="section-heading">
                {user.role === "teacher" ? "Assigned Classes" : "Organization Classes"} (
                {classes.length})
              </h2>
              {classes.length === 0 ? (
                <p className="muted-note">
                  {user.role === "teacher"
                    ? "No classes have been assigned to you yet."
                    : "No classes exist in this organization yet. Create one under Org Admin -> Classes."}
                </p>
              ) : (
                <div className="form-stack" style={{ gap: 8 }}>
                  {classes.map((cls) => (
                    <button
                      key={cls.id}
                      type="button"
                      className={`class-list-item${selectedClass?.id === cls.id ? " active" : ""}`}
                      onClick={() => {
                        setSelectedClassId(cls.id);
                        setImportSummary(null);
                      }}
                      data-testid={`teach-class-item-${cls.id}`}
                    >
                      <div className="card-header-row" style={{ marginBottom: 0, width: "100%" }}>
                        <strong>{cls.name}</strong>
                        <span
                          className={`badge ${cls.status === "active" ? "badge-success" : "badge-warning"}`}
                        >
                          {cls.status}
                        </span>
                      </div>
                      <span className="muted-note">{cls.student_count} student(s)</span>
                    </button>
                  ))}
                </div>
              )}
            </section>

            {selectedClass ? (
              <div className="section-stack">
                <section className="card" data-testid="teach-class-roster-card">
                  <div className="card-header-row">
                    <div>
                      <h2 className="section-heading" style={{ marginBottom: 4 }}>
                        {selectedClass.name}
                      </h2>
                      <p className="muted-note">
                        Teachers:{" "}
                        {selectedClass.teachers.length === 0
                          ? "None assigned"
                          : selectedClass.teachers
                              .map((t) => `${t.display_name}${t.is_lead ? " (Lead)" : ""}`)
                              .join(", ")}
                      </p>
                    </div>
                    <span
                      className={`badge ${selectedClass.status === "active" ? "badge-success" : "badge-warning"}`}
                    >
                      {selectedClass.status}
                    </span>
                  </div>

                  {selectedClass.status === "active" ? (
                    <form
                      className="row-actions"
                      style={{ marginBottom: 14 }}
                      onSubmit={(e) => void handleEnrollExisting(e)}
                    >
                      <select
                        aria-label="Enroll existing student"
                        className="select"
                        style={{ maxWidth: 280 }}
                        value={enrollStudentId}
                        onChange={(e) => setEnrollStudentId(e.target.value)}
                      >
                        <option value="">Enroll existing org student...</option>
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
                          {selectedClass.students.map((student) => (
                            <tr
                              key={student.user_id}
                              data-testid={`teach-roster-row-${student.username}`}
                            >
                              <td className="mono">
                                <Link
                                  href={`/profile/${encodeURIComponent(student.username)}`}
                                  className="text-link"
                                >
                                  {student.username}
                                </Link>
                              </td>
                              <td>
                                <Link
                                  href={`/profile/${encodeURIComponent(student.username)}`}
                                  className="text-link"
                                >
                                  {student.display_name}
                                </Link>
                              </td>
                              <td>
                                <span
                                  className={`badge ${student.status === "active" ? "badge-success" : "badge-danger"}`}
                                >
                                  {student.status}
                                </span>
                              </td>
                              <td>
                                <div className="row-actions">
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    disabled={submitting}
                                    onClick={() =>
                                      void handleResetStudentPassword(student.user_id)
                                    }
                                  >
                                    Reset Password
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-danger"
                                    disabled={submitting}
                                    onClick={() => void handleRemoveStudent(student.user_id)}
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

                {selectedClass.status === "active" ? (
                  <>
                    <section className="card" data-testid="bulk-import-card">
                      <h3 className="section-heading">Bulk Import Students (.csv / .xlsx)</h3>
                      <p className="muted-note" style={{ marginBottom: 12 }}>
                        Required columns: <span className="mono">username</span>,{" "}
                        <span className="mono">display_name</span>. Optional column:{" "}
                        <span className="mono">initial_password</span> (blank cells receive a
                        generated temporary password with forced password change).
                      </p>
                      <form className="row-actions" onSubmit={(e) => void handleBulkImport(e)}>
                        <input
                          key={scopeKey}
                          ref={fileInputRef}
                          type="file"
                          accept=".csv,.xlsx"
                          aria-label="Student import file"
                          data-testid="bulk-import-file-input"
                          onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
                        />
                        <button
                          type="submit"
                          className="btn btn-primary"
                          disabled={submitting || !importFile}
                          data-testid="bulk-import-submit"
                        >
                          {submitting ? "Importing..." : "Import Students"}
                        </button>
                      </form>

                      {importSummary ? (
                        <div style={{ marginTop: 14 }} data-testid="bulk-import-summary">
                          <div className="row-actions" style={{ marginBottom: 10 }}>
                            <span className="badge">Total rows: {importSummary.total_rows}</span>
                            <span className="badge badge-success">
                              Created: {importSummary.created_count}
                            </span>
                            <span
                              className={`badge ${importSummary.failed_count > 0 ? "badge-danger" : ""}`}
                            >
                              Failed: {importSummary.failed_count}
                            </span>
                          </div>

                          {importSummary.failed.length > 0 ? (
                            <div className="table-wrap">
                              <table className="data-table">
                                <thead>
                                  <tr>
                                    <th>Row</th>
                                    <th>Username</th>
                                    <th>Reason</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {importSummary.failed.map((err) => (
                                    <tr key={`${err.row_number}-${err.username ?? "blank"}`}>
                                      <td className="mono">{err.row_number}</td>
                                      <td className="mono">{err.username ?? "-"}</td>
                                      <td>{err.reason}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                    </section>

                    <section className="card">
                      <h3 className="section-heading">Create Single Student &amp; Enroll</h3>
                      <form
                        className="form-grid"
                        onSubmit={(e) => void handleCreateSingleStudent(e)}
                      >
                        <div className="field">
                          <label htmlFor="teach-new-student-username">Username</label>
                          <input
                            id="teach-new-student-username"
                            className="input mono"
                            required
                            maxLength={64}
                            placeholder="e.g. stu_new_01"
                            value={newUsername}
                            onChange={(e) => setNewUsername(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label htmlFor="teach-new-student-display">Display Name</label>
                          <input
                            id="teach-new-student-display"
                            className="input"
                            required
                            maxLength={128}
                            placeholder="e.g. Student Zhou"
                            value={newDisplayName}
                            onChange={(e) => setNewDisplayName(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label htmlFor="teach-new-student-password">
                            Initial Password (optional)
                          </label>
                          <input
                            id="teach-new-student-password"
                            type="password"
                            className="input"
                            maxLength={128}
                            placeholder="Auto-generated if blank"
                            value={newInitialPassword}
                            onChange={(e) => setNewInitialPassword(e.target.value)}
                          />
                        </div>
                        <div className="field" style={{ justifyContent: "flex-end" }}>
                          <button type="submit" className="btn btn-primary" disabled={submitting}>
                            Create &amp; Enroll
                          </button>
                        </div>
                      </form>
                    </section>
                  </>
                ) : null}
              </div>
            ) : (
              <section className="card">
                <p className="muted-note">Select an assigned class to manage its roster.</p>
              </section>
            )}
          </div>
        </>
      ) : (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching context...
        </section>
      )}
    </div>
  );
}
