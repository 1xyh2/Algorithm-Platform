"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  createAdminImportToken,
  createOrgImportToken,
  fetchAdminImportTokens,
  fetchOrgContext,
  fetchOrgImportTokens,
  isAbortError,
  revokeAdminImportToken,
  revokeOrgImportToken,
} from "@/lib/api-client";
import type {
  ImportApiTokenCreatedResponse,
  ImportApiTokenSummary,
  OrgContextResponse,
  ProblemVisibility,
} from "@/lib/types";

interface ImportTokensViewProps {
  mode: "admin" | "org";
}

interface LoadedTokensState {
  scopeKey: string;
  items: ImportApiTokenSummary[];
  orgContext: OrgContextResponse | null;
}

type ExpiryPreset = "never" | "30d" | "90d" | "custom";

function computeExpiresAtIso(preset: ExpiryPreset, customValue: string): {
  iso: string | null;
  error: string | null;
} {
  if (preset === "never") {
    return { iso: null, error: null };
  }
  if (preset === "30d" || preset === "90d") {
    const days = preset === "30d" ? 30 : 90;
    return {
      iso: new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString(),
      error: null,
    };
  }
  if (!customValue.trim()) {
    return { iso: null, error: "Select an expiration date and time or choose Never expires." };
  }
  const parsed = new Date(customValue);
  if (Number.isNaN(parsed.getTime())) {
    return { iso: null, error: "Invalid expiration date." };
  }
  if (parsed.getTime() <= Date.now()) {
    return { iso: null, error: "Expiration time must be in the future." };
  }
  return { iso: parsed.toISOString(), error: null };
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

export function ImportTokensView({ mode }: ImportTokensViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const requiresActingOrg = mode === "org" && isSuperAdmin;
  const waitingForInitialOrg = requiresActingOrg && loadingOrgs;
  const needsActingOrg = requiresActingOrg && !loadingOrgs && actingOrgId === null;
  const targetOrgId = mode === "org" && isSuperAdmin ? actingOrgId : undefined;
  const scopeKey =
    mode === "admin"
      ? "admin:platform"
      : isSuperAdmin
        ? actingOrgId !== null
          ? `org:acting:${actingOrgId}`
          : "org:none"
        : `org:native:${user.org_id ?? "none"}`;

  const [loaded, setLoaded] = useState<LoadedTokensState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [defaultVisibility, setDefaultVisibility] = useState<ProblemVisibility>(
    mode === "admin" ? "platform_public" : "org_only",
  );
  const [expiryPreset, setExpiryPreset] = useState<ExpiryPreset>("never");
  const [customExpiresAt, setCustomExpiresAt] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [revokingId, setRevokingId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [createdToken, setCreatedToken] = useState<ImportApiTokenCreatedResponse | null>(null);
  const [copied, setCopied] = useState(false);

  const requestIdRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const listControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);

  const abortAll = useCallback(() => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
  }, []);

  const loadTokens = useCallback(
    async (options?: { preserveVisible?: boolean }) => {
      listControllerRef.current?.abort();
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      listControllerRef.current = controller;

      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        if (mode === "admin") {
          const res = await fetchAdminImportTokens(controller.signal);
          if (
            controller.signal.aborted ||
            requestId !== requestIdRef.current ||
            epoch !== scopeEpochRef.current
          ) {
            return;
          }
          setLoaded({ scopeKey, items: res.items, orgContext: null });
          setLoading(false);
        } else {
          const [orgCtx, res] = await Promise.all([
            fetchOrgContext(targetOrgId, controller.signal),
            fetchOrgImportTokens(targetOrgId, controller.signal),
          ]);
          if (
            controller.signal.aborted ||
            requestId !== requestIdRef.current ||
            epoch !== scopeEpochRef.current
          ) {
            return;
          }
          setLoaded({ scopeKey, items: res.items, orgContext: orgCtx });
          setLoading(false);
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(
          err instanceof ApiClientError ? err.message : "Failed to load Import API Tokens",
        );
        setLoading(false);
      }
    },
    [mode, needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAll();
    setName("");
    setDefaultVisibility(mode === "admin" ? "platform_public" : "org_only");
    setExpiryPreset("never");
    setCustomExpiresAt("");
    setCreatedToken(null);
    setCopied(false);
    setSubmitting(false);
    setRevokingId(null);
    setActionError(null);
    setStatusMessage(null);
    void loadTokens();
    return () => {
      scopeEpochRef.current += 1;
      abortAll();
    };
  }, [abortAll, loadTokens, mode]);

  const currentData =
    !waitingForInitialOrg &&
    !(mode === "org" && switchingOrg) &&
    !loading &&
    loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
      return;
    }

    const trimmedName = name.trim();
    if (!trimmedName) {
      setActionError("Token name is required.");
      return;
    }

    const expiry = computeExpiresAtIso(expiryPreset, customExpiresAt);
    if (expiry.error) {
      setActionError(expiry.error);
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;

    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    setCopied(false);

    try {
      const payload = {
        name: trimmedName,
        default_visibility: mode === "admin" ? ("platform_public" as const) : defaultVisibility,
        expires_at: expiry.iso,
      };
      const created =
        mode === "admin"
          ? await createAdminImportToken(payload, controller.signal)
          : await createOrgImportToken(payload, scopedOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setName("");
      setExpiryPreset("never");
      setCustomExpiresAt("");
      setCreatedToken(created);
      setStatusMessage(`Issued Import API Token "${created.name}" (${created.token_prefix}...).`);
      await loadTokens({ preserveVisible: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Failed to issue Import API Token",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRevoke = async (token: ImportApiTokenSummary) => {
    if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;

    setRevokingId(token.id);
    setActionError(null);
    setStatusMessage(null);

    try {
      const revoked =
        mode === "admin"
          ? await revokeAdminImportToken(token.id, controller.signal)
          : await revokeOrgImportToken(token.id, scopedOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`Revoked Import API Token "${revoked.name}" (${revoked.token_prefix}...).`);
      if (createdToken?.id === token.id) {
        setCreatedToken(null);
      }
      await loadTokens({ preserveVisible: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Failed to revoke Import API Token",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setRevokingId(null);
      }
    }
  };

  const handleCopyPlaintext = async () => {
    if (!createdToken) {
      return;
    }
    try {
      await navigator.clipboard.writeText(createdToken.token);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const heading =
    mode === "admin"
      ? "Platform Admin · Import API Tokens"
      : "Organization Admin · Import API Tokens";

  const subtitle =
    mode === "admin"
      ? "Issue and revoke problems:import-scoped machine tokens for Platform Public ingestion via POST /api/v1/import/problems."
      : currentData?.orgContext
        ? `Issue and revoke problems:import-scoped machine tokens for ${currentData.orgContext.organization.name} via POST /api/v1/import/problems.`
        : "Issue and revoke problems:import-scoped machine tokens for your organization.";

  return (
    <div className="section-stack" data-testid={`import-tokens-${mode}`}>
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">{heading}</h1>
          <p className="page-subtitle">{subtitle}</p>
        </div>
      </div>

      {waitingForInitialOrg || (mode === "org" && switchingOrg) ? (
        <section className="card" data-testid="org-context-loading">
          Loading organization context...
        </section>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="organization import API tokens" />
      ) : error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : currentData ? (
        <>
          {actionError ? (
            <div className="alert alert-danger" role="alert" data-testid="import-tokens-error">
              {actionError}
            </div>
          ) : null}

          {statusMessage ? (
            <div className="alert alert-success" role="status" data-testid="import-tokens-status">
              {statusMessage}
            </div>
          ) : null}

          <section className="card">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ margin: 0 }}>
                Create Import API Token
              </h2>
              <span className="badge badge-accent mono">scope: problems:import</span>
            </div>

            <form className="form-stack" onSubmit={(e) => void handleCreate(e)}>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="import-token-name">Token Name</label>
                  <input
                    id="import-token-name"
                    className="input"
                    required
                    maxLength={128}
                    placeholder="e.g. Codeforces Crawler CLI"
                    value={name}
                    data-testid="import-token-name-input"
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>

                <div className="field">
                  <label htmlFor="import-token-visibility">Default Visibility</label>
                  {mode === "admin" ? (
                    <select
                      id="import-token-visibility"
                      className="select"
                      value="platform_public"
                      disabled
                      data-testid="import-token-visibility-select"
                    >
                      <option value="platform_public">Platform Public (platform_public)</option>
                    </select>
                  ) : (
                    <select
                      id="import-token-visibility"
                      className="select"
                      value={defaultVisibility}
                      data-testid="import-token-visibility-select"
                      onChange={(e) => setDefaultVisibility(e.target.value as ProblemVisibility)}
                    >
                      <option value="org_only">Org Only (org_only)</option>
                      <option value="private">Private (private)</option>
                    </select>
                  )}
                </div>

                <div className="field">
                  <label htmlFor="import-token-expiry">Expiration</label>
                  <select
                    id="import-token-expiry"
                    className="select"
                    value={expiryPreset}
                    data-testid="import-token-expiry-select"
                    onChange={(e) => setExpiryPreset(e.target.value as ExpiryPreset)}
                  >
                    <option value="never">Never expires</option>
                    <option value="30d">Expires in 30 days</option>
                    <option value="90d">Expires in 90 days</option>
                    <option value="custom">Custom date &amp; time</option>
                  </select>
                </div>

                {expiryPreset === "custom" ? (
                  <div className="field">
                    <label htmlFor="import-token-custom-expiry">Expires At (Local Time)</label>
                    <input
                      id="import-token-custom-expiry"
                      type="datetime-local"
                      className="input"
                      value={customExpiresAt}
                      data-testid="import-token-custom-expiry-input"
                      onChange={(e) => setCustomExpiresAt(e.target.value)}
                    />
                  </div>
                ) : null}
              </div>

              <p className="muted-note">
                Tokens authenticate strictly to <span className="mono">POST /api/v1/import/problems</span>{" "}
                with <span className="mono">Authorization: Bearer &lt;token&gt;</span> and are rejected on
                all browser/user endpoints. Only an HMAC-SHA256 hash is stored at rest.
              </p>

              <div className="row-actions">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={submitting}
                  data-testid="create-import-token-submit"
                >
                  {submitting ? "Issuing Token..." : "Issue Import API Token"}
                </button>
              </div>
            </form>
          </section>

          <section className="card">
            <h2 className="section-heading">
              Issued Tokens ({currentData.items.length})
            </h2>
            {currentData.items.length === 0 ? (
              <p className="muted-note" data-testid="import-tokens-empty">
                No Import API Tokens issued yet.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="data-table" data-testid="import-tokens-table">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Prefix</th>
                      <th>Scope</th>
                      <th>Visibility</th>
                      <th>Status</th>
                      <th>Created / Expires</th>
                      <th>Last Used</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {currentData.items.map((item) => (
                      <tr key={item.id} data-testid={`import-token-row-${item.id}`}>
                        <td>
                          <strong>{item.name}</strong>
                          {item.created_by_username ? (
                            <div className="muted-note" style={{ fontSize: 12 }}>
                              by <span className="mono">{item.created_by_username}</span>
                            </div>
                          ) : null}
                        </td>
                        <td className="mono" data-testid={`import-token-prefix-${item.id}`}>
                          {item.token_prefix}...
                        </td>
                        <td className="mono">{item.scope}</td>
                        <td>
                          <span className="badge">{item.default_visibility}</span>
                        </td>
                        <td>
                          <span
                            className={`badge ${
                              item.status === "active"
                                ? "badge-success"
                                : item.status === "expired"
                                  ? "badge-warning"
                                  : "badge-danger"
                            }`}
                            data-testid={`import-token-status-${item.id}`}
                          >
                            {item.status}
                          </span>
                        </td>
                        <td className="muted-note" style={{ fontSize: 12 }}>
                          <div>Created: {formatDateTime(item.created_at)}</div>
                          <div>
                            Expires: {item.expires_at ? formatDateTime(item.expires_at) : "Never"}
                          </div>
                        </td>
                        <td className="muted-note" style={{ fontSize: 12 }}>
                          {item.last_used_at ? formatDateTime(item.last_used_at) : "Never used"}
                        </td>
                        <td>
                          {item.revoked_at ? (
                            <span className="muted-note" style={{ fontSize: 12 }}>
                              Revoked {formatDateTime(item.revoked_at)}
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={revokingId === item.id || submitting}
                              data-testid={`revoke-import-token-${item.id}`}
                              onClick={() => void handleRevoke(item)}
                            >
                              {revokingId === item.id ? "Revoking..." : "Revoke"}
                            </button>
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
      ) : (
        <section className="card" data-testid="org-context-loading">
          Loading tokens...
        </section>
      )}

      {createdToken ? (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="import-token-modal-title"
          data-testid="import-token-created-modal"
        >
          <div className="modal-card">
            <div className="card-header-row" style={{ marginBottom: 10 }}>
              <h2 id="import-token-modal-title" className="section-heading" style={{ margin: 0 }}>
                Copy Your New Import API Token
              </h2>
              <span className="badge badge-warning">Shown Once</span>
            </div>

            <div className="alert alert-warning" style={{ marginBottom: 14 }}>
              Save this plaintext token now. The server stores only an HMAC-SHA256 hash and will
              never display this token again once you close this dialog.
            </div>

            <div className="field" style={{ marginBottom: 14 }}>
              <label>
                Token · <strong>{createdToken.name}</strong> ({createdToken.default_visibility})
              </label>
              <div className="token-secret-box">
                <code className="mono" data-testid="import-token-plaintext">
                  {createdToken.token}
                </code>
              </div>
            </div>

            <div className="row-actions" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn"
                data-testid="import-token-copy-btn"
                onClick={() => void handleCopyPlaintext()}
              >
                {copied ? "Copied!" : "Copy Token"}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                data-testid="import-token-modal-close"
                onClick={() => {
                  setCreatedToken(null);
                  setCopied(false);
                }}
              >
                I Have Saved This Token
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
