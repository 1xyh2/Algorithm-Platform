"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  createOrgExport,
  downloadOrgExportZip,
  fetchOrgAuditLogs,
  fetchOrgContext,
  fetchOrgDataIssueReports,
  fetchOrgEditProposals,
  fetchOrgExports,
  fetchOrgImportTokens,
  fetchOrgPromotionRequests,
  fetchOrgQuotas,
  isAbortError,
  triageOrgDataIssueReport,
  withdrawOrgEditProposal,
  withdrawOrgPromotionRequest,
} from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  DATA_ISSUE_REASON_LABELS,
  dataIssueStatusBadgeClass,
  EDIT_PROPOSAL_TYPE_LABELS,
  editProposalStatusBadgeClass,
  promotionStatusBadgeClass,
} from "@/lib/governance-domain";
import type {
  AuditLogItem,
  DataIssueReportItem,
  EditProposalItem,
  ImportApiTokenSummary,
  OrgContextResponse,
  OrgExportSummary,
  OrganizationQuotas,
  PromotionRequestItem,
} from "@/lib/types";

interface LoadedSettingsState {
  scopeKey: string;
  orgContext: OrgContextResponse;
  quotas: OrganizationQuotas;
  tokens: ImportApiTokenSummary[];
  exports: OrgExportSummary[];
  promotions: PromotionRequestItem[];
  proposals: EditProposalItem[];
  reports: DataIssueReportItem[];
}

interface LoadedAuditState {
  scopeKey: string;
  items: AuditLogItem[];
  total: number;
  page: number;
  pageSize: number;
}

const AUDIT_PAGE_SIZE = 20;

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

function usagePercent(used: number, limit: number | null): number {
  if (limit === null || limit <= 0) {
    return 0;
  }
  return Math.min(100, Math.round((used / limit) * 100));
}

