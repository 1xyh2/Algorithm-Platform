"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  Check,
  Clock,
  Copy,
  ExternalLink,
  Globe,
  HardDrive,
  Languages,
  SlidersHorizontal,
  Trophy,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  findChineseStatement,
  findOriginalStatement,
  hasDualBilingualStatements,
  isChineseLang,
  resolveDefaultStatementLang,
} from "@/lib/translation-domain";
import type { ProblemDetail } from "@/lib/types";

const DIFFICULTY_META: Record<
  string,
  { label: string; tone: "green" | "orange" | "red" | "neutral" }
> = {
  easy: { label: "简单", tone: "green" },
  medium: { label: "中等", tone: "orange" },
  hard: { label: "困难", tone: "red" },
};

const VISIBILITY_META: Record<
  string,
  { label: string; tone: "blue" | "purple" | "neutral" }
> = {
  private: { label: "私有", tone: "neutral" },
  org_only: { label: "机构题库", tone: "purple" },
  platform_public: { label: "公开题库", tone: "blue" },
};

const SOURCE_PLATFORM_LABEL: Record<string, string> = {
  local: "本地自建",
  luogu: "洛谷",
  codeforces: "CF",
  atcoder: "AT",
};

const LANGUAGE_LABELS: Record<string, string> = {
  cpp17: "C++17",
  cpp20: "C++20",
  go: "Go",
  java21: "Java 21",
  python3: "Python 3",
};

