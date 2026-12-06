"use client";

import { Building2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import {
  ApiClientError,
  fetchAdminContext,
  fetchOrgContext,
  fetchOrgMembers,
  fetchTeachContext,
  isAbortError,
} from "@/lib/api-client";
import { localizeApiError } from "@/lib/error-messages-zh";
import {
  ROLE_LABELS,
  hasRoleAtLeast,
  type AdminContextResponse,
  type OrgContextResponse,
  type TeachContextResponse,
  type UserSummary,
} from "@/lib/types";

export function ActingOrgRequiredCard({ scopeLabel: _scopeLabel }: { scopeLabel?: string }) {
  const { organizations, loadingOrgs, busy, error, enterOrg } = useActingOrg();
  const [selectedOrgId, setSelectedOrgId] = useState<string>("");

  useEffect(() => {
    if (!selectedOrgId && organizations.length > 0) {
      setSelectedOrgId(String(organizations[0].id));
    }
  }, [organizations, selectedOrgId]);

  return (
    <AppleCard data-testid="acting-org-required-card" className="max-w-[560px]">
      <div className="mb-4 flex items-center gap-3">
        <span className="inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
          <Building2 className="h-5 w-5" strokeWidth={1.8} />
        </span>
        <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
          请选择目标机构
        </h2>
      </div>

      {error ? (
        <div
          role="alert"
          className="mb-4 rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
        >
          {localizeApiError(error, "切换机构视角失败")}
        </div>
      ) : null}

      {loadingOrgs ? (
        <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载机构列表...</div>
      ) : organizations.length === 0 ? (
        <div data-ui-state="empty" className="text-[14px] text-[var(--apple-ink-secondary)]">
          暂无可用机构
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <select
            aria-label="目标机构"
            data-testid="acting-org-required-select"
            value={selectedOrgId}
            onChange={(e) => setSelectedOrgId(e.target.value)}
            className="h-10 min-w-[220px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
          >
            {organizations.map((org) => (
              <option key={org.id} value={String(org.id)}>
                {org.name} ({org.slug})
              </option>
            ))}
          </select>
          <AppleButton
            type="button"
            variant="primary"
            size="md"
            disabled={busy || !selectedOrgId}
            onClick={() => {
              const id = Number.parseInt(selectedOrgId, 10);
              if (Number.isInteger(id) && id > 0) {
                void enterOrg(id);
              }
            }}
          >
            {busy ? "正在进入..." : "进入机构视角"}
          </AppleButton>
        </div>
      )}
    </AppleCard>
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

interface LoadedTeachState {
  scopeKey: string;
  context: TeachContextResponse;
}

export function TeachView({ section }: { section: string }) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedTeachState | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const requestIdRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    const requestId = ++requestIdRef.current;

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    const targetOrgId = isSuperAdmin ? actingOrgId : undefined;

    setLoaded(null);
    setError(null);
    setLoading(true);

    fetchTeachContext(targetOrgId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current) {
          return;
        }
        setLoaded({ scopeKey, context: res });
        setError(null);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current || isAbortError(err)) {
          return;
        }
        setLoaded(null);
        setError(err instanceof ApiClientError ? err.message : "Failed to load teaching context");
        setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [isSuperAdmin, actingOrgId, waitingForInitialOrg, switchingOrg, needsActingOrg, scopeKey]);

  const currentContext =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded.context
      : null;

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

      {waitingForInitialOrg || switchingOrg ? (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching context...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="teaching endpoints" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : currentContext ? (
        <div className="card-grid">
          <section className="card">
            <div className="stat-label">Active Organization</div>
            <div className="stat-value">{currentContext.organization.name}</div>
            <div className="stat-meta">
              Slug: <span className="mono">{currentContext.organization.slug}</span> · Timezone:{" "}
              {currentContext.organization.timezone}
            </div>
          </section>
          <section className="card">
            <div className="stat-label">Actor Scope</div>
            <div className="stat-value">{ROLE_LABELS[currentContext.actor_role]}</div>
            <div className="stat-meta">
              Actor ID: <span className="mono">{currentContext.actor_user_id}</span> ·{" "}
              {currentContext.is_acting_org
                ? "Acting via X-Acting-Org-Id"
                : "Native organization scope"}
            </div>
          </section>
        </div>
      ) : (
        <section className="card" data-testid="teach-context-loading">
          Loading teaching context...
        </section>
      )}
    </div>
  );
}

