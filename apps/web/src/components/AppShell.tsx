"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  clearActingOrgId,
  readActingOrgId,
  writeActingOrgId,
} from "@/lib/acting-org";
import {
  AUTH_UNAUTHENTICATED_EVENT,
  ApiClientError,
  enterActingOrgRequest,
  exitActingOrgRequest,
  fetchAdminOrganizations,
  isAbortError,
  logoutRequest,
} from "@/lib/api-client";
import {
  getVisibleSubNavItems,
  getVisibleTopNavItems,
  resolveSubNavSection,
} from "@/lib/navigation";
import {
  ROLE_LABELS,
  roleHomePath,
  type ActingOrg,
  type OrganizationSummary,
  type UserSummary,
} from "@/lib/types";

interface ActingOrgContextValue {
  user: UserSummary;
  actingOrg: ActingOrg | null;
  actingOrgId: number | null;
  organizations: OrganizationSummary[];
  loadingOrgs: boolean;
  switchingOrg: boolean;
  busy: boolean;
  error: string | null;
  enterOrg: (orgId: number) => Promise<void>;
  exitOrg: () => Promise<void>;
  refreshOrganizations: () => Promise<void>;
}

const ActingOrgContext = createContext<ActingOrgContextValue | null>(null);

export function useActingOrg(): ActingOrgContextValue {
  const ctx = useContext(ActingOrgContext);
  if (!ctx) {
    throw new Error("useActingOrg must be used within AppShell");
  }
  return ctx;
}

interface AppShellProps {
  user: UserSummary;
  children: ReactNode;
  fullBleed?: boolean;
}

