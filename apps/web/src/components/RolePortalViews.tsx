"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  ApiClientError,
  fetchAdminContext,
  fetchOrgContext,
  fetchOrgMembers,
  fetchTeachContext,
} from "@/lib/api-client";
import {
  ROLE_LABELS,
  hasRoleAtLeast,
  type AdminContextResponse,
  type OrgContextResponse,
  type TeachContextResponse,
  type UserSummary,
} from "@/lib/types";

function ActingOrgRequiredCard({ scopeLabel }: { scopeLabel: string }) {
  const { organizations, loadingOrgs, busy, error, enterOrg } = useActingOrg();
  const [selectedOrgId, setSelectedOrgId] = useState<string>("");

  useEffect(() => {
    if (!selectedOrgId && organizations.length > 0) {
      setSelectedOrgId(String(organizations[0].id));
    }
  }, [organizations, selectedOrgId]);

  return (
    <section className="card" data-testid="acting-org-required-card">
      <h2 style={{ margin: "0 0 8px", fontSize: 17 }}>Organization context required</h2>
      <p style={{ margin: "0 0 16px", color: "var(--text-secondary)" }}>
        Super Admin accounts have <span className="mono">org_id = NULL</span>. Select a target
        organization to send <span className="mono">X-Acting-Org-Id</span> for {scopeLabel}.
      </p>

      {error ? (
        <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
          {error}
        </div>
      ) : null}

      {loadingOrgs ? (
        <p style={{ margin: 0, color: "var(--text-muted)" }}>Loading organizations...</p>
      ) : organizations.length === 0 ? (
        <p style={{ margin: 0, color: "var(--text-muted)" }}>No organizations exist yet.</p>
      ) : (
        <div className="row-actions">
          <select
            aria-label="Target organization"
            className="select"
            style={{ maxWidth: 320 }}
            value={selectedOrgId}
            onChange={(e) => setSelectedOrgId(e.target.value)}
          >
            {organizations.map((org) => (
              <option key={org.id} value={String(org.id)}>
                {org.name} ({org.slug})
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || !selectedOrgId}
            onClick={() => {
              const id = Number.parseInt(selectedOrgId, 10);
              if (Number.isInteger(id) && id > 0) {
                void enterOrg(id);
              }
            }}
          >
            {busy ? "Entering..." : "Enter Organization Context"}
          </button>
        </div>
      )}
    </section>
  );
}

export function DashboardView() {
  const { user, actingOrg } = useActingOrg();

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Welcome, {user.display_name}</h1>
          <p className="page-subtitle">
            Signed in as <span className="mono">{user.username}</span> ({ROLE_LABELS[user.role]})
            {user.org_name ? ` in ${user.org_name}` : " with platform scope"}.
          </p>
        </div>
      </div>

      <div className="card-grid">
        <section className="card">
          <div className="stat-label">Account Role</div>
          <div className="stat-value">{ROLE_LABELS[user.role]}</div>
          <div className="stat-meta">
            Organization: {user.org_name ?? (actingOrg ? `${actingOrg.name} (Acting)` : "Platform")}
          </div>
        </section>

        <section className="card">
          <div className="stat-label">Preferred Language</div>
          <div className="stat-value mono">{user.preferred_language}</div>
          <div className="stat-meta">Session authenticated via Redis HTTP-only cookie</div>
        </section>

        <section className="card">
          <div className="stat-label">Quick Navigation</div>
          <div className="row-actions" style={{ marginTop: 12 }}>
            <Link href="/problems" className="btn btn-primary btn-sm">
              Problems
            </Link>
            <Link href="/workspace" className="btn btn-sm">
              Coding Workspace
            </Link>
            {hasRoleAtLeast(user.role, "teacher") ? (
              <Link href="/teach" className="btn btn-sm">
                Teaching
              </Link>
            ) : null}
            {hasRoleAtLeast(user.role, "org_admin") ? (
              <Link href="/org" className="btn btn-sm">
                Org Admin
              </Link>
            ) : null}
            {user.role === "super_admin" ? (
              <Link href="/admin" className="btn btn-sm">
                Platform Admin
              </Link>
            ) : null}
          </div>
        </section>
      </div>
    </div>
  );
}

export function TeachView({ section }: { section: string }) {
  const { user, actingOrg } = useActingOrg();
  const [context, setContext] = useState<TeachContextResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const needsActingOrg = user.role === "super_admin" && actingOrg === null;

  useEffect(() => {
    if (needsActingOrg) {
      setContext(null);
      setError(null);
      return;
    }

    let cancelled = false;
    fetchTeachContext(user.role === "super_admin" ? actingOrg?.id : undefined)
      .then((res) => {
        if (!cancelled) {
          setContext(res);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof ApiClientError ? err.message : "Failed to load teaching context");
        }
      });

    return () => {
      cancelled = true;
    };
  }, [needsActingOrg, user.role, actingOrg]);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Teaching · {section}</h1>
          <p className="page-subtitle">
            Classroom, problem authoring, and attendance workspace for Teachers and Org Admins.
          </p>
        </div>
      </div>

      {needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="teaching endpoints" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : context ? (
        <div className="card-grid">
          <section className="card">
            <div className="stat-label">Active Organization</div>
            <div className="stat-value">{context.organization.name}</div>
            <div className="stat-meta">
              Slug: <span className="mono">{context.organization.slug}</span> · Timezone:{" "}
              {context.organization.timezone}
            </div>
          </section>
          <section className="card">
            <div className="stat-label">Actor Scope</div>
            <div className="stat-value">{ROLE_LABELS[context.actor_role]}</div>
            <div className="stat-meta">
              Actor ID: <span className="mono">{context.actor_user_id}</span> ·{" "}
              {context.is_acting_org ? "Acting via X-Acting-Org-Id" : "Native organization scope"}
            </div>
          </section>
        </div>
      ) : (
        <section className="card">Loading teaching context...</section>
      )}
    </div>
  );
}

