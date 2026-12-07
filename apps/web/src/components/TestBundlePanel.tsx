"use client";

import { motion } from "motion/react";
import {
  CheckCircle2,
  Database,
  FileArchive,
  Send,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  fetchAdminProblemBundles,
  fetchTeachProblemBundles,
  getLocalizedApiError,
  isAbortError,
  publishAdminProblem,
  publishTeachProblem,
  uploadAdminProblemBundle,
  uploadTeachProblemBundle,
  verifyAdminProblemBundle,
  verifyTeachProblemBundle,
} from "@/lib/api-client";
import { CONSOLE_BANNER_TONES, CONSOLE_ICON_TONES } from "@/lib/console-contrast";
import { isFeatureEnabled } from "@/lib/feature-flags";
import type { CheckerMode, ProblemStatus, TestBundleListResponse } from "@/lib/types";

interface TestBundlePanelProps {
  mode: "teach" | "admin";
  problemCode: string;
  problemTitle: string;
  problemStatus: ProblemStatus;
  hasTestBundle: boolean;
  actingOrgId?: number | null;
  scopeKey: string;
  switchingOrg?: boolean;
  hideClose?: boolean;
  hideTestdataStudioLink?: boolean;
  onClose?: () => void;
  onProblemMutated: () => Promise<void>;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KiB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

function problemStatusZh(status: ProblemStatus): {
  label: string;
  tone: "green" | "orange" | "neutral";
} {
  if (status === "published") return { label: "已发布", tone: "green" };
  if (status === "draft") return { label: "草稿", tone: "orange" };
  return { label: "已归档", tone: "neutral" };
}

function checkerTypeZh(checker: string): string {
  if (checker === "standard") return "标准评测";
  if (checker === "float_tolerance") return "浮点误差评测";
  if (checker === "custom_spj") return "自定义评测 (SPJ)";
  return checker;
}

function provenanceZh(provenance: string): { label: string; tone: "blue" | "purple" | "neutral" } {
  if (provenance === "ai_generated") return { label: "AI 生成", tone: "purple" };
  if (provenance === "imported") return { label: "批量导入", tone: "blue" };
  if (provenance === "manual") return { label: "手动上传", tone: "neutral" };
  return { label: provenance, tone: "neutral" };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TestBundlePanel({
  mode,
  problemCode,
  problemTitle,
  problemStatus,
  hasTestBundle,
  actingOrgId,
  scopeKey,
  switchingOrg = false,
  hideClose = false,
  hideTestdataStudioLink = false,
  onClose,
  onProblemMutated,
}: TestBundlePanelProps) {
  const [bundleList, setBundleList] = useState<TestBundleListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploadMode, setUploadMode] = useState<"zip" | "files">("zip");
  const [fileInputKey, setFileInputKey] = useState(0);
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [caseFiles, setCaseFiles] = useState<File[]>([]);
  const [checkerType, setCheckerType] = useState<CheckerMode>("standard");
  const [checkerEps, setCheckerEps] = useState("1e-6");
  const [spjFile, setSpjFile] = useState<File | null>(null);
  const [spjSource, setSpjSource] = useState("");
  const [subtasksJson, setSubtasksJson] = useState("");

  const [uploading, setUploading] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [verifyingBundleId, setVerifyingBundleId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [currentStatus, setCurrentStatus] = useState<ProblemStatus>(problemStatus);
  const [currentHasBundle, setCurrentHasBundle] = useState<boolean>(hasTestBundle);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const spjInputRef = useRef<HTMLInputElement | null>(null);
  const listControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const scopeEpochRef = useRef(0);

  const panelKey = `${scopeKey}:${problemCode}`;
  const prevPanelKeyRef = useRef(panelKey);

  useEffect(() => {
    setCurrentStatus(problemStatus);
    setCurrentHasBundle(hasTestBundle);
  }, [problemStatus, hasTestBundle]);

  const abortAll = useCallback(() => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
  }, []);

  const resetUploadDrafts = useCallback(() => {
    setUploadMode("zip");
    setZipFile(null);
    setCaseFiles([]);
    setCheckerType("standard");
    setCheckerEps("1e-6");
    setSpjFile(null);
    setSpjSource("");
    setSubtasksJson("");
    setFileInputKey((prev) => prev + 1);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    if (spjInputRef.current) {
      spjInputRef.current.value = "";
    }
  }, []);

  const loadBundles = useCallback(async () => {
    listControllerRef.current?.abort();
    const controller = new AbortController();
    listControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setLoading(true);
    try {
      const res =
        mode === "admin"
          ? await fetchAdminProblemBundles(problemCode, controller.signal)
          : await fetchTeachProblemBundles(problemCode, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setBundleList(res);
      setCurrentHasBundle(res.active_test_bundle_id !== null);
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "加载测试数据包列表失败"));
      setLoading(false);
    }
  }, [actingOrgId, mode, problemCode]);

