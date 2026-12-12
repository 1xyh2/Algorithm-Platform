"use client";

import { motion } from "motion/react";
import { Download, ScrollText } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { AuditLogTable } from "@/components/AuditLogTable";
import { AppleButton, AppleCard, FilterToggle } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  buildAdminAuditLogsCsvUrl,
  fetchAdminAuditLogs,
  fetchAdminOrganizations,
  getLocalizedApiError,
  isAbortError,
  type AuditLogQueryParams,
} from "@/lib/api-client";
import type { AuditLogItem, OrganizationSummary } from "@/lib/types";

const PAGE_SIZE = 25;

const INPUT_CLASS =
  "h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]";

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

function orgStatusLabelZh(status: string): string {
  if (status === "active") return "正常";
  if (status === "suspended") return "已暂停";
  return "已归档";
}

export function AdminAuditLogsView() {
  const [orgs, setOrgs] = useState<OrganizationSummary[]>([]);
  const [items, setItems] = useState<AuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [filtersOpen, setFiltersOpen] = useState(false);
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
        setError(getLocalizedApiError(err, "加载审计日志失败"));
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
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="admin-audit-logs-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            全局审计日志
          </h1>
          <span className={consoleBadgeClass("neutral")}>只读账本</span>
        </div>
        <a
          href={csvExportUrl}
          data-testid="admin-audit-export-csv"
          className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
        >
          <Download className="h-4 w-4" strokeWidth={1.8} />
          <span>导出表格</span>
        </a>
      </div>

      {error ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      <AppleCard>
        <form className="space-y-4" onSubmit={handleApplyFilters}>
          <div className="grid min-w-0 gap-3 sm:grid-cols-3">
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-org"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                所属机构
              </label>
              <select
                id="admin-audit-org"
                className={INPUT_CLASS}
                value={actingOrgIdInput}
                onChange={(e) => setActingOrgIdInput(e.target.value)}
              >
                <option value="">全部机构与平台</option>
                {orgs.map((org) => (
                  <option key={org.id} value={String(org.id)}>
                    {org.name} ({org.slug}) · {orgStatusLabelZh(org.status)}
                  </option>
                ))}
              </select>
            </div>
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-actor-id"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                操作者 ID
              </label>
              <input
                id="admin-audit-actor-id"
                className={`${INPUT_CLASS} apple-tabular font-mono`}
                inputMode="numeric"
                placeholder="输入用户 ID"
                value={actorUserIdInput}
                onChange={(e) => setActorUserIdInput(e.target.value)}
              />
            </div>
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-action"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                操作标识
              </label>
              <input
                id="admin-audit-action"
                className={`${INPUT_CLASS} font-mono`}
                placeholder="输入操作编码"
                value={actionInput}
                onChange={(e) => setActionInput(e.target.value)}
              />
            </div>
          </div>
          <div id="audit-filters" hidden={!filtersOpen} className="grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-target-type"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                目标类型
              </label>
              <input
                id="admin-audit-target-type"
                className={`${INPUT_CLASS} font-mono`}
                placeholder="输入目标类型"
                value={targetTypeInput}
                onChange={(e) => setTargetTypeInput(e.target.value)}
              />
            </div>
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-target-id"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                目标 ID
              </label>
              <input
                id="admin-audit-target-id"
                className={`${INPUT_CLASS} apple-tabular font-mono`}
                placeholder="输入目标 ID"
                value={targetIdInput}
                onChange={(e) => setTargetIdInput(e.target.value)}
              />
            </div>
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-from"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                开始时间
              </label>
              <input
                id="admin-audit-from"
                type="datetime-local"
                className={INPUT_CLASS}
                value={fromInput}
                onChange={(e) => setFromInput(e.target.value)}
              />
            </div>
            <div className="min-w-0 space-y-1.5">
              <label
                htmlFor="admin-audit-to"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                结束时间
              </label>
              <input
                id="admin-audit-to"
                type="datetime-local"
                className={INPUT_CLASS}
                value={toInput}
                onChange={(e) => setToInput(e.target.value)}
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <AppleButton
              type="submit"
              variant="primary"
              size="md"
              data-testid="admin-audit-filter-submit"
            >
              查询
            </AppleButton>
            <FilterToggle
              expanded={filtersOpen}
              aria-controls="audit-filters"
              count={[appliedFilters.target_type, appliedFilters.target_id, appliedFilters.from, appliedFilters.to].filter(Boolean).length}
              onToggle={() => setFiltersOpen(!filtersOpen)}
            />
            <AppleButton variant="ghost" onClick={handleResetFilters}>
              重置
            </AppleButton>
          </div>
        </form>
      </AppleCard>

      <AppleCard>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
            >
              <ScrollText className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              审计事件
            </h2>
            <span className={consoleBadgeClass("neutral")}>{total} 条</span>
          </div>
        </div>

        {loading ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载审计记录...</div>
        ) : items.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无匹配的审计事件
          </div>
        ) : (
          <>
            <AuditLogTable items={items} mode="admin" />

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
              <span className="apple-tabular text-[13px] text-[var(--apple-ink-secondary)]">
                第 {page} / {totalPages} 页
              </span>
              <div className="flex items-center gap-2">
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={page <= 1 || loading}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  上一页
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={page >= totalPages || loading}
                  onClick={() => setPage((p) => p + 1)}
                >
                  下一页
                </AppleButton>
              </div>
            </div>
          </>
        )}
      </AppleCard>
    </motion.div>
  );
}