export function OrgView({ section }: { section: string }) {
  const { user, actingOrg } = useActingOrg();
  const [context, setContext] = useState<OrgContextResponse | null>(null);
  const [members, setMembers] = useState<UserSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  const needsActingOrg = user.role === "super_admin" && actingOrg === null;

  useEffect(() => {
    if (needsActingOrg) {
      setContext(null);
      setMembers([]);
      setError(null);
      return;
    }

    let cancelled = false;
    const targetOrgId = user.role === "super_admin" ? actingOrg?.id : undefined;

    Promise.all([fetchOrgContext(targetOrgId), fetchOrgMembers(targetOrgId)])
      .then(([ctxRes, memberList]) => {
        if (!cancelled) {
          setContext(ctxRes);
          setMembers(memberList);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(
            err instanceof ApiClientError ? err.message : "Failed to load organization context",
          );
        }
      });

    return () => {
      cancelled = true;
    };
  }, [needsActingOrg, user.role, actingOrg]);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Organization Admin · {section}</h1>
          <p className="page-subtitle">
            Tenant-isolated roster and class administration for your organization.
          </p>
        </div>
      </div>

      {needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="organization administration" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : context ? (
        <>
          <div className="card-grid">
            <section className="card">
              <div className="stat-label">Organization</div>
              <div className="stat-value">{context.organization.name}</div>
              <div className="stat-meta">
                ID: <span className="mono">{context.organization.id}</span> ·{" "}
                <span className="mono">{context.organization.slug}</span>
              </div>
            </section>
            <section className="card">
              <div className="stat-label">Members</div>
              <div className="stat-value">{context.member_count}</div>
              <div className="stat-meta">Strictly isolated to organization #{context.organization.id}</div>
            </section>
            <section className="card">
              <div className="stat-label">Actor Attribution</div>
              <div className="stat-value">#{context.actor_user_id}</div>
              <div className="stat-meta">
                {ROLE_LABELS[context.actor_role]}
                {context.is_acting_org ? " (X-Acting-Org-Id active)" : ""}
              </div>
            </section>
          </div>

          <section className="card">
            <h2 style={{ margin: "0 0 12px", fontSize: 16 }}>Organization Members</h2>
            <table className="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Username</th>
                  <th>Display Name</th>
                  <th>Role</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {members.map((member) => (
                  <tr key={member.id}>
                    <td className="mono">{member.id}</td>
                    <td className="mono">{member.username}</td>
                    <td>{member.display_name}</td>
                    <td>
                      <span className="badge badge-accent">{ROLE_LABELS[member.role]}</span>
                    </td>
                    <td>
                      <span
                        className={`badge ${member.status === "active" ? "badge-success" : "badge-danger"}`}
                      >
                        {member.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </>
      ) : (
        <section className="card">Loading organization context...</section>
      )}
    </div>
  );
}

export function AdminView({ section }: { section: string }) {
  const { actingOrg, organizations, loadingOrgs, busy, error, enterOrg, exitOrg } = useActingOrg();
  const [adminCtx, setAdminCtx] = useState<AdminContextResponse | null>(null);
  const [ctxError, setCtxError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchAdminContext()
      .then((res) => {
        if (!cancelled) {
          setAdminCtx(res);
          setCtxError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setCtxError(
            err instanceof ApiClientError ? err.message : "Failed to load platform context",
          );
        }
      });

    return () => {
      cancelled = true;
    };
  }, [actingOrg]);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Platform Admin · {section}</h1>
          <p className="page-subtitle">
            Multi-organization overview and explicit tab-scoped Super Admin context switching.
          </p>
        </div>
      </div>

      {error || ctxError ? (
        <div className="alert alert-danger" role="alert" style={{ marginBottom: 16 }}>
          {error ?? ctxError}
        </div>
      ) : null}

      <div className="card-grid">
        <section className="card">
          <div className="stat-label">Organizations</div>
          <div className="stat-value">{adminCtx ? adminCtx.organization_count : organizations.length}</div>
          <div className="stat-meta">Multi-organization tenants on this instance</div>
        </section>

        <section className="card">
          <div className="stat-label">Total Accounts</div>
          <div className="stat-value">{adminCtx ? adminCtx.user_count : "-"}</div>
          <div className="stat-meta">Globally unique usernames across all roles</div>
        </section>

        <section className="card">
          <div className="stat-label">Acting Organization</div>
          <div className="stat-value">{actingOrg ? actingOrg.name : "None"}</div>
          <div className="stat-meta">
            {actingOrg
              ? `Tab-scoped header X-Acting-Org-Id: ${actingOrg.id}`
              : "Enter an organization below to manage /org or /teach"}
          </div>
        </section>
      </div>

      <section className="card">
        <h2 style={{ margin: "0 0 12px", fontSize: 16 }}>Organizations</h2>
        {loadingOrgs ? (
          <p style={{ margin: 0, color: "var(--text-muted)" }}>Loading organizations...</p>
        ) : organizations.length === 0 ? (
          <p style={{ margin: 0, color: "var(--text-muted)" }}>No organizations provisioned yet.</p>
        ) : (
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
                        className={`badge ${org.status === "active" ? "badge-success" : "badge-warning"}`}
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
        )}
      </section>
    </div>
  );
}

export function ModuleShellView({ title, subtitle }: { title: string; subtitle: string }) {
  const { user } = useActingOrg();

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">{title}</h1>
          <p className="page-subtitle">{subtitle}</p>
        </div>
      </div>

      <section className="card">
        <p style={{ margin: 0, color: "var(--text-secondary)" }}>
          Authenticated as <strong className="mono">{user.username}</strong> ({ROLE_LABELS[user.role]}
          ). This Phase 1A shell route is ready for module content.
        </p>
      </section>
    </div>
  );
}
