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
  createAdminOrgExport,
  createAdminOrganization,
  disableAdminOrgAdmin,
  downloadAdminOrgExportZip,
  enableAdminOrgAdmin,
  fetchAdminOrgAdmins,
  fetchAdminOrgExports,
  fetchAdminOrganizationQuotas,
  fetchAdminOrganizations,
  isAbortError,
  resetAdminOrgAdminPassword,
  updateAdminOrgAdmin,
  updateAdminOrganization,
  updateAdminOrganizationQuotas,
  updateAdminOrganizationStatus,
} from "@/lib/api-client";
import type {
  OrgExportSummary,
  OrgStatus,
  OrganizationQuotas,
  OrganizationSummary,
  UpdateOrganizationQuotasPayload,
  UserSummary,
} from "@/lib/types";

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

function formatDateTime(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  const normalized = raw.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) {
    return raw;
  }
  return parsed.toLocaleString();
}

function formatBytes(bytes: number | null): string {
  if (bytes === null) {
    return "Unlimited";
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(value >= 100 ? 0 : value >= 10 ? 1 : 2)} ${units[unitIndex]}`;
}

function parseOptionalNonNegInt(raw: string, label: string): { value: number | null; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { value: null, error: null };
  }
  if (!/^\d+$/.test(trimmed)) {
    return { value: null, error: `${label} must be a non-negative integer or blank for unlimited.` };
  }
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(parsed) || parsed < 0) {
    return { value: null, error: `${label} is out of range.` };
  }
  return { value: parsed, error: null };
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function AdminOrgsView() {
  const {
    actingOrg,
    busy: contextBusy,
    error: shellError,
    enterOrg,
    exitOrg,
    refreshOrganizations,
  } = useActingOrg();

  const [includeArchived, setIncludeArchived] = useState(false);
  const [orgRows, setOrgRows] = useState<OrganizationSummary[]>([]);
  const [loadingOrgsList, setLoadingOrgsList] = useState(true);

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

  const [quotaModalOrg, setQuotaModalOrg] = useState<OrganizationSummary | null>(null);
  const [quotaData, setQuotaData] = useState<OrganizationQuotas | null>(null);
  const [loadingQuotaModal, setLoadingQuotaModal] = useState(false);
  const [quotaMaxStudents, setQuotaMaxStudents] = useState("");
  const [quotaMaxTeachers, setQuotaMaxTeachers] = useState("");
  const [quotaMaxClasses, setQuotaMaxClasses] = useState("");
  const [quotaMaxStorageBytes, setQuotaMaxStorageBytes] = useState("");
  const [quotaMaxConcurrentSubmissions, setQuotaMaxConcurrentSubmissions] = useState("");
  const [quotaMaxLowInflight, setQuotaMaxLowInflight] = useState("");
  const [savingQuotas, setSavingQuotas] = useState(false);

  const [exportsModalOrg, setExportsModalOrg] = useState<OrganizationSummary | null>(null);
  const [exportsList, setExportsList] = useState<OrgExportSummary[]>([]);
  const [loadingExportsModal, setLoadingExportsModal] = useState(false);
  const [creatingExport, setCreatingExport] = useState(false);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);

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

  const orgsRequestIdRef = useRef(0);
  const adminsRequestIdRef = useRef(0);
  const exportsRequestIdRef = useRef(0);

  const loadOrganizations = useCallback(
    async (withArchived: boolean, signal?: AbortSignal) => {
      const reqId = ++orgsRequestIdRef.current;
      setLoadingOrgsList(true);
      try {
        const list = await fetchAdminOrganizations({ includeArchived: withArchived, signal });
        if (signal?.aborted || reqId !== orgsRequestIdRef.current) {
          return;
        }
        setOrgRows(list);
      } catch (err: unknown) {
        if (signal?.aborted || reqId !== orgsRequestIdRef.current || isAbortError(err)) {
          return;
        }
        setActionError(err instanceof ApiClientError ? err.message : "Failed to load organizations");
      } finally {
        if (!signal?.aborted && reqId === orgsRequestIdRef.current) {
          setLoadingOrgsList(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadOrganizations(includeArchived, controller.signal);
    return () => controller.abort();
  }, [includeArchived, loadOrganizations]);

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
    if (!newAdminOrgId && orgRows.length > 0) {
      setNewAdminOrgId(String(orgRows[0].id));
    }
  }, [orgRows, newAdminOrgId]);

  const loadAdminExports = useCallback(async (orgId: number, signal?: AbortSignal) => {
    const reqId = ++exportsRequestIdRef.current;
    try {
      const res = await fetchAdminOrgExports(orgId, signal);
      if (signal?.aborted || reqId !== exportsRequestIdRef.current) {
        return;
      }
      setExportsList(res.items);
    } catch (err: unknown) {
      if (signal?.aborted || reqId !== exportsRequestIdRef.current || isAbortError(err)) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to load exports");
    } finally {
      if (!signal?.aborted && reqId === exportsRequestIdRef.current) {
        setLoadingExportsModal(false);
      }
    }
  }, []);

  const hasPendingAdminExport = Boolean(
    exportsModalOrg &&
      exportsList.some((item) => item.status === "queued" || item.status === "running"),
  );

  useEffect(() => {
    if (!exportsModalOrg || !hasPendingAdminExport) {
      return;
    }
    const orgId = exportsModalOrg.id;
    const timer = window.setInterval(() => {
      void loadAdminExports(orgId);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [exportsModalOrg, hasPendingAdminExport, loadAdminExports]);

  const syncAfterOrgMutation = async () => {
    await Promise.all([loadOrganizations(includeArchived), refreshOrganizations()]);
    const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
    await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
  };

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
      await syncAfterOrgMutation();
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
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update organization");
    } finally {
      setSubmitting(false);
    }
  };

  const handleStatusTransition = async (org: OrganizationSummary, nextStatus: OrgStatus) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const res = await updateAdminOrganizationStatus(org.id, { status: nextStatus });
      setStatusMessage(
        `Transitioned ${org.name} (${res.previous_status} -> ${res.status}). Revoked ${res.revoked_sessions} session(s) and cancelled ${res.cancelled_testcase_gen_jobs} queued test-gen job(s).`,
      );
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(
        err instanceof ApiClientError ? err.message : "Failed to transition organization status",
      );
    } finally {
      setSubmitting(false);
    }
  };

  const openQuotaModal = async (org: OrganizationSummary) => {
    setQuotaModalOrg(org);
    setQuotaData(null);
    setLoadingQuotaModal(true);
    setActionError(null);
    try {
      const quotas = await fetchAdminOrganizationQuotas(org.id);
      setQuotaData(quotas);
      setQuotaMaxStudents(quotas.max_students === null ? "" : String(quotas.max_students));
      setQuotaMaxTeachers(quotas.max_teachers === null ? "" : String(quotas.max_teachers));
      setQuotaMaxClasses(quotas.max_classes === null ? "" : String(quotas.max_classes));
      setQuotaMaxStorageBytes(
        quotas.max_storage_bytes === null ? "" : String(quotas.max_storage_bytes),
      );
      setQuotaMaxConcurrentSubmissions(
        quotas.max_concurrent_submissions === null ? "" : String(quotas.max_concurrent_submissions),
      );
      setQuotaMaxLowInflight(
        quotas.max_low_inflight === null ? "" : String(quotas.max_low_inflight),
      );
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to load quotas");
      setQuotaModalOrg(null);
    } finally {
      setLoadingQuotaModal(false);
    }
  };

  const handleSaveQuotas = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!quotaModalOrg) {
      return;
    }
    const students = parseOptionalNonNegInt(quotaMaxStudents, "Max Students");
    const teachers = parseOptionalNonNegInt(quotaMaxTeachers, "Max Teachers");
    const classes = parseOptionalNonNegInt(quotaMaxClasses, "Max Classes");
    const storage = parseOptionalNonNegInt(quotaMaxStorageBytes, "Max Storage Bytes");
    const concurrent = parseOptionalNonNegInt(
      quotaMaxConcurrentSubmissions,
      "Max Concurrent Submissions",
    );
    const lowInflight = parseOptionalNonNegInt(quotaMaxLowInflight, "Max Low-Lane In-Flight");
    const firstErr =
      students.error ??
      teachers.error ??
      classes.error ??
      storage.error ??
      concurrent.error ??
      lowInflight.error;
    if (firstErr) {
      setActionError(firstErr);
      return;
    }

    const payload: UpdateOrganizationQuotasPayload = {
      max_students: students.value,
      max_teachers: teachers.value,
      max_classes: classes.value,
      max_storage_bytes: storage.value,
      max_concurrent_submissions: concurrent.value,
      max_low_inflight: lowInflight.value,
    };

    setSavingQuotas(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await updateAdminOrganizationQuotas(quotaModalOrg.id, payload);
      setQuotaData(updated);
      setStatusMessage(`Updated quotas for ${quotaModalOrg.name}.`);
      setQuotaModalOrg(null);
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to update quotas");
    } finally {
      setSavingQuotas(false);
    }
  };

  const openExportsModal = async (org: OrganizationSummary) => {
    setExportsModalOrg(org);
    setExportsList([]);
    setLoadingExportsModal(true);
    setActionError(null);
    await loadAdminExports(org.id);
  };

  const handleCreateAdminExport = async () => {
    if (!exportsModalOrg) {
      return;
    }
    setCreatingExport(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrgExport(exportsModalOrg.id);
      setStatusMessage(
        `Queued export ${created.public_id.slice(0, 8)} for ${exportsModalOrg.name} (${exportsModalOrg.status}).`,
      );
      await loadAdminExports(exportsModalOrg.id);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to queue org export");
    } finally {
      setCreatingExport(false);
    }
  };

  const handleDownloadAdminExport = async (orgId: number, exp: OrgExportSummary) => {
    setDownloadingExportId(exp.public_id);
    setActionError(null);
    try {
      const { blob, filename } = await downloadAdminOrgExportZip(orgId, exp.public_id);
      triggerBlobDownload(blob, filename);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Failed to download export ZIP");
    } finally {
      setDownloadingExportId(null);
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
            Provision organizations, manage lifecycle draining (active, suspended, archived), tune
            resource quotas, and trigger 24-hour ZIP exports.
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
        <div className="card-header-row">
          <h2 className="section-heading" style={{ marginBottom: 0 }}>
            Organizations ({orgRows.length})
          </h2>
          <label className="row-actions muted-note" style={{ cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={includeArchived}
              data-testid="admin-orgs-include-archived"
              onChange={(e) => setIncludeArchived(e.target.checked)}
            />
            <span>Include archived organizations</span>
          </label>
        </div>
        {loadingOrgsList ? (
          <p className="muted-note">Loading organizations...</p>
        ) : orgRows.length === 0 ? (
          <p className="muted-note">No organizations match the current filter.</p>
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
                {orgRows.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  const isEditing = editingOrgId === org.id;
                  const statusBadgeClass =
                    org.status === "active"
                      ? "badge-success"
                      : org.status === "suspended"
                        ? "badge-warning"
                        : "badge-danger";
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
                          className={`badge ${statusBadgeClass}`}
                          data-testid={`admin-org-status-${org.slug}`}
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
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={submitting}
                            data-testid={`org-quotas-btn-${org.slug}`}
                            onClick={() => void openQuotaModal(org)}
                          >
                            Quotas
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={submitting}
                            data-testid={`org-exports-btn-${org.slug}`}
                            onClick={() => void openExportsModal(org)}
                          >
                            Exports
                          </button>
                          {org.status !== "active" ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-active`}
                              onClick={() => void handleStatusTransition(org, "active")}
                            >
                              Activate
                            </button>
                          ) : null}
                          {org.status !== "suspended" ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-suspended`}
                              onClick={() => void handleStatusTransition(org, "suspended")}
                            >
                              Suspend
                            </button>
                          ) : null}
                          {org.status !== "archived" ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-archived`}
                              onClick={() => void handleStatusTransition(org, "archived")}
                            >
                              Archive
                            </button>
                          ) : null}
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
              {orgRows.map((org) => (
                <option key={org.id} value={String(org.id)}>
                  {org.name} ({org.slug})
                </option>
              ))}
            </select>
          </div>
        </div>

        {orgRows.length > 0 ? (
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
                {orgRows.map((org) => (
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

      {quotaModalOrg ? (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="admin-org-quotas-modal">
          <div className="modal-card">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ marginBottom: 0 }}>
                Quotas · {quotaModalOrg.name}
              </h2>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setQuotaModalOrg(null)}
              >
                Close
              </button>
            </div>
            <p className="muted-note" style={{ marginTop: 4 }}>
              Leave any field blank for unlimited. Storage is configured in exact bytes.
            </p>
            {loadingQuotaModal || !quotaData ? (
              <p className="muted-note">Loading quota details...</p>
            ) : (
              <form className="form-stack" onSubmit={(e) => void handleSaveQuotas(e)}>
                <div className="form-grid">
                  <div className="field">
                    <label htmlFor="quota-max-students">
                      Max Students (live: {quotaData.students_count})
                    </label>
                    <input
                      id="quota-max-students"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxStudents}
                      onChange={(e) => setQuotaMaxStudents(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="quota-max-teachers">
                      Max Teachers (live: {quotaData.teachers_count})
                    </label>
                    <input
                      id="quota-max-teachers"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxTeachers}
                      onChange={(e) => setQuotaMaxTeachers(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="quota-max-classes">
                      Max Classes (live: {quotaData.classes_count})
                    </label>
                    <input
                      id="quota-max-classes"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxClasses}
                      onChange={(e) => setQuotaMaxClasses(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="quota-max-storage">
                      Max Storage Bytes (used: {formatBytes(quotaData.storage_used_bytes)})
                    </label>
                    <input
                      id="quota-max-storage"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxStorageBytes}
                      onChange={(e) => setQuotaMaxStorageBytes(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="quota-max-concurrent">
                      Max Judge Concurrency (live: {quotaData.active_judge_inflight})
                    </label>
                    <input
                      id="quota-max-concurrent"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxConcurrentSubmissions}
                      onChange={(e) => setQuotaMaxConcurrentSubmissions(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="quota-max-low">
                      Max Low-Lane In-Flight (live: {quotaData.active_low_inflight})
                    </label>
                    <input
                      id="quota-max-low"
                      className="input mono"
                      inputMode="numeric"
                      placeholder="Unlimited"
                      value={quotaMaxLowInflight}
                      onChange={(e) => setQuotaMaxLowInflight(e.target.value)}
                    />
                  </div>
                </div>
                <div className="row-actions" style={{ justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={savingQuotas}
                    onClick={() => setQuotaModalOrg(null)}
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={savingQuotas}
                    data-testid="admin-org-quotas-save-btn"
                  >
                    {savingQuotas ? "Saving..." : "Save Quotas"}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      ) : null}

      {exportsModalOrg ? (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="admin-org-exports-modal">
          <div className="modal-card" style={{ maxWidth: 740 }}>
            <div className="card-header-row">
              <div>
                <h2 className="section-heading" style={{ marginBottom: 2 }}>
                  ZIP Exports · {exportsModalOrg.name} ({exportsModalOrg.status})
                </h2>
                <p className="muted-note" style={{ margin: 0 }}>
                  Platform Super Admin can generate and download 24-hour ZIP exports for active,
                  suspended, or archived organizations.
                </p>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setExportsModalOrg(null)}
              >
                Close
              </button>
            </div>
            <div className="row-actions" style={{ margin: "12px 0" }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={creatingExport}
                data-testid="admin-org-export-create-btn"
                onClick={() => void handleCreateAdminExport()}
              >
                {creatingExport ? "Queueing..." : "Generate ZIP Export"}
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={loadingExportsModal}
                onClick={() => void loadAdminExports(exportsModalOrg.id)}
              >
                Refresh
              </button>
            </div>
            {loadingExportsModal ? (
              <p className="muted-note">Loading exports...</p>
            ) : exportsList.length === 0 ? (
              <p className="muted-note">No exports created for this organization yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Status</th>
                      <th>Size</th>
                      <th>Created</th>
                      <th>Expires</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {exportsList.map((exp) => (
                      <tr key={exp.public_id} data-testid={`admin-org-export-row-${exp.public_id}`}>
                        <td className="mono">{exp.public_id.slice(0, 8)}</td>
                        <td>
                          <span
                            className={`badge ${
                              exp.status === "ready"
                                ? "badge-success"
                                : exp.status === "failed"
                                  ? "badge-danger"
                                  : exp.status === "expired"
                                    ? ""
                                    : "badge-warning"
                            }`}
                          >
                            {exp.status}
                          </span>
                        </td>
                        <td className="mono">
                          {exp.size_bytes !== null ? formatBytes(exp.size_bytes) : "—"}
                        </td>
                        <td>{formatDateTime(exp.created_at)}</td>
                        <td>{formatDateTime(exp.expires_at)}</td>
                        <td>
                          {exp.status === "ready" ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              disabled={downloadingExportId === exp.public_id}
                              data-testid={`admin-org-export-download-${exp.public_id}`}
                              onClick={() => void handleDownloadAdminExport(exportsModalOrg.id, exp)}
                            >
                              {downloadingExportId === exp.public_id ? "Downloading..." : "Download"}
                            </button>
                          ) : (
                            <span className="muted-note">{exp.error_message ?? "—"}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}
