"use client";

import { ChevronDown } from "lucide-react";
import { useState } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { formatDateTime } from "@/lib/console-format";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import type { AuditLogItem, UserRole } from "@/lib/types";

type AuditMode = "admin" | "org";

function AuditRow({ row, mode }: { row: AuditLogItem; mode: AuditMode }) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = `${mode}-audit-details-${row.id}`;
  const fields = Object.entries(row.summary_json ?? {});

  return (
    <>
      <tr
        data-testid={`${mode}-audit-row-${row.id}`}
        className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
      >
        <td data-label="时间" className="apple-tabular px-3 py-3 text-[var(--apple-ink-secondary)]">
          <time dateTime={row.created_at}>{formatDateTime(row.created_at)}</time>
        </td>
        <td data-label="操作者" className="px-3 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono [overflow-wrap:anywhere]">
              {row.actor_username ?? `#${row.actor_user_id}`}
            </span>
            <AppleBadge tone={row.actor_role === "super_admin" ? "orange" : "neutral"}>
              {ROLE_LABELS_ZH[row.actor_role as UserRole] ?? row.actor_role}
            </AppleBadge>
          </div>
        </td>
        {mode === "admin" ? (
          <td data-label="所属范围" className="px-3 py-3 text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
            {row.acting_org_id === null ? (
              <AppleBadge tone="blue">平台级</AppleBadge>
            ) : row.acting_org_name ? (
              `${row.acting_org_name} (#${row.acting_org_id})`
            ) : (
              `#${row.acting_org_id}`
            )}
          </td>
        ) : null}
        <td data-cell="title" className="px-3 py-3 font-mono font-medium">
          {row.action}
          {mode === "admin" ? (
            <span className="ml-2 inline-block font-normal text-[var(--apple-ink-secondary)]">#{row.id}</span>
          ) : null}
        </td>
        <td data-label="目标" className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
          {row.target_type ? `${row.target_type}${row.target_id ? `:${row.target_id}` : ""}` : "—"}
        </td>
        <td data-label="来源 IP" className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
          {row.ip_address ?? "—"}
        </td>
        <td className="px-3 py-3 text-right">
          {fields.length > 0 ? (
            <AppleButton
              size="sm"
              variant="ghost"
              aria-label={`${expanded ? "收起" : "查看"}记录 #${row.id} 的详情`}
              aria-expanded={expanded}
              aria-controls={expanded ? detailsId : undefined}
              onClick={() => setExpanded(!expanded)}
            >
              {expanded ? "收起" : "详情"}
              <ChevronDown aria-hidden className={`h-4 w-4 ${expanded ? "rotate-180" : ""}`} />
            </AppleButton>
          ) : "—"}
        </td>
      </tr>
      {expanded ? (
        <tr id={detailsId} className="bg-[var(--apple-surface-secondary)]">
          <td colSpan={mode === "admin" ? 7 : 6} className="w-full px-4 py-3">
            <dl className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,200px),1fr))] gap-4 font-mono [overflow-wrap:anywhere]">
              {fields.map(([name, value]) => (
                <div key={name}>
                  <dt className="mb-1 text-[var(--apple-ink-secondary)]">{name}</dt>
                  <dd className="whitespace-pre-wrap">{typeof value === "string" ? value : JSON.stringify(value)}</dd>
                </div>
              ))}
            </dl>
          </td>
        </tr>
      ) : null}
    </>
  );
}

export function AuditLogTable({ items, mode }: { items: AuditLogItem[]; mode: AuditMode }) {
  return (
    <div className="@container/records max-h-[62dvh] overflow-auto">
      <table
        data-records="wide"
        data-testid={mode === "admin" ? "admin-audit-table" : "org-audit-logs-table"}
        className="w-full border-collapse text-left text-[13px]"
      >
        <thead>
          <tr className="border-b border-[var(--apple-glass-border)] font-semibold text-[var(--apple-ink-secondary)]">
            <th className="px-3 py-2.5">时间</th>
            <th className="px-3 py-2.5">操作者</th>
            {mode === "admin" ? <th className="px-3 py-2.5">所属范围</th> : null}
            <th className="px-3 py-2.5">操作</th>
            <th className="px-3 py-2.5">目标</th>
            <th className="px-3 py-2.5">来源 IP</th>
            <th className="px-3 py-2.5 text-right">详情</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[var(--apple-glass-border)]">
          {items.map((row) => <AuditRow key={row.id} row={row} mode={mode} />)}
        </tbody>
      </table>
    </div>
  );
}
