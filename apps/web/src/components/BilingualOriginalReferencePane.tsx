"use client";

import { BookOpenText } from "lucide-react";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { AppleBadge } from "@/components/ui/ApplePrimitives";
import type { ProblemStatementPayload } from "@/lib/types";

interface BilingualOriginalReferencePaneProps {
  statement: ProblemStatementPayload;
}

function formatOriginalLangZh(lang: string): string {
  const lower = lang.trim().toLowerCase();
  if (lower === "zh" || lower === "zh-cn") {
    return "中文";
  }
  if (lower === "en") {
    return "英文 (EN)";
  }
  if (lower === "ja") {
    return "日文 (JA)";
  }
  return lang.toUpperCase();
}

export function BilingualOriginalReferencePane({
  statement,
}: BilingualOriginalReferencePaneProps) {
  return (
    <aside
      aria-label="原题面对照"
      data-testid="original-statement-reference"
      className="flex max-h-[820px] flex-col gap-4 overflow-y-auto rounded-[22px] border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/75 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-[14px] font-semibold text-[var(--apple-ink)]">
          <BookOpenText className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <span>原题面对照（{formatOriginalLangZh(statement.lang)}）</span>
        </div>
        <AppleBadge tone="blue">权威原题面</AppleBadge>
      </div>

      <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-3">
        <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
          题目名称
        </div>
        <div className="text-[15px] font-semibold text-[var(--apple-ink)]">
          {statement.title || "—"}
        </div>
      </div>

      <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-3">
        <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
          题目描述
        </div>
        <MarkdownLatexRenderer content={statement.description_md} emptyText="暂无描述" />
      </div>

      {statement.input_format_md.trim() ? (
        <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-3">
          <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
            输入格式
          </div>
          <MarkdownLatexRenderer content={statement.input_format_md} />
        </div>
      ) : null}

      {statement.output_format_md.trim() ? (
        <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-3">
          <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
            输出格式
          </div>
          <MarkdownLatexRenderer content={statement.output_format_md} />
        </div>
      ) : null}

      {statement.constraints_and_hints_md.trim() ? (
        <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-3">
          <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
            数据范围与提示
          </div>
          <MarkdownLatexRenderer content={statement.constraints_and_hints_md} />
        </div>
      ) : null}

      {statement.samples.length > 0 ? (
        <div className="space-y-2.5 border-t border-[var(--apple-glass-border)] pt-3">
          <div data-ui-meta className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
            样例数据（已锁定）
          </div>
          <div className="space-y-2.5">
            {statement.samples.map((sample, idx) => (
              <div
                key={idx}
                className="space-y-2 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] p-3"
              >
                <div
                  data-ui-meta
                  className="apple-tabular text-[12px] font-semibold text-[var(--apple-ink-secondary)]"
                >
                  样例 #{idx + 1}
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div className="space-y-1">
                    <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                      输入
                    </div>
                    <pre className="m-0 overflow-x-auto rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]">
                      {sample.input}
                    </pre>
                  </div>
                  <div className="space-y-1">
                    <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                      输出
                    </div>
                    <pre className="m-0 overflow-x-auto rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]">
                      {sample.output}
                    </pre>
                  </div>
                </div>
                {sample.explanation && sample.explanation.trim() ? (
                  <div className="border-t border-[var(--apple-glass-border)] pt-2">
                    <MarkdownLatexRenderer content={sample.explanation} />
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </aside>
  );
}
