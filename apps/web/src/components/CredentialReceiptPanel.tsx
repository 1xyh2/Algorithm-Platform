"use client";

import { motion } from "motion/react";
import { Check, Copy, Download, KeyRound, X } from "lucide-react";
import { useState } from "react";

import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { consoleBadgeClass } from "@/lib/console-contrast";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import type { CredentialReceiptItem } from "@/lib/types";

export interface ReceiptPayload {
  title: string;
  subtitle?: string;
  items: CredentialReceiptItem[];
  csv: string;
  filename: string;
}

interface CredentialReceiptPanelProps {
  receipt: ReceiptPayload;
  onDismiss: () => void;
}

export function CredentialReceiptPanel({ receipt, onDismiss }: CredentialReceiptPanelProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(receipt.csv);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const handleDownload = () => {
    const blob = new Blob([receipt.csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = receipt.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <motion.section
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_SNAPPY}
      role="status"
      aria-live="polite"
      data-testid="credential-receipt-panel"
      className="min-w-0 rounded-[18px] border border-[#fed7aa] bg-[#fff3e0] p-4 shadow-[var(--apple-shadow-card)] sm:p-5 dark:border-[#7c2d12] dark:bg-[#3d230a]"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3 [overflow-wrap:anywhere]">
          <span className="mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl bg-[var(--apple-surface)] text-[#9a3412] shadow-[var(--apple-shadow-sm)] dark:text-[#fdba74]">
            <KeyRound className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                {receipt.title}
              </h2>
              <span className="inline-flex items-center gap-1 rounded-full border border-[#fed7aa] bg-white px-2.5 py-0.5 text-[12px] font-medium whitespace-nowrap text-[#9a3412] dark:border-[#7c2d12] dark:bg-[#1c1c1e] dark:text-[#fdba74]">
                仅展示一次
              </span>
            </div>
            <p className="text-[13px] font-medium text-[#9a3412] dark:text-[#fdba74]">
              {receipt.subtitle ?? "请立即保存或导出临时密码，关闭后无法再次查看明文。"}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <AppleButton
            variant="secondary"
            size="sm"
            onClick={() => void handleCopy()}
            data-testid="receipt-copy-btn"
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-[#146c2e] dark:text-[#6ee7b7]" strokeWidth={1.8} />
            ) : (
              <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
            )}
            <span>{copied ? "已复制" : "复制凭据"}</span>
          </AppleButton>
          <AppleButton
            variant="primary"
            size="sm"
            onClick={handleDownload}
            data-testid="receipt-download-btn"
          >
            <Download className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>下载凭据</span>
          </AppleButton>
          <AppleButton
            variant="ghost"
            size="sm"
            className="text-[#3a3a3c]! hover:bg-black/5! dark:text-[#e5e5ea]! dark:hover:bg-white/10!"
            onClick={onDismiss}
            data-testid="receipt-dismiss-btn"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>
      </div>

      <div className="@container/records mt-4 max-h-[55dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]">
        <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
          <thead>
            <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
              <th className="px-3.5 py-2.5">用户名</th>
              <th className="px-3.5 py-2.5">姓名</th>
              <th className="px-3.5 py-2.5">角色</th>
              <th className="px-3.5 py-2.5">临时密码</th>
              <th className="px-3.5 py-2.5">首次登录</th>
            </tr>
          </thead>
          <tbody>
            {receipt.items.map((item) => (
              <tr
                key={`${item.user_id}-${item.username}`}
                data-testid={`receipt-row-${item.username}`}
                className="border-b border-[var(--apple-glass-border)] last:border-b-0"
              >
                <td data-label="用户名" className="px-3.5 py-3 font-mono font-medium text-[var(--apple-ink)] [overflow-wrap:anywhere]">
                  {item.username}
                </td>
                <td data-cell="title" className="px-3.5 py-3 text-[var(--apple-ink)]">{item.display_name}</td>
                <td className="px-3.5 py-3">
                  <span className={consoleBadgeClass("blue")}>{ROLE_LABELS_ZH[item.role]}</span>
                </td>
                <td
                  data-label="临时密码"
                  className="apple-tabular select-all px-3.5 py-3 font-mono font-semibold text-[var(--apple-ink)] [overflow-wrap:anywhere]"
                  data-testid={`receipt-password-${item.username}`}
                >
                  {item.temporary_password}
                </td>
                <td className="px-3.5 py-3">
                  <span className={consoleBadgeClass("orange")}>须修改密码</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </motion.section>
  );
}
