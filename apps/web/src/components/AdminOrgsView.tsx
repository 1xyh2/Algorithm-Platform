"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  CredentialReceiptPanel,
  type ReceiptPayload,
} from "@/components/CredentialReceiptPanel";
import {
  ApiClientError,
  createAdminOrgAdmin,
  createAdminOrganization,
  disableAdminOrgAdmin,
  enableAdminOrgAdmin,
  fetchAdminOrgAdmins,
  isAbortError,
  resetAdminOrgAdminPassword,
  updateAdminOrgAdmin,
  updateAdminOrganization,
} from "@/lib/api-client";
import type { OrganizationSummary, UserSummary } from "@/lib/types";

const COMMON_TIMEZONES = [
  "Asia/Shanghai",
  "Asia/Tokyo",
  "Asia/Singapore",
  "UTC",
  "America/New_York",
  "America/Los_Angeles",
  "Europe/London",
];

function slugifyName(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
}

export function AdminOrgsView() {
  const {
    actingOrg,
    organizations,
    loadingOrgs,
    busy: contextBusy,
    error: shellError,
    enterOrg,
    exitOrg,
    refreshOrganizations,
  } = useActingOrg();

  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [orgTimezone, setOrgTimezone] = useState("Asia/Shanghai");
  const [initAdminUsername, setInitAdminUsername] = useState("");
  const [initAdminDisplayName, setInitAdminDisplayName] = useState("");
  const [initAdminPassword, setInitAdminPassword] = useState("");

  const [editingOrgId, setEditingOrgId] = useState<number | null>(null);
  const [editOrgName, setEditOrgName] = useState("");
  const [editOrgTimezone, setEditOrgTimezone] = useState("");

  const [orgAdmins, setOrgAdmins] = useState<UserSummary[]>([]);
  const [loadingAdmins, setLoadingAdmins] = useState(true);
  const [filterOrgId, setFilterOrgId] = useState<string>("");

  const [newAdminOrgId, setNewAdminOrgId] = useState<string>("");
  const [newAdminUsername, setNewAdminUsername] = useState("");
  const [newAdminDisplayName, setNewAdminDisplayName] = useState("");
  const [newAdminPassword, setNewAdminPassword] = useState("");

  const [editingAdminId, setEditingAdminId] = useState<number | null>(null);
  const [editAdminDisplayName, setEditAdminDisplayName] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<ReceiptPayload | null>(null);

  const adminsRequestIdRef = useRef(0);

  const loadOrgAdmins = useCallback(async (orgIdFilter: number | null, signal?: AbortSignal) => {
    const reqId = ++adminsRequestIdRef.current;
    setLoadingAdmins(true);
    try {
      const list = await fetchAdminOrgAdmins(orgIdFilter, signal);
      if (signal?.aborted || reqId !== adminsRequestIdRef.current) {
        return;
      }
      setOrgAdmins(list);
    } catch (err: unknown) {
      if (signal?.aborted || reqId !== adminsRequestIdRef.current || isAbortError(err)) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to load Org Admins");
    } finally {
      if (!signal?.aborted && reqId === adminsRequestIdRef.current) {
        setLoadingAdmins(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
    void loadOrgAdmins(
      parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null,
      controller.signal,
    );
    return () => controller.abort();
  }, [filterOrgId, loadOrgAdmins]);

  useEffect(() => {
    if (!newAdminOrgId && organizations.length > 0) {
      setNewAdminOrgId(String(organizations[0].id));
    }
  }, [organizations, newAdminOrgId]);

  const handleCreateOrg = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrganization({
        name: orgName,
        slug: orgSlug,
        timezone: orgTimezone,
        initial_admin: {
          username: initAdminUsername,
          display_name: initAdminDisplayName,
          initial_password: initAdminPassword || null,
        },
      });
      setOrgName("");
      setOrgSlug("");
      setSlugTouched(false);
      setOrgTimezone("Asia/Shanghai");
      setInitAdminUsername("");
      setInitAdminDisplayName("");
      setInitAdminPassword("");
      setReceipt({
        title: `Initial Org Admin credentials for ${created.organization.name}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.organization.slug}-org-admin-credentials.csv`,
      });
      setStatusMessage(
        `Created organization ${created.organization.name} (${created.organization.slug}) with initial Org Admin ${created.initial_admin.username}.`,
      );
      await refreshOrganizations();
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to create organization");
    } finally {
      setSubmitting(false);
    }
  };

  const startEditOrg = (org: OrganizationSummary) => {
    setEditingOrgId(org.id);
    setEditOrgName(org.name);
    setEditOrgTimezone(org.timezone);
    setActionError(null);
  };

  const handleSaveOrg = async (orgId: number) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await updateAdminOrganization(orgId, {
        name: editOrgName,
        timezone: editOrgTimezone,
      });
      setEditingOrgId(null);
      setStatusMessage(`Updated organization ${updated.name} (${updated.timezone}).`);
      await refreshOrganizations();
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update organization");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateOrgAdmin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const targetOrgId = Number.parseInt(newAdminOrgId, 10);
    if (!Number.isInteger(targetOrgId) || targetOrgId <= 0) {
      setActionError("Select a target organization first.");
      return;
    }
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrgAdmin({
        org_id: targetOrgId,
        username: newAdminUsername,
        display_name: newAdminDisplayName,
        initial_password: newAdminPassword || null,
      });
      setNewAdminUsername("");
      setNewAdminDisplayName("");
      setNewAdminPassword("");
      setReceipt({
        title: `Org Admin credentials for ${created.user.username}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`Created Org Admin ${created.user.username}.`);
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to create Org Admin");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveOrgAdmin = async (userId: number) => {
    setSubmitting(true);
    setActionError(null);
    try {
      await updateAdminOrgAdmin(userId, { display_name: editAdminDisplayName });
      setEditingAdminId(null);
      setStatusMessage("Updated Org Admin display name.");
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update Org Admin");
    } finally {
      setSubmitting(false);
    }
  };

  const handleResetOrgAdminPassword = async (admin: UserSummary) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetAdminOrgAdminPassword(admin.id);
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
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to reset password");
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleOrgAdminStatus = async (admin: UserSummary) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      if (admin.status === "active") {
        const res = await disableAdminOrgAdmin(admin.id);
        setStatusMessage(
          `Disabled ${admin.username} (${res.revoked_sessions} active session(s) revoked).`,
        );
      } else {
        await enableAdminOrgAdmin(admin.id);
        setStatusMessage(`Re-enabled ${admin.username}.`);
      }
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update status");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Platform Admin · Organizations</h1>
          <p className="page-subtitle">
            Provision organizations atomically with their initial Org Admin and manage institution
            administrators.
          </p>
        </div>
      </div>

      {shellError || actionError ? (
        <div className="alert alert-danger" role="alert">
          {actionError ?? shellError}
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

      <section className="card" data-testid="create-organization-card">
        <h2 className="section-heading">Create Organization &amp; Initial Org Admin</h2>
        <form className="form-stack" onSubmit={(e) => void handleCreateOrg(e)}>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="create-org-name">Organization Name</label>
              <input
                id="create-org-name"
                className="input"
                required
                maxLength={128}
                placeholder="e.g. Zhejiang OI Training Center"
                value={orgName}
                onChange={(e) => {
                  const next = e.target.value;
                  setOrgName(next);
                  if (!slugTouched) {
                    setOrgSlug(slugifyName(next));
                  }
                }}
              />
            </div>

            <div className="field">
              <label htmlFor="create-org-slug">Organization Slug</label>
              <input
                id="create-org-slug"
                className="input mono"
                required
                maxLength={64}
                placeholder="e.g. zhejiang-oi"
                value={orgSlug}
                onChange={(e) => {
                  setSlugTouched(true);
                  setOrgSlug(e.target.value);
                }}
              />
            </div>

            <div className="field">
              <label htmlFor="create-org-timezone">IANA Timezone</label>
              <input
                id="create-org-timezone"
                className="input"
                list="iana-timezone-presets"
                required
                value={orgTimezone}
                onChange={(e) => setOrgTimezone(e.target.value)}
              />
              <datalist id="iana-timezone-presets">
                {COMMON_TIMEZONES.map((tz) => (
                  <option key={tz} value={tz} />
                ))}
              </datalist>
            </div>
          </div>

          <div className="form-grid">
            <div className="field">
              <label htmlFor="create-org-admin-username">Initial Org Admin Username</label>
              <input
                id="create-org-admin-username"
                className="input mono"
                required
                maxLength={64}
                placeholder="e.g. zj_admin"
                value={initAdminUsername}
                onChange={(e) => setInitAdminUsername(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="create-org-admin-display-name">Initial Org Admin Display Name</label>
              <input
                id="create-org-admin-display-name"
                className="input"
                required
                maxLength={128}
                placeholder="e.g. Coach Chen"
                value={initAdminDisplayName}
                onChange={(e) => setInitAdminDisplayName(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="create-org-admin-password">
                Initial Password (optional, auto-generated if blank)
              </label>
              <input
                id="create-org-admin-password"
                type="password"
                className="input"
                maxLength={128}
                placeholder="Leave blank to generate strong password"
                value={initAdminPassword}
                onChange={(e) => setInitAdminPassword(e.target.value)}
              />
            </div>
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
              data-testid="create-organization-submit"
            >
              {submitting ? "Creating..." : "Create Organization"}
            </button>
          </div>
        </form>
      </section>

      <section className="card">
        <h2 className="section-heading">Organizations ({organizations.length})</h2>
        {loadingOrgs ? (
          <p className="muted-note">Loading organizations...</p>
        ) : organizations.length === 0 ? (
          <p className="muted-note">No organizations provisioned yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Name</th>
                  <th>Slug</th>
                  <th>Timezone</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {organizations.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  const isEditing = editingOrgId === org.id;
                  return (
                    <tr key={org.id} data-testid={`admin-org-row-${org.slug}`}>
                      <td className="mono">{org.id}</td>
                      <td>
                        {isEditing ? (
                          <input
                            aria-label="Edit organization name"
                            className="inline-input"
                            value={editOrgName}
                            onChange={(e) => setEditOrgName(e.target.value)}
                          />
                        ) : (
                          org.name
                        )}
                      </td>
                      <td className="mono">{org.slug}</td>
                      <td>
                        {isEditing ? (
                          <input
                            aria-label="Edit organization timezone"
                            className="inline-input"
                            list="iana-timezone-presets"
                            value={editOrgTimezone}
                            onChange={(e) => setEditOrgTimezone(e.target.value)}
                          />
                        ) : (
                          org.timezone
                        )}
                      </td>
                      <td>
                        <span
                          className={`badge ${org.status === "active" ? "badge-success" : "badge-warning"}`}
                        >
                          {org.status}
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
                                onClick={() => void handleSaveOrg(org.id)}
                              >
                                Save
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={submitting}
                                onClick={() => setEditingOrgId(null)}
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={submitting}
                              onClick={() => startEditOrg(org)}
                            >
                              Edit
                            </button>
                          )}
                          {isActive ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={contextBusy}
                              onClick={() => void exitOrg()}
                            >
                              Exit Context
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              disabled={contextBusy}
                              onClick={() => void enterOrg(org.id)}
                            >
                              Enter Context
                            </button>
                          )}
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

      <section className="card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ marginBottom: 0 }}>
            Org Admin Accounts
          </h2>
          <div className="row-actions">
            <label htmlFor="filter-org-admins" className="muted-note">
              Organization:
            </label>
            <select
              id="filter-org-admins"
              className="select"
              style={{ width: 240 }}
              value={filterOrgId}
              onChange={(e) => setFilterOrgId(e.target.value)}
            >
              <option value="">All Organizations</option>
              {organizations.map((org) => (
                <option key={org.id} value={String(org.id)}>
                  {org.name} ({org.slug})
                </option>
              ))}
            </select>
          </div>
        </div>

        {organizations.length > 0 ? (
          <form
            className="form-grid"
            style={{ marginBottom: 16 }}
            onSubmit={(e) => void handleCreateOrgAdmin(e)}
          >
            <div className="field">
              <label htmlFor="new-org-admin-org">Organization</label>
              <select
                id="new-org-admin-org"
                className="select"
                value={newAdminOrgId}
                onChange={(e) => setNewAdminOrgId(e.target.value)}
              >
                {organizations.map((org) => (
                  <option key={org.id} value={String(org.id)}>
                    {org.name} ({org.slug})
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="new-org-admin-username">Org Admin Username</label>
              <input
                id="new-org-admin-username"
                className="input mono"
                required
                placeholder="e.g. co_admin"
                value={newAdminUsername}
                onChange={(e) => setNewAdminUsername(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="new-org-admin-display-name">Display Name</label>
              <input
                id="new-org-admin-display-name"
                className="input"
                required
                placeholder="e.g. Co-Admin Wang"
                value={newAdminDisplayName}
                onChange={(e) => setNewAdminDisplayName(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="new-org-admin-password">Initial Password (optional)</label>
              <input
                id="new-org-admin-password"
                type="password"
                className="input"
                placeholder="Auto-generated if blank"
                value={newAdminPassword}
                onChange={(e) => setNewAdminPassword(e.target.value)}
              />
            </div>
            <div className="field" style={{ justifyContent: "flex-end" }}>
              <button type="submit" className="btn btn-primary" disabled={submitting}>
                Add Org Admin
              </button>
            </div>
          </form>
        ) : null}

        {loadingAdmins ? (
          <p className="muted-note">Loading Org Admin accounts...</p>
        ) : orgAdmins.length === 0 ? (
          <p className="muted-note">No Org Admin accounts found.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Username</th>
                  <th>Display Name</th>
                  <th>Organization</th>
                  <th>Status</th>
                  <th>Password</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {orgAdmins.map((admin) => {
                  const isEditing = editingAdminId === admin.id;
                  return (
                    <tr key={admin.id} data-testid={`org-admin-row-${admin.username}`}>
                      <td className="mono">{admin.username}</td>
                      <td>
                        {isEditing ? (
                          <input
                            aria-label="Edit Org Admin display name"
                            className="inline-input"
                            value={editAdminDisplayName}
                            onChange={(e) => setEditAdminDisplayName(e.target.value)}
                          />
                        ) : (
                          admin.display_name
                        )}
                      </td>
                      <td>{admin.org_name ?? `#${admin.org_id}`}</td>
                      <td>
                        <span
                          className={`badge ${admin.status === "active" ? "badge-success" : "badge-danger"}`}
                        >
                          {admin.status}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`badge ${admin.must_change_password ? "badge-warning" : ""}`}
                        >
                          {admin.must_change_password ? "Must change" : "Set"}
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
                                onClick={() => void handleSaveOrgAdmin(admin.id)}
                              >
                                Save
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={submitting}
                                onClick={() => setEditingAdminId(null)}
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
                                setEditingAdminId(admin.id);
                                setEditAdminDisplayName(admin.display_name);
                              }}
                            >
                              Edit
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={submitting}
                            onClick={() => void handleResetOrgAdminPassword(admin)}
                          >
                            Reset Password
                          </button>
                          <button
                            type="button"
                            className={`btn btn-sm ${admin.status === "active" ? "btn-danger" : ""}`}
                            disabled={submitting}
                            onClick={() => void handleToggleOrgAdminStatus(admin)}
                          >
                            {admin.status === "active" ? "Disable" : "Enable"}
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
    </div>
  );
}