interface LoadedOrgState {
  scopeKey: string;
  context: OrgContextResponse;
  members: UserSummary[];
}

export function OrgView({ section }: { section: string }) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedOrgState | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const requestIdRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    const requestId = ++requestIdRef.current;

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    const targetOrgId = isSuperAdmin ? actingOrgId : undefined;

    setLoaded(null);
    setError(null);
    setLoading(true);

    Promise.all([
      fetchOrgContext(targetOrgId, controller.signal),
      fetchOrgMembers(targetOrgId, controller.signal),
    ])
      .then(([ctxRes, memberList]) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current) {
          return;
        }
        setLoaded({ scopeKey, context: ctxRes, members: memberList });
        setError(null);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current || isAbortError(err)) {
          return;
        }
        setLoaded(null);
        setError(
          err instanceof ApiClientError ? err.message : "Failed to load organization context",
        );
        setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [isSuperAdmin, actingOrgId, waitingForInitialOrg, switchingOrg, needsActingOrg, scopeKey]);

  const currentData =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded
      : null;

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
          <div className="card-grid">
            <section className="card">
              <div className="stat-label">Organization</div>
              <div className="stat-value">{currentData.context.organization.name}</div>
              <div className="stat-meta">
                ID: <span className="mono">{currentData.context.organization.id}</span> ·{" "}
                <span className="mono">{currentData.context.organization.slug}</span>
              </div>
            </section>
            <section className="card">
              <div className="stat-label">Members</div>
              <div className="stat-value">{currentData.context.member_count}</div>
              <div className="stat-meta">
                Strictly isolated to organization #{currentData.context.organization.id}
              </div>
            </section>
            <section className="card">
              <div className="stat-label">Actor Attribution</div>
              <div className="stat-value">#{currentData.context.actor_user_id}</div>
              <div className="stat-meta">
                {ROLE_LABELS[currentData.context.actor_role]}
                {currentData.context.is_acting_org ? " (X-Acting-Org-Id active)" : ""}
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
                {currentData.members.map((member) => (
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
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      )}
    </div>
  );
}

export function AdminView({ section }: { section: string }) {
  const { actingOrg, actingOrgId, organizations, loadingOrgs, busy, error, enterOrg, exitOrg } =
    useActingOrg();
  const [adminCtx, setAdminCtx] = useState<AdminContextResponse | null>(null);
  const [ctxError, setCtxError] = useState<string | null>(null);
  const requestIdRef = useRef(0);

  useEffect(() => {
    const requestId = ++requestIdRef.current;
    const controller = new AbortController();

    fetchAdminContext(actingOrgId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current) {
          return;
        }
        setAdminCtx(res);
        setCtxError(null);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || requestId !== requestIdRef.current || isAbortError(err)) {
          return;
        }
        setCtxError(
          err instanceof ApiClientError ? err.message : "Failed to load platform context",
        );
      });

    return () => {
      controller.abort();
    };
  }, [actingOrgId]);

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
  const { user, actingOrg } = useActingOrg();
  const orgLabel =
    user.org_name ?? (actingOrg ? `${actingOrg.name} (Acting)` : "Platform Scope");

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">{title}</h1>
          <p className="page-subtitle">{subtitle}</p>
        </div>
      </div>

      <div className="card-grid">
        <section className="card">
          <div className="stat-label">Signed-In Account</div>
          <div className="stat-value">{user.display_name}</div>
          <div className="stat-meta">
            <span className="mono">{user.username}</span> · {ROLE_LABELS[user.role]}
          </div>
        </section>

        <section className="card">
          <div className="stat-label">Active Scope</div>
          <div className="stat-value">{orgLabel}</div>
          <div className="stat-meta">Preferred language: {user.preferred_language}</div>
        </section>
      </div>
    </div>
  );
}
