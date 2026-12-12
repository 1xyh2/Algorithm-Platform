"use client";

import { motion } from "motion/react";
import { Building2, Compass, ShieldCheck, Users } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  fetchAdminContext,
  fetchOrgContext,
  fetchOrgMembers,
  fetchTeachContext,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
import { localizeApiError } from "@/lib/error-messages-zh";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import {
  hasRoleAtLeast,
  type AdminContextResponse,
  type OrgContextResponse,
  type TeachContextResponse,
  type UserSummary,
} from "@/lib/types";

function orgStatusMetaZh(status: string): { label: string; tone: "green" | "orange" | "red" } {
  if (status === "active") return { label: "正常", tone: "green" };
  if (status === "suspended") return { label: "已暂停", tone: "orange" };
  return { label: "已归档", tone: "red" };
}

function userStatusMetaZh(status: string): { label: string; tone: "green" | "red" } {
  if (status === "active") return { label: "正常", tone: "green" };
  return { label: "已停用", tone: "red" };
}

export function ActingOrgRequiredCard({ scopeLabel: _scopeLabel }: { scopeLabel?: string }) {
  const { organizations, loadingOrgs, busy, error, enterOrg } = useActingOrg();
  const [selectedOrgId, setSelectedOrgId] = useState<string>("");

  useEffect(() => {
    if (!selectedOrgId && organizations.length > 0) {
      setSelectedOrgId(String(organizations[0].id));
    }
  }, [organizations, selectedOrgId]);

  return (
    <AppleCard data-testid="acting-org-required-card" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <span
            className={`inline-flex h-10 w-10 items-center justify-center rounded-2xl ${CONSOLE_ICON_TONES.orange}`}
          >
            <Building2 className="h-5 w-5" strokeWidth={1.8} />
          </span>
          <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
            请选择目标机构
          </h2>
        </div>
        {organizations.length > 0 ? (
          <AppleBadge tone="neutral">{organizations.length} 家机构</AppleBadge>
        ) : null}
      </div>

      {error ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[13px] font-medium ${CONSOLE_BANNER_TONES.red}`}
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
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <select
              aria-label="目标机构"
              data-testid="acting-org-required-select"
              value={selectedOrgId}
              onChange={(e) => setSelectedOrgId(e.target.value)}
              className="h-10 min-w-[240px] max-w-[420px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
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

          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {organizations.map((org) => {
              const selected = String(org.id) === selectedOrgId;
              return (
                <button
                  key={org.id}
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    setSelectedOrgId(String(org.id));
                    void enterOrg(org.id);
                  }}
                  className={`flex cursor-pointer items-center justify-between gap-3 rounded-2xl border p-3.5 text-left transition-colors ${
                    selected
                      ? "border-[#b6d4fe] bg-[#e8f2ff] dark:border-[#1e4b7a] dark:bg-[#0d2847]"
                      : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                  }`}
                >
                  <div className="min-w-0">
                    <div className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                      {org.name}
                    </div>
                    <div
                      data-ui-meta=""
                      className="truncate font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                    >
                      {org.slug}
                    </div>
                  </div>
                  <AppleBadge tone={org.status === "active" ? "green" : "neutral"}>
                    {org.status === "active" ? "运行中" : org.status}
                  </AppleBadge>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </AppleCard>
  );
}

export function DashboardView() {
  const { user, actingOrg } = useActingOrg();

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          {user.display_name} 的工作台
        </h1>
        <span className={consoleBadgeClass("blue")}>{ROLE_LABELS_ZH[user.role]}</span>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">账号角色</div>
          <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
            {ROLE_LABELS_ZH[user.role]}
          </div>
          <div className="mt-1.5 text-[13px] text-[var(--apple-ink-secondary)]">
            {user.org_name ?? (actingOrg ? `${actingOrg.name}（代管）` : "平台范围")}
          </div>
        </AppleCard>

        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">默认编程语言</div>
          <div className="mt-2 font-mono text-[22px] font-semibold text-[var(--apple-ink)]">
            {user.preferred_language}
          </div>
          <div className="mt-1.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
            {user.username}
          </div>
        </AppleCard>

        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">快捷入口</div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <Link
              href="/problems"
              className="inline-flex h-8 items-center rounded-full bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              题库
            </Link>
            <Link
              href="/workspace"
              className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
            >
              在线编程
            </Link>
            {hasRoleAtLeast(user.role, "teacher") ? (
              <Link
                href="/teach"
                className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
              >
                教学空间
              </Link>
            ) : null}
            {hasRoleAtLeast(user.role, "org_admin") ? (
              <Link
                href="/org"
                className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
              >
                机构管理
              </Link>
            ) : null}
            {user.role === "super_admin" ? (
              <Link
                href="/admin"
                className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
              >
                平台管理
              </Link>
            ) : null}
          </div>
        </AppleCard>
      </div>
    </motion.div>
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
        setError(getLocalizedApiError(err, "教学上下文加载失败"));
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
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
        教学空间 · {section}
      </h1>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard data-testid="teach-context-loading">正在加载教学上下文...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard />
      ) : error ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : currentContext ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <AppleCard>
            <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前机构</div>
            <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
              {currentContext.organization.name}
            </div>
            <div className="mt-1.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
              {currentContext.organization.slug} · {currentContext.organization.timezone}
            </div>
          </AppleCard>
          <AppleCard>
            <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前权限范围</div>
            <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
              {ROLE_LABELS_ZH[currentContext.actor_role]}
            </div>
            <div className="apple-tabular mt-1.5 text-[13px] text-[var(--apple-ink-secondary)]">
              账号 #{currentContext.actor_user_id} ·{" "}
              {currentContext.is_acting_org ? "机构代管视角" : "本机构视角"}
            </div>
          </AppleCard>
        </div>
      ) : (
        <AppleCard data-testid="teach-context-loading">正在加载教学上下文...</AppleCard>
      )}
    </motion.div>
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
        setError(getLocalizedApiError(err, "机构上下文加载失败"));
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
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
        机构管理 · {section}
      </h1>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard />
      ) : error ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : currentData ? (
        <>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <AppleCard>
              <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">机构名称</div>
              <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
                {currentData.context.organization.name}
              </div>
              <div className="apple-tabular mt-1.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                ID {currentData.context.organization.id} · {currentData.context.organization.slug}
              </div>
            </AppleCard>
            <AppleCard>
              <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">机构成员</div>
              <div className="apple-tabular mt-2 text-[28px] font-semibold text-[var(--apple-ink)]">
                {currentData.context.member_count}
              </div>
            </AppleCard>
            <AppleCard>
              <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前操作者</div>
              <div className="apple-tabular mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
                #{currentData.context.actor_user_id}
              </div>
              <div className="mt-1.5 text-[13px] text-[var(--apple-ink-secondary)]">
                {ROLE_LABELS_ZH[currentData.context.actor_role]}
                {currentData.context.is_acting_org ? "（代管视角）" : ""}
              </div>
            </AppleCard>
          </div>

          <AppleCard>
            <div className="mb-4 flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
              >
                <Users className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                机构成员列表
              </h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-[13px]">
                <thead>
                  <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    <th className="px-3 py-2.5">ID</th>
                    <th className="px-3 py-2.5">用户名</th>
                    <th className="px-3 py-2.5">姓名</th>
                    <th className="px-3 py-2.5">角色</th>
                    <th className="px-3 py-2.5">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {currentData.members.map((member) => {
                    const statusMeta = userStatusMetaZh(member.status);
                    return (
                      <tr
                        key={member.id}
                        className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                      >
                        <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                          {member.id}
                        </td>
                        <td className="px-3 py-3 font-mono text-[var(--apple-ink)]">
                          {member.username}
                        </td>
                        <td className="px-3 py-3 text-[var(--apple-ink)]">{member.display_name}</td>
                        <td className="px-3 py-3">
                          <span className={consoleBadgeClass("blue")}>
                            {ROLE_LABELS_ZH[member.role]}
                          </span>
                        </td>
                        <td className="px-3 py-3">
                          <span className={consoleBadgeClass(statusMeta.tone)}>
                            {statusMeta.label}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </AppleCard>
        </>
      ) : (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      )}
    </motion.div>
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
        setCtxError(getLocalizedApiError(err, "平台上下文加载失败"));
      });

    return () => {
      controller.abort();
    };
  }, [actingOrgId]);

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
        平台管理 · {section}
      </h1>

      {error || ctxError ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error ?? ctxError}
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">机构数量</div>
          <div className="apple-tabular mt-2 text-[28px] font-semibold text-[var(--apple-ink)]">
            {adminCtx ? adminCtx.organization_count : organizations.length}
          </div>
        </AppleCard>

        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">全平台账号</div>
          <div className="apple-tabular mt-2 text-[28px] font-semibold text-[var(--apple-ink)]">
            {adminCtx ? adminCtx.user_count : "—"}
          </div>
        </AppleCard>

        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前代管机构</div>
          <div className="mt-2 truncate text-[22px] font-semibold text-[var(--apple-ink)]">
            {actingOrg ? actingOrg.name : "未选择"}
          </div>
        </AppleCard>
      </div>

      <AppleCard>
        <div className="mb-4 flex items-center gap-2.5">
          <span
            className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
          >
            <ShieldCheck className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            机构列表
          </h2>
        </div>
        {loadingOrgs ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载机构列表...</div>
        ) : organizations.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂未创建机构
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3 py-2.5">ID</th>
                  <th className="px-3 py-2.5">机构名称</th>
                  <th className="px-3 py-2.5">机构标识</th>
                  <th className="px-3 py-2.5">时区</th>
                  <th className="px-3 py-2.5">状态</th>
                  <th className="px-3 py-2.5">视角切换</th>
                </tr>
              </thead>
              <tbody>
                {organizations.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  const statusMeta = orgStatusMetaZh(org.status);
                  return (
                    <tr
                      key={org.id}
                      data-testid={`admin-org-row-${org.slug}`}
                      className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.id}
                      </td>
                      <td className="px-3 py-3 font-medium text-[var(--apple-ink)]">{org.name}</td>
                      <td className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.slug}
                      </td>
                      <td className="px-3 py-3 text-[var(--apple-ink-secondary)]">{org.timezone}</td>
                      <td className="px-3 py-3">
                        <span className={consoleBadgeClass(statusMeta.tone)}>
                          {statusMeta.label}
                        </span>
                      </td>
                      <td className="px-3 py-3">
                        {isActive ? (
                          <div className="flex items-center gap-2">
                            <span className={consoleBadgeClass("blue")}>当前视角</span>
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={busy}
                              onClick={() => void exitOrg()}
                            >
                              退出视角
                            </AppleButton>
                          </div>
                        ) : (
                          <AppleButton
                            variant="primary"
                            size="sm"
                            disabled={busy}
                            onClick={() => void enterOrg(org.id)}
                          >
                            进入视角
                          </AppleButton>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>
    </motion.div>
  );
}

export function ModuleShellView({ title }: { title: string; subtitle?: string }) {
  const { user, actingOrg } = useActingOrg();
  const orgLabel = user.org_name ?? (actingOrg ? `${actingOrg.name}（代管）` : "平台范围");

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex items-center gap-2.5">
        <span
          className={`inline-flex h-9 w-9 items-center justify-center rounded-2xl ${CONSOLE_ICON_TONES.blue}`}
        >
          <Compass className="h-5 w-5" strokeWidth={1.8} />
        </span>
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">{title}</h1>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前账号</div>
          <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">
            {user.display_name}
          </div>
          <div className="mt-1.5 flex items-center gap-2 text-[13px] text-[var(--apple-ink-secondary)]">
            <span className="font-mono">{user.username}</span>
            <span className={consoleBadgeClass("blue")}>{ROLE_LABELS_ZH[user.role]}</span>
          </div>
        </AppleCard>

        <AppleCard>
          <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">当前范围</div>
          <div className="mt-2 text-[22px] font-semibold text-[var(--apple-ink)]">{orgLabel}</div>
          <div className="mt-1.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
            {user.preferred_language}
          </div>
        </AppleCard>
      </div>
    </motion.div>
  );
}
