import type { ProblemStatement, TranslationStatusValue } from "./types.ts";

export function isChineseLang(lang: string | null | undefined): boolean {
  if (!lang) {
    return false;
  }
  const lower = lang.trim().toLowerCase();
  return lower === "zh" || lower === "zh-cn";
}

export function formatLanguageName(lang: string): string {
  const lower = lang.trim().toLowerCase();
  if (lower === "zh" || lower === "zh-cn") {
    return "中文 (ZH)";
  }
  if (lower === "en") {
    return "English (EN)";
  }
  if (lower === "ja") {
    return "日本語 (JA)";
  }
  return lang.toUpperCase();
}

export function findOriginalStatement<T extends { lang: string; is_original?: boolean }>(
  statements: readonly T[],
): T | null {
  if (statements.length === 0) {
    return null;
  }
  return statements.find((stmt) => stmt.is_original === true) ?? statements[0] ?? null;
}

export function findChineseStatement<T extends { lang: string }>(
  statements: readonly T[],
): T | null {
  return statements.find((stmt) => isChineseLang(stmt.lang)) ?? null;
}

export function hasForeignOriginal(
  statements: readonly Pick<ProblemStatement, "lang" | "is_original">[],
): boolean {
  const original = findOriginalStatement(statements);
  return original !== null && !isChineseLang(original.lang);
}

export function hasDualBilingualStatements(
  statements: readonly Pick<ProblemStatement, "lang" | "is_original">[],
): boolean {
  const original = findOriginalStatement(statements);
  const zh = findChineseStatement(statements);
  return original !== null && zh !== null && !isChineseLang(original.lang) && zh.lang !== original.lang;
}

export function resolveDefaultStatementLang(
  statements: readonly Pick<ProblemStatement, "lang" | "is_original">[],
): string {
  if (statements.length === 0) {
    return "zh";
  }
  const zh = findChineseStatement(statements);
  if (zh !== null) {
    return zh.lang;
  }
  const original = findOriginalStatement(statements);
  return original?.lang ?? statements[0].lang;
}

export function isActiveTranslationStatus(status: TranslationStatusValue | null | undefined): boolean {
  return status === "queued" || status === "running";
}

export function translationStatusLabel(status: TranslationStatusValue): string {
  switch (status) {
    case "idle":
      return "空闲 / Idle";
    case "queued":
      return "排队中 / Queued";
    case "running":
      return "翻译中 / Translating...";
    case "succeeded":
      return "已完成 / Succeeded";
    case "warning_draft":
      return "草稿待精修 / Warning Draft";
    case "failed":
      return "失败 / Failed";
  }
}

export function translationStatusBadgeClass(status: TranslationStatusValue): string {
  switch (status) {
    case "succeeded":
      return "badge badge-success";
    case "warning_draft":
      return "badge badge-warning";
    case "failed":
      return "badge badge-danger";
    case "queued":
    case "running":
      return "badge badge-accent";
    case "idle":
    default:
      return "badge";
  }
}