function exportStatusBadgeClass(status: OrgExportSummary["status"]): string {
  if (status === "ready") {
    return "badge-success";
  }
  if (status === "failed") {
    return "badge-danger";
  }
  if (status === "expired") {
    return "";
  }
  return "badge-warning";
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

export function OrgSettingsView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `org:acting:${actingOrgId}`
      : "org:none"
    : `org:native:${user.org_id ?? "none"}`;

  const [loaded, setLoaded] = useState<LoadedSettingsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [auditState, setAuditState] = useState<LoadedAuditState | null>(null);
  const [loadingAudit, setLoadingAudit] = useState(true);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [auditActionInput, setAuditActionInput] = useState("");
  const [auditTargetTypeInput, setAuditTargetTypeInput] = useState("");
  const [appliedAction, setAppliedAction] = useState("");
  const [appliedTargetType, setAppliedTargetType] = useState("");
  const [auditPage, setAuditPage] = useState(1);

  const [creatingExport, setCreatingExport] = useState(false);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);
  const [governanceBusyKey, setGovernanceBusyKey] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const governanceEnabled = isFeatureEnabled("problemGovernance");

  const scopeEpochRef = useRef(0);
  const settingsReqRef = useRef(0);
  const auditReqRef = useRef(0);
  const settingsCtrlRef = useRef<AbortController | null>(null);
  const auditCtrlRef = useRef<AbortController | null>(null);
  const exportCreateCtrlRef = useRef<AbortController | null>(null);
  const exportDownloadCtrlRef = useRef<AbortController | null>(null);
  const governanceCtrlRef = useRef<AbortController | null>(null);

  const abortAll = useCallback(() => {
    settingsCtrlRef.current?.abort();
    settingsCtrlRef.current = null;
    auditCtrlRef.current?.abort();
    auditCtrlRef.current = null;
    exportCreateCtrlRef.current?.abort();
    exportCreateCtrlRef.current = null;
    exportDownloadCtrlRef.current?.abort();
    exportDownloadCtrlRef.current = null;
    governanceCtrlRef.current?.abort();
    governanceCtrlRef.current = null;
  }, []);

  const loadSettings = useCallback(
    async (options?: { preserveVisible?: boolean }) => {
      settingsCtrlRef.current?.abort();
      const requestId = ++settingsReqRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      settingsCtrlRef.current = controller;
      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        const [orgContext, quotas, tokensRes, exportsRes, promotionsRes, proposalsRes, reportsRes] =
          await Promise.all([
            fetchOrgContext(targetOrgId, controller.signal),
            fetchOrgQuotas(targetOrgId, controller.signal),
            fetchOrgImportTokens(targetOrgId, controller.signal),
            fetchOrgExports(targetOrgId, controller.signal),
            governanceEnabled
              ? fetchOrgPromotionRequests({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
            governanceEnabled
              ? fetchOrgEditProposals({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
            governanceEnabled
              ? fetchOrgDataIssueReports({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
          ]);
        if (
          controller.signal.aborted ||
          requestId !== settingsReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({
          scopeKey,
          orgContext,
          quotas,
          tokens: tokensRes.items,
          exports: exportsRes.items,
          promotions: promotionsRes.items,
          proposals: proposalsRes.items,
          reports: reportsRes.items,
        });
        setLoading(false);
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== settingsReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load organization settings");
        setLoading(false);
      }
    },
    [governanceEnabled, needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  const loadAuditLogs = useCallback(
    async (page: number, action: string, targetType: string) => {
      auditCtrlRef.current?.abort();
      const requestId = ++auditReqRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setAuditState(null);
        setAuditError(null);
        setLoadingAudit(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      auditCtrlRef.current = controller;
      setLoadingAudit(true);
      setAuditError(null);

      try {
        const res = await fetchOrgAuditLogs(
          {
            action: action || undefined,
            target_type: targetType || undefined,
            page,
            page_size: AUDIT_PAGE_SIZE,
          },
          targetOrgId,
          controller.signal,
        );
        if (
          controller.signal.aborted ||
          requestId !== auditReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setAuditState({
          scopeKey,
          items: res.items,
          total: res.total,
          page: res.page,
          pageSize: res.page_size,
        });
        setLoadingAudit(false);
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== auditReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setAuditError(err instanceof ApiClientError ? err.message : "Failed to load audit logs");
        setLoadingAudit(false);
      }
    },
    [governanceEnabled, needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAll();
    setLoaded(null);
    setAuditState(null);
    setCreatingExport(false);
    setDownloadingExportId(null);
    setGovernanceBusyKey(null);
    setActionError(null);
    setStatusMessage(null);
    setAuditActionInput("");
    setAuditTargetTypeInput("");
    setAppliedAction("");
    setAppliedTargetType("");
    setAuditPage(1);
    return () => {
      abortAll();
    };
  }, [abortAll, scopeKey]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    void loadAuditLogs(auditPage, appliedAction, appliedTargetType);
  }, [appliedAction, appliedTargetType, auditPage, loadAuditLogs]);

  const visibleSettings = loaded?.scopeKey === scopeKey ? loaded : null;
  const visibleAudit = auditState?.scopeKey === scopeKey ? auditState : null;

  const hasPendingExport = Boolean(
    visibleSettings?.exports.some((item) => item.status === "queued" || item.status === "running"),
  );

  useEffect(() => {
    if (!hasPendingExport) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadSettings({ preserveVisible: true });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [hasPendingExport, loadSettings]);

  const handleCreateExport = async () => {
    exportCreateCtrlRef.current?.abort();
    const controller = new AbortController();
    exportCreateCtrlRef.current = controller;
    setCreatingExport(true);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      const created = await createOrgExport(targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(
        `Queued organization export ${created.public_id.slice(0, 8)}. It will remain downloadable for 24 hours once ready.`,
      );
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to start export");
    } finally {
      if (exportCreateCtrlRef.current === controller) {
        exportCreateCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setCreatingExport(false);
        }
      }
    }
  };

  const handleDownloadExport = async (exp: OrgExportSummary) => {
    exportDownloadCtrlRef.current?.abort();
    const controller = new AbortController();
    exportDownloadCtrlRef.current = controller;
    setDownloadingExportId(exp.public_id);
    setActionError(null);
    const epoch = scopeEpochRef.current;
    try {
      const { blob, filename } = await downloadOrgExportZip(
        exp.public_id,
        targetOrgId,
        controller.signal,
      );
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      triggerBlobDownload(blob, filename);
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Failed to download export ZIP");
    } finally {
      if (exportDownloadCtrlRef.current === controller) {
        exportDownloadCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setDownloadingExportId(null);
        }
      }
    }
  };

  const handleAuditFilterSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setAuditPage(1);
    setAppliedAction(auditActionInput.trim());
    setAppliedTargetType(auditTargetTypeInput.trim());
  };

  const handleAuditFilterReset = () => {
    setAuditActionInput("");
    setAuditTargetTypeInput("");
    setAppliedAction("");
    setAppliedTargetType("");
    setAuditPage(1);
  };

  const handleWithdrawPromotion = async (req: PromotionRequestItem) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `promo:${req.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await withdrawOrgPromotionRequest(req.id, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`Withdrew promotion request #${req.id} for ${req.problem_code}.`);
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(
        err instanceof ApiClientError ? err.message : "Failed to withdraw promotion request",
      );
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  const handleWithdrawProposal = async (prop: EditProposalItem) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `prop:${prop.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await withdrawOrgEditProposal(prop.id, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`Withdrew edit proposal #${prop.id} for ${prop.problem_code}.`);
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(
        err instanceof ApiClientError ? err.message : "Failed to withdraw edit proposal",
      );
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  const handleOrgReportTriage = async (
    rep: DataIssueReportItem,
    action: "downgrade" | "resolve" | "dismiss",
  ) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `rep:${rep.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await triageOrgDataIssueReport(rep.id, action, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(
        action === "downgrade"
          ? `Downgraded ${rep.problem_code} to draft from report #${rep.id}.`
          : `Marked report #${rep.id} as ${action === "resolve" ? "resolved" : "dismissed"}.`,
      );
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(
        err instanceof ApiClientError ? err.message : "Failed to triage data issue report",
      );
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Organization Settings" />;
  }

  const quotas = visibleSettings?.quotas ?? null;
  const org = visibleSettings?.orgContext.organization ?? null;
  const totalAuditPages = visibleAudit
    ? Math.max(1, Math.ceil(visibleAudit.total / visibleAudit.pageSize))
    : 1;

  return (
    <div className="section-stack" data-testid="org-settings-view">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Organization Settings</h1>
          <p className="page-subtitle">
            {org
              ? `${org.name} (${org.slug}) · Status: ${org.status}`
              : "Review resource quotas, Import API tokens, 24-hour ZIP exports, and append-only audit logs."}
          </p>
        </div>
        {org ? (
          <span
            className={`badge ${
              org.status === "active"
                ? "badge-success"
                : org.status === "suspended"
                  ? "badge-warning"
                  : "badge-danger"
            }`}
            data-testid="org-settings-status-badge"
          >
            {org.status}
          </span>
        ) : null}
      </div>

      {error || actionError ? (
        <div className="alert alert-danger" role="alert">
          {actionError ?? error}
        </div>
      ) : null}

      {statusMessage ? (
        <div className="alert alert-success" role="status">
          {statusMessage}
        </div>
      ) : null}

      <section className="card" data-testid="org-quotas-section">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ marginBottom: 0 }}>
            Resource Quotas &amp; Live Usage
          </h2>
          <button
            type="button"
            className="btn btn-sm"
            disabled={loading}
            onClick={() => void loadSettings({ preserveVisible: true })}
          >
            Refresh
          </button>
        </div>
        {loading || !quotas ? (
          <p className="muted-note">Loading organization quotas...</p>
        ) : (
          <div className="card-grid" style={{ marginBottom: 0 }}>
            {[
              {
                key: "students",
                label: "Students",
                used: quotas.students_count,
                limit: quotas.max_students,
                display: `${quotas.students_count} / ${quotas.max_students ?? "Unlimited"}`,
              },
              {
                key: "teachers",
                label: "Teachers",
                used: quotas.teachers_count,
                limit: quotas.max_teachers,
                display: `${quotas.teachers_count} / ${quotas.max_teachers ?? "Unlimited"}`,
              },
              {
                key: "classes",
                label: "Classes",
                used: quotas.classes_count,
                limit: quotas.max_classes,
                display: `${quotas.classes_count} / ${quotas.max_classes ?? "Unlimited"}`,
              },
              {
                key: "storage",
                label: "Storage",
                used: quotas.storage_used_bytes,
                limit: quotas.max_storage_bytes,
                display: `${formatBytes(quotas.storage_used_bytes)} / ${formatBytes(quotas.max_storage_bytes)}`,
              },
              {
                key: "judge",
                label: "Judge Concurrency",
                used: quotas.active_judge_inflight,
                limit: quotas.max_concurrent_submissions,
                display: `${quotas.active_judge_inflight} / ${quotas.max_concurrent_submissions ?? "Unlimited"}`,
              },
              {
                key: "low",
                label: "Test-Gen Concurrency",
                used: quotas.active_low_inflight,
                limit: quotas.max_low_inflight,
                display: `${quotas.active_low_inflight} / ${quotas.max_low_inflight ?? "Unlimited"}`,
              },
            ].map((item) => {
              const pct = usagePercent(item.used, item.limit);
              const fillClass =
                pct >= 95 ? "quota-bar-fill danger" : pct >= 80 ? "quota-bar-fill warning" : "quota-bar-fill";
              return (
                <div
                  key={item.key}
                  className="quota-metric-card"
                  data-testid={`org-quota-${item.key}`}
                >
                  <div className="stat-label">{item.label}</div>
                  <div className="quota-metric-value mono">{item.display}</div>
                  <div className="quota-bar-track" aria-hidden="true">
                    <div className={fillClass} style={{ width: `${pct}%` }} />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className="card" data-testid="org-exports-section">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ marginBottom: 4 }}>
              24-Hour Organization Data Exports (ZIP)
            </h2>
            <p className="muted-note" style={{ margin: 0 }}>
              Exports include organization metadata, classes, safe user profiles (no password hashes),
              Problem Importer v1 bundles, attendance, and submission history. Downloads expire after 24 hours.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={creatingExport || loading || org?.status !== "active"}
            data-testid="org-export-create-btn"
            onClick={() => void handleCreateExport()}
          >
            {creatingExport ? "Queueing..." : "Generate ZIP Export"}
          </button>
        </div>

        {loading || !visibleSettings ? (
          <p className="muted-note">Loading exports...</p>
        ) : visibleSettings.exports.length === 0 ? (
          <p className="muted-note">No exports generated yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table" data-testid="org-exports-table">
              <thead>
                <tr>
                  <th>Export ID</th>
                  <th>Status</th>
                  <th>Size</th>
                  <th>SHA-256</th>
                  <th>Created</th>
                  <th>Expires</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {visibleSettings.exports.map((exp) => (
                  <tr key={exp.public_id} data-testid={`org-export-row-${exp.public_id}`}>
                    <td className="mono">{exp.public_id.slice(0, 8)}</td>
                    <td>
                      <span
                        className={`badge ${exportStatusBadgeClass(exp.status)}`}
                        data-testid={`org-export-status-${exp.public_id}`}
                      >
                        {exp.status}
                      </span>
                    </td>
                    <td className="mono">{exp.size_bytes !== null ? formatBytes(exp.size_bytes) : "—"}</td>
                    <td className="mono" title={exp.sha256 ?? undefined}>
                      {exp.sha256 ? `${exp.sha256.slice(0, 12)}…` : "—"}
                    </td>
                    <td>{formatDateTime(exp.created_at)}</td>
                    <td>{formatDateTime(exp.expires_at)}</td>
                    <td>
                      {exp.status === "ready" ? (
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          disabled={downloadingExportId === exp.public_id}
                          data-testid={`org-export-download-${exp.public_id}`}
                          onClick={() => void handleDownloadExport(exp)}
                        >
                          {downloadingExportId === exp.public_id ? "Downloading..." : "Download ZIP"}
                        </button>
                      ) : exp.status === "failed" ? (
                        <span className="muted-note">{exp.error_message ?? "Export failed"}</span>
                      ) : (
                        <span className="muted-note">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card" data-testid="org-settings-tokens-section">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ marginBottom: 0 }}>
            Import API Tokens ({visibleSettings?.tokens.length ?? 0})
          </h2>
          <Link href="/org/import-tokens" className="btn btn-sm">
            Manage Import Tokens
          </Link>
        </div>
        {loading || !visibleSettings ? (
          <p className="muted-note">Loading import tokens...</p>
        ) : visibleSettings.tokens.length === 0 ? (
          <p className="muted-note">No Import API tokens issued for this organization yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Prefix</th>
                  <th>Default Visibility</th>
                  <th>Status</th>
                  <th>Last Used</th>
                </tr>
              </thead>
              <tbody>
                {visibleSettings.tokens.slice(0, 5).map((tok) => (
                  <tr key={tok.id}>
                    <td>{tok.name}</td>
                    <td className="mono">{tok.token_prefix}…</td>
                    <td className="mono">{tok.default_visibility}</td>
                    <td>
                      <span
                        className={`badge ${tok.status === "active" ? "badge-success" : "badge-danger"}`}
                      >
                        {tok.status}
                      </span>
                    </td>
                    <td>{formatDateTime(tok.last_used_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {governanceEnabled ? (
        <>
          <section className="card" data-testid="org-promotions-section">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ marginBottom: 0 }}>
                Promotion Requests ({visibleSettings?.promotions.length ?? 0})
              </h2>
              <Link href="/teach/problems" className="btn btn-sm">
                Submit from Teaching Problems
              </Link>
            </div>
            {loading || !visibleSettings ? (
              <p className="muted-note">Loading promotion requests...</p>
            ) : visibleSettings.promotions.length === 0 ? (
              <p className="muted-note">No promotion requests submitted by this organization yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" data-testid="org-promotions-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Problem</th>
                      <th>Requester</th>
                      <th>Status</th>
                      <th>Note</th>
                      <th>Created</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.promotions.map((req) => (
                      <tr key={req.id} data-testid={`org-promotion-row-${req.id}`}>
                        <td className="mono">#{req.id}</td>
                        <td>
                          <Link href={`/problems/${req.problem_code}`} className="text-link">
                            <span className="mono">{req.problem_code}</span> · {req.problem_title}
                          </Link>
                        </td>
                        <td className="mono">{req.requested_by_username ?? `#${req.requested_by}`}</td>
                        <td>
                          <span className={`badge ${promotionStatusBadgeClass(req.status)}`}>
                            {req.status}
                          </span>
                        </td>
                        <td>{req.review_note ?? req.request_note ?? "—"}</td>
                        <td>{formatDateTime(req.created_at)}</td>
                        <td>
                          {req.status === "pending" ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={governanceBusyKey === `promo:${req.id}`}
                              data-testid={`org-withdraw-promotion-${req.id}`}
                              onClick={() => void handleWithdrawPromotion(req)}
                            >
                              Withdraw
                            </button>
                          ) : (
                            <span className="muted-note">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card" data-testid="org-proposals-section">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ marginBottom: 0 }}>
                Platform Public Edit Proposals ({visibleSettings?.proposals.length ?? 0})
              </h2>
            </div>
            {loading || !visibleSettings ? (
              <p className="muted-note">Loading edit proposals...</p>
            ) : visibleSettings.proposals.length === 0 ? (
              <p className="muted-note">No edit proposals submitted for promoted problems yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" data-testid="org-proposals-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Problem</th>
                      <th>Type</th>
                      <th>Summary</th>
                      <th>Status</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.proposals.map((prop) => (
                      <tr key={prop.id} data-testid={`org-proposal-row-${prop.id}`}>
                        <td className="mono">#{prop.id}</td>
                        <td className="mono">{prop.problem_code}</td>
                        <td>
                          <span className="badge badge-accent">
                            {EDIT_PROPOSAL_TYPE_LABELS[prop.proposal_type]}
                          </span>
                        </td>
                        <td>{prop.summary}</td>
                        <td>
                          <span className={`badge ${editProposalStatusBadgeClass(prop.status)}`}>
                            {prop.status}
                          </span>
                        </td>
                        <td>
                          {prop.status === "pending" ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={governanceBusyKey === `prop:${prop.id}`}
                              data-testid={`org-withdraw-proposal-${prop.id}`}
                              onClick={() => void handleWithdrawProposal(prop)}
                            >
                              Withdraw
                            </button>
                          ) : (
                            <span className="muted-note">{prop.review_note ?? "—"}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card" data-testid="org-data-reports-section">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ marginBottom: 0 }}>
                Organization Data Issue Reports ({visibleSettings?.reports.length ?? 0})
              </h2>
            </div>
            {loading || !visibleSettings ? (
              <p className="muted-note">Loading data issue reports...</p>
            ) : visibleSettings.reports.length === 0 ? (
              <p className="muted-note">No test data issue reports for organization problems.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" data-testid="org-data-reports-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Problem</th>
                      <th>Submission</th>
                      <th>Reason</th>
                      <th>Description</th>
                      <th>Status</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.reports.map((rep) => (
                      <tr key={rep.id} data-testid={`org-report-row-${rep.id}`}>
                        <td className="mono">#{rep.id}</td>
                        <td>
                          <span className="mono">{rep.problem_code}</span> ({rep.problem_status})
                        </td>
                        <td className="mono">#{rep.submission_id}</td>
                        <td>
                          <span className="badge badge-warning">
                            {DATA_ISSUE_REASON_LABELS[rep.reason_category]}
                          </span>
                        </td>
                        <td>{rep.description}</td>
                        <td>
                          <span className={`badge ${dataIssueStatusBadgeClass(rep.status)}`}>
                            {rep.status}
                          </span>
                        </td>
                        <td>
                          {rep.status === "open" ? (
                            <div className="row-actions">
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={governanceBusyKey === `rep:${rep.id}`}
                                data-testid={`org-downgrade-report-${rep.id}`}
                                onClick={() => void handleOrgReportTriage(rep, "downgrade")}
                              >
                                Downgrade
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                disabled={governanceBusyKey === `rep:${rep.id}`}
                                data-testid={`org-resolve-report-${rep.id}`}
                                onClick={() => void handleOrgReportTriage(rep, "resolve")}
                              >
                                Resolve
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={governanceBusyKey === `rep:${rep.id}`}
                                data-testid={`org-dismiss-report-${rep.id}`}
                                onClick={() => void handleOrgReportTriage(rep, "dismiss")}
                              >
                                Dismiss
                              </button>
                            </div>
                          ) : (
                            <span className="muted-note">{rep.resolution_note ?? "—"}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}

      <section className="card" data-testid="org-audit-logs-section">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ marginBottom: 4 }}>
              Organization Audit Log (Read-Only)
            </h2>
            <p className="muted-note" style={{ margin: 0 }}>
              Append-only record of every privileged action in this organization, including Platform
              Super Admin cross-organization operations.
            </p>
          </div>
        </div>

        <form
          className="form-grid"
          style={{ marginBottom: 14 }}
          onSubmit={handleAuditFilterSubmit}
        >
          <div className="field">
            <label htmlFor="org-audit-action-filter">Action</label>
            <input
              id="org-audit-action-filter"
              className="input mono"
              placeholder="e.g. org.quotas_updated"
              value={auditActionInput}
              onChange={(e) => setAuditActionInput(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="org-audit-target-type-filter">Target Type</label>
            <input
              id="org-audit-target-type-filter"
              className="input mono"
              placeholder="e.g. organization, user, problem"
              value={auditTargetTypeInput}
              onChange={(e) => setAuditTargetTypeInput(e.target.value)}
            />
          </div>
          <div className="field" style={{ justifyContent: "flex-end" }}>
            <div className="row-actions">
              <button type="submit" className="btn btn-primary btn-sm">
                Filter
              </button>
              <button type="button" className="btn btn-sm" onClick={handleAuditFilterReset}>
                Reset
              </button>
            </div>
          </div>
        </form>

        {auditError ? (
          <div className="alert alert-danger" role="alert">
            {auditError}
          </div>
        ) : null}

        {loadingAudit || !visibleAudit ? (
          <p className="muted-note">Loading audit logs...</p>
        ) : visibleAudit.items.length === 0 ? (
          <p className="muted-note">No audit events match the current filter.</p>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table" data-testid="org-audit-logs-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Target</th>
                    <th>Summary</th>
                    <th>IP</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleAudit.items.map((row) => (
                    <tr key={row.id} data-testid={`org-audit-row-${row.id}`}>
                      <td>{formatDateTime(row.created_at)}</td>
                      <td>
                        <div className="row-actions">
                          <span className="mono">{row.actor_username ?? `#${row.actor_user_id}`}</span>
                          <span
                            className={`badge ${row.actor_role === "super_admin" ? "badge-warning" : ""}`}
                          >
                            {row.actor_role}
                          </span>
                        </div>
                      </td>
                      <td className="mono">{row.action}</td>
                      <td className="mono">
                        {row.target_type ? `${row.target_type}${row.target_id ? `:${row.target_id}` : ""}` : "—"}
                      </td>
                      <td className="mono" style={{ maxWidth: 280, wordBreak: "break-word" }}>
                        {JSON.stringify(row.summary_json)}
                      </td>
                      <td className="mono">{row.ip_address ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="card-header-row" style={{ marginTop: 12, marginBottom: 0 }}>
              <span className="muted-note">
                Showing page {visibleAudit.page} of {totalAuditPages} ({visibleAudit.total} events)
              </span>
              <div className="row-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={visibleAudit.page <= 1 || loadingAudit}
                  onClick={() => setAuditPage((p) => Math.max(1, p - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={visibleAudit.page >= totalAuditPages || loadingAudit}
                  onClick={() => setAuditPage((p) => p + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
