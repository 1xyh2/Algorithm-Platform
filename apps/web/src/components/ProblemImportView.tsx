"use client";

import { motion } from "motion/react";
import { ArrowLeft, Building2, FileUp, PackageCheck, Sparkles, Upload } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  getLocalizedApiError,
  importAdminProblems,
  importTeachProblems,
  isAbortError,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_BLUE_PILL_CLASS,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_PURPLE_PILL_CLASS,
} from "@/lib/console-contrast";
import { isFeatureEnabled } from "@/lib/feature-flags";
import type {
  ImportConflictPolicy,
  ProblemImportReport,
  ProblemVisibility,
} from "@/lib/types";

interface ProblemImportViewProps {
  mode: "teach" | "admin";
}

function importItemStatusZh(status: string): {
  label: string;
  tone: "green" | "blue" | "red" | "neutral";
} {
  if (status === "created") return { label: "新增", tone: "green" };
  if (status === "updated") return { label: "已更新", tone: "blue" };
  if (status === "failed") return { label: "失败", tone: "red" };
  return { label: "已跳过", tone: "neutral" };
}

function sourcePlatformZh(platform: string | null | undefined): string {
  if (!platform) return "—";
  if (platform === "local") return "自建";
  if (platform === "luogu") return "洛谷";
  if (platform === "codeforces") return "CF";
  if (platform === "atcoder") return "AT";
  return platform;
}