export function AppShell({ user, children, fullBleed = false }: AppShellProps) {
  const pathname = usePathname();
  const isSuperAdmin = user.role === "super_admin";

  const [organizations, setOrganizations] = useState<OrganizationSummary[]>([]);
  const [actingOrg, setActingOrg] = useState<ActingOrg | null>(null);
  const [loadingOrgs, setLoadingOrgs] = useState<boolean>(isSuperAdmin);
  const [switchingOrg, setSwitchingOrg] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [signingOut, setSigningOut] = useState<boolean>(false);

  const orgListRequestIdRef = useRef(0);
  const switchControllerRef = useRef<AbortController | null>(null);
  const switchRequestIdRef = useRef(0);
  const redirectingToLoginRef = useRef(false);

  useEffect(() => {
    return () => {
      switchControllerRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    let activeController: AbortController | null = null;
    let disposed = false;

    const redirectToLogin = () => {
      if (disposed || redirectingToLoginRef.current) {
        return;
      }
      redirectingToLoginRef.current = true;
      clearActingOrgId();
      window.location.assign("/login");
    };

    const probeSession = () => {
      if (disposed || redirectingToLoginRef.current || activeController !== null) {
        return;
      }
      const controller = new AbortController();
      activeController = controller;
      fetch("/api/v1/auth/me", {
        credentials: "include",
        cache: "no-store",
        signal: controller.signal,
      })
        .then((res) => {
          if (!disposed && !controller.signal.aborted && res.status === 401) {
            redirectToLogin();
          }
        })
        .catch(() => {})
        .finally(() => {
          if (activeController === controller) {
            activeController = null;
          }
        });
    };

    const handleUnauthenticated = () => {
      redirectToLogin();
    };
    const handleFocus = () => {
      probeSession();
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        probeSession();
      }
    };

    window.addEventListener(AUTH_UNAUTHENTICATED_EVENT, handleUnauthenticated);
    window.addEventListener("focus", handleFocus);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    probeSession();
    const intervalId = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        probeSession();
      }
    }, 3000);

    return () => {
      disposed = true;
      window.clearInterval(intervalId);
      window.removeEventListener(AUTH_UNAUTHENTICATED_EVENT, handleUnauthenticated);
      window.removeEventListener("focus", handleFocus);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      activeController?.abort();
      activeController = null;
    };
  }, [user.id, pathname]);

  useEffect(() => {
    const requestId = ++orgListRequestIdRef.current;

    if (!isSuperAdmin) {
      clearActingOrgId();
      setActingOrg(null);
      setOrganizations([]);
      setLoadingOrgs(false);
      return;
    }

    const controller = new AbortController();
    setLoadingOrgs(true);

    fetchAdminOrganizations(controller.signal)
      .then((orgs) => {
        if (controller.signal.aborted || requestId !== orgListRequestIdRef.current) {
          return;
        }
        setOrganizations(orgs);
        const storedId = readActingOrgId();
        if (storedId !== null) {
          const matched = orgs.find((o) => o.id === storedId) ?? null;
          if (matched) {
            setActingOrg(matched);
          } else {
            clearActingOrgId();
            setActingOrg(null);
          }
        }
        setError(null);
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          requestId !== orgListRequestIdRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(err instanceof Error ? err.message : "Failed to load organizations");
      })
      .finally(() => {
        if (!controller.signal.aborted && requestId === orgListRequestIdRef.current) {
          setLoadingOrgs(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [isSuperAdmin]);

  const refreshOrganizations = useCallback(async () => {
    if (!isSuperAdmin) {
      return;
    }
    const requestId = ++orgListRequestIdRef.current;
    try {
      const orgs = await fetchAdminOrganizations();
      if (requestId !== orgListRequestIdRef.current) {
        return;
      }
      setOrganizations(orgs);
      const storedId = readActingOrgId();
      if (storedId !== null) {
        const matched = orgs.find((o) => o.id === storedId) ?? null;
        if (matched) {
          setActingOrg(matched);
        } else {
          clearActingOrgId();
          setActingOrg(null);
        }
      }
      setError(null);
    } catch (err: unknown) {
      if (requestId !== orgListRequestIdRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load organizations");
    }
  }, [isSuperAdmin]);

  const enterOrg = useCallback(async (orgId: number) => {
    switchControllerRef.current?.abort();
    const controller = new AbortController();
    switchControllerRef.current = controller;
    const requestId = ++switchRequestIdRef.current;

    setBusy(true);
    setSwitchingOrg(true);
    setError(null);
    try {
      const response = await enterActingOrgRequest(orgId, controller.signal);
      if (controller.signal.aborted || requestId !== switchRequestIdRef.current) {
        return;
      }
      writeActingOrgId(response.acting_org.id);
      setActingOrg(response.acting_org);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        requestId !== switchRequestIdRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      const message =
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to enter organization context";
      setError(message);
    } finally {
      if (requestId === switchRequestIdRef.current) {
        setBusy(false);
        setSwitchingOrg(false);
      }
    }
  }, []);

  const exitOrg = useCallback(async () => {
    switchControllerRef.current?.abort();
    const controller = new AbortController();
    switchControllerRef.current = controller;
    const requestId = ++switchRequestIdRef.current;

    setBusy(true);
    setSwitchingOrg(true);
    setError(null);
    try {
      await exitActingOrgRequest(actingOrg?.id ?? readActingOrgId(), controller.signal);
      if (controller.signal.aborted || requestId !== switchRequestIdRef.current) {
        return;
      }
      clearActingOrgId();
      setActingOrg(null);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        requestId !== switchRequestIdRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      const message =
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to exit organization context";
      setError(message);
    } finally {
      if (requestId === switchRequestIdRef.current) {
        setBusy(false);
        setSwitchingOrg(false);
      }
    }
  }, [actingOrg]);

  const handleLogout = async () => {
    setSigningOut(true);
    try {
      await logoutRequest();
    } finally {
      window.location.assign("/login");
    }
  };

  const topItems = useMemo(() => getVisibleTopNavItems(user.role), [user.role]);
  const subSection = resolveSubNavSection(pathname);
  const subItems = useMemo(
    () => (subSection ? getVisibleSubNavItems(subSection, user.role) : []),
    [subSection, user.role],
  );

  const actingOrgId = actingOrg?.id ?? null;

  const contextValue = useMemo<ActingOrgContextValue>(
    () => ({
      user,
      actingOrg,
      actingOrgId,
      organizations,
      loadingOrgs,
      switchingOrg,
      busy,
      error,
      enterOrg,
      exitOrg,
      refreshOrganizations,
    }),
    [
      user,
      actingOrg,
      actingOrgId,
      organizations,
      loadingOrgs,
      switchingOrg,
      busy,
      error,
      enterOrg,
      exitOrg,
      refreshOrganizations,
    ],
  );

  return (
    <ActingOrgContext.Provider value={contextValue}>
      <div className={fullBleed ? "app-root app-root-fullbleed" : "app-root"}>
        <div className="sticky-chrome">
          {isSuperAdmin && actingOrg ? (
            <div
              className="acting-org-banner"
              role="region"
              aria-label="Acting organization context"
              data-testid="acting-org-banner"
            >
              <div className="acting-org-left">
                <span className="acting-org-pill">X-Acting-Org-Id: {actingOrg.id}</span>
                <span>
                  Acting in <strong>{actingOrg.name}</strong> ({actingOrg.slug}) as Super Admin{" "}
                  <span className="mono">{user.username}</span>. Cross-organization writes are
                  audited under your actor ID.
                </span>
              </div>
              <div className="acting-org-actions">
                {organizations.length > 1 ? (
                  <label className="acting-org-left" htmlFor="acting-org-switcher">
                    <span>Switch Organization</span>
                    <select
                      id="acting-org-switcher"
                      aria-label="Switch Organization"
                      className="acting-org-select"
                      value={String(actingOrg.id)}
                      disabled={busy}
                      onChange={(event) => {
                        const nextId = Number.parseInt(event.target.value, 10);
                        if (Number.isInteger(nextId) && nextId > 0 && nextId !== actingOrg.id) {
                          void enterOrg(nextId);
                        }
                      }}
                    >
                      {organizations.map((org) => (
                        <option key={org.id} value={String(org.id)}>
                          {org.name} ({org.slug})
                        </option>
                      ))}
                    </select>
                  </label>
                ) : null}
                <button
                  type="button"
                  className="acting-org-btn exit"
                  disabled={busy}
                  onClick={() => void exitOrg()}
                >
                  Exit Context
                </button>
              </div>
            </div>
          ) : null}

          <header className="va-header">
            <Link className="va-brand" href={roleHomePath(user.role)}>
              <span className="brand-mark">OI</span>
              <span>Algorithm Platform</span>
            </Link>

            <nav className="va-nav" aria-label="Primary navigation">
              {topItems.map((item) => {
                const active =
                  pathname === item.matchPrefix ||
                  pathname.startsWith(`${item.matchPrefix}/`);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`va-nav-item${active ? " active" : ""}`}
                    aria-current={active ? "page" : undefined}
                  >
                    {item.label}
                  </Link>
                );
              })}
            </nav>

            <div className="va-right">
              {user.org_name ? <span className="badge">{user.org_name}</span> : null}
              <Link
                href={`/profile/${encodeURIComponent(user.username)}`}
                className="badge badge-accent"
                data-testid="user-role-badge"
              >
                {ROLE_LABELS[user.role]} · {user.display_name}
              </Link>
              <Link
                href={`/profile/${encodeURIComponent(user.username)}`}
                className="btn btn-sm btn-ghost"
                data-testid="nav-my-profile-link"
              >
                Profile
              </Link>
              <Link href="/change-password" className="btn btn-sm btn-ghost">
                Password
              </Link>
              <button
                type="button"
                className="btn btn-sm"
                disabled={signingOut}
                onClick={() => void handleLogout()}
              >
                {signingOut ? "Signing out..." : "Sign Out"}
              </button>
            </div>
          </header>

          {subItems.length > 0 ? (
            <nav className="va-subnav" aria-label="Section navigation">
              {subItems.map((tab) => {
                const active = tab.exact
                  ? pathname === tab.href
                  : pathname === tab.href || pathname.startsWith(`${tab.href}/`);
                return (
                  <Link
                    key={tab.href}
                    href={tab.href}
                    className={`va-subtab${active ? " active" : ""}`}
                    aria-current={active ? "page" : undefined}
                  >
                    {tab.label}
                  </Link>
                );
              })}
            </nav>
          ) : null}
        </div>

        <main className={fullBleed ? "app-main-fullbleed" : "app-main"}>{children}</main>
      </div>
    </ActingOrgContext.Provider>
  );
}