  useEffect(() => {
    const panelChanged = prevPanelKeyRef.current !== panelKey;
    prevPanelKeyRef.current = panelKey;

    scopeEpochRef.current += 1;
    abortAll();
    setBundleList(null);
    setError(null);
    setFeedback(null);
    setUploading(false);
    setPublishing(false);
    setVerifyingBundleId(null);
    if (panelChanged || switchingOrg) {
      resetUploadDrafts();
    }
    if (!switchingOrg) {
      void loadBundles();
    }
    return () => {
      scopeEpochRef.current += 1;
      abortAll();
    };
  }, [panelKey, switchingOrg, abortAll, loadBundles, resetUploadDrafts]);

  const handleUpload = async (event: FormEvent) => {
    event.preventDefault();
    if (switchingOrg) {
      return;
    }
    setError(null);
    setFeedback(null);

    if (uploadMode === "zip" && !zipFile) {
      setError("请先选择测试数据压缩包");
      return;
    }
    if (uploadMode === "files" && caseFiles.length === 0) {
      setError("请至少选择一组输入与输出测试点文件");
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setUploading(true);

    try {
      const params = {
        zipFile: uploadMode === "zip" ? zipFile : null,
        caseFiles: uploadMode === "files" ? caseFiles : undefined,
        checkerType,
        checkerEps,
        spjFile: checkerType === "custom_spj" ? spjFile : null,
        spjSource: checkerType === "custom_spj" ? spjSource : undefined,
        subtasksJson,
      };
      const created =
        mode === "admin"
          ? await uploadAdminProblemBundle(problemCode, params, controller.signal)
          : await uploadTeachProblemBundle(problemCode, params, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(
        `已上传不可变测试数据包 ${created.bundle_id} v${created.version}（共 ${created.testcase_count} 组测试点，${checkerTypeZh(created.checker_type)}）。`,
      );
      setCurrentHasBundle(true);
      setZipFile(null);
      setCaseFiles([]);
      setSpjFile(null);
      setFileInputKey((prev) => prev + 1);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      if (spjInputRef.current) {
        spjInputRef.current.value = "";
      }
      await loadBundles();
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "上传测试数据包失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setUploading(false);
      }
    }
  };

  const handlePublish = async () => {
    if (switchingOrg) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    setPublishing(true);
    try {
      const updated =
        mode === "admin"
          ? await publishAdminProblem(problemCode, controller.signal)
          : await publishTeachProblem(problemCode, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setCurrentStatus(updated.status);
      setFeedback(`已发布题目 ${updated.problem_code}，学生现在可以查看并提交评测。`);
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "发布题目失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setPublishing(false);
      }
    }
  };

  const handleVerifyBundle = async (bundleId: number) => {
    if (switchingOrg) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    setVerifyingBundleId(bundleId);
    try {
      const verified =
        mode === "admin"
          ? await verifyAdminProblemBundle(problemCode, bundleId, controller.signal)
          : await verifyTeachProblemBundle(problemCode, bundleId, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(
        `已完成测试数据包 v${verified.version} 人工核验${
          verified.verified_by_username ? `（核验人：${verified.verified_by_username}）` : ""
        }。`,
      );
      await loadBundles();
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "测试数据包核验失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setVerifyingBundleId(null);
      }
    }
  };

  const activeBundle =
    bundleList?.items.find((b) => b.id === bundleList.active_test_bundle_id) ?? null;
  const statusMeta = problemStatusZh(currentStatus);

  return (
    <AppleCard data-testid="test-bundle-panel" className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
          >
            <Database className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            测试数据包管理 · <span className="font-mono">{problemCode}</span>（{problemTitle}）
          </h2>
          <AppleBadge tone={statusMeta.tone} data-testid="bundle-problem-status">
            {statusMeta.label}
          </AppleBadge>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {currentStatus !== "published" ? (
            <AppleButton
              variant="primary"
              size="sm"
              disabled={publishing || switchingOrg}
              data-testid="bundle-publish-btn"
              onClick={() => void handlePublish()}
            >
              <Send className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{publishing ? "发布中..." : "发布题目"}</span>
            </AppleButton>
          ) : null}
          {!hideTestdataStudioLink && isFeatureEnabled("aiTestcaseGenerator") ? (
            <Link
              href={
                mode === "admin"
                  ? `/admin/problems/${problemCode}/testdata`
                  : `/teach/problems/${problemCode}/testdata`
              }
              data-testid="open-testdata-studio-link"
              className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
            >
              <Sparkles
                className="h-3.5 w-3.5 text-[#6b21a8] dark:text-[#d8b4fe]"
                strokeWidth={1.8}
              />
              <span>测试数据生成器</span>
            </Link>
          ) : null}
          {!hideClose && onClose ? (
            <AppleButton variant="ghost" size="sm" aria-label="关闭面板" onClick={onClose}>
              <X className="h-4 w-4" strokeWidth={1.8} />
            </AppleButton>
          ) : null}
        </div>
      </div>

      {!currentHasBundle && currentStatus === "draft" ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[13.5px] font-medium ${CONSOLE_BANNER_TONES.orange}`}
        >
          当前题目尚未绑定测试数据包，上传并生效后方可发布。
        </div>
      ) : null}

      {feedback ? (
        <div
          role="status"
          data-testid="bundle-feedback-alert"
          className={`rounded-2xl px-4 py-3 text-[13.5px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          data-testid="bundle-error-alert"
          className={`rounded-2xl px-4 py-3 text-[13.5px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      {activeBundle ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px]">
            <AppleBadge tone="green">当前生效 v{activeBundle.version}</AppleBadge>
            <span className="text-[var(--apple-ink-secondary)]">
              数据包：<strong className="font-mono text-[var(--apple-ink)]">{activeBundle.bundle_id}</strong>
            </span>
            <span className="text-[var(--apple-ink-secondary)]">
              评测方式：<strong className="text-[var(--apple-ink)]">{checkerTypeZh(activeBundle.checker_type)}</strong>
            </span>
            <span className="apple-tabular text-[var(--apple-ink-secondary)]">
              测试点：<strong className="font-mono text-[var(--apple-ink)]">{activeBundle.testcase_count}</strong>
            </span>
            <span className="apple-tabular text-[var(--apple-ink-secondary)]">
              体积：<strong className="font-mono text-[var(--apple-ink)]">{formatBytes(activeBundle.total_size_bytes)}</strong>
            </span>
            <span className="text-[var(--apple-ink-secondary)]">
              来源：<strong className="text-[var(--apple-ink)]">{provenanceZh(activeBundle.provenance).label}</strong>
            </span>
            <span className="text-[var(--apple-ink-secondary)]">
              摘要：<strong className="font-mono text-[var(--apple-ink)]">{activeBundle.manifest_sha256.slice(0, 12)}</strong>
            </span>
          </div>

          {activeBundle.verified_at ? (
            <AppleBadge tone="green" data-testid="active-bundle-verified-badge">
              <CheckCircle2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>
                已核验
                {activeBundle.verified_by_username ? ` · ${activeBundle.verified_by_username}` : ""}
              </span>
            </AppleBadge>
          ) : (
            <AppleButton
              variant="secondary"
              size="sm"
              disabled={verifyingBundleId !== null || switchingOrg}
              data-testid="verify-active-bundle-btn"
              onClick={() => void handleVerifyBundle(activeBundle.id)}
            >
              <ShieldCheck className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{verifyingBundleId === activeBundle.id ? "核验中..." : "标记已核验"}</span>
            </AppleButton>
          )}
        </div>
      ) : null}

      <form className="space-y-4" onSubmit={(e) => void handleUpload(e)}>
        <div
          role="tablist"
          aria-label="测试数据上传方式"
          className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
        >
          {(
            [
              { value: "zip", label: "压缩包上传", testId: "bundle-upload-mode-zip" },
              { value: "files", label: "逐个文件上传", testId: "bundle-upload-mode-files" },
            ] as const
          ).map((opt) => {
            const active = uploadMode === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={opt.testId}
                onClick={() => {
                  setUploadMode(opt.value);
                  if (opt.value === "zip") {
                    setCaseFiles([]);
                  } else {
                    setZipFile(null);
                  }
                  if (fileInputRef.current) {
                    fileInputRef.current.value = "";
                  }
                }}
                className={`relative z-10 cursor-pointer rounded-full px-3.5 py-1 text-[13px] font-medium transition-colors whitespace-nowrap ${
                  active
                    ? "text-[var(--apple-ink)]"
                    : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
                }`}
              >
                {active ? (
                  <motion.span
                    layoutId={`bundle-upload-mode-${problemCode}`}
                    transition={APPLE_SPRING_SNAPPY}
                    className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                  />
                ) : null}
                {opt.label}
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor="bundle-upload-input"
              className="block text-[13px] font-medium text-[var(--apple-ink)]"
            >
              {uploadMode === "zip"
                ? "测试数据压缩包（单文件 ≤ 16 MiB，总计 ≤ 64 MiB）"
                : "选择成对输入输出文件（单文件 ≤ 16 MiB，总计 ≤ 64 MiB）"}
            </label>
            <input
              key={`bundle-file-${uploadMode}-${fileInputKey}`}
              ref={fileInputRef}
              id="bundle-upload-input"
              type="file"
              accept={uploadMode === "zip" ? ".zip" : ".in,.out,.cpp"}
              multiple={uploadMode === "files"}
              data-testid="bundle-file-input"
              onChange={(e) => {
                const selected = Array.from(e.target.files ?? []);
                if (uploadMode === "zip") {
                  setZipFile(selected[0] ?? null);
                } else {
                  setCaseFiles(selected);
                }
              }}
              className="w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-2 text-[13px] text-[var(--apple-ink)] file:mr-3 file:rounded-lg file:border-0 file:bg-[var(--apple-surface)] file:px-3 file:py-1 file:text-[13px] file:font-medium file:text-[var(--apple-ink)]"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="bundle-checker-mode"
              className="block text-[13px] font-medium text-[var(--apple-ink)]"
            >
              评测方式
            </label>
            <select
              id="bundle-checker-mode"
              value={checkerType}
              data-testid="bundle-checker-select"
              onChange={(e) => setCheckerType(e.target.value as CheckerMode)}
              className={INPUT_CLASS}
            >
              <option value="standard">标准评测（自动忽略行末空白）</option>
              <option value="float_tolerance">浮点误差评测</option>
              <option value="custom_spj">自定义评测 (SPJ)</option>
            </select>
          </div>

          {checkerType === "float_tolerance" ? (
            <div className="space-y-1.5">
              <label
                htmlFor="bundle-checker-eps"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                允许误差阈值
              </label>
              <input
                id="bundle-checker-eps"
                value={checkerEps}
                placeholder="1e-6"
                data-testid="bundle-checker-eps-input"
                onChange={(e) => setCheckerEps(e.target.value)}
                className={`${INPUT_CLASS} apple-tabular font-mono`}
              />
            </div>
          ) : null}

          {checkerType === "custom_spj" ? (
            <div className="space-y-1.5">
              <label
                htmlFor="bundle-spj-file"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                自定义评测器源码文件（压缩包内已有时可留空）
              </label>
              <input
                key={`bundle-spj-${fileInputKey}`}
                ref={spjInputRef}
                id="bundle-spj-file"
                type="file"
                accept=".cpp,.cc,.cxx"
                data-testid="bundle-spj-file-input"
                onChange={(e) => setSpjFile(e.target.files?.[0] ?? null)}
                className="w-full cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 py-2 text-[13px] text-[var(--apple-ink)] file:mr-3 file:rounded-lg file:border-0 file:bg-[var(--apple-surface)] file:px-3 file:py-1 file:text-[13px] file:font-medium file:text-[var(--apple-ink)]"
              />
            </div>
          ) : null}
        </div>

        {checkerType === "custom_spj" ? (
          <div className="space-y-1.5">
            <label
              htmlFor="bundle-spj-source"
              className="block text-[13px] font-medium text-[var(--apple-ink)]"
            >
              或直接粘贴 C++ 自定义评测器源码
            </label>
            <textarea
              id="bundle-spj-source"
              rows={4}
              value={spjSource}
              placeholder="在此粘贴 C++ 自定义评测器代码"
              data-testid="bundle-spj-source-input"
              onChange={(e) => setSpjSource(e.target.value)}
              className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
            />
          </div>
        ) : null}

        <div className="space-y-1.5">
          <label
            htmlFor="bundle-subtasks-json"
            className="block text-[13px] font-medium text-[var(--apple-ink)]"
          >
            OI 子任务配置（可选，各子任务总分须为 100 且覆盖全部测试点）
          </label>
          <textarea
            id="bundle-subtasks-json"
            rows={3}
            value={subtasksJson}
            placeholder="留空则按单测试点均分；如需启用子任务，请粘贴子任务分值结构"
            data-testid="bundle-subtasks-input"
            onChange={(e) => setSubtasksJson(e.target.value)}
            className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
          />
        </div>

        <div>
          <AppleButton
            type="submit"
            variant="primary"
            size="md"
            disabled={uploading || switchingOrg}
            data-testid="bundle-upload-submit"
          >
            <Upload className="h-4 w-4" strokeWidth={1.8} />
            <span>{uploading ? "上传并校验中..." : "上传新版本测试数据包"}</span>
          </AppleButton>
        </div>
      </form>

      <div className="space-y-3 border-t border-[var(--apple-glass-border)] pt-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileArchive className="h-4 w-4 text-[var(--apple-ink-secondary)]" strokeWidth={1.8} />
            <h3 className="apple-heading text-[15px] font-semibold text-[var(--apple-ink)]">
              不可变版本历史
            </h3>
          </div>
          <AppleBadge tone="neutral">{bundleList?.items.length ?? 0}</AppleBadge>
        </div>

        {loading && !bundleList ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载数据包历史...</div>
        ) : !bundleList || bundleList.items.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无已上传的测试数据包版本
          </div>
        ) : (
          <div className="overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table
              data-testid="bundle-history-table"
              className="w-full min-w-[840px] border-collapse text-left text-[13px]"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="whitespace-nowrap px-3.5 py-2.5">版本</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">来源</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">评测方式</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">测试点</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">体积</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">校验摘要</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">核验状态</th>
                  <th className="whitespace-nowrap px-3.5 py-2.5">创建时间</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {bundleList.items.map((item) => {
                  const isActive = item.id === bundleList.active_test_bundle_id;
                  const prov = provenanceZh(item.provenance);
                  return (
                    <tr key={item.id} data-testid={`bundle-version-row-${item.version}`}>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono font-semibold">
                        <div className="flex items-center gap-1.5">
                          <span>v{item.version}</span>
                          {isActive ? <AppleBadge tone="green">当前生效</AppleBadge> : null}
                        </div>
                      </td>
                      <td className="px-3.5 py-2.5">
                        <AppleBadge tone={prov.tone}>{prov.label}</AppleBadge>
                      </td>
                      <td className="px-3.5 py-2.5">{checkerTypeZh(item.checker_type)}</td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono">
                        {item.testcase_count}
                      </td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono">
                        {formatBytes(item.total_size_bytes)}
                      </td>
                      <td className="px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {item.manifest_sha256.slice(0, 16)}
                      </td>
                      <td className="whitespace-nowrap px-3.5 py-2.5">
                        {item.verified_at ? (
                          <div className="flex flex-col gap-0.5">
                            <AppleBadge tone="green" data-testid={`bundle-verified-badge-${item.id}`}>
                              已核验
                              {item.verified_by_username ? ` · ${item.verified_by_username}` : ""}
                            </AppleBadge>
                            <span className="apple-tabular font-mono text-[11px] text-[var(--apple-ink-secondary)]">
                              {new Date(item.verified_at).toLocaleString("zh-CN")}
                            </span>
                          </div>
                        ) : (
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={verifyingBundleId !== null || switchingOrg}
                            data-testid={`bundle-verify-btn-${item.id}`}
                            onClick={() => void handleVerifyBundle(item.id)}
                          >
                            {verifyingBundleId === item.id ? "核验中..." : "核验"}
                          </AppleButton>
                        )}
                      </td>
                      <td className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {new Date(item.created_at).toLocaleString("zh-CN")}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </AppleCard>
  );
}
