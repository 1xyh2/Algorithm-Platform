"use client";

import { motion } from "motion/react";
import { Check, Copy, Download, KeyRound, X } from "lucide-react";
import { useState } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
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
      className="rounded-[22px] border border-[var(--apple-orange)]/30 bg-[var(--apple-orange-soft)] p-5 shadow-[var(--apple-shadow-card)]"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl bg-[var(--apple-surface)] text-[var(--apple-orange)] shadow-[var(--apple-shadow-sm)]">
            <KeyRound className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                {receipt.title}
              </h2>
              <AppleBadge tone="orange">仅展示一次</AppleBadge>
            </div>
            <p className="text-[13px] font-medium text-[var(--apple-orange)]">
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
              <Check className="h-3.5 w-3.5 text-[var(--apple-green)]" strokeWidth={1.8} />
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
            onClick={onDismiss}
            data-testid="receipt-dismiss-btn"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>关闭</span>
          </AppleButton>
        </div>
      </div>

      <div className="mt-4 overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]">
        <table className="w-full border-collapse text-left text-[13px]">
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
                <td className="px-3.5 py-3 font-mono font-medium text-[var(--apple-ink)]">
                  {item.username}
                </td>
                <td className="px-3.5 py-3 text-[var(--apple-ink)]">{item.display_name}</td>
                <td className="px-3.5 py-3">
                  <AppleBadge tone="blue">{ROLE_LABELS_ZH[item.role]}</AppleBadge>
                </td>
                <td
                  className="apple-tabular select-all px-3.5 py-3 font-mono font-semibold text-[var(--apple-ink)]"
                  data-testid={`receipt-password-${item.username}`}
                >
                  {item.temporary_password}
                </td>
                <td className="px-3.5 py-3">
                  <AppleBadge tone="orange">须修改密码</AppleBadge>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </motion.section>
  );
}
