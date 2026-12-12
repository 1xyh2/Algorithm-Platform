"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  Building2,
  ChevronDown,
  ChevronRight,
  KeyRound,
  LogOut,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  User,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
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

import { AppleBadge, AppleSegmentedControl } from "@/components/ui/ApplePrimitives";
import { BrandMark, ThemeToggle } from "@/components/ui/BrandMark";
import { NavIcon } from "@/components/ui/NavIcon";
import {
  APPLE_SPRING_DEFAULT,
  APPLE_SPRING_SNAPPY,
  APPLE_TAP_SCALE,
} from "@/components/ui/motion-presets";
import {
  clearActingOrgId,
  readActingOrgId,
  writeActingOrgId,
} from "@/lib/acting-org";
import {
  AUTH_UNAUTHENTICATED_EVENT,
  enterActingOrgRequest,
  exitActingOrgRequest,
  fetchAdminOrganizations,
  getLocalizedApiError,
  isAbortError,
  logoutRequest,
} from "@/lib/api-client";
import {
  ROLE_LABELS_ZH,
  getVisibleRoleSpaces,
  isNavItemActive,
  resolveActiveSpace,
  type RoleSpaceId,
} from "@/lib/navigation-spaces";
import type {
  ActingOrg,
  OrganizationSummary,
  UserSummary,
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

function ActingOrgCapsule({ compact = false }: { compact?: boolean }) {
  const { user, actingOrg, organizations, busy, enterOrg, exitOrg } = useActingOrg();
  if (user.role !== "super_admin" || !actingOrg) {
    return null;
  }

  return (
    <div className={compact ? "" : "mx-auto w-full max-w-[1280px] px-4 pt-4 sm:px-7 xl:px-9"}>
      <div
        role="region"
        aria-label="当前代管机构"
        data-testid="acting-org-banner"
        className={`flex flex-wrap items-center justify-between gap-2 border border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)] text-[13px] font-medium text-[var(--apple-orange)] ${
          compact ? "rounded-none border-x-0 border-t-0 px-4 py-2" : "rounded-2xl px-4 py-2.5"
        }`}
      >
        <div className="flex min-w-0 items-center gap-2 [overflow-wrap:anywhere]">
          <Building2 className="h-4 w-4 shrink-0" strokeWidth={1.8} />
          <span>当前视角：{actingOrg.name}</span>
        </div>
        <div className="flex min-w-0 max-w-full items-center gap-2">
          {organizations.length > 1 ? (
            <select
              id="acting-org-switcher"
              aria-label="切换机构"
              data-testid="acting-org-select"
              value={String(actingOrg.id)}
              disabled={busy}
              onChange={(event) => {
                const nextId = Number.parseInt(event.target.value, 10);
                if (Number.isInteger(nextId) && nextId > 0 && nextId !== actingOrg.id) {
                  void enterOrg(nextId);
                }
              }}
              className="h-9 min-w-0 max-w-[360px] cursor-pointer rounded-full border border-[var(--apple-orange)]/30 bg-[var(--apple-surface)] px-2.5 text-[12px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
            >
              {organizations.map((org) => (
                <option key={org.id} value={String(org.id)}>
                  {org.name} ({org.slug})
                </option>
              ))}
            </select>
          ) : null}
          <button
            type="button"
            data-testid="acting-org-exit-btn"
            disabled={busy}
            onClick={() => void exitOrg()}
            className="shrink-0 cursor-pointer rounded-full bg-[var(--apple-orange)] px-3 py-1 text-[12px] font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            退出视角
          </button>
        </div>
      </div>
    </div>
  );
}

function AccountPopover({ user }: { user: UserSummary }) {
  const [open, setOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onPointerDown = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const handleLogout = async () => {
    setSigningOut(true);
    try {
      await logoutRequest();
    } finally {
      window.location.assign("/login");
    }
  };

  const initial = (user.display_name || user.username).slice(0, 1).toUpperCase();

  return (
    <div className="relative" ref={ref}>
      <motion.button
        type="button"
        whileTap={APPLE_TAP_SCALE}
        transition={APPLE_SPRING_SNAPPY}
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        aria-label={`账号菜单，${user.display_name}，${ROLE_LABELS_ZH[user.role]}`}
        aria-haspopup="menu"
        data-testid="user-role-badge"
        className="inline-flex h-11 cursor-pointer items-center gap-2.5 rounded-full px-1.5 text-[14px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
      >
        <span className="inline-flex h-9 w-9 items-center justify-center rounded-full bg-[var(--apple-blue-soft)] text-[15px] font-semibold text-[var(--apple-blue)]">
          {initial}
        </span>
        <span className="hidden max-w-[150px] truncate sm:block">{user.display_name}</span>
        <AppleBadge tone="blue" className="max-sm:hidden!">
          {ROLE_LABELS_ZH[user.role]}
        </AppleBadge>
        <ChevronDown className="h-3.5 w-3.5 text-[var(--apple-ink-tertiary)]" strokeWidth={1.8} />
      </motion.button>

      <AnimatePresence>
        {open ? (
          <motion.div
            role="menu"
            data-testid="account-menu-popover"
            initial={{ opacity: 0, scale: 0.94, y: -6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -4 }}
            transition={APPLE_SPRING_SNAPPY}
            style={{ transformOrigin: "top right" }}
            className="apple-glass absolute right-0 z-50 mt-2 w-56 overflow-hidden rounded-2xl p-1.5 shadow-[var(--apple-shadow-float)]"
          >
            <div className="border-b border-[var(--apple-glass-border)] px-3 py-2">
              <div className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                {user.display_name}
              </div>
              {user.org_name ? (
                <div className="mt-0.5 truncate text-[12px] font-medium text-[var(--apple-blue)]">
                  {user.org_name}
                </div>
              ) : null}
            </div>
            <div className="flex flex-col gap-0.5 pt-1">
              <Link
                role="menuitem"
                href={`/profile/${encodeURIComponent(user.username)}`}
                data-testid="nav-my-profile-link"
                onClick={() => setOpen(false)}
                className="flex items-center gap-2.5 rounded-xl px-3 py-2 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <User className="h-4 w-4 text-[var(--apple-ink-secondary)]" strokeWidth={1.8} />
                <span>个人主页</span>
              </Link>
              <Link
                role="menuitem"
                href="/change-password"
                onClick={() => setOpen(false)}
                className="flex items-center gap-2.5 rounded-xl px-3 py-2 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <KeyRound className="h-4 w-4 text-[var(--apple-ink-secondary)]" strokeWidth={1.8} />
                <span>修改密码</span>
              </Link>
              <button
                type="button"
                role="menuitem"
                data-testid="nav-signout-btn"
                disabled={signingOut}
                onClick={() => void handleLogout()}
                className="flex w-full cursor-pointer items-center gap-2.5 rounded-xl px-3 py-2 text-left text-[13px] font-medium text-[var(--apple-red)] transition-colors hover:bg-[var(--apple-red-soft)] disabled:opacity-50"
              >
                <LogOut className="h-4 w-4" strokeWidth={1.8} />
                <span>{signingOut ? "正在退出..." : "退出登录"}</span>
              </button>
            </div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

interface AppShellProps {
  user: UserSummary;
  children: ReactNode;
  fullBleed?: boolean;
  bare?: boolean;
}

export function AppShell({ user, children, fullBleed = false, bare = false }: AppShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const isSuperAdmin = user.role === "super_admin";

  const [organizations, setOrganizations] = useState<OrganizationSummary[]>([]);
  const [actingOrg, setActingOrg] = useState<ActingOrg | null>(null);
  const [loadingOrgs, setLoadingOrgs] = useState<boolean>(isSuperAdmin);
  const [switchingOrg, setSwitchingOrg] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const mobileMenu = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    try {
      setSidebarCollapsed(sessionStorage.getItem("lf-sidebar") === "collapsed");
    } catch {
      // 浏览器限制会话存储时，侧栏默认展开。
    }
  }, []);

  const toggleSidebar = () => {
    setSidebarCollapsed(!sidebarCollapsed);
    try {
      sessionStorage.setItem("lf-sidebar", sidebarCollapsed ? "expanded" : "collapsed");
    } catch {
      // 浏览器限制会话存储时，仅在当前页面保留侧栏状态。
    }
  };

  useEffect(() => {
    const dialog = mobileMenu.current;
    if (!mobileMenuOpen || !dialog) return;
    const desktop = window.matchMedia("(min-width: 64rem)");
    const closeMenu = () => setMobileMenuOpen(false);
    dialog.showModal();
    desktop.addEventListener("change", closeMenu);
    return () => {
      dialog.close();
      desktop.removeEventListener("change", closeMenu);
    };
  }, [mobileMenuOpen]);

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
        setError(getLocalizedApiError(err, "加载机构列表失败"));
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
      setError(getLocalizedApiError(err, "加载机构列表失败"));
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
      setError(getLocalizedApiError(err, "切换机构视角失败"));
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
      setError(getLocalizedApiError(err, "退出机构视角失败"));
    } finally {
      if (requestId === switchRequestIdRef.current) {
        setBusy(false);
        setSwitchingOrg(false);
      }
    }
  }, [actingOrg]);

  const spaces = useMemo(() => getVisibleRoleSpaces(user.role), [user.role]);
  const defaultSpace = useMemo(() => resolveActiveSpace(pathname, user.role), [pathname, user.role]);
  const [selectedSpace, setSelectedSpace] = useState<RoleSpaceId>(defaultSpace);

  useEffect(() => {
    setSelectedSpace(defaultSpace);
  }, [defaultSpace]);

  useEffect(() => {
    setMobileMenuOpen(false);
  }, [pathname]);

  const currentSpace = useMemo(
    () => spaces.find((s) => s.id === selectedSpace) ?? spaces[0],
    [spaces, selectedSpace],
  );

  const handleSpaceSwitch = useCallback(
    (nextSpaceId: RoleSpaceId) => {
      setSelectedSpace(nextSpaceId);
      setMobileMenuOpen(false);
      const target = spaces.find((s) => s.id === nextSpaceId);
      if (target && pathname !== target.homeHref) {
        router.push(target.homeHref);
      }
    },
    [spaces, pathname, router],
  );

  const activeItem = currentSpace?.items.find((item) => isNavItemActive(pathname, item));
  const sectionTitle = activeItem?.label ?? (
    pathname.startsWith("/profile/") ? "个人主页" :
    pathname.startsWith("/live/") ? "直播课堂" :
    pathname.startsWith("/classes/") && pathname.includes("/whiteboard-snapshots") ? "白板快照" :
    null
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

  if (bare) {
    return <ActingOrgContext.Provider value={contextValue}>{children}</ActingOrgContext.Provider>;
  }

  return (
    <ActingOrgContext.Provider value={contextValue}>
      <div
        className={`apple-surface-root flex ${
          fullBleed
            ? "min-h-dvh lg:h-dvh lg:max-h-dvh lg:overflow-hidden"
            : "min-h-screen"
        }`}
      >
        <motion.aside
          initial={false}
          animate={{ width: sidebarCollapsed ? 72 : 222 }}
          transition={APPLE_SPRING_DEFAULT}
          data-testid="app-sidebar"
          className="apple-glass-thick sticky top-0 hidden h-dvh shrink-0 flex-col border-r p-3 lg:flex"
        >
          <div className="flex h-11 shrink-0 items-center justify-center">
            <Link href={currentSpace?.homeHref ?? "/dashboard"} aria-label="Luogu Father"
              className={sidebarCollapsed ? "" : "w-full px-3"}>
              <BrandMark symbolOnly={sidebarCollapsed} />
            </Link>
          </div>

          {!sidebarCollapsed && spaces.length > 1 ? (
            <div
              role="group"
              aria-label="工作空间切换"
              data-testid="role-space-switcher"
              className="mt-4 flex gap-0.5 rounded-xl bg-[var(--apple-surface-secondary)] p-1"
            >
              {spaces.map((sp) => {
                const active = sp.id === currentSpace?.id;
                return (
                  <button
                    key={sp.id}
                    type="button"
                    data-testid={`role-space-btn-${sp.id}`}
                    aria-pressed={active}
                    onClick={() => handleSpaceSwitch(sp.id)}
                    className={`relative z-10 flex-1 cursor-pointer rounded-lg px-1 py-2 text-[13px] font-medium whitespace-nowrap transition-colors ${
                      active
                        ? "text-[var(--apple-ink)]"
                        : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                    }`}
                  >
                    {active ? (
                      <motion.span
                        layoutId="sidebar-space-pill"
                        transition={APPLE_SPRING_SNAPPY}
                        className="absolute inset-0 -z-10 rounded-lg bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                      />
                    ) : null}
                    {sp.label}
                  </button>
                );
              })}
            </div>
          ) : null}

          <nav aria-label="主导航" className="mt-6 flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto">
            {currentSpace?.items.map((item) => {
              const active = isNavItemActive(pathname, item);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={active ? "page" : undefined}
                  aria-label={item.label}
                  title={sidebarCollapsed ? item.label : undefined}
                  className={`relative isolate flex min-h-12 shrink-0 items-center gap-3.5 rounded-xl px-3.5 text-[15px] font-medium transition-colors ${
                    active
                      ? "font-semibold text-[var(--apple-blue)]"
                      : "text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
                  } ${sidebarCollapsed ? "justify-center px-0" : ""}`}
                >
                  {active ? (
                    <motion.span
                      layoutId="sidebar-active-item"
                      transition={APPLE_SPRING_SNAPPY}
                      className="absolute inset-0 -z-10 rounded-xl bg-[var(--apple-blue-soft)]"
                    />
                  ) : null}
                  <NavIcon name={item.icon} className="h-5 w-5 shrink-0" />
                  {!sidebarCollapsed ? <span className="truncate">{item.label}</span> : null}
                </Link>
              );
            })}
          </nav>

          <button
            type="button"
            data-testid="sidebar-collapse-btn"
            onClick={toggleSidebar}
            aria-label={sidebarCollapsed ? "展开侧边栏" : "收起侧边栏"}
            aria-expanded={!sidebarCollapsed}
            className="mt-3 flex h-12 shrink-0 cursor-pointer items-center gap-3 rounded-xl px-3.5 text-[14px] text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            {sidebarCollapsed ? (
              <PanelLeftOpen className="mx-auto h-5 w-5" strokeWidth={1.8} />
            ) : (
              <>
                <PanelLeftClose className="h-5 w-5" strokeWidth={1.8} />
                收起侧边栏
              </>
            )}
          </button>
        </motion.aside>

        <div
          className={`flex min-w-0 flex-1 flex-col ${
            fullBleed ? "lg:min-h-0 lg:overflow-hidden" : ""
          }`}
        >
          <header className="apple-glass-thick sticky top-0 z-30 flex h-16 shrink-0 items-center justify-between gap-3 border-b px-3 sm:px-7">
            <div className="flex min-w-0 items-center gap-2.5">
              <button
                type="button"
                onClick={() => setMobileMenuOpen((prev) => !prev)}
                aria-label="打开菜单"
                aria-expanded={mobileMenuOpen}
                aria-haspopup="dialog"
                className="cursor-pointer rounded-full p-2 text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)] lg:hidden"
              >
                <Menu className="h-5 w-5" strokeWidth={1.8} />
              </button>
              {sidebarCollapsed && spaces.length > 1 ? (
                <AppleSegmentedControl
                  className="max-lg:hidden!"
                  ariaLabel="工作空间切换"
                  manualActivation
                  layoutId="topbar-collapsed-space"
                  options={spaces.map((sp) => ({ value: sp.id, label: sp.label }))}
                  value={currentSpace?.id ?? spaces[0].id}
                  onChange={handleSpaceSwitch}
                />
              ) : null}
              <span className={`shrink-0 text-[14px] font-medium text-[var(--apple-ink-secondary)] ${sidebarCollapsed && spaces.length > 1 ? "lg:hidden" : ""}`}>
                {currentSpace?.label}
              </span>
              {sectionTitle ? (
                <>
                  <ChevronRight className="h-4 w-4 shrink-0 text-[var(--apple-ink-tertiary)]" aria-hidden />
                  <span className="truncate text-[15px] font-semibold">{sectionTitle}</span>
                </>
              ) : null}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <ThemeToggle />
              <AccountPopover user={user} />
            </div>
          </header>

          <ActingOrgCapsule compact={fullBleed} />

          {fullBleed ? (
            <main className="flex min-w-0 w-full flex-1 flex-col lg:min-h-0 lg:overflow-hidden">
              {children}
            </main>
          ) : (
            <main className="mx-auto w-full min-w-0 max-w-[1280px] flex-1 px-4 pt-5 pb-12 sm:px-7 sm:pt-7 xl:px-9">
              {children}
            </main>
          )}
        </div>

        <dialog
          ref={mobileMenu}
          aria-label="导航菜单"
          onCancel={() => setMobileMenuOpen(false)}
          onClick={() => setMobileMenuOpen(false)}
          className="fixed inset-0 m-0 h-dvh max-h-none w-full max-w-none bg-transparent p-0 text-[var(--apple-ink)] backdrop:bg-black/35 backdrop:backdrop-blur-sm"
        >
          {mobileMenuOpen ? (
            <motion.div
              initial={{ x: "-100%" }}
              animate={{ x: 0 }}
              transition={APPLE_SPRING_DEFAULT}
              onClick={(e) => e.stopPropagation()}
              className="apple-glass-thick flex h-full w-[min(300px,90vw)] flex-col border-r p-4"
            >
              <div className="mb-4 flex items-center justify-between">
                <BrandMark size="sm" />
                <button
                  type="button"
                  onClick={() => setMobileMenuOpen(false)}
                  aria-label="关闭菜单"
                  className="cursor-pointer rounded-full p-1.5 text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
                >
                  <X className="h-4 w-4" strokeWidth={1.8} />
                </button>
              </div>

              {spaces.length > 1 ? (
                <div className="mb-3 flex flex-wrap gap-1 rounded-2xl bg-[var(--apple-surface-secondary)] p-1">
                  {spaces.map((sp) => {
                    const active = sp.id === currentSpace?.id;
                    return (
                      <button
                        key={sp.id}
                        type="button"
                        aria-pressed={active}
                        onClick={() => handleSpaceSwitch(sp.id)}
                        className={`flex-1 cursor-pointer rounded-xl px-2.5 py-1.5 text-[12px] font-medium whitespace-nowrap transition-colors ${
                          active
                            ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                            : "text-[var(--apple-ink-secondary)]"
                        }`}
                      >
                        {sp.label}
                      </button>
                    );
                  })}
                </div>
              ) : null}

              <nav aria-label="移动端导航" className="flex flex-1 flex-col gap-1 overflow-y-auto">
                {currentSpace?.items.map((item) => {
                  const active = isNavItemActive(pathname, item);
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      aria-current={active ? "page" : undefined}
                      onClick={() => setMobileMenuOpen(false)}
                      className={`flex items-center gap-3 rounded-xl px-3 py-3.5 text-[15px] font-medium transition-colors ${
                        active
                          ? "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                          : "text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
                      }`}
                    >
                      <NavIcon name={item.icon} className="h-4 w-4 shrink-0" />
                      <span>{item.label}</span>
                    </Link>
                  );
                })}
              </nav>

              <div className="mt-4 flex items-center justify-between border-t border-[var(--apple-glass-border)] pt-3">
                <ThemeToggle />
                <AppleBadge tone="neutral">{ROLE_LABELS_ZH[user.role]}</AppleBadge>
              </div>
            </motion.div>
          ) : null}
        </dialog>
      </div>
    </ActingOrgContext.Provider>
  );
}
