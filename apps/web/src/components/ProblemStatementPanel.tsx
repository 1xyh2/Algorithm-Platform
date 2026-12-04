"use client";

import { useEffect, useMemo, useState } from "react";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  findChineseStatement,
  findOriginalStatement,
  hasDualBilingualStatements,
  isChineseLang,
  resolveDefaultStatementLang,
} from "@/lib/translation-domain";
import type { ProblemDetail } from "@/lib/types";

const DIFFICULTY_META: Record<string, { label: string; badgeClass: string }> = {
  easy: { label: "Easy", badgeClass: "badge-success" },
  medium: { label: "Medium", badgeClass: "badge-warning" },
  hard: { label: "Hard", badgeClass: "badge-danger" },
};

const VISIBILITY_LABELS: Record<string, string> = {
  private: "Private",
  org_only: "Org Only",
  platform_public: "Platform Public",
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
      return "Original (EN)";
    }
    if (lower === "ja") {
      return "Original (JA)";
    }
  }
  if (lower === "zh" || lower === "zh-cn") {
    return "中文";
  }
  if (lower === "en") {
    return "English";
  }
  if (lower === "ja") {
    return "日本語";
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
    badgeClass: "",
  };

  const handleCopy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIdx(key);
      setTimeout(() => setCopiedIdx((prev) => (prev === key ? null : prev)), 1500);
    } catch {
      setCopiedIdx(null);
    }
  };

  return (
    <article className="problem-statement-panel" data-testid="problem-statement-panel">
      <div className="card">
        <div className="problem-detail-top">
          <div>
            <div className="row-actions" style={{ marginBottom: 8 }}>
              <span className="badge badge-accent mono" data-testid="problem-code-badge">
                {problem.problem_code}
              </span>
              {problem.user_status === "ac" ? (
                <span className="badge badge-success" data-testid="problem-detail-user-status">
                  AC
                </span>
              ) : problem.user_status === "attempted" ? (
                <span className="badge badge-warning" data-testid="problem-detail-user-status">
                  Attempted
                </span>
              ) : null}
              <span className={`badge ${diff.badgeClass}`}>{diff.label}</span>
              <span className="badge">{VISIBILITY_LABELS[problem.visibility] ?? problem.visibility}</span>
              {problem.status !== "published" ? (
                <span className="badge badge-warning">
                  {problem.status === "draft" ? "Draft" : "Archived"}
                </span>
              ) : null}
              {!problem.has_test_bundle ? (
                <span className="badge badge-danger" data-testid="missing-test-data-badge">
                  Missing Test Data
                </span>
              ) : null}
              {showDualOriginalToggle && activeStatement ? (
                viewingChinese ? (
                  <span className="badge badge-accent" data-testid="statement-translation-badge">
                    {activeStatement.translation_source === "manual"
                      ? "中文译文 · 人工精修"
                      : "中文译文 · AI"}
                  </span>
                ) : (
                  <span className="badge" data-testid="statement-original-badge">
                    原题面 ({activeStatement.lang.toUpperCase()})
                  </span>
                )
              ) : null}
              {showDualOriginalToggle && viewingChinese && activeStatement?.is_stale ? (
                <span className="badge badge-warning" data-testid="statement-stale-reader-badge">
                  原题面已更新
                </span>
              ) : null}
            </div>
            <h1 className="page-title" data-testid="problem-detail-title">
              {activeStatement ? activeStatement.title : problem.title}
            </h1>
          </div>

          {problem.statements.length > 1 ? (
            <div className="row-actions" style={{ alignItems: "center" }}>
              {showDualOriginalToggle && originalStatement && zhStatement ? (
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  data-testid="toggle-original-statement-btn"
                  onClick={() =>
                    setSelectedLang(viewingChinese ? originalStatement.lang : zhStatement.lang)
                  }
                >
                  {viewingChinese
                    ? "查看原题面 / View Original"
                    : "返回中文译文 / Back to Chinese"}
                </button>
              ) : null}
              <div
                className="lang-toggle-group"
                role="tablist"
                aria-label="Statement language"
                data-testid="statement-lang-toggle"
              >
                {problem.statements.map((stmt) => (
                  <button
                    key={stmt.lang}
                    type="button"
                    role="tab"
                    aria-selected={stmt.lang === activeStatement?.lang}
                    data-testid={`statement-lang-tab-${stmt.lang}`}
                    className={`btn btn-sm ${
                      stmt.lang === activeStatement?.lang ? "btn-primary" : ""
                    }`}
                    onClick={() => setSelectedLang(stmt.lang)}
                  >
                    {formatLangTabLabel(stmt.lang, langs)}
                  </button>
                ))}
              </div>
            </div>
          ) : null}
        </div>

        <div className="problem-meta-strip">
          <span>
            <strong>Time Limit:</strong> {problem.time_limit_ms} ms
          </span>
          <span>
            <strong>Memory Limit:</strong> {formatMemoryMb(problem.memory_limit_kb)}
          </span>
          {problem.strict_limits ? <span className="badge">Strict 1x Limits</span> : null}
          {problem.contest_series ? (
            <span>
              <strong>Contest:</strong> {problem.contest_series}
              {problem.contest_year ? ` ${problem.contest_year}` : ""}
            </span>
          ) : null}
          {problem.source_platform ? (
            <span>
              <strong>Source:</strong> {problem.source_platform}
              {problem.external_id ? ` · ${problem.external_id}` : ""}
            </span>
          ) : null}
          {problem.source_difficulty ? (
            <span>
              <strong>Source Rating:</strong> {problem.source_difficulty}
            </span>
          ) : null}
          {problem.source_url ? (
            <a
              href={problem.source_url}
              target="_blank"
              rel="noopener noreferrer nofollow"
              className="text-link"
            >
              External Link
            </a>
          ) : null}
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => setShowLimitsDetail((v) => !v)}
          >
            {showLimitsDetail ? "Hide Language Limits" : "Language Limits"}
          </button>
        </div>

        {showLimitsDetail ? (
          <div className="limits-grid">
            {Object.entries(problem.effective_limits).map(([lang, lim]) => (
              <div key={lang} className="limit-chip">
                <span className="mono" style={{ fontWeight: 700 }}>
                  {LANGUAGE_LABELS[lang] ?? lang}
                </span>
                <span>
                  {lim.time_limit_ms} ms / {formatMemoryMb(lim.memory_limit_kb)}
                </span>
              </div>
            ))}
          </div>
        ) : null}

        {problem.tags.length > 0 ? (
          <div className="row-actions" style={{ marginTop: 12 }}>
            {problem.tags.map((tag) => (
              <span key={tag.id} className="badge">
                {tag.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>

      {activeStatement ? (
        <div className="section-stack" style={{ marginTop: 16 }}>
          <section className="card" data-testid="problem-description-section">
            <h2 className="section-heading">Problem Description</h2>
            <MarkdownLatexRenderer
              content={activeStatement.description_md}
              emptyText="No description provided."
            />
          </section>

          {activeStatement.input_format_md.trim() ? (
            <section className="card">
              <h2 className="section-heading">Input Format</h2>
              <MarkdownLatexRenderer content={activeStatement.input_format_md} />
            </section>
          ) : null}

          {activeStatement.output_format_md.trim() ? (
            <section className="card">
              <h2 className="section-heading">Output Format</h2>
              <MarkdownLatexRenderer content={activeStatement.output_format_md} />
            </section>
          ) : null}

          {activeStatement.samples.length > 0 ? (
            <section className="card">
              <h2 className="section-heading">Samples</h2>
              <div className="section-stack" style={{ gap: 14 }}>
                {activeStatement.samples.map((sample, idx) => (
                  <div key={idx} className="sample-block">
                    <div className="sample-grid">
                      <div className="sample-box">
                        <div className="sample-box-header">
                          <span>Sample Input #{idx + 1}</span>
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost"
                            onClick={() => void handleCopy(`in-${idx}`, sample.input)}
                          >
                            {copiedIdx === `in-${idx}` ? "Copied" : "Copy"}
                          </button>
                        </div>
                        <pre className="sample-pre mono">{sample.input}</pre>
                      </div>
                      <div className="sample-box">
                        <div className="sample-box-header">
                          <span>Sample Output #{idx + 1}</span>
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost"
                            onClick={() => void handleCopy(`out-${idx}`, sample.output)}
                          >
                            {copiedIdx === `out-${idx}` ? "Copied" : "Copy"}
                          </button>
                        </div>
                        <pre className="sample-pre mono">{sample.output}</pre>
                      </div>
                    </div>
                    {sample.explanation && sample.explanation.trim() ? (
                      <div className="sample-explanation">
                        <div className="muted-note" style={{ marginBottom: 4, fontWeight: 600 }}>
                          Explanation
                        </div>
                        <MarkdownLatexRenderer content={sample.explanation} />
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
            </section>
          ) : null}

          {activeStatement.constraints_and_hints_md.trim() ? (
            <section className="card">
              <h2 className="section-heading">Constraints & Hints</h2>
              <MarkdownLatexRenderer content={activeStatement.constraints_and_hints_md} />
            </section>
          ) : null}
        </div>
      ) : null}
    </article>
  );
}
