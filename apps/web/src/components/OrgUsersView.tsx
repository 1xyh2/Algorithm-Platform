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
  createOrgStudent,
  createOrgTeacher,
  disableOrgUser,
  enableOrgUser,
  fetchOrgClasses,
  fetchOrgContext,
  fetchOrgStudents,
  fetchOrgTeachers,
  isAbortError,
  resetOrgUserPassword,
  updateOrgUser,
} from "@/lib/api-client";
import type { ClassDetail, OrgContextResponse, OrgUserDetail } from "@/lib/types";

interface LoadedUsersState {
  scopeKey: string;
  context: OrgContextResponse;
  users: OrgUserDetail[];
  classes: ClassDetail[];
}

interface OrgUsersViewProps {
  role: "teacher" | "student";
}

export function OrgUsersView({ role }: OrgUsersViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedUsersState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [initialPassword, setInitialPassword] = useState("");
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);

  const [editingUserId, setEditingUserId] = useState<number | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");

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

  const roleLabel = role === "teacher" ? "Teachers" : "Students";
  const roleSingular = role === "teacher" ? "Teacher" : "Student";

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
        const [ctxRes, usersList, classList] = await Promise.all([
          fetchOrgContext(targetOrgId, signal),
          role === "teacher"
            ? fetchOrgTeachers(targetOrgId, signal)
            : fetchOrgStudents(targetOrgId, signal),
          role === "student" ? fetchOrgClasses(targetOrgId, signal) : Promise.resolve([]),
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
          users: usersList,
          classes: classList,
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
        setError(
          err instanceof ApiClientError ? err.message : `Failed to load ${roleLabel.toLowerCase()}`,
        );
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, role, scopeKey, roleLabel],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setUsername("");
    setDisplayName("");
    setInitialPassword("");
    setSelectedClassIds([]);
    setEditingUserId(null);
    setEditDisplayName("");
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

  const activeClasses = (currentData?.classes ?? []).filter((c) => c.status === "active");

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created =
        role === "teacher"
          ? await createOrgTeacher(
              {
                username,
                display_name: displayName,
                initial_password: initialPassword || null,
              },
              scopedOrgId,
            )
          : await createOrgStudent(
              {
                username,
                display_name: displayName,
                initial_password: initialPassword || null,
                class_ids: selectedClassIds,
              },
              scopedOrgId,
            );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setUsername("");
      setDisplayName("");
      setInitialPassword("");
      setSelectedClassIds([]);
      setReceipt({
        title: `${roleSingular} credentials for ${created.user.username}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`Created ${roleSingular.toLowerCase()} ${created.user.username}.`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(
        err instanceof ApiClientError
          ? err.message
          : `Failed to create ${roleSingular.toLowerCase()}`,
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleSaveDisplayName = async (userId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    try {
      await updateOrgUser(userId, { display_name: editDisplayName }, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setEditingUserId(null);
      setEditDisplayName("");
      setStatusMessage(`Updated ${roleSingular.toLowerCase()} display name.`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update account");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleResetPassword = async (target: OrgUserDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetOrgUserPassword(target.id, null, scopedOrgId);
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
      await loadData(undefined, { preserveVisible: true });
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

  const handleToggleStatus = async (target: OrgUserDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      if (target.status === "active") {
        const res = await disableOrgUser(target.id, scopedOrgId);
        if (epoch !== scopeEpochRef.current) {
          return;
        }
        setStatusMessage(
          `Disabled ${target.username} (${res.revoked_sessions} active session(s) revoked).`,
        );
      } else {
        await enableOrgUser(target.id, scopedOrgId);
        if (epoch !== scopeEpochRef.current) {
          return;
        }
        setStatusMessage(`Re-enabled ${target.username}.`);
      }
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to change status");
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const toggleClassSelection = (classId: number) => {
    setSelectedClassIds((prev) =>
      prev.includes(classId) ? prev.filter((id) => id !== classId) : [...prev, classId],
    );
  };

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Organization Admin · {roleLabel}</h1>
          <p className="page-subtitle">
            {currentData
              ? `Provision, edit, reset passwords, and soft-disable ${roleLabel.toLowerCase()} in ${currentData.context.organization.name}.`
              : `Manage ${roleLabel.toLowerCase()} in your organization.`}
          </p>
        </div>
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="organization administration" />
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

          <section className="card">
            <h2 className="section-heading">Create {roleSingular}</h2>
            <form className="form-stack" onSubmit={(e) => void handleCreate(e)}>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor={`create-${role}-username`}>Username</label>
                  <input
                    id={`create-${role}-username`}
                    className="input mono"
                    required
                    maxLength={64}
                    placeholder={role === "teacher" ? "e.g. coach_lin" : "e.g. stu_2026_01"}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor={`create-${role}-display-name`}>Display Name</label>
                  <input
                    id={`create-${role}-display-name`}
                    className="input"
                    required
                    maxLength={128}
                    placeholder={role === "teacher" ? "e.g. Coach Lin" : "e.g. Alice Zhang"}
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor={`create-${role}-password`}>
                    Initial Password (optional, auto-generated if blank)
                  </label>
                  <input
                    id={`create-${role}-password`}
                    type="password"
                    className="input"
                    maxLength={128}
                    placeholder="Leave blank to auto-generate"
                    value={initialPassword}
                    onChange={(e) => setInitialPassword(e.target.value)}
                  />
                </div>
              </div>

              {role === "student" && activeClasses.length > 0 ? (
                <div className="field">
                  <label>Initial Class Enrollment (optional, 0..N classes)</label>
                  <div className="row-actions">
                    {activeClasses.map((cls) => (
                      <label key={cls.id} className="checkbox-row">
                        <input
                          type="checkbox"
                          checked={selectedClassIds.includes(cls.id)}
                          onChange={() => toggleClassSelection(cls.id)}
                        />
                        <span>{cls.name}</span>
                      </label>
                    ))}
                  </div>
                </div>
              ) : null}

              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting}
                  data-testid={`create-${role}-submit`}
                >
                  {submitting ? "Creating..." : `Create ${roleSingular}`}
                </button>
              </div>
            </form>
          </section>

          <section className="card">
            <h2 className="section-heading">
              {roleLabel} ({currentData.users.length})
            </h2>
            {currentData.users.length === 0 ? (
              <p className="muted-note">No {roleLabel.toLowerCase()} provisioned yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Username</th>
                      <th>Display Name</th>
                      <th>Classes</th>
                      <th>Status</th>
                      <th>Password</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {currentData.users.map((member) => {
                      const isEditing = editingUserId === member.id;
                      return (
                        <tr key={member.id} data-testid={`org-user-row-${member.username}`}>
                          <td className="mono">
                            <Link
                              href={`/profile/${encodeURIComponent(member.username)}`}
                              className="text-link"
                            >
                              {member.username}
                            </Link>
                          </td>
                          <td>
                            {isEditing ? (
                              <input
                                aria-label="Edit display name"
                                className="inline-input"
                                value={editDisplayName}
                                onChange={(e) => setEditDisplayName(e.target.value)}
                              />
                            ) : (
                              member.display_name
                            )}
                          </td>
                          <td>
                            {member.classes.length === 0 ? (
                              <span className="muted-note">Unassigned</span>
                            ) : (
                              <div className="row-actions">
                                {member.classes.map((cls) => (
                                  <span
                                    key={cls.id}
                                    className={`badge ${cls.status === "archived" ? "badge-warning" : "badge-accent"}`}
                                  >
                                    {cls.name}
                                  </span>
                                ))}
                              </div>
                            )}
                          </td>
                          <td>
                            <span
                              className={`badge ${member.status === "active" ? "badge-success" : "badge-danger"}`}
                            >
                              {member.status}
                            </span>
                          </td>
                          <td>
                            <span
                              className={`badge ${member.must_change_password ? "badge-warning" : ""}`}
                            >
                              {member.must_change_password ? "Must change" : "Set"}
                            </span>
                          </td>
                          <td>
                            <div className="row-actions">
                              {isEditing ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-primary"
                                    disabled={submitting}
                                    onClick={() => void handleSaveDisplayName(member.id)}
                                  >
                                    Save
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    disabled={submitting}
                                    onClick={() => setEditingUserId(null)}
                                  >
                                    Cancel
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={submitting}
                                  onClick={() => {
                                    setEditingUserId(member.id);
                                    setEditDisplayName(member.display_name);
                                  }}
                                >
                                  Edit
                                </button>
                              )}
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={submitting}
                                onClick={() => void handleResetPassword(member)}
                              >
                                Reset Password
                              </button>
                              <button
                                type="button"
                                className={`btn btn-sm ${member.status === "active" ? "btn-danger" : ""}`}
                                disabled={submitting}
                                onClick={() => void handleToggleStatus(member)}
                              >
                                {member.status === "active" ? "Disable" : "Enable"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : (
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      )}
    </div>
  );
}
