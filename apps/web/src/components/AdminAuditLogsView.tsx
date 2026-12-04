"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import {
  ApiClientError,
  buildAdminAuditLogsCsvUrl,
  fetchAdminAuditLogs,
  fetchAdminOrganizations,
  isAbortError,
  type AuditLogQueryParams,
} from "@/lib/api-client";
import type { AuditLogItem, OrganizationSummary } from "@/lib/types";

const PAGE_SIZE = 25;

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

function toIsoOrUndefined(localValue: string): string | undefined {
  if (!localValue.trim()) {
    return undefined;
  }
  const parsed = new Date(localValue);
  if (Number.isNaN(parsed.getTime())) {
    return localValue.trim();
  }
  return parsed.toISOString();
}

export function AdminAuditLogsView() {
  const [orgs, setOrgs] = useState<OrganizationSummary[]>([]);
  const [items, setItems] = useState<AuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [actingOrgIdInput, setActingOrgIdInput] = useState("");
  const [actorUserIdInput, setActorUserIdInput] = useState("");
  const [actionInput, setActionInput] = useState("");
  const [targetTypeInput, setTargetTypeInput] = useState("");
  const [targetIdInput, setTargetIdInput] = useState("");
  const [fromInput, setFromInput] = useState("");
  const [toInput, setToInput] = useState("");

  const [appliedFilters, setAppliedFilters] = useState<AuditLogQueryParams>({});

  const reqIdRef = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    void fetchAdminOrganizations({ includeArchived: true, signal: controller.signal })
      .then((list) => {
        if (!controller.signal.aborted) {
          setOrgs(list);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setOrgs([]);
        }
      });
    return () => controller.abort();
  }, []);

  const loadLogs = useCallback(
    async (nextPage: number, filters: AuditLogQueryParams, signal?: AbortSignal) => {
      const requestId = ++reqIdRef.current;
      setLoading(true);
      setError(null);
      try {
        const res = await fetchAdminAuditLogs(
          {
            ...filters,
            page: nextPage,
            page_size: PAGE_SIZE,
          },
          signal,
        );
        if (signal?.aborted || requestId !== reqIdRef.current) {
          return;
        }
        setItems(res.items);
        setTotal(res.total);
        setLoading(false);
      } catch (err: unknown) {
        if (signal?.aborted || requestId !== reqIdRef.current || isAbortError(err)) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load audit logs");
        setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadLogs(page, appliedFilters, controller.signal);
    return () => controller.abort();
  }, [appliedFilters, loadLogs, page]);

  const handleApplyFilters = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsedOrg = actingOrgIdInput ? Number.parseInt(actingOrgIdInput, 10) : undefined;
    const parsedActor = actorUserIdInput.trim()
      ? Number.parseInt(actorUserIdInput.trim(), 10)
      : undefined;
    setPage(1);
    setAppliedFilters({
      acting_org_id: parsedOrg && Number.isInteger(parsedOrg) ? parsedOrg : undefined,
      actor_user_id: parsedActor && Number.isInteger(parsedActor) ? parsedActor : undefined,
      action: actionInput.trim() || undefined,
      target_type: targetTypeInput.trim() || undefined,
      target_id: targetIdInput.trim() || undefined,
      from: toIsoOrUndefined(fromInput),
      to: toIsoOrUndefined(toInput),
    });
  };

  const handleResetFilters = () => {
    setActingOrgIdInput("");
    setActorUserIdInput("");
    setActionInput("");
    setTargetTypeInput("");
    setTargetIdInput("");
    setFromInput("");
    setToInput("");
    setPage(1);
    setAppliedFilters({});
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const csvExportUrl = buildAdminAuditLogsCsvUrl(appliedFilters);

  return (
    <div className="section-stack" data-testid="admin-audit-logs-view">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Platform Admin · Audit Logs</h1>
          <p className="page-subtitle">
            Global append-only audit trail across all organizations and platform administration actions.
          </p>
        </div>
        <a
          href={csvExportUrl}
          className="btn btn-primary"
          data-testid="admin-audit-export-csv"
        >
          Export CSV
        </a>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      <section className="card">
        <h2 className="section-heading">Filters</h2>
        <form className="form-stack" onSubmit={handleApplyFilters}>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="admin-audit-org">Organization</label>
              <select
                id="admin-audit-org"
                className="select"
                value={actingOrgIdInput}
                onChange={(e) => setActingOrgIdInput(e.target.value)}
              >
                <option value="">All Organizations &amp; Platform</option>
                {orgs.map((org) => (
                  <option key={org.id} value={String(org.id)}>
                    {org.name} ({org.slug}) [{org.status}]
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="admin-audit-actor-id">Actor User ID</label>
              <input
                id="admin-audit-actor-id"
                className="input mono"
                inputMode="numeric"
                placeholder="e.g. 1"
                value={actorUserIdInput}
                onChange={(e) => setActorUserIdInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="admin-audit-action">Action</label>
              <input
                id="admin-audit-action"
                className="input mono"
                placeholder="e.g. org.status_changed"
                value={actionInput}
                onChange={(e) => setActionInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="admin-audit-target-type">Target Type</label>
              <input
                id="admin-audit-target-type"
                className="input mono"
                placeholder="e.g. organization"
                value={targetTypeInput}
                onChange={(e) => setTargetTypeInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="admin-audit-target-id">Target ID</label>
              <input
                id="admin-audit-target-id"
                className="input mono"
                placeholder="e.g. 1"
                value={targetIdInput}
                onChange={(e) => setTargetIdInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="admin-audit-from">From (UTC / Local)</label>
              <input
                id="admin-audit-from"
                type="datetime-local"
                className="input"
                value={fromInput}
                onChange={(e) => setFromInput(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="admin-audit-to">To (UTC / Local)</label>
              <input
                id="admin-audit-to"
                type="datetime-local"
                className="input"
                value={toInput}
                onChange={(e) => setToInput(e.target.value)}
              />
            </div>
          </div>
          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              data-testid="admin-audit-filter-submit"
            >
              Apply Filters
            </button>
            <button type="button" className="btn" onClick={handleResetFilters}>
              Reset
            </button>
          </div>
        </form>
      </section>

      <section className="card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ marginBottom: 0 }}>
            Audit Events ({total})
          </h2>
          <span className="muted-note">Read-only append-only ledger</span>
        </div>

        {loading ? (
          <p className="muted-note">Loading audit events...</p>
        ) : items.length === 0 ? (
          <p className="muted-note">No audit events match the current filter.</p>
        ) : (
          <>
            <div className="table-wrap">
              <table className="data-table" data-testid="admin-audit-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Org</th>
                    <th>Action</th>
                    <th>Target</th>
                    <th>Summary</th>
                    <th>IP</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((row) => (
                    <tr key={row.id} data-testid={`admin-audit-row-${row.id}`}>
                      <td className="mono">{row.id}</td>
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
                      <td className="mono">
                        {row.acting_org_id !== null
                          ? row.acting_org_name
                            ? `${row.acting_org_name} (#${row.acting_org_id})`
                            : `#${row.acting_org_id}`
                          : "platform"}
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
                Page {page} of {totalPages}
              </span>
              <div className="row-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page <= 1 || loading}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={page >= totalPages || loading}
                  onClick={() => setPage((p) => p + 1)}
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
