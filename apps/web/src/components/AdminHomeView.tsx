"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchAdminHome } from "@/lib/attendance-api";
import type { AdminHomeResponse } from "@/lib/attendance-types";
import "./attendance-home.css";

export function AdminHomeView() {
  const {
    actingOrg,
    actingOrgId,
    organizations,
    loadingOrgs,
    switchingOrg,
    busy,
    error,
    enterOrg,
    exitOrg,
  } = useActingOrg();
  const [adminHome, setAdminHome] = useState<AdminHomeResponse | null>(null);
  const [homeError, setHomeError] = useState<string | null>(null);
  const requestIdRef = useRef(0);

  useEffect(() => {
    const requestId = ++requestIdRef.current;
    if (loadingOrgs || switchingOrg) {
      return;
    }
    const controller = new AbortController();
    setHomeError(null);

    fetchAdminHome(actingOrgId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current) {
          return;
        }
        setAdminHome(res);
        setHomeError(null);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current || isAbortError(err)) {
          return;
        }
        setHomeError(
          err instanceof ApiClientError ? err.message : "Failed to load platform overview",
        );
      });

    return () => controller.abort();
  }, [actingOrgId, loadingOrgs, switchingOrg]);

  const judge = adminHome?.judge_engine ?? null;

  return (
    <div className="section-stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Platform Admin · Overview</h1>
          <p className="page-subtitle">
            Active organizations, global problem bank totals, Judge Engine readiness, and acting
            context controls.
          </p>
        </div>
        <div className="row-actions">
          <Link href="/admin/orgs" className="btn btn-primary btn-sm">
            Manage Organizations
          </Link>
          <Link href="/admin/problems" className="btn btn-sm">
            Public Problems
          </Link>
        </div>
      </div>

      {error || homeError ? (
        <div className="alert alert-danger" role="alert">
          {error ?? homeError}
        </div>
      ) : null}

      <div className="card-grid" style={{ marginBottom: 0 }}>
        <section className="card" data-testid="admin-orgs-stat">
          <div className="stat-label">Active Organizations</div>
          <div className="stat-value">
            {adminHome ? adminHome.active_organization_count : organizations.length}
          </div>
          <div className="stat-meta">
            {adminHome ? `${adminHome.total_organization_count} total tenants` : "Loading totals..."}
          </div>
        </section>

        <section className="card" data-testid="admin-problems-stat">
          <div className="stat-label">Global Problems</div>
          <div className="stat-value">
            {adminHome ? adminHome.platform_public_problem_count : "—"}
          </div>
          <div className="stat-meta">
            {adminHome
              ? `${adminHome.published_platform_public_problem_count} published public · ${adminHome.total_problem_count} total`
              : "Platform Public & total problems"}
          </div>
        </section>

        <section className="card">
          <div className="stat-label">Total Accounts</div>
          <div className="stat-value">{adminHome ? adminHome.user_count : "—"}</div>
          <div className="stat-meta">Globally unique usernames across all roles</div>
        </section>

        <section className="card">
          <div className="stat-label">Acting Organization</div>
          <div className="stat-value" style={{ fontSize: 20 }}>
            {actingOrg ? actingOrg.name : "None"}
          </div>
          <div className="stat-meta">
            {actingOrg
              ? `Tab-scoped header X-Acting-Org-Id: ${actingOrg.id}`
              : "Enter an organization below to manage /org or /teach"}
          </div>
        </section>
      </div>

      <section className="card" data-testid="admin-judge-engine-card">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              Judge Engine Live Probe
            </h2>
            <p className="muted-note">
              Direct internal status from <span className="mono">/readyz</span> and{" "}
              <span className="mono">/v1/languages</span>.
            </p>
          </div>
          {judge ? (
            <span
              className={`badge ${
                judge.ready
                  ? "badge-success"
                  : judge.status === "not_ready"
                    ? "badge-warning"
                    : "badge-danger"
              }`}
              data-testid="admin-judge-engine-status"
            >
              {judge.ready ? "Ready" : judge.status}
              {judge.latency_ms !== null ? ` · ${judge.latency_ms} ms` : ""}
            </span>
          ) : (
            <span className="badge">Probing...</span>
          )}
        </div>

        {judge ? (
          <div className="section-stack" style={{ gap: 12 }}>
            {judge.error ? (
              <div className="alert alert-warning" role="status">
                {judge.error}
              </div>
            ) : null}

            {Object.keys(judge.dependencies).length > 0 ? (
              <div className="pill-list">
                {Object.entries(judge.dependencies).map(([dep, st]) => (
                  <span
                    key={dep}
                    className={`badge ${st === "ok" ? "badge-success" : "badge-danger"}`}
                  >
                    {dep}: {st}
                  </span>
                ))}
              </div>
            ) : null}

            <div>
              <div className="stat-label" style={{ marginBottom: 6 }}>
                Available Languages ({judge.languages.length})
              </div>
              {judge.languages.length === 0 ? (
                <p className="muted-note">No language descriptors returned by Judge Engine.</p>
              ) : (
                <div className="pill-list" data-testid="admin-judge-languages">
                  {judge.languages.map((lang) => (
                    <span key={lang.id} className="badge badge-accent mono">
                      {lang.id} ({lang.name})
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <p className="muted-note">Checking Judge Engine readiness...</p>
        )}
      </section>

      <section className="card">
        <h2 className="section-heading">Organizations</h2>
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
                  <th>Context</th>
                </tr>
              </thead>
              <tbody>
                {organizations.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  return (
                    <tr key={org.id} data-testid={`admin-org-row-${org.slug}`}>
                      <td className="mono">{org.id}</td>
                      <td>{org.name}</td>
                      <td className="mono">{org.slug}</td>
                      <td>{org.timezone}</td>
                      <td>
                        <span
                          className={`badge ${
                            org.status === "active" ? "badge-success" : "badge-warning"
                          }`}
                        >
                          {org.status}
                        </span>
                      </td>
                      <td>
                        {isActive ? (
                          <div className="row-actions">
                            <span className="badge badge-accent">Active Context</span>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={busy}
                              onClick={() => void exitOrg()}
                            >
                              Exit
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={busy}
                            onClick={() => void enterOrg(org.id)}
                          >
                            Enter Context
                          </button>
                        )}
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
