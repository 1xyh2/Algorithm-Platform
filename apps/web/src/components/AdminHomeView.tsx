"use client";

import { motion } from "motion/react";
import { Activity, BookOpen, Building2, Compass, Cpu, Users } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { getLocalizedApiError, isAbortError } from "@/lib/api-client";
import { fetchAdminHome } from "@/lib/attendance-api";
import type { AdminHomeResponse, JudgeEngineStatus } from "@/lib/attendance-types";
import { localizeApiError } from "@/lib/error-messages-zh";
import { isFeatureEnabled } from "@/lib/feature-flags";
import type { OrgStatus } from "@/lib/types";

const JUDGE_DEPENDENCY_LABELS_ZH: Readonly<Record<string, string>> = {
  redis_mq: "消息队列",
  judge_sandbox: "评测沙箱",
  consumer: "任务消费",
};

function judgeStatusMetaZh(judge: JudgeEngineStatus): {
  label: string;
  tone: "green" | "orange" | "red";
} {
  if (judge.ready) {
    return { label: "已就绪", tone: "green" };
  }
  if (judge.status === "not_ready") {
    return { label: "未就绪", tone: "orange" };
  }
  return { label: "不可用", tone: "red" };
}

function judgeDependencyLabelZh(key: string): string {
  return JUDGE_DEPENDENCY_LABELS_ZH[key] ?? "核心依赖";
}