function formatLangTabLabel(lang: string, allLangs: string[]): string {
  const lower = lang.toLowerCase();
  if (allLangs.length > 1) {
    if (lower === "zh" || lower === "zh-cn") {
      return "中文译文";
    }
    if (lower === "en") {
      return "原题面 (EN)";
    }
    if (lower === "ja") {
      return "原题面 (JA)";
    }
  }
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

function formatMemoryMb(kb: number): string {
  const mb = kb / 1024;
  return Number.isInteger(mb) ? `${mb} MiB` : `${mb.toFixed(1)} MiB`;
}

interface ProblemStatementPanelProps {
  problem: ProblemDetail;
}

export function ProblemStatementPanel({ problem }: ProblemStatementPanelProps) {
  const langs = useMemo(() => problem.statements.map((s) => s.lang), [problem.statements]);
  const bilingualEnabled = isFeatureEnabled("aiBilingualTranslation");
  const originalStatement = useMemo(
    () => findOriginalStatement(problem.statements),
    [problem.statements],
  );
  const zhStatement = useMemo(
    () => findChineseStatement(problem.statements),
    [problem.statements],
  );
  const showDualOriginalToggle =
    bilingualEnabled && hasDualBilingualStatements(problem.statements);
  const defaultLang = useMemo(
    () => resolveDefaultStatementLang(problem.statements),
    [problem.statements],
  );
  const [selectedLang, setSelectedLang] = useState<string>(() => defaultLang);
  const [showLimitsDetail, setShowLimitsDetail] = useState(false);
  const [copiedIdx, setCopiedIdx] = useState<string | null>(null);

  useEffect(() => {
    setSelectedLang(defaultLang);
  }, [problem.id, defaultLang]);

  useEffect(() => {
    if (langs.length > 0 && !langs.includes(selectedLang)) {
      setSelectedLang(defaultLang);
    }
  }, [defaultLang, langs, selectedLang]);

  const activeStatement =
    problem.statements.find((stmt) => stmt.lang === selectedLang) ?? problem.statements[0] ?? null;
  const viewingChinese = activeStatement ? isChineseLang(activeStatement.lang) : false;

  const diff = DIFFICULTY_META[problem.difficulty] ?? {
    label: problem.difficulty,
    tone: "neutral" as const,
  };
  const vis = VISIBILITY_META[problem.visibility] ?? {
    label: problem.visibility,
    tone: "neutral" as const,
  };
  const sourceLabel = problem.source_platform
    ? (SOURCE_PLATFORM_LABEL[problem.source_platform] ?? problem.source_platform)
    : null;

  const handleCopy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIdx(key);
      window.setTimeout(() => setCopiedIdx((prev) => (prev === key ? null : prev)), 1500);
    } catch {
      setCopiedIdx(null);
    }
  };

  return (
    <article className="space-y-4" data-testid="problem-statement-panel">
      <AppleCard variant="elevated" className="space-y-3.5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <AppleBadge tone="blue" className="font-mono" data-testid="problem-code-badge">
                {problem.problem_code}
              </AppleBadge>
              {problem.user_status === "ac" ? (
                <AppleBadge tone="green" data-testid="problem-detail-user-status">
                  AC
                </AppleBadge>
              ) : problem.user_status === "attempted" ? (
                <AppleBadge tone="orange" data-testid="problem-detail-user-status">
                  尝试中
                </AppleBadge>
              ) : null}
              <AppleBadge tone={diff.tone}>{diff.label}</AppleBadge>
              <AppleBadge tone={vis.tone}>{vis.label}</AppleBadge>
              {problem.status !== "published" ? (
                <AppleBadge tone="orange">
                  {problem.status === "draft" ? "草稿" : "已归档"}
                </AppleBadge>
              ) : null}
              {!problem.has_test_bundle ? (
                <AppleBadge tone="red" data-testid="missing-test-data-badge">
                  缺少测试数据
                </AppleBadge>
              ) : null}
              {showDualOriginalToggle && activeStatement ? (
                viewingChinese ? (
                  <AppleBadge tone="blue" data-testid="statement-translation-badge">
                    {activeStatement.translation_source === "manual"
                      ? "中文译文 · 人工精修"
                      : "中文译文 · AI"}
                  </AppleBadge>
                ) : (
                  <AppleBadge tone="neutral" data-testid="statement-original-badge">
                    原题面 ({activeStatement.lang.toUpperCase()})
                  </AppleBadge>
                )
              ) : null}
              {showDualOriginalToggle && viewingChinese && activeStatement?.is_stale ? (
                <AppleBadge tone="orange" data-testid="statement-stale-reader-badge">
                  原题面已更新
                </AppleBadge>
              ) : null}
            </div>

            <h1
              data-testid="problem-detail-title"
              className="apple-heading text-[22px] font-semibold text-[var(--apple-ink)]"
            >
              {activeStatement ? activeStatement.title : problem.title}
            </h1>
          </div>

          {problem.statements.length > 1 ? (
            <div className="flex flex-wrap items-center gap-2">
              {showDualOriginalToggle && originalStatement && zhStatement ? (
                <AppleButton
                  variant="primary"
                  size="sm"
                  data-testid="toggle-original-statement-btn"
                  onClick={() =>
                    setSelectedLang(viewingChinese ? originalStatement.lang : zhStatement.lang)
                  }
                >
                  <Languages className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>{viewingChinese ? "查看原题面" : "返回中文译文"}</span>
                </AppleButton>
              ) : null}
              <div
                role="tablist"
                aria-label="题面语言切换"
                data-testid="statement-lang-toggle"
                className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
              >
                {problem.statements.map((stmt) => {
                  const active = stmt.lang === activeStatement?.lang;
                  return (
                    <button
                      key={stmt.lang}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-testid={`statement-lang-tab-${stmt.lang}`}
                      onClick={() => setSelectedLang(stmt.lang)}
                      className={`cursor-pointer rounded-full px-3 py-1 text-[12px] font-medium whitespace-nowrap transition-colors ${
                        active
                          ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                          : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                      }`}
                    >
                      {formatLangTabLabel(stmt.lang, langs)}
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-[var(--apple-glass-border)] pt-3 text-[13px] text-[var(--apple-ink-secondary)]">
          <span className="apple-tabular inline-flex items-center gap-1.5">
            <Clock className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>时间限制</span>
            <strong className="font-mono font-semibold text-[var(--apple-ink)]">
              {problem.time_limit_ms} ms
            </strong>
          </span>

          <span className="apple-tabular inline-flex items-center gap-1.5">
            <HardDrive className="h-3.5 w-3.5 text-[var(--apple-purple)]" strokeWidth={1.8} />
            <span>内存限制</span>
            <strong className="font-mono font-semibold text-[var(--apple-ink)]">
              {formatMemoryMb(problem.memory_limit_kb)}
            </strong>
          </span>

          {problem.strict_limits ? <AppleBadge tone="orange">严格 1x 限制</AppleBadge> : null}

          {problem.contest_series ? (
            <span className="apple-tabular inline-flex items-center gap-1.5">
              <Trophy className="h-3.5 w-3.5 text-[var(--apple-orange)]" strokeWidth={1.8} />
              <strong className="font-medium text-[var(--apple-ink)]">
                {problem.contest_series}
                {problem.contest_year ? ` ${problem.contest_year}` : ""}
              </strong>
            </span>
          ) : null}

          {sourceLabel ? (
            <span className="inline-flex items-center gap-1.5">
              <Globe className="h-3.5 w-3.5 text-[var(--apple-ink-tertiary)]" strokeWidth={1.8} />
              <span>
                {sourceLabel}
                {problem.external_id ? ` · ${problem.external_id}` : ""}
              </span>
            </span>
          ) : null}

          {problem.source_difficulty ? (
            <span className="apple-tabular">
              原站难度{" "}
              <strong className="font-mono text-[var(--apple-ink)]">
                {problem.source_difficulty}
              </strong>
            </span>
          ) : null}

          {problem.source_url ? (
            <a
              href={problem.source_url}
              target="_blank"
              rel="noopener noreferrer nofollow"
              className="inline-flex items-center gap-1 font-medium text-[var(--apple-blue)] hover:underline"
            >
              <span>原题链接</span>
              <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.8} />
            </a>
          ) : null}

          <AppleButton
            variant="ghost"
            size="sm"
            onClick={() => setShowLimitsDetail((v) => !v)}
            className="!h-7 !px-2.5 !text-[12px]"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>{showLimitsDetail ? "收起各语言限制" : "各语言限制"}</span>
          </AppleButton>
        </div>

        <AnimatePresence initial={false}>
          {showLimitsDetail ? (
            <motion.div
              key="limits-detail"
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={APPLE_SPRING_SNAPPY}
              className="overflow-hidden"
            >
              <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2">
                {Object.entries(problem.effective_limits).map(([lang, lim]) => (
                  <div
                    key={lang}
                    className="flex items-center justify-between rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-2 text-[12.5px]"
                  >
                    <span className="font-mono font-semibold text-[var(--apple-ink)]">
                      {LANGUAGE_LABELS[lang] ?? lang}
                    </span>
                    <span className="apple-tabular font-mono text-[var(--apple-ink-secondary)]">
                      {lim.time_limit_ms} ms / {formatMemoryMb(lim.memory_limit_kb)}
                    </span>
                  </div>
                ))}
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>

        {problem.tags.length > 0 ? (
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            {problem.tags.map((tag) => (
              <AppleBadge key={tag.id} tone="neutral">
                {tag.name}
              </AppleBadge>
            ))}
          </div>
        ) : null}
      </AppleCard>

      {activeStatement ? (
        <div className="space-y-4">
          <AppleCard variant="elevated" data-testid="problem-description-section" className="space-y-3">
            <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
              题目描述
            </h2>
            <MarkdownLatexRenderer
              content={activeStatement.description_md}
              emptyText="暂无题目描述"
            />
          </AppleCard>

          {activeStatement.input_format_md.trim() ? (
            <AppleCard variant="elevated" className="space-y-3">
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                输入格式
              </h2>
              <MarkdownLatexRenderer content={activeStatement.input_format_md} />
            </AppleCard>
          ) : null}

          {activeStatement.output_format_md.trim() ? (
            <AppleCard variant="elevated" className="space-y-3">
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                输出格式
              </h2>
              <MarkdownLatexRenderer content={activeStatement.output_format_md} />
            </AppleCard>
          ) : null}

          {activeStatement.samples.length > 0 ? (
            <AppleCard variant="elevated" className="space-y-3.5">
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                输入输出样例
              </h2>
              <div className="space-y-4">
                {activeStatement.samples.map((sample, idx) => (
                  <div
                    key={idx}
                    className="space-y-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/55 p-3.5"
                  >
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="apple-tabular text-[12.5px] font-semibold text-[var(--apple-ink)]">
                            样例输入 #{idx + 1}
                          </span>
                          <AppleButton
                            variant="ghost"
                            size="sm"
                            className="!h-7 !px-2.5 !text-[12px]"
                            onClick={() => void handleCopy(`in-${idx}`, sample.input)}
                          >
                            {copiedIdx === `in-${idx}` ? (
                              <Check className="h-3.5 w-3.5 text-[var(--apple-green)]" strokeWidth={2} />
                            ) : (
                              <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
                            )}
                            <span>{copiedIdx === `in-${idx}` ? "已复制" : "复制"}</span>
                          </AppleButton>
                        </div>
                        <pre className="m-0 max-h-60 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]">
                          {sample.input}
                        </pre>
                      </div>

                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="apple-tabular text-[12.5px] font-semibold text-[var(--apple-ink)]">
                            样例输出 #{idx + 1}
                          </span>
                          <AppleButton
                            variant="ghost"
                            size="sm"
                            className="!h-7 !px-2.5 !text-[12px]"
                            onClick={() => void handleCopy(`out-${idx}`, sample.output)}
                          >
                            {copiedIdx === `out-${idx}` ? (
                              <Check className="h-3.5 w-3.5 text-[var(--apple-green)]" strokeWidth={2} />
                            ) : (
                              <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
                            )}
                            <span>{copiedIdx === `out-${idx}` ? "已复制" : "复制"}</span>
                          </AppleButton>
                        </div>
                        <pre className="m-0 max-h-60 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)]">
                          {sample.output}
                        </pre>
                      </div>
                    </div>

                    {sample.explanation && sample.explanation.trim() ? (
                      <div className="space-y-1.5 border-t border-[var(--apple-glass-border)] pt-2.5">
                        <div
                          data-ui-meta
                          className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]"
                        >
                          样例说明
                        </div>
                        <MarkdownLatexRenderer content={sample.explanation} />
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
            </AppleCard>
          ) : null}

          {activeStatement.constraints_and_hints_md.trim() ? (
            <AppleCard variant="elevated" className="space-y-3">
              <h2 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                数据范围与提示
              </h2>
              <MarkdownLatexRenderer content={activeStatement.constraints_and_hints_md} />
            </AppleCard>
          ) : null}
        </div>
      ) : null}
    </article>
  );
}