const SELECT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function ProblemImportView({ mode }: ProblemImportViewProps) {
  const { user, actingOrgId, actingOrg, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const requiresActingOrg = mode === "teach" && isSuperAdmin;
  const waitingForInitialOrg = requiresActingOrg && loadingOrgs;
  const needsActingOrg = requiresActingOrg && !loadingOrgs && actingOrgId === null;
  const targetOrgId = mode === "teach" && isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = `${mode}:${
    isSuperAdmin
      ? actingOrgId !== null
        ? `acting:${actingOrgId}`
        : "none"
      : `native:${user.org_id ?? "none"}`
  }`;

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [fileInputKey, setFileInputKey] = useState(0);
  const [onConflict, setOnConflict] = useState<ImportConflictPolicy>("skip");
  const [visibility, setVisibility] = useState<ProblemVisibility>(
    mode === "admin" ? "platform_public" : "org_only",
  );
  const [autoGenerateTests, setAutoGenerateTests] = useState(false);
  const [autoTranslate, setAutoTranslate] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<ProblemImportReport | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const scopeEpochRef = useRef(0);
  const prevScopeKeyRef = useRef(scopeKey);

  const abortInFlight = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
  }, []);

  const resetScopeState = useCallback(() => {
    scopeEpochRef.current += 1;
    abortInFlight();
    setSelectedFile(null);
    setFileInputKey((prev) => prev + 1);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    setOnConflict("skip");
    setAutoGenerateTests(false);
    setAutoTranslate(false);
    setVisibility(mode === "admin" ? "platform_public" : "org_only");
    setReport(null);
    setError(null);
    setSubmitting(false);
  }, [mode, abortInFlight]);

  useEffect(() => {
    if (prevScopeKeyRef.current === scopeKey) {
      return;
    }
    prevScopeKeyRef.current = scopeKey;
    resetScopeState();
  }, [scopeKey, resetScopeState]);

  useEffect(() => {
    if (!switchingOrg) {
      return;
    }
    resetScopeState();
  }, [switchingOrg, resetScopeState]);

  useEffect(() => {
    return () => {
      scopeEpochRef.current += 1;
      abortInFlight();
    };
  }, [abortInFlight]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (switchingOrg || waitingForInitialOrg || needsActingOrg) {
      return;
    }
    setError(null);
    setReport(null);

    if (!selectedFile) {
      setError("请先选择题目导入包文件");
      return;
    }
    if (mode === "admin" && visibility !== "platform_public" && actingOrgId === null) {
      setError("请先选择目标机构，或将可见范围切换为平台公开");
      return;
    }

    abortInFlight();
    const controller = new AbortController();
    controllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setSubmitting(true);

    try {
      const params = {
        file: selectedFile,
        onConflict,
        visibility,
        autoGenerateTests,
        autoTranslate,
      };
      const result =
        mode === "admin"
          ? await importAdminProblems(params, actingOrgId, controller.signal)
          : await importTeachProblems(params, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setReport(result);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "题目导入失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  if (waitingForInitialOrg) {
    return <AppleCard>正在加载机构上下文...</AppleCard>;
  }

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="题目导入器" />;
  }

  const backHref = mode === "admin" ? "/admin/problems" : "/teach/problems";
  const orgName = actingOrg?.name ?? user.org_name;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid={`problem-import-${mode}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            {mode === "admin" ? "公开题库 · 题目导入器" : "题目导入器"}
          </h1>
          {mode === "teach" && orgName ? (
            <AppleBadge tone="blue">
              <Building2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{orgName}</span>
            </AppleBadge>
          ) : null}
        </div>

        <Link
          href={backHref}
          className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
        >
          <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
          <span>返回题目管理</span>
        </Link>
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="import-error-alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      <AppleCard>
        <div className="mb-4 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <FileUp className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              上传标准导入包（v1）
            </h2>
          </div>
          <AppleBadge tone="neutral">单次最多 100 题</AppleBadge>
        </div>

        <form className="space-y-4" onSubmit={(e) => void handleSubmit(e)}>
          <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-3">
            <div className="space-y-1.5">
              <label
                htmlFor="import-package-file"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                导入包文件（结构化文件或压缩包）
              </label>
              <input
                key={`import-file-${fileInputKey}`}
                ref={fileInputRef}
                id="import-package-file"
                type="file"
                accept=".json,.zip,application/json,application/zip"
                data-testid="import-file-input"
                onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
                className="w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-2 text-[13px] text-[var(--apple-ink)] file:mr-3 file:rounded-lg file:border-0 file:bg-[var(--apple-surface)] file:px-3 file:py-1 file:text-[13px] file:font-medium file:text-[var(--apple-ink)]"
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="import-on-conflict"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                重名冲突策略
              </label>
              <select
                id="import-on-conflict"
                value={onConflict}
                data-testid="import-on-conflict-select"
                onChange={(e) => setOnConflict(e.target.value as ImportConflictPolicy)}
                className={SELECT_CLASS}
              >
                <option value="skip">跳过已有题目（默认）</option>
                <option value="update_statement">仅更新题面（保留测试数据包与标签）</option>
              </select>
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="import-visibility"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                默认可见范围
              </label>
              <select
                id="import-visibility"
                value={visibility}
                data-testid="import-visibility-select"
                onChange={(e) => setVisibility(e.target.value as ProblemVisibility)}
                className={SELECT_CLASS}
              >
                {mode === "admin" ? (
                  <>
                    <option value="platform_public">平台公开</option>
                    {actingOrgId !== null ? (
                      <>
                        <option value="org_only">机构内公开（机构 #{actingOrgId}）</option>
                        <option value="private">私有题目（机构 #{actingOrgId}）</option>
                      </>
                    ) : null}
                  </>
                ) : (
                  <>
                    <option value="org_only">机构内公开</option>
                    <option value="private">仅作者可见</option>
                  </>
                )}
              </select>
            </div>
          </div>

          <div className="flex flex-col gap-2.5 rounded-2xl bg-[var(--apple-surface-secondary)] p-4">
            <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] text-[var(--apple-ink)]">
              <input
                type="checkbox"
                checked={autoGenerateTests}
                data-testid="import-auto-generate-checkbox"
                onChange={(e) => setAutoGenerateTests(e.target.checked)}
                className="h-4 w-4 rounded accent-[var(--apple-blue)]"
              />
              <span>对缺少测试数据包的题目触发自动生成测试数据（生成前保持草稿状态）</span>
            </label>

            <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] text-[var(--apple-ink)]">
              <input
                type="checkbox"
                checked={autoTranslate}
                data-testid="import-auto-translate-checkbox"
                onChange={(e) => setAutoTranslate(e.target.checked)}
                className="h-4 w-4 rounded accent-[var(--apple-blue)]"
              />
              <span>对非中文原题面自动发起 AI 中文翻译</span>
            </label>
          </div>

          <div>
            <AppleButton
              type="submit"
              variant="primary"
              size="md"
              disabled={submitting || switchingOrg}
              data-testid="import-submit-btn"
            >
              <Upload className="h-4 w-4" strokeWidth={1.8} />
              <span>{submitting ? "导入中..." : "开始导入"}</span>
            </AppleButton>
          </div>
        </form>
      </AppleCard>

      {report ? (
        <AppleCard data-testid="import-report-card" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
              >
                <PackageCheck className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                导入报告（共 {report.total} 题）
              </h2>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <AppleBadge tone="green" data-testid="import-count-created">
                新增 {report.created}
              </AppleBadge>
              <AppleBadge tone="blue" data-testid="import-count-updated">
                更新 {report.updated}
              </AppleBadge>
              <AppleBadge tone="neutral" data-testid="import-count-skipped">
                跳过 {report.skipped}
              </AppleBadge>
              <AppleBadge
                tone={report.failed > 0 ? "red" : "neutral"}
                data-testid="import-count-failed"
              >
                失败 {report.failed}
              </AppleBadge>
            </div>
          </div>

          {report.warnings.length > 0 ? (
            <div
              role="status"
              data-testid="import-warnings-box"
              className={`rounded-2xl px-4 py-3 text-[13.5px] ${CONSOLE_BANNER_TONES.orange}`}
            >
              <div className="font-semibold">非阻断警告</div>
              <ul className="mt-1.5 list-disc space-y-1 pl-5">
                {report.warnings.map((warn, idx) => (
                  <li key={idx}>{warn}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table
              data-testid="import-report-table"
              className="w-full min-w-[840px] border-collapse text-left text-[13px]"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="whitespace-nowrap px-3.5 py-2.5">#</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">来源 / 外部编号</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">题目标题</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">导入结果</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">测试数据</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">详情与提示</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {report.items.map((item) => {
                  const statusMeta = importItemStatusZh(item.status);
                  return (
                    <tr key={item.index} data-testid={`import-item-row-${item.index}`}>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono">{item.index + 1}</td>
                      <td className="px-3.5 py-2.5 font-mono text-[12.5px]">
                        {sourcePlatformZh(item.source_platform)}
                        {item.external_id ? ` · ${item.external_id}` : ""}
                      </td>
                      <td className="px-3.5 py-2.5 font-medium text-[var(--apple-ink)]">
                        {item.title ?? "—"}
                      </td>
                      <td className="px-3.5 py-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                          {item.translation_stale ? (
                            <AppleBadge tone="orange" data-testid={`import-item-stale-${item.index}`}>
                              译文过期
                            </AppleBadge>
                          ) : null}
                        </div>
                      </td>
                      <td className="px-3.5 py-2.5">
                        {item.status === "failed" ? (
                          "—"
                        ) : item.has_test_bundle ? (
                          <AppleBadge tone="green">
                            {item.bundle_version ? `数据包 v${item.bundle_version}` : "已就绪"}
                          </AppleBadge>
                        ) : (
                          <AppleBadge tone="orange">草稿（缺测试数据）</AppleBadge>
                        )}
                      </td>
                      <td className="px-3.5 py-2.5">
                        {item.error ? (
                          <span className={CONSOLE_ERROR_TEXT_CLASS}>
                            {item.error_code ? `[${item.error_code}] ` : ""}
                            {item.error}
                          </span>
                        ) : item.warnings.length > 0 ? (
                          <span className="text-[var(--apple-ink-secondary)]">
                            {item.warnings.join("；")}
                          </span>
                        ) : (
                          <span className="text-[var(--apple-ink-secondary)]">正常</span>
                        )}
                      </td>
                      <td className="whitespace-nowrap px-3.5 py-2.5">
                        {item.problem_code ? (
                          <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                            <Link
                              href={`/problems/${item.problem_code}`}
                              data-testid={`import-view-${item.problem_code}`}
                              className={`inline-flex h-7 shrink-0 items-center whitespace-nowrap rounded-full px-2.5 font-mono text-[12px] font-medium transition-colors ${CONSOLE_BLUE_PILL_CLASS}`}
                            >
                              {item.problem_code}
                            </Link>
                            <Link
                              href={`${backHref}?bundle=${encodeURIComponent(item.problem_code)}`}
                              data-testid={`import-manage-bundle-${item.problem_code}`}
                              className="inline-flex h-7 shrink-0 items-center whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
                            >
                              测试数据包
                            </Link>
                            {isFeatureEnabled("aiTestcaseGenerator") ? (
                              <Link
                                href={`${backHref}/${encodeURIComponent(item.problem_code)}/testdata`}
                                data-testid={`import-testdata-studio-${item.problem_code}`}
                                className={`inline-flex h-7 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 text-[12px] font-medium transition-colors ${CONSOLE_PURPLE_PILL_CLASS}`}
                              >
                                <Sparkles className="h-3 w-3" strokeWidth={1.8} />
                                <span>生成器</span>
                              </Link>
                            ) : null}
                          </div>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </AppleCard>
      ) : null}
    </motion.div>
  );
}