function orgStatusMetaZh(status: OrgStatus): {
  label: string;
  tone: "green" | "orange" | "neutral";
} {
  if (status === "active") {
    return { label: "运行中", tone: "green" };
  }
  if (status === "suspended") {
    return { label: "已暂停", tone: "orange" };
  }
  return { label: "已归档", tone: "neutral" };
}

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
        setHomeError(getLocalizedApiError(err, "平台总览加载失败"));
      });

    return () => controller.abort();
  }, [actingOrgId, loadingOrgs, switchingOrg]);

  const judge = adminHome?.judge_engine ?? null;
  const judgeMeta = judge ? judgeStatusMetaZh(judge) : null;
  const bannerError = error ? localizeApiError(error, "切换机构视角失败") : homeError;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          平台总览
        </h1>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/admin/orgs"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-3.5 text-[13px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.24)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <Building2 className="h-4 w-4" strokeWidth={1.8} />
            <span>机构管理</span>
          </Link>
          <Link
            href="/admin/problems"
            className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <BookOpen className="h-4 w-4" strokeWidth={1.8} />
            <span>公共题库</span>
          </Link>
          {isFeatureEnabled("systemAlertingOps") ? (
            <Link
              href="/admin/system"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
            >
              <Activity className="h-4 w-4" strokeWidth={1.8} />
              <span>系统健康</span>
            </Link>
          ) : null}
        </div>
      </div>

      {bannerError ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[14px] font-medium text-[var(--apple-red)]"
        >
          {bannerError}
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <AppleCard data-testid="admin-orgs-stat">
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
              运行中机构
            </span>
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Building2 className="h-4 w-4" strokeWidth={1.8} />
            </span>
          </div>
          <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
            {adminHome ? adminHome.active_organization_count : organizations.length}
          </div>
          <div className="mt-2.5">
            <AppleBadge tone="neutral">
              {adminHome ? `共 ${adminHome.total_organization_count} 家机构` : "加载中..."}
            </AppleBadge>
          </div>
        </AppleCard>

        <AppleCard data-testid="admin-problems-stat">
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
              公共题库
            </span>
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
              <BookOpen className="h-4 w-4" strokeWidth={1.8} />
            </span>
          </div>
          <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
            {adminHome ? adminHome.platform_public_problem_count : "—"}
          </div>
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            <AppleBadge tone="neutral">
              {adminHome
                ? `已发布 ${adminHome.published_platform_public_problem_count} · 总题数 ${adminHome.total_problem_count}`
                : "加载中..."}
            </AppleBadge>
          </div>
        </AppleCard>

        <AppleCard>
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
              账号总数
            </span>
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
              <Users className="h-4 w-4" strokeWidth={1.8} />
            </span>
          </div>
          <div className="apple-tabular text-[28px] font-semibold leading-tight text-[var(--apple-ink)]">
            {adminHome ? adminHome.user_count : "—"}
          </div>
          <div className="mt-2.5">
            <AppleBadge tone="neutral">全平台账号</AppleBadge>
          </div>
        </AppleCard>

        <AppleCard>
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] font-medium text-[var(--apple-ink-secondary)]">
              机构视角
            </span>
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${
                actingOrg
                  ? "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]"
                  : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]"
              }`}
            >
              <Compass className="h-4 w-4" strokeWidth={1.8} />
            </span>
          </div>
          <div className="truncate text-[20px] font-semibold text-[var(--apple-ink)]">
            {actingOrg ? actingOrg.name : "平台全局"}
          </div>
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <AppleBadge tone={actingOrg ? "orange" : "neutral"}>
              {actingOrg ? "已进入机构" : "未选择机构"}
            </AppleBadge>
            {actingOrg ? (
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={busy}
                onClick={() => void exitOrg()}
              >
                退出视角
              </AppleButton>
            ) : null}
          </div>
        </AppleCard>
      </div>

      <AppleCard data-testid="admin-judge-engine-card">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${
                judge?.ready
                  ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                  : judge
                    ? "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]"
                    : "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
              }`}
            >
              <Cpu className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              评测引擎
            </h2>
          </div>

          {judge && judgeMeta ? (
            <AppleBadge tone={judgeMeta.tone} data-testid="admin-judge-engine-status">
              {judgeMeta.label}
              {judge.latency_ms !== null ? ` · ${judge.latency_ms} ms` : ""}
            </AppleBadge>
          ) : (
            <AppleBadge tone="neutral">探测中...</AppleBadge>
          )}
        </div>

        {judge ? (
          <div className="space-y-4">
            {judge.error ? (
              <div
                role="status"
                className="rounded-2xl bg-[var(--apple-orange-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-orange)]"
              >
                {localizeApiError(judge.error, "评测引擎当前未就绪")}
              </div>
            ) : null}

            {Object.keys(judge.dependencies).length > 0 ? (
              <div className="flex flex-wrap items-center gap-2">
                {Object.entries(judge.dependencies).map(([dep, st]) => (
                  <AppleBadge key={dep} tone={st === "ok" ? "green" : "red"}>
                    {judgeDependencyLabelZh(dep)} · {st === "ok" ? "正常" : "异常"}
                  </AppleBadge>
                ))}
              </div>
            ) : null}

            <div>
              <div className="mb-2.5 text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                可用语言（{judge.languages.length}）
              </div>
              {judge.languages.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3 text-[13px] text-[var(--apple-ink-secondary)]"
                >
                  暂无可用评测语言
                </div>
              ) : (
                <div className="flex flex-wrap gap-2" data-testid="admin-judge-languages">
                  {judge.languages.map((lang) => (
                    <span
                      key={lang.id}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-1.5 font-mono text-[12px] font-medium text-[var(--apple-ink)]"
                    >
                      <span>{lang.id}</span>
                      <span className="font-sans text-[var(--apple-ink-secondary)]">
                        {lang.name}
                      </span>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-3.5 text-[14px] text-[var(--apple-ink-secondary)]">
            正在探测评测引擎状态...
          </div>
        )}
      </AppleCard>

      <AppleCard>
        <div className="mb-4 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Building2 className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              机构列表
            </h2>
          </div>
          <AppleBadge tone="neutral">{organizations.length} 家</AppleBadge>
        </div>

        {loadingOrgs ? (
          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]">
            正在加载机构列表...
          </div>
        ) : organizations.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无已创建机构
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                  <th className="pb-2.5 pr-3 font-medium">ID</th>
                  <th className="pb-2.5 pr-3 font-medium">名称</th>
                  <th className="pb-2.5 pr-3 font-medium">标识</th>
                  <th className="pb-2.5 pr-3 font-medium">时区</th>
                  <th className="pb-2.5 pr-3 font-medium">状态</th>
                  <th className="pb-2.5 font-medium">机构视角</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {organizations.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  const statusMeta = orgStatusMetaZh(org.status);
                  return (
                    <tr key={org.id} data-testid={`admin-org-row-${org.slug}`}>
                      <td className="apple-tabular py-3 pr-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.id}
                      </td>
                      <td className="py-3 pr-3 font-semibold text-[var(--apple-ink)]">
                        {org.name}
                      </td>
                      <td className="py-3 pr-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.slug}
                      </td>
                      <td className="py-3 pr-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {org.timezone}
                      </td>
                      <td className="py-3 pr-3">
                        <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                      </td>
                      <td className="py-3">
                        {isActive ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <AppleBadge tone="blue">当前视角</AppleBadge>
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
                            进入机构视角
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
