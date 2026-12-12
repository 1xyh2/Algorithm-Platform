"use client";

import { motion } from "motion/react";
import {
  AlertTriangle,
  Archive,
  ArrowUpRight,
  BookOpen,
  Building2,
  Database,
  Eye,
  FileUp,
  Globe,
  Languages,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { SectionLinks } from "@/components/ui/SectionLinks";
import { useActingOrg } from "@/components/AppShell";
import { BilingualOriginalReferencePane } from "@/components/BilingualOriginalReferencePane";
import { EditProposalModal } from "@/components/EditProposalModal";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { PromotionRequestModal } from "@/components/PromotionRequestModal";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { TestBundlePanel } from "@/components/TestBundlePanel";
import { TopicTagManager } from "@/components/TopicTagManager";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  archiveAdminProblem,
  archiveTeachProblem,
  createAdminProblem,
  createTeachProblem,
  demoteAdminProblem,
  fetchAdminProblemDetail,
  fetchAdminProblemTranslationStatus,
  fetchAdminProblems,
  fetchTeachDataIssueReports,
  fetchTeachProblemDetail,
  fetchTeachProblemTranslationStatus,
  fetchTeachProblems,
  fetchTeachPromotedProblems,
  fetchTopicTags,
  getLocalizedApiError,
  isAbortError,
  publishAdminProblem,
  publishTeachProblem,
  restoreAdminProblem,
  restoreTeachProblem,
  triageTeachDataIssueReport,
  triggerAdminPracticeRejudge,
  triggerAdminProblemTranslation,
  triggerTeachProblemTranslation,
  updateAdminProblem,
  updateTeachProblem,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_PURPLE_PILL_CLASS,
} from "@/lib/console-contrast";
import { isFeatureEnabled } from "@/lib/feature-flags";
import {
  findChineseStatement,
  findOriginalStatement,
  isActiveTranslationStatus,
  isChineseLang,
} from "@/lib/translation-domain";
import type {
  DataIssueReasonCategory,
  DataIssueReportItem,
  DataIssueReportStatus,
  LanguageLimitOverride,
  ProblemCreatePayload,
  ProblemDetail,
  ProblemDifficulty,
  ProblemListItem,
  ProblemListResponse,
  ProblemSample,
  ProblemStatementPayload,
  ProblemStatus,
  ProblemVisibility,
  SourcePlatform,
  TopicTagSummary,
  TranslationSource,
  TranslationStatusResponse,
  TranslationStatusValue,
} from "@/lib/types";

interface ProblemManagerViewProps {
  mode: "teach" | "admin";
}

interface LoadedProblemManagerState {
  scopeKey: string;
  data: ProblemListResponse;
}

const OVERRIDE_LANGUAGES = [
  { key: "cpp17", label: "C++17", timeMult: 1.0, memMult: 1.0 },
  { key: "cpp20", label: "C++20", timeMult: 1.0, memMult: 1.0 },
  { key: "go", label: "Go", timeMult: 1.5, memMult: 1.0 },
  { key: "java21", label: "Java 21", timeMult: 2.0, memMult: 1.5 },
  { key: "python3", label: "Python 3", timeMult: 3.0, memMult: 1.5 },
] as const;

type SupportedLanguageKey = (typeof OVERRIDE_LANGUAGES)[number]["key"];
type LanguageOverrideFormState = Record<
  SupportedLanguageKey,
  { time_limit_ms: string; memory_limit_kb: string }
>;

const DATA_ISSUE_REASON_ZH: Readonly<Record<DataIssueReasonCategory, string>> = {
  wrong_output: "标准输出有误",
  invalid_input: "测试输入非法",
  time_limit: "时限过紧",
  spj_needed: "缺少自定义评测 (SPJ)",
  other: "其他数据问题",
};

function dataIssueStatusZh(status: DataIssueReportStatus): {
  label: string;
  tone: "orange" | "red" | "green" | "neutral";
} {
  if (status === "open") return { label: "待处理", tone: "orange" };
  if (status === "downgraded") return { label: "已降级", tone: "red" };
  if (status === "resolved") return { label: "已解决", tone: "green" };
  return { label: "已忽略", tone: "neutral" };
}

function problemStatusZh(status: ProblemStatus): {
  label: string;
  tone: "green" | "orange" | "neutral";
} {
  if (status === "published") return { label: "已发布", tone: "green" };
  if (status === "draft") return { label: "草稿", tone: "orange" };
  return { label: "已归档", tone: "neutral" };
}

function problemVisibilityZh(visibility: ProblemVisibility): {
  label: string;
  tone: "blue" | "purple" | "neutral";
} {
  if (visibility === "platform_public") return { label: "平台公开", tone: "blue" };
  if (visibility === "org_only") return { label: "机构内公开", tone: "purple" };
  return { label: "仅作者可见", tone: "neutral" };
}

function difficultyZh(difficulty: ProblemDifficulty): {
  label: string;
  tone: "green" | "orange" | "red";
} {
  if (difficulty === "easy") return { label: "简单", tone: "green" };
  if (difficulty === "hard") return { label: "困难", tone: "red" };
  return { label: "中等", tone: "orange" };
}

function statementLangZh(lang: string): string {
  const lower = lang.trim().toLowerCase();
  if (lower === "zh" || lower === "zh-cn") return "中文";
  if (lower === "en") return "英文";
  if (lower === "ja") return "日文";
  return lang.toUpperCase();
}

function translationStatusZh(status: TranslationStatusValue): {
  label: string;
  tone: "green" | "orange" | "red" | "blue" | "neutral";
} {
  switch (status) {
    case "idle":
      return { label: "空闲", tone: "neutral" };
    case "queued":
      return { label: "排队中", tone: "blue" };
    case "running":
      return { label: "翻译中", tone: "blue" };
    case "succeeded":
      return { label: "已完成", tone: "green" };
    case "warning_draft":
      return { label: "草稿待精修", tone: "orange" };
    case "failed":
      return { label: "翻译失败", tone: "red" };
  }
}

function buildStatementTestId(section: string, lang: string): string {
  return `stmt-${section}-${lang}`;
}

function emptyLanguageOverrides(): LanguageOverrideFormState {
  return {
    cpp17: { time_limit_ms: "", memory_limit_kb: "" },
    cpp20: { time_limit_ms: "", memory_limit_kb: "" },
    go: { time_limit_ms: "", memory_limit_kb: "" },
    java21: { time_limit_ms: "", memory_limit_kb: "" },
    python3: { time_limit_ms: "", memory_limit_kb: "" },
  };
}

function hydrateLanguageOverrides(
  raw: Record<string, LanguageLimitOverride> | null | undefined,
): LanguageOverrideFormState {
  const next = emptyLanguageOverrides();
  if (!raw) {
    return next;
  }
  for (const { key } of OVERRIDE_LANGUAGES) {
    const entry = raw[key];
    if (!entry) {
      continue;
    }
    if (entry.time_limit_ms != null) {
      next[key].time_limit_ms = String(entry.time_limit_ms);
    }
    if (entry.memory_limit_kb != null) {
      next[key].memory_limit_kb = String(entry.memory_limit_kb);
    }
  }
  return next;
}

function parseLanguageOverrides(state: LanguageOverrideFormState): {
  value: Record<string, LanguageLimitOverride> | null;
  error: string | null;
} {
  const out: Record<string, LanguageLimitOverride> = {};
  for (const { key, label } of OVERRIDE_LANGUAGES) {
    const rawTime = state[key].time_limit_ms.trim();
    const rawMem = state[key].memory_limit_kb.trim();
    const entry: LanguageLimitOverride = {};

    if (rawTime !== "") {
      if (!/^\d+$/.test(rawTime)) {
        return { value: null, error: `${label} 时间限制覆写须为整数（100–60000 ms）。` };
      }
      const parsedTime = Number.parseInt(rawTime, 10);
      if (parsedTime < 100 || parsedTime > 60000) {
        return {
          value: null,
          error: `${label} 时间限制覆写须在 100 至 60000 ms 之间。`,
        };
      }
      entry.time_limit_ms = parsedTime;
    }

    if (rawMem !== "") {
      if (!/^\d+$/.test(rawMem)) {
        return { value: null, error: `${label} 内存限制覆写须为整数（16384–4194304 KiB）。` };
      }
      const parsedMem = Number.parseInt(rawMem, 10);
      if (parsedMem < 16384 || parsedMem > 4194304) {
        return {
          value: null,
          error: `${label} 内存限制覆写须在 16384 至 4194304 KiB 之间。`,
        };
      }
      entry.memory_limit_kb = parsedMem;
    }

    if (entry.time_limit_ms !== undefined || entry.memory_limit_kb !== undefined) {
      out[key] = entry;
    }
  }
  return { value: Object.keys(out).length > 0 ? out : null, error: null };
}

function emptyStatement(lang: string): ProblemStatementPayload {
  return {
    lang,
    title: "",
    description_md: "",
    input_format_md: "",
    output_format_md: "",
    constraints_and_hints_md: "",
    samples: [{ input: "", output: "", explanation: "" }],
  };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function ProblemManagerView({ mode }: ProblemManagerViewProps) {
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

  const [adminTab, setAdminTab] = useState<"problems" | "tags">("problems");
  const [tags, setTags] = useState<TopicTagSummary[]>([]);
  const [loadedList, setLoadedList] = useState<LoadedProblemManagerState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<ProblemStatus | "">("");
  const [searchQuery, setSearchQuery] = useState("");
  const [missingDataOnly, setMissingDataOnly] = useState(false);

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingCode, setEditingCode] = useState<string | null>(null);
  const [bundleTargetCode, setBundleTargetCode] = useState<string | null>(null);
  const initialBundleParamConsumedRef = useRef(false);
  const initialEditParamConsumedRef = useRef(false);
  const [visibility, setVisibility] = useState<ProblemVisibility>(
    mode === "admin" ? "platform_public" : "org_only",
  );
  const [difficulty, setDifficulty] = useState<ProblemDifficulty>("medium");
  const [sourcePlatform, setSourcePlatform] = useState<SourcePlatform>("local");
  const [externalId, setExternalId] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [sourceDifficulty, setSourceDifficulty] = useState("");
  const [contestSeries, setContestSeries] = useState("");
  const [contestYear, setContestYear] = useState("");
  const [timeLimitMs, setTimeLimitMs] = useState("1000");
  const [memoryLimitKb, setMemoryLimitKb] = useState("262144");
  const [strictLimits, setStrictLimits] = useState(false);
  const [languageOverrides, setLanguageOverrides] = useState<LanguageOverrideFormState>(() =>
    emptyLanguageOverrides(),
  );
  const [selectedTagIds, setSelectedTagIds] = useState<number[]>([]);
  const [statements, setStatements] = useState<ProblemStatementPayload[]>([emptyStatement("zh")]);
  const [statementMeta, setStatementMeta] = useState<
    Record<
      string,
      { is_original: boolean; is_stale: boolean; translation_source: TranslationSource | null }
    >
  >({});
  const [dirtyLangs, setDirtyLangs] = useState<Record<string, boolean>>({});
  const [activeLang, setActiveLang] = useState("zh");
  const [showOriginalReference, setShowOriginalReference] = useState(true);

  const [translationStatus, setTranslationStatus] = useState<TranslationStatusResponse | null>(
    null,
  );
  const [translationTriggering, setTranslationTriggering] = useState(false);
  const [translationError, setTranslationError] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const governanceEnabled = isFeatureEnabled("problemGovernance");
  const [promotionTarget, setPromotionTarget] = useState<ProblemListItem | null>(null);
  const [proposalTarget, setProposalTarget] = useState<ProblemListItem | null>(null);
  const [promotedProblems, setPromotedProblems] = useState<ProblemListItem[]>([]);
  const [teachReports, setTeachReports] = useState<DataIssueReportItem[]>([]);
  const [govBusyKey, setGovBusyKey] = useState<string | null>(null);

  const reqIdRef = useRef(0);
  const detailReqIdRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const listControllerRef = useRef<AbortController | null>(null);
  const detailControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const translationStatusControllerRef = useRef<AbortController | null>(null);
  const translationTriggerControllerRef = useRef<AbortController | null>(null);
  const prevTranslationStatusRef = useRef<TranslationStatusValue | null>(null);
  const bilingualEnabled = isFeatureEnabled("aiBilingualTranslation");

  const abortAllRequests = useCallback(() => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    translationStatusControllerRef.current?.abort();
    translationStatusControllerRef.current = null;
    translationTriggerControllerRef.current?.abort();
    translationTriggerControllerRef.current = null;
  }, []);

  const resetEditorFields = useCallback(() => {
    setEditingCode(null);
    setVisibility(mode === "admin" ? "platform_public" : "org_only");
    setDifficulty("medium");
    setSourcePlatform("local");
    setExternalId("");
    setSourceUrl("");
    setSourceDifficulty("");
    setContestSeries("");
    setContestYear("");
    setTimeLimitMs("1000");
    setMemoryLimitKb("262144");
    setStrictLimits(false);
    setLanguageOverrides(emptyLanguageOverrides());
    setSelectedTagIds([]);
    setStatements([emptyStatement("zh")]);
    setStatementMeta({});
    setDirtyLangs({});
    setActiveLang("zh");
    setShowOriginalReference(true);
    setTranslationStatus(null);
    setTranslationTriggering(false);
    setTranslationError(null);
    prevTranslationStatusRef.current = null;
    setFormError(null);
  }, [mode]);

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAllRequests();
    setLoadedList(null);
    setEditorOpen(false);
    setBundleTargetCode(null);
    setPromotionTarget(null);
    setProposalTarget(null);
    setPromotedProblems([]);
    setTeachReports([]);
    resetEditorFields();
    setSubmitting(false);
    setError(null);
    setFeedback(null);
  }, [scopeKey, abortAllRequests, resetEditorFields]);

  useEffect(() => {
    if (!switchingOrg) {
      return;
    }
    scopeEpochRef.current += 1;
    abortAllRequests();
    setLoadedList(null);
    setEditorOpen(false);
    setBundleTargetCode(null);
    setPromotionTarget(null);
    setProposalTarget(null);
    setPromotedProblems([]);
    setTeachReports([]);
    resetEditorFields();
    setSubmitting(false);
    setError(null);
    setFeedback(null);
  }, [switchingOrg, abortAllRequests, resetEditorFields]);

  useEffect(() => {
    return () => {
      scopeEpochRef.current += 1;
      abortAllRequests();
    };
  }, [abortAllRequests]);

  useEffect(() => {
    const controller = new AbortController();
    fetchTopicTags(controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) {
          setTags(list);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [adminTab]);

  const loadList = useCallback(async () => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;

    const reqId = ++reqIdRef.current;
    const epoch = scopeEpochRef.current;

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoadedList(null);
      setError(null);
      setLoading(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    listControllerRef.current = controller;
    setLoading(true);
    setError(null);

    try {
      const params = {
        q: searchQuery.trim() || undefined,
        status: statusFilter || undefined,
        missing_test_data: missingDataOnly ? true : undefined,
        page_size: 50,
      };
      const res =
        mode === "admin"
          ? await fetchAdminProblems(params, controller.signal)
          : await fetchTeachProblems(params, targetOrgId, controller.signal);
      let nextPromoted: ProblemListItem[] = [];
      let nextTeachReports: DataIssueReportItem[] = [];
      if (mode === "teach" && governanceEnabled) {
        const [promotedRes, reportsRes] = await Promise.all([
          fetchTeachPromotedProblems({ page_size: 50 }, targetOrgId, controller.signal),
          fetchTeachDataIssueReports(
            { status: "open", page_size: 20 },
            targetOrgId,
            controller.signal,
          ),
        ]);
        nextPromoted = promotedRes.items;
        nextTeachReports = reportsRes.items;
      }
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current
      ) {
        return;
      }
      setLoadedList({ scopeKey, data: res });
      setPromotedProblems(nextPromoted);
      setTeachReports(nextTeachReports);
      setLoading(false);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setLoadedList(null);
      setError(getLocalizedApiError(err, "加载题目列表失败"));
      setLoading(false);
    }
  }, [
    governanceEnabled,
    missingDataOnly,
    mode,
    needsActingOrg,
    scopeKey,
    searchQuery,
    statusFilter,
    switchingOrg,
    targetOrgId,
    waitingForInitialOrg,
  ]);

  useEffect(() => {
    void loadList();
    return () => {
      listControllerRef.current?.abort();
      listControllerRef.current = null;
    };
  }, [loadList]);

  const listData =
    !waitingForInitialOrg &&
    !switchingOrg &&
    !needsActingOrg &&
    loadedList?.scopeKey === scopeKey
      ? loadedList.data
      : null;

  useEffect(() => {
    if (initialBundleParamConsumedRef.current || !listData) {
      return;
    }
    if (typeof window === "undefined") {
      return;
    }
    const requested = new URLSearchParams(window.location.search).get("bundle")?.trim();
    if (!requested) {
      initialBundleParamConsumedRef.current = true;
      return;
    }
    const matched = listData.items.find(
      (item) => item.problem_code.toUpperCase() === requested.toUpperCase(),
    );
    if (matched) {
      setBundleTargetCode(matched.problem_code);
      initialBundleParamConsumedRef.current = true;
    }
  }, [listData]);

  const activeBundleProblem = useMemo(() => {
    if (!bundleTargetCode || !listData) {
      return null;
    }
    return listData.items.find((item) => item.problem_code === bundleTargetCode) ?? null;
  }, [bundleTargetCode, listData]);

  const tagGroups = useMemo(() => {
    const categories = tags.filter((t) => t.parent_id === null);
    const byParent = new Map<number, TopicTagSummary[]>();
    for (const tag of tags) {
      if (tag.parent_id !== null) {
        const list = byParent.get(tag.parent_id) ?? [];
        list.push(tag);
        byParent.set(tag.parent_id, list);
      }
    }
    return categories.map((cat) => ({
      category: cat,
      children: byParent.get(cat.id) ?? [],
    }));
  }, [tags]);

  const hydrateStatementsFromDetail = useCallback(
    (detail: ProblemDetail, preferredLang?: string) => {
      const mapped: ProblemStatementPayload[] = detail.statements.map((stmt) => ({
        lang: stmt.lang,
        title: stmt.title,
        description_md: stmt.description_md,
        input_format_md: stmt.input_format_md,
        output_format_md: stmt.output_format_md,
        constraints_and_hints_md: stmt.constraints_and_hints_md,
        is_original: stmt.is_original,
        translation_source: stmt.translation_source ?? null,
        samples:
          stmt.samples.length > 0
            ? stmt.samples.map((s) => ({
                input: s.input,
                output: s.output,
                explanation: s.explanation ?? "",
              }))
            : [{ input: "", output: "", explanation: "" }],
      }));
      const meta: Record<
        string,
        { is_original: boolean; is_stale: boolean; translation_source: TranslationSource | null }
      > = {};
      for (const stmt of detail.statements) {
        meta[stmt.lang] = {
          is_original: Boolean(stmt.is_original),
          is_stale: Boolean(stmt.is_stale),
          translation_source: stmt.translation_source ?? null,
        };
      }
      setStatements(mapped.length > 0 ? mapped : [emptyStatement("zh")]);
      setStatementMeta(meta);
      setDirtyLangs({});
      if (preferredLang && mapped.some((s) => s.lang === preferredLang)) {
        setActiveLang(preferredLang);
      } else {
        setActiveLang(mapped[0]?.lang ?? "zh");
      }
    },
    [],
  );

  const loadTranslationStatus = useCallback(
    async (problemCode: string) => {
      if (!bilingualEnabled) {
        return;
      }
      translationStatusControllerRef.current?.abort();
      const controller = new AbortController();
      translationStatusControllerRef.current = controller;
      const epoch = scopeEpochRef.current;

      try {
        const nextStatus =
          mode === "admin"
            ? await fetchAdminProblemTranslationStatus(problemCode, controller.signal)
            : await fetchTeachProblemTranslationStatus(problemCode, targetOrgId, controller.signal);
        if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
          return;
        }
        const prevStatus = prevTranslationStatusRef.current;
        prevTranslationStatusRef.current = nextStatus.status;
        setTranslationStatus(nextStatus);
        setTranslationError(null);

        if (
          isActiveTranslationStatus(prevStatus) &&
          (nextStatus.status === "succeeded" || nextStatus.status === "warning_draft")
        ) {
          const refreshed =
            mode === "admin"
              ? await fetchAdminProblemDetail(problemCode, controller.signal)
              : await fetchTeachProblemDetail(problemCode, targetOrgId, controller.signal);
          if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
            return;
          }
          hydrateStatementsFromDetail(refreshed, "zh");
          setFeedback(
            nextStatus.status === "warning_draft"
              ? `AI 翻译草稿已生成（${refreshed.problem_code}），请根据校验提示精修后保存。`
              : `AI 中文译文已生成（${refreshed.problem_code}），可对照原题面进一步编辑。`,
          );
          void loadList();
        }
      } catch (err: unknown) {
        if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
          return;
        }
        setTranslationError(getLocalizedApiError(err, "获取翻译状态失败"));
      }
    },
    [bilingualEnabled, hydrateStatementsFromDetail, loadList, mode, targetOrgId],
  );

  const closeEditor = () => {
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    translationStatusControllerRef.current?.abort();
    translationStatusControllerRef.current = null;
    translationTriggerControllerRef.current?.abort();
    translationTriggerControllerRef.current = null;
    setEditorOpen(false);
    setEditingCode(null);
    setTranslationStatus(null);
    setTranslationError(null);
    prevTranslationStatusRef.current = null;
    setFormError(null);
  };

  const openCreateForm = () => {
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    translationStatusControllerRef.current?.abort();
    translationStatusControllerRef.current = null;
    resetEditorFields();
    setFeedback(null);
    setEditorOpen(true);
  };

  const openEditForm = useCallback(
    async (problemCode: string, preferredLang?: string) => {
      detailControllerRef.current?.abort();
      translationStatusControllerRef.current?.abort();
      const controller = new AbortController();
      detailControllerRef.current = controller;
      const detailReqId = ++detailReqIdRef.current;
      const epoch = scopeEpochRef.current;

      setFormError(null);
      setFeedback(null);
      setTranslationStatus(null);
      setTranslationError(null);
      prevTranslationStatusRef.current = null;
      try {
        const detail: ProblemDetail =
          mode === "admin"
            ? await fetchAdminProblemDetail(problemCode, controller.signal)
            : await fetchTeachProblemDetail(problemCode, targetOrgId, controller.signal);
        if (
          controller.signal.aborted ||
          detailReqId !== detailReqIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setEditingCode(detail.problem_code);
        setVisibility(detail.visibility);
        setDifficulty(detail.difficulty);
        setSourcePlatform((detail.source_platform as SourcePlatform) || "local");
        setExternalId(detail.external_id ?? "");
        setSourceUrl(detail.source_url ?? "");
        setSourceDifficulty(detail.source_difficulty ?? "");
        setContestSeries(detail.contest_series ?? "");
        setContestYear(detail.contest_year ? String(detail.contest_year) : "");
        setTimeLimitMs(String(detail.time_limit_ms));
        setMemoryLimitKb(String(detail.memory_limit_kb));
        setStrictLimits(detail.strict_limits);
        setLanguageOverrides(hydrateLanguageOverrides(detail.language_limit_overrides));
        setSelectedTagIds(detail.tags.map((t) => t.id));
        hydrateStatementsFromDetail(detail, preferredLang);
        setEditorOpen(true);

        const orig = findOriginalStatement(detail.statements);
        if (bilingualEnabled && orig && !isChineseLang(orig.lang)) {
          void loadTranslationStatus(detail.problem_code);
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          detailReqId !== detailReqIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(getLocalizedApiError(err, "加载题目详情失败"));
      }
    },
    [bilingualEnabled, hydrateStatementsFromDetail, loadTranslationStatus, mode, targetOrgId],
  );

  useEffect(() => {
    if (initialEditParamConsumedRef.current || !listData) {
      return;
    }
    if (typeof window === "undefined") {
      return;
    }
    const requested = new URLSearchParams(window.location.search).get("edit")?.trim();
    if (!requested) {
      initialEditParamConsumedRef.current = true;
      return;
    }
    const matched = listData.items.find(
      (item) => item.problem_code.toUpperCase() === requested.toUpperCase(),
    );
    if (matched) {
      initialEditParamConsumedRef.current = true;
      void openEditForm(matched.problem_code);
    }
  }, [listData, openEditForm]);

  useEffect(() => {
    if (
      !bilingualEnabled ||
      !editorOpen ||
      !editingCode ||
      switchingOrg ||
      !isActiveTranslationStatus(translationStatus?.status)
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadTranslationStatus(editingCode);
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [
    bilingualEnabled,
    editingCode,
    editorOpen,
    loadTranslationStatus,
    switchingOrg,
    translationStatus?.status,
  ]);

  const handleTriggerAiTranslation = async () => {
    if (!editingCode || switchingOrg) {
      return;
    }
    translationTriggerControllerRef.current?.abort();
    const controller = new AbortController();
    translationTriggerControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setTranslationTriggering(true);
    setTranslationError(null);
    setFeedback(null);
    try {
      const nextStatus =
        mode === "admin"
          ? await triggerAdminProblemTranslation(editingCode, controller.signal)
          : await triggerTeachProblemTranslation(editingCode, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      prevTranslationStatusRef.current = nextStatus.status;
      setTranslationStatus(nextStatus);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "发起 AI 翻译失败");
      setTranslationError(
        err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg,
      );
      void loadTranslationStatus(editingCode);
    } finally {
      if (epoch === scopeEpochRef.current) {
        setTranslationTriggering(false);
      }
    }
  };

  const updateLanguageOverride = (
    lang: SupportedLanguageKey,
    field: "time_limit_ms" | "memory_limit_kb",
    value: string,
  ) => {
    setLanguageOverrides((prev) => ({
      ...prev,
      [lang]: {
        ...prev[lang],
        [field]: value,
      },
    }));
  };

  const activeStatement =
    statements.find((s) => s.lang === activeLang) ?? statements[0] ?? emptyStatement("zh");
  const editorOriginalStatement = useMemo(() => findOriginalStatement(statements), [statements]);
  const editorZhStatement = useMemo(() => findChineseStatement(statements), [statements]);
  const isForeignOriginalProblem =
    editorOriginalStatement !== null && !isChineseLang(editorOriginalStatement.lang);
  const zhMeta = editorZhStatement ? statementMeta[editorZhStatement.lang] : undefined;
  const zhIsStale = Boolean(zhMeta?.is_stale || translationStatus?.zh_is_stale);

  const updateActiveStatement = (patch: Partial<ProblemStatementPayload>) => {
    setDirtyLangs((prev) => ({ ...prev, [activeStatement.lang]: true }));
    setStatements((prev) =>
      prev.map((stmt) => (stmt.lang === activeStatement.lang ? { ...stmt, ...patch } : stmt)),
    );
  };

  const addSecondLanguage = (lang: string) => {
    if (statements.some((s) => s.lang === lang)) {
      setActiveLang(lang);
      return;
    }
    const baseSamples =
      editorOriginalStatement && editorOriginalStatement.samples.length > 0
        ? editorOriginalStatement.samples.map((sample) => ({
            input: sample.input,
            output: sample.output,
            explanation: sample.explanation ?? "",
          }))
        : [{ input: "", output: "", explanation: "" }];
    setStatements((prev) => [...prev, { ...emptyStatement(lang), samples: baseSamples }]);
    setDirtyLangs((prev) => ({ ...prev, [lang]: true }));
    setActiveLang(lang);
  };

  const removeLanguage = (lang: string) => {
    if (statements.length <= 1 || statementMeta[lang]?.is_original) {
      return;
    }
    const next = statements.filter((s) => s.lang !== lang);
    setStatements(next);
    if (activeLang === lang) {
      setActiveLang(next[0].lang);
    }
  };

  const updateSample = (index: number, patch: Partial<ProblemSample>) => {
    const nextSamples = activeStatement.samples.map((sample, idx) =>
      idx === index ? { ...sample, ...patch } : sample,
    );
    updateActiveStatement({ samples: nextSamples });
  };

  const addSample = () => {
    updateActiveStatement({
      samples: [...activeStatement.samples, { input: "", output: "", explanation: "" }],
    });
  };

  const removeSample = (index: number) => {
    updateActiveStatement({
      samples: activeStatement.samples.filter((_, idx) => idx !== index),
    });
  };

  const toggleTagId = (tagId: number) => {
    setSelectedTagIds((prev) =>
      prev.includes(tagId) ? prev.filter((id) => id !== tagId) : [...prev, tagId],
    );
  };

  const handleSaveProblem = async (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    setFeedback(null);

    let serializedOverrides: Record<string, LanguageLimitOverride> | null = null;
    if (!strictLimits) {
      const parsed = parseLanguageOverrides(languageOverrides);
      if (parsed.error) {
        setFormError(parsed.error);
        return;
      }
      serializedOverrides = parsed.value;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setSubmitting(true);

    const cleanedStatements = statements.map((stmt) => {
      const meta = statementMeta[stmt.lang];
      const isOrig = meta ? meta.is_original : stmt.is_original;
      const editedOrStale = Boolean(dirtyLangs[stmt.lang]) || Boolean(meta?.is_stale);
      const resolvedTranslationSource: TranslationSource | null | undefined = isOrig
        ? undefined
        : editedOrStale
          ? "manual"
          : (meta?.translation_source ?? "manual");
      return {
        ...stmt,
        is_original: isOrig,
        translation_source: resolvedTranslationSource,
        title: stmt.title.trim(),
        samples: stmt.samples
          .filter((s) => s.input !== "" || s.output !== "" || (s.explanation ?? "").trim() !== "")
          .map((s) => ({
            input: s.input,
            output: s.output,
            explanation: s.explanation?.trim() ? s.explanation : null,
          })),
      };
    });

    const parsedYear = contestYear.trim() ? Number.parseInt(contestYear.trim(), 10) : null;
    const payload: ProblemCreatePayload = {
      visibility,
      difficulty,
      source_platform: sourcePlatform,
      external_id: externalId.trim() || null,
      source_url: sourceUrl.trim() || null,
      source_difficulty: sourceDifficulty.trim() || null,
      contest_series: contestSeries.trim() || null,
      contest_year: parsedYear,
      time_limit_ms: Number.parseInt(timeLimitMs, 10) || 1000,
      memory_limit_kb: Number.parseInt(memoryLimitKb, 10) || 262144,
      strict_limits: strictLimits,
      language_limit_overrides: serializedOverrides,
      tag_ids: selectedTagIds,
      statements: cleanedStatements,
    };

    try {
      let saved: ProblemDetail;
      if (editingCode) {
        saved =
          mode === "admin"
            ? await updateAdminProblem(editingCode, payload, controller.signal)
            : await updateTeachProblem(editingCode, payload, targetOrgId, controller.signal);
        if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
          return;
        }
        setFeedback(`已更新 ${saved.problem_code}（${saved.title}）。`);
      } else {
        saved =
          mode === "admin"
            ? await createAdminProblem(payload, controller.signal)
            : await createTeachProblem(payload, targetOrgId, controller.signal);
        if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
          return;
        }
        setFeedback(`已创建草稿题目 ${saved.problem_code}（${saved.title}）。`);
      }
      setEditorOpen(false);
      setEditingCode(null);
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setFormError(getLocalizedApiError(err, "保存题目失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handlePublish = async (problemCode: string) => {
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    try {
      const updated =
        mode === "admin"
          ? await publishAdminProblem(problemCode, controller.signal)
          : await publishTeachProblem(problemCode, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(`已发布题目 ${updated.problem_code}。`);
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg = getLocalizedApiError(err, "发布题目失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    }
  };

  const handleArchiveToggle = async (problemCode: string, currentStatus: ProblemStatus) => {
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    try {
      const updated =
        currentStatus === "archived"
          ? mode === "admin"
            ? await restoreAdminProblem(problemCode, controller.signal)
            : await restoreTeachProblem(problemCode, targetOrgId, controller.signal)
          : mode === "admin"
            ? await archiveAdminProblem(problemCode, controller.signal)
            : await archiveTeachProblem(problemCode, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(
        updated.status === "archived"
          ? `已归档题目 ${updated.problem_code}。`
          : `已将题目 ${updated.problem_code} 恢复为草稿。`,
      );
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "操作失败"));
    }
  };

  const handleAdminRejudge = async (problemCode: string) => {
    const key = `rejudge:${problemCode}`;
    setGovBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const res = await triggerAdminPracticeRejudge(problemCode);
      setFeedback(
        `已为 ${res.problem_code} 排队重测 ${res.queued_count} 条练习提交（数据包 v${res.bundle_version}）。`,
      );
    } catch (err: unknown) {
      const msg = getLocalizedApiError(err, "触发练习重测失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      setGovBusyKey(null);
    }
  };

  const handleAdminDemote = async (problemCode: string) => {
    const key = `demote:${problemCode}`;
    setGovBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      await demoteAdminProblem(problemCode);
      setFeedback(`已将 ${problemCode} 退回原机构私有题库。`);
      await loadList();
    } catch (err: unknown) {
      const msg = getLocalizedApiError(err, "退回题目失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      setGovBusyKey(null);
    }
  };

  const handleTeachReportTriage = async (
    rep: DataIssueReportItem,
    action: "downgrade" | "resolve" | "dismiss",
  ) => {
    const key = `teach-rep:${rep.id}`;
    setGovBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      await triageTeachDataIssueReport(rep.id, action, null, targetOrgId);
      setFeedback(
        action === "downgrade"
          ? `已根据数据报错 #${rep.id} 将 ${rep.problem_code} 降级为草稿。`
          : `已将数据报错 #${rep.id} 标记为${action === "resolve" ? "已解决" : "已忽略"}。`,
      );
      await loadList();
    } catch (err: unknown) {
      const msg = getLocalizedApiError(err, "处理数据报错失败");
      setError(err instanceof ApiClientError && err.code ? `${msg} (${err.code})` : msg);
    } finally {
      setGovBusyKey(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="题目管理" />;
  }

  const orgName = actingOrg?.name ?? user.org_name;
  const showBilingualSplit =
    bilingualEnabled &&
    isForeignOriginalProblem &&
    isChineseLang(activeStatement.lang) &&
    showOriginalReference &&
    editorOriginalStatement;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid={`problem-manager-${mode}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            {mode === "admin" ? "平台公开题库" : "题目管理"}
          </h1>
          {mode === "teach" && orgName ? (
            <AppleBadge tone="blue">
              <Building2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{orgName}</span>
            </AppleBadge>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {mode === "admin" ? (
            <div
              role="tablist"
              aria-label="公开题库管理视图"
              className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
            >
              {(
                [
                  { value: "problems", label: "题目列表", testId: undefined },
                  { value: "tags", label: "算法标签", testId: "admin-topic-tags-tab" },
                ] as const
              ).map((tab) => {
                const active = adminTab === tab.value;
                return (
                  <button
                    key={tab.value}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    data-testid={tab.testId}
                    onClick={() => setAdminTab(tab.value)}
                    className={`relative z-10 cursor-pointer rounded-full px-3.5 py-1 text-[13px] font-medium transition-colors whitespace-nowrap ${
                      active
                        ? "text-[var(--apple-ink)]"
                        : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
                    }`}
                  >
                    {active ? (
                      <motion.span
                        layoutId="admin-problem-bank-tabs"
                        transition={APPLE_SPRING_SNAPPY}
                        className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                      />
                    ) : null}
                    {tab.label}
                  </button>
                );
              })}
            </div>
          ) : null}

          {adminTab === "problems" ? (
            <>
              <Link
                href={mode === "admin" ? "/admin/problems/import" : "/teach/problems/import"}
                data-testid="import-problems-link"
                className="inline-flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[14px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
              >
                <FileUp className="h-4 w-4" strokeWidth={1.8} />
                <span>题目导入器</span>
              </Link>
              <AppleButton
                variant="primary"
                size="md"
                data-testid="create-problem-btn"
                onClick={openCreateForm}
              >
                <Plus className="h-4 w-4" strokeWidth={1.8} />
                <span>新建题目</span>
              </AppleButton>
            </>
          ) : null}
        </div>
      </div>

      {mode === "admin" && adminTab === "tags" ? (
        <TopicTagManager />
      ) : (
        <>
          {feedback ? (
            <div
              role="status"
              data-testid="problem-manager-feedback"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
            >
              {feedback}
            </div>
          ) : null}
          {error ? (
            <div
              role="alert"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
            >
              {error}
            </div>
          ) : null}

          {editorOpen ? (
            <AppleCard data-testid="problem-authoring-form" className="space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <Pencil className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    {editingCode ? `编辑题目 ${editingCode}` : "新建题目"}
                  </h2>
                </div>
                <AppleButton variant="secondary" size="sm" onClick={closeEditor}>
                  <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>关闭编辑器</span>
                </AppleButton>
              </div>

              {formError ? (
                <div
                  role="alert"
                  className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
                >
                  {formError}
                </div>
              ) : null}

              <form className="space-y-5" onSubmit={(e) => void handleSaveProblem(e)}>
                <SectionLinks
                  label="题目编辑区"
                  items={[
                    { id: "problem-info", label: "基本信息" },
                    { id: "problem-limits", label: "评测限制" },
                    { id: "problem-tags", label: "算法标签" },
                    { id: "problem-statement", label: "题面" },
                    { id: "problem-samples", label: "样例" },
                  ]}
                />
                <div id="problem-info" className="grid scroll-mt-20 grid-cols-2 gap-3.5 border-t border-[var(--apple-glass-border)] pt-5 lg:grid-cols-4">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-visibility"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      可见范围
                    </label>
                    <select
                      id="prob-visibility"
                      value={visibility}
                      data-testid="problem-visibility-select"
                      onChange={(e) => setVisibility(e.target.value as ProblemVisibility)}
                      className={INPUT_CLASS}
                    >
                      {mode === "admin" ? <option value="platform_public">平台公开</option> : null}
                      <option value="org_only">机构内公开</option>
                      <option value="private">仅作者可见</option>
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-difficulty"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      难度
                    </label>
                    <select
                      id="prob-difficulty"
                      value={difficulty}
                      data-testid="problem-difficulty-select"
                      onChange={(e) => setDifficulty(e.target.value as ProblemDifficulty)}
                      className={INPUT_CLASS}
                    >
                      <option value="easy">简单</option>
                      <option value="medium">中等</option>
                      <option value="hard">困难</option>
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-platform"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      题目来源
                    </label>
                    <select
                      id="prob-platform"
                      value={sourcePlatform}
                      onChange={(e) => setSourcePlatform(e.target.value as SourcePlatform)}
                      className={INPUT_CLASS}
                    >
                      <option value="local">自建题目</option>
                      <option value="luogu">洛谷</option>
                      <option value="codeforces">CF 题库</option>
                      <option value="atcoder">AT 题库</option>
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-external-id"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      原站编号（可选）
                    </label>
                    <input
                      id="prob-external-id"
                      value={externalId}
                      placeholder="如：P1000 / 1000A"
                      onChange={(e) => setExternalId(e.target.value)}
                      className={`${INPUT_CLASS} font-mono`}
                    />
                  </div>

                  <div className="col-span-2 space-y-1.5 lg:col-span-4">
                    <label
                      htmlFor="prob-source-url"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      原题链接（可选）
                    </label>
                    <input
                      id="prob-source-url"
                      value={sourceUrl}
                      placeholder="输入完整网页地址"
                      onChange={(e) => setSourceUrl(e.target.value)}
                      className={INPUT_CLASS}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-source-diff"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      原站难度（可选）
                    </label>
                    <input
                      id="prob-source-diff"
                      value={sourceDifficulty}
                      placeholder="如：CF 1400 / 普及-"
                      onChange={(e) => setSourceDifficulty(e.target.value)}
                      className={INPUT_CLASS}
                    />
                  </div>

                  <div className="space-y-1.5 lg:col-span-2">
                    <label
                      htmlFor="prob-series"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      赛事系列（可选）
                    </label>
                    <input
                      id="prob-series"
                      value={contestSeries}
                      placeholder="如：提高组 / 省选 / CF"
                      onChange={(e) => setContestSeries(e.target.value)}
                      className={INPUT_CLASS}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-year"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      年份（可选）
                    </label>
                    <input
                      id="prob-year"
                      type="number"
                      value={contestYear}
                      placeholder="2025"
                      onChange={(e) => setContestYear(e.target.value)}
                      className={`${INPUT_CLASS} apple-tabular font-mono`}
                    />
                  </div>
                </div>

                <div id="problem-limits" className="grid scroll-mt-20 grid-cols-2 gap-3.5 border-t border-[var(--apple-glass-border)] pt-5">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-time-limit"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      C++ 基准时限 (ms)
                    </label>
                    <input
                      id="prob-time-limit"
                      type="number"
                      min={100}
                      max={30000}
                      required
                      value={timeLimitMs}
                      onChange={(e) => setTimeLimitMs(e.target.value)}
                      className={`${INPUT_CLASS} apple-tabular font-mono`}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="prob-mem-limit"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      C++ 基准内存 (KiB)
                    </label>
                    <input
                      id="prob-mem-limit"
                      type="number"
                      min={16384}
                      max={2097152}
                      required
                      value={memoryLimitKb}
                      onChange={(e) => setMemoryLimitKb(e.target.value)}
                      className={`${INPUT_CLASS} apple-tabular font-mono`}
                    />
                  </div>
                </div>

                <label className="flex cursor-pointer items-center gap-2.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
                  <input
                    type="checkbox"
                    checked={strictLimits}
                    data-testid="problem-strict-limits-checkbox"
                    onChange={(e) => setStrictLimits(e.target.checked)}
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>全语言严格统一时空限制（关闭默认语言倍率）</span>
                </label>

                {!strictLimits ? (
                  <div
                    data-testid="language-limit-overrides-section"
                    className="space-y-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-4"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[13.5px] font-semibold text-[var(--apple-ink)]">
                        按编程语言设置限制（可选）
                      </span>
                      <AppleBadge tone="neutral">留空按默认倍率计算</AppleBadge>
                    </div>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-5">
                      {OVERRIDE_LANGUAGES.map((lang) => {
                        const baseTime = Number.parseInt(timeLimitMs, 10) || 1000;
                        const baseMem = Number.parseInt(memoryLimitKb, 10) || 262144;
                        const defaultTime = Math.round(baseTime * lang.timeMult);
                        const defaultMem = Math.round(baseMem * lang.memMult);
                        return (
                          <div
                            key={lang.key}
                            className="grid min-w-0 grid-cols-2 gap-2 md:grid-cols-1 [&>div:first-child]:col-span-full"
                          >
                            <div className="font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                              {lang.label}
                            </div>
                            <div className="space-y-1">
                              <label
                                htmlFor={`prob-override-${lang.key}-time`}
                                className="block text-[12px] text-[var(--apple-ink-secondary)]"
                              >
                                时限 (ms)
                              </label>
                              <input
                                id={`prob-override-${lang.key}-time`}
                                type="number"
                                min={100}
                                max={60000}
                                placeholder={String(defaultTime)}
                                data-testid={`override-${lang.key}-time`}
                                value={languageOverrides[lang.key].time_limit_ms}
                                onChange={(e) =>
                                  updateLanguageOverride(lang.key, "time_limit_ms", e.target.value)
                                }
                                className="apple-tabular h-8 w-full rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                              />
                            </div>
                            <div className="space-y-1">
                              <label
                                htmlFor={`prob-override-${lang.key}-memory`}
                                className="block text-[12px] text-[var(--apple-ink-secondary)]"
                              >
                                内存 (KiB)
                              </label>
                              <input
                                id={`prob-override-${lang.key}-memory`}
                                type="number"
                                min={16384}
                                max={4194304}
                                placeholder={String(defaultMem)}
                                data-testid={`override-${lang.key}-memory`}
                                value={languageOverrides[lang.key].memory_limit_kb}
                                onChange={(e) =>
                                  updateLanguageOverride(
                                    lang.key,
                                    "memory_limit_kb",
                                    e.target.value,
                                  )
                                }
                                className="apple-tabular h-8 w-full rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                              />
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                <div id="problem-tags" className="scroll-mt-20 space-y-3 border-t border-[var(--apple-glass-border)] pt-5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[16px] font-semibold text-[var(--apple-ink)]">
                      算法标签
                    </span>
                    <AppleBadge tone="blue">已选 {selectedTagIds.length}</AppleBadge>
                  </div>
                  <div className="max-h-64 space-y-4 overflow-y-auto p-1">
                    {tagGroups.map(({ category, children }) => (
                      <div key={category.id} className="space-y-2">
                        <div className="text-[12.5px] font-semibold text-[var(--apple-ink-secondary)]">
                          {category.name}
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {children.map((child) => {
                            const selected = selectedTagIds.includes(child.id);
                            return (
                              <button
                                key={child.id}
                                type="button"
                                onClick={() => toggleTagId(child.id)}
                                className={`cursor-pointer rounded-full px-3 py-1 text-[12.5px] font-medium transition-colors ${
                                  selected
                                    ? "bg-[var(--apple-blue-solid)] text-white"
                                    : "border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                                }`}
                              >
                                {child.name}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                <div id="problem-statement" className="scroll-mt-20 space-y-4 border-t border-[var(--apple-glass-border)] pt-5">
                  {editingCode && bilingualEnabled && isForeignOriginalProblem ? (
                    <div
                      data-testid="bilingual-translation-panel"
                      className="space-y-3 rounded-2xl border border-[#b6d4fe] bg-[#f0f7ff] p-4 dark:border-[#1e4b7a] dark:bg-[#0d2138]"
                    >
                      {zhIsStale ? (
                        <div
                          role="status"
                          data-testid="translation-stale-banner"
                          className={`space-y-2 rounded-2xl px-4 py-3 text-[13.5px] ${CONSOLE_BANNER_TONES.orange}`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2 font-semibold">
                              <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
                              <span>译文已过期</span>
                            </div>
                            <div className="flex flex-wrap items-center gap-2">
                              <AppleButton
                                variant="primary"
                                size="sm"
                                data-testid="stale-retranslate-btn"
                                disabled={
                                  translationTriggering ||
                                  isActiveTranslationStatus(translationStatus?.status) ||
                                  translationStatus?.llm_configured === false
                                }
                                onClick={() => void handleTriggerAiTranslation()}
                              >
                                重新 AI 翻译
                              </AppleButton>
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                data-testid="stale-edit-zh-btn"
                                onClick={() => {
                                  setActiveLang("zh");
                                  setShowOriginalReference(true);
                                }}
                              >
                                编辑中文译文
                              </AppleButton>
                            </div>
                          </div>
                          <div>
                            原题面（{statementLangZh(editorOriginalStatement.lang)}
                            ）已重新导入更新，当前中文译文已保留，请核对后重新翻译或保存精修。
                          </div>
                        </div>
                      ) : null}

                      <div className="flex flex-wrap items-center justify-between gap-2.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <AppleButton
                            variant="primary"
                            size="sm"
                            data-testid="one-click-ai-translate-btn"
                            disabled={
                              translationTriggering ||
                              isActiveTranslationStatus(translationStatus?.status) ||
                              translationStatus?.llm_configured === false
                            }
                            onClick={() => void handleTriggerAiTranslation()}
                          >
                            <Languages className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>
                              {translationTriggering ||
                              isActiveTranslationStatus(translationStatus?.status)
                                ? "正在 AI 翻译..."
                                : "一键 AI 翻译"}
                            </span>
                          </AppleButton>
                          {translationStatus ? (
                            <AppleBadge
                              tone={translationStatusZh(translationStatus.status).tone}
                              data-testid="translation-status-badge"
                            >
                              {translationStatusZh(translationStatus.status).label}
                            </AppleBadge>
                          ) : null}
                          {zhMeta?.translation_source ? (
                            <AppleBadge tone="neutral" data-testid="translation-source-badge">
                              {zhMeta.translation_source === "manual" ? "人工精修" : "AI 翻译"}
                            </AppleBadge>
                          ) : null}
                        </div>

                        {isChineseLang(activeStatement.lang) ? (
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            data-testid="toggle-original-ref-btn"
                            onClick={() => setShowOriginalReference((prev) => !prev)}
                          >
                            {showOriginalReference ? "隐藏原题面对照" : "对照原题面"}
                          </AppleButton>
                        ) : null}
                      </div>

                      {translationStatus?.llm_configured === false ? (
                        <div
                          role="alert"
                          className={`rounded-xl px-3.5 py-2.5 text-[13px] font-medium ${CONSOLE_BANNER_TONES.orange}`}
                        >
                          大模型网关尚未配置，暂不可发起一键 AI 翻译。
                        </div>
                      ) : null}

                      {isActiveTranslationStatus(translationStatus?.status) ? (
                        <div
                          role="status"
                          data-testid="translation-progress-note"
                          className={`rounded-xl px-3.5 py-2.5 text-[13px] font-medium ${CONSOLE_BANNER_TONES.blue}`}
                        >
                          后台 AI 翻译执行中，正在冻结样例并校验数学公式与图片链接...
                        </div>
                      ) : null}

                      {translationError ? (
                        <div
                          role="alert"
                          data-testid="translation-error-alert"
                          className={`rounded-xl px-3.5 py-2.5 text-[13px] font-medium ${CONSOLE_BANNER_TONES.red}`}
                        >
                          {translationError}
                        </div>
                      ) : translationStatus?.status === "failed" &&
                        translationStatus.error_message ? (
                        <div
                          role="alert"
                          data-testid="translation-error-alert"
                          className={`rounded-xl px-3.5 py-2.5 text-[13px] font-medium ${CONSOLE_BANNER_TONES.red}`}
                        >
                          {translationStatus.error_code
                            ? `[${translationStatus.error_code}] `
                            : ""}
                          {translationStatus.error_message}
                        </div>
                      ) : null}

                      {translationStatus && translationStatus.translation_warnings.length > 0 ? (
                        <div
                          role="status"
                          data-testid="translation-warnings-callout"
                          className={`rounded-xl px-3.5 py-2.5 text-[13px] ${CONSOLE_BANNER_TONES.orange}`}
                        >
                          <div className="font-semibold">
                            翻译校验提示（已保存草稿，请精修后保存修改）：
                          </div>
                          <ul className="mt-1 list-disc space-y-0.5 pl-5">
                            {translationStatus.translation_warnings.map((warn, idx) => (
                              <li key={idx}>{warn}</li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  <div className="flex flex-wrap items-center justify-between gap-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[14px] font-semibold text-[var(--apple-ink)]">
                        题面语言
                      </span>
                      {statements.map((stmt) => (
                        <div key={stmt.lang} className="inline-flex items-center gap-1">
                          <AppleButton
                            variant={stmt.lang === activeStatement.lang ? "primary" : "secondary"}
                            size="sm"
                            data-testid={`editor-lang-tab-${stmt.lang}`}
                            onClick={() => setActiveLang(stmt.lang)}
                          >
                            {statementLangZh(stmt.lang)}
                            {statementMeta[stmt.lang]?.is_original ? " · 原" : ""}
                          </AppleButton>
                          {statements.length > 1 && !statementMeta[stmt.lang]?.is_original ? (
                            <AppleButton
                              variant="ghost"
                              size="sm"
                              aria-label={`移除${statementLangZh(stmt.lang)}题面`}
                              onClick={() => removeLanguage(stmt.lang)}
                            >
                              <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                            </AppleButton>
                          ) : null}
                        </div>
                      ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {!statements.some((s) => s.lang === "en") ? (
                        <AppleButton
                          variant="secondary"
                          size="sm"
                          data-testid="add-lang-en-btn"
                          onClick={() => addSecondLanguage("en")}
                        >
                          + 添加英文题面
                        </AppleButton>
                      ) : null}
                      {!statements.some((s) => s.lang === "zh") ? (
                        <AppleButton
                          variant="secondary"
                          size="sm"
                          data-testid="add-lang-zh-btn"
                          onClick={() => addSecondLanguage("zh")}
                        >
                          + 添加中文题面
                        </AppleButton>
                      ) : null}
                    </div>
                  </div>

                  <div
                    className={showBilingualSplit ? "grid grid-cols-1 gap-5 lg:grid-cols-2" : undefined}
                    data-testid={showBilingualSplit ? "bilingual-workbench" : undefined}
                  >
                    {showBilingualSplit ? (
                      <BilingualOriginalReferencePane statement={editorOriginalStatement} />
                    ) : null}

                    <div className="space-y-4">
                      <div className="space-y-1.5">
                        <label
                          htmlFor={`stmt-title-${activeStatement.lang}`}
                          className="block text-[13px] font-medium text-[var(--apple-ink)]"
                        >
                          题目标题（{statementLangZh(activeStatement.lang)}）
                        </label>
                        <input
                          id={`stmt-title-${activeStatement.lang}`}
                          required
                          value={activeStatement.title}
                          placeholder="如：线段树区间求和"
                          data-testid={`stmt-title-${activeStatement.lang}`}
                          onChange={(e) => updateActiveStatement({ title: e.target.value })}
                          className={INPUT_CLASS}
                        />
                      </div>

                      <MarkdownLatexEditor
                        id={`stmt-desc-${activeStatement.lang}`}
                        label={`题目描述（${statementLangZh(activeStatement.lang)}）`}
                        value={activeStatement.description_md}
                        onChange={(next) => updateActiveStatement({ description_md: next })}
                        placeholder="请输入题目描述，支持数学公式与排版语法..."
                        rows={8}
                        allowImageUpload
                        actingOrgId={mode === "admin" ? null : targetOrgId}
                        testIdPrefix={buildStatementTestId("desc", activeStatement.lang)}
                      />

                      <MarkdownLatexEditor
                        id={`stmt-input-${activeStatement.lang}`}
                        label={`输入格式（${statementLangZh(activeStatement.lang)}）`}
                        value={activeStatement.input_format_md}
                        onChange={(next) => updateActiveStatement({ input_format_md: next })}
                        placeholder="请描述输入格式..."
                        rows={4}
                        allowImageUpload={false}
                        testIdPrefix={buildStatementTestId("input", activeStatement.lang)}
                      />

                      <MarkdownLatexEditor
                        id={`stmt-output-${activeStatement.lang}`}
                        label={`输出格式（${statementLangZh(activeStatement.lang)}）`}
                        value={activeStatement.output_format_md}
                        onChange={(next) => updateActiveStatement({ output_format_md: next })}
                        placeholder="请描述输出格式..."
                        rows={4}
                        allowImageUpload={false}
                        testIdPrefix={buildStatementTestId("output", activeStatement.lang)}
                      />

                      <MarkdownLatexEditor
                        id={`stmt-constraints-${activeStatement.lang}`}
                        label={`数据范围与提示（${statementLangZh(activeStatement.lang)}）`}
                        value={activeStatement.constraints_and_hints_md}
                        onChange={(next) =>
                          updateActiveStatement({ constraints_and_hints_md: next })
                        }
                        placeholder="如：1 ≤ n ≤ 100000"
                        rows={4}
                        allowImageUpload={false}
                        testIdPrefix={buildStatementTestId("constraints", activeStatement.lang)}
                      />

                      <div id="problem-samples" className="scroll-mt-20 space-y-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[13.5px] font-semibold text-[var(--apple-ink)]">
                            样例（{statementLangZh(activeStatement.lang)}）
                          </span>
                          <AppleButton variant="secondary" size="sm" onClick={addSample}>
                            <Plus className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>添加样例</span>
                          </AppleButton>
                        </div>

                        <div className="space-y-3">
                          {activeStatement.samples.map((sample, idx) => (
                            <div
                              key={idx}
                              className="space-y-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/60 p-4"
                            >
                              <div className="flex items-center justify-between gap-2">
                                <strong className="text-[13.5px] text-[var(--apple-ink)]">
                                  样例 #{idx + 1}
                                </strong>
                                {activeStatement.samples.length > 1 ? (
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    onClick={() => removeSample(idx)}
                                  >
                                    <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                                    <span>删除</span>
                                  </AppleButton>
                                ) : null}
                              </div>
                              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                                <div className="space-y-1">
                                  <label
                                    htmlFor={`sample-in-${activeStatement.lang}-${idx}`}
                                    className="block text-[12.5px] font-medium text-[var(--apple-ink-secondary)]"
                                  >
                                    样例输入
                                  </label>
                                  <textarea
                                    id={`sample-in-${activeStatement.lang}-${idx}`}
                                    rows={3}
                                    value={sample.input}
                                    onChange={(e) => updateSample(idx, { input: e.target.value })}
                                    className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                                  />
                                </div>
                                <div className="space-y-1">
                                  <label
                                    htmlFor={`sample-out-${activeStatement.lang}-${idx}`}
                                    className="block text-[12.5px] font-medium text-[var(--apple-ink-secondary)]"
                                  >
                                    样例输出
                                  </label>
                                  <textarea
                                    id={`sample-out-${activeStatement.lang}-${idx}`}
                                    rows={3}
                                    value={sample.output}
                                    onChange={(e) => updateSample(idx, { output: e.target.value })}
                                    className="w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                                  />
                                </div>
                              </div>
                              <div className="space-y-1">
                                <label
                                  htmlFor={`sample-exp-${activeStatement.lang}-${idx}`}
                                  className="block text-[12.5px] font-medium text-[var(--apple-ink-secondary)]"
                                >
                                  样例解释（可选）
                                </label>
                                <input
                                  id={`sample-exp-${activeStatement.lang}-${idx}`}
                                  value={sample.explanation ?? ""}
                                  onChange={(e) =>
                                    updateSample(idx, { explanation: e.target.value })
                                  }
                                  className={INPUT_CLASS}
                                />
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="sticky bottom-0 z-10 -mx-4 flex flex-wrap items-center justify-end gap-2.5 border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 py-3 sm:-mx-5 sm:px-5">
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={submitting}
                    data-testid="save-problem-submit"
                  >
                    {submitting ? "保存中..." : editingCode ? "保存修改" : "创建草稿题目"}
                  </AppleButton>
                  <AppleButton variant="secondary" size="md" onClick={closeEditor}>
                    取消
                  </AppleButton>
                </div>
              </form>
            </AppleCard>
          ) : null}

          {activeBundleProblem ? (
            <TestBundlePanel
              key={`${scopeKey}:${activeBundleProblem.problem_code}`}
              mode={mode}
              problemCode={activeBundleProblem.problem_code}
              problemTitle={activeBundleProblem.title}
              problemStatus={activeBundleProblem.status}
              hasTestBundle={activeBundleProblem.has_test_bundle}
              actingOrgId={targetOrgId}
              scopeKey={scopeKey}
              switchingOrg={switchingOrg}
              onClose={() => setBundleTargetCode(null)}
              onProblemMutated={loadList}
            />
          ) : null}

          <AppleCard className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                >
                  <BookOpen className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  题库列表
                </h2>
                {listData ? <AppleBadge tone="neutral">{listData.total}</AppleBadge> : null}
              </div>

              <div className="flex flex-wrap items-center gap-2.5">
                <input
                  value={searchQuery}
                  placeholder="按题号或标题筛选..."
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="h-9 w-52 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                />
                <select
                  value={statusFilter}
                  aria-label="按题目状态筛选"
                  onChange={(e) => setStatusFilter(e.target.value as ProblemStatus | "")}
                  className="h-9 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                >
                  <option value="">全部状态</option>
                  <option value="draft">草稿</option>
                  <option value="published">已发布</option>
                  <option value="archived">已归档</option>
                </select>
                <label className="flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
                  <input
                    type="checkbox"
                    checked={missingDataOnly}
                    onChange={(e) => setMissingDataOnly(e.target.checked)}
                    className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                  />
                  <span>仅看缺测试数据</span>
                </label>
              </div>
            </div>

            {loading && !listData ? (
              <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载题目列表...</div>
            ) : listData && listData.items.length === 0 ? (
              <div
                data-ui-state="empty"
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
              >
                <span>暂无符合条件的题目</span>
                <AppleButton variant="primary" size="sm" onClick={openCreateForm}>
                  新建题目
                </AppleButton>
              </div>
            ) : (
              <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                <table data-records="wide" className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="whitespace-nowrap px-3.5 py-2.5">题号</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5">标题</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5">测试数据</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5">可见范围</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5">难度</th>
                      <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {(listData?.items ?? []).map((item) => {
                      const statusMeta = problemStatusZh(item.status);
                      const visMeta = problemVisibilityZh(item.visibility);
                      const diffMeta = difficultyZh(item.difficulty);
                      return (
                        <tr
                          key={item.id}
                          data-testid={`managed-problem-row-${item.problem_code}`}
                          className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                        >
                          <td className="whitespace-nowrap px-3.5 py-2.5 font-mono font-semibold text-[var(--apple-ink)]">
                            {item.problem_code}
                          </td>
                          <td data-cell="title" className="min-w-[180px] px-3.5 py-2.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Link
                                href={`/problems/${item.problem_code}`}
                                className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                              >
                                {item.title}
                              </Link>
                              {bilingualEnabled &&
                              item.original_lang &&
                              !isChineseLang(item.original_lang) ? (
                                <AppleBadge tone="neutral">
                                  {statementLangZh(item.original_lang)}
                                  {item.has_zh_translation ? " → 中文" : ""}
                                </AppleBadge>
                              ) : null}
                              {bilingualEnabled && item.translation_stale ? (
                                <AppleBadge
                                  tone="orange"
                                  data-testid={`problem-stale-badge-${item.problem_code}`}
                                >
                                  译文过期
                                </AppleBadge>
                              ) : null}
                            </div>
                          </td>
                          <td className="px-3.5 py-2.5">
                            <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                          </td>
                          <td data-label="测试数据" className="px-3.5 py-2.5">
                            {item.has_test_bundle ? (
                              <AppleBadge tone="green">已就绪</AppleBadge>
                            ) : (
                              <AppleBadge tone="red">缺测试数据</AppleBadge>
                            )}
                          </td>
                          <td className="px-3.5 py-2.5">
                            <AppleBadge tone={visMeta.tone}>{visMeta.label}</AppleBadge>
                          </td>
                          <td className="px-3.5 py-2.5">
                            <AppleBadge tone={diffMeta.tone}>{diffMeta.label}</AppleBadge>
                          </td>
                          <td data-cell="actions" className="px-3 py-2.5">
                            <div className="flex flex-wrap items-center justify-end gap-1.5">
                              <Link
                                href={`/problems/${item.problem_code}`}
                                data-testid={`view-problem-${item.problem_code}`}
                                className="inline-flex h-7 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                              >
                                <Eye className="h-3.5 w-3.5" strokeWidth={1.8} />
                                <span>查看</span>
                              </Link>
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                className="!h-7 !px-2.5 !text-[12px]"
                                data-testid={`manage-bundles-${item.problem_code}`}
                                onClick={() => {
                                  setEditorOpen(false);
                                  setBundleTargetCode(item.problem_code);
                                }}
                              >
                                <Database className="h-3.5 w-3.5" strokeWidth={1.8} />
                                <span>测试数据</span>
                              </AppleButton>
                              {isFeatureEnabled("aiTestcaseGenerator") ? (
                                <Link
                                  href={
                                    mode === "admin"
                                      ? `/admin/problems/${item.problem_code}/testdata`
                                      : `/teach/problems/${item.problem_code}/testdata`
                                  }
                                  data-testid={`testdata-studio-${item.problem_code}`}
                                  className={`inline-flex h-7 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 text-[12px] font-medium transition-colors ${CONSOLE_PURPLE_PILL_CLASS}`}
                                >
                                  <Sparkles className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>数据生成</span>
                                </Link>
                              ) : null}
                              {item.status === "draft" ? (
                                <AppleButton
                                  variant={item.has_test_bundle ? "primary" : "secondary"}
                                  size="sm"
                                  className="!h-7 !px-2.5 !text-[12px]"
                                  data-testid={`publish-problem-${item.problem_code}`}
                                  onClick={() => void handlePublish(item.problem_code)}
                                >
                                  <Send className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>发布</span>
                                </AppleButton>
                              ) : null}
                              {bilingualEnabled &&
                              item.original_lang &&
                              !isChineseLang(item.original_lang) ? (
                                <AppleButton
                                  variant="secondary"
                                  size="sm"
                                  className="!h-7 !px-2.5 !text-[12px]"
                                  data-testid={`translate-problem-${item.problem_code}`}
                                  onClick={() => {
                                    setBundleTargetCode(null);
                                    void openEditForm(
                                      item.problem_code,
                                      item.has_zh_translation
                                        ? "zh"
                                        : (item.original_lang ?? undefined),
                                    );
                                  }}
                                >
                                  <Languages className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>
                                    {item.translation_stale
                                      ? "重新翻译"
                                      : item.has_zh_translation
                                        ? "译文编辑"
                                        : "AI 翻译"}
                                  </span>
                                </AppleButton>
                              ) : null}
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                className="!h-7 !px-2.5 !text-[12px]"
                                data-testid={`edit-problem-${item.problem_code}`}
                                onClick={() => {
                                  setBundleTargetCode(null);
                                  void openEditForm(item.problem_code);
                                }}
                              >
                                <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                                <span>编辑</span>
                              </AppleButton>
                              {governanceEnabled &&
                              mode === "teach" &&
                              item.visibility === "org_only" &&
                              item.status === "published" &&
                              item.has_test_bundle ? (
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  className="!h-7 !px-2.5 !text-[12px]"
                                  data-testid={`request-promotion-${item.problem_code}`}
                                  onClick={() => setPromotionTarget(item)}
                                >
                                  <ArrowUpRight className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>申请公开</span>
                                </AppleButton>
                              ) : null}
                              {governanceEnabled && mode === "admin" && item.has_test_bundle ? (
                                <AppleButton
                                  variant="secondary"
                                  size="sm"
                                  className="!h-7 !px-2.5 !text-[12px]"
                                  disabled={govBusyKey === `rejudge:${item.problem_code}`}
                                  data-testid={`rejudge-problem-${item.problem_code}`}
                                  onClick={() => void handleAdminRejudge(item.problem_code)}
                                >
                                  <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>重测</span>
                                </AppleButton>
                              ) : null}
                              {governanceEnabled &&
                              mode === "admin" &&
                              item.visibility === "platform_public" &&
                              item.origin_org_id !== null ? (
                                <AppleButton
                                  variant="danger"
                                  size="sm"
                                  className={`!h-7 !px-2.5 !text-[12px] ${CONSOLE_DANGER_BTN_CLASS}`}
                                  disabled={govBusyKey === `demote:${item.problem_code}`}
                                  data-testid={`demote-problem-${item.problem_code}`}
                                  onClick={() => void handleAdminDemote(item.problem_code)}
                                >
                                  退回机构
                                </AppleButton>
                              ) : null}
                              <AppleButton
                                variant={item.status === "archived" ? "secondary" : "danger"}
                                size="sm"
                                className={`!h-7 !px-2.5 !text-[12px] ${
                                  item.status === "archived" ? "" : CONSOLE_DANGER_BTN_CLASS
                                }`}
                                onClick={() =>
                                  void handleArchiveToggle(item.problem_code, item.status)
                                }
                              >
                                {item.status === "archived" ? (
                                  <>
                                    <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                                    <span>恢复</span>
                                  </>
                                ) : (
                                  <>
                                    <Archive className="h-3.5 w-3.5" strokeWidth={1.8} />
                                    <span>归档</span>
                                  </>
                                )}
                              </AppleButton>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </AppleCard>

          {governanceEnabled && mode === "teach" ? (
            <>
              <AppleCard data-testid="teach-promoted-problems-section" className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <span
                      className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                    >
                      <Globe className="h-4 w-4" strokeWidth={1.8} />
                    </span>
                    <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                      已收录至平台公开题库
                    </h2>
                  </div>
                  <AppleBadge tone="neutral">{promotedProblems.length}</AppleBadge>
                </div>

                {promotedProblems.length === 0 ? (
                  <div
                    data-ui-state="empty"
                    className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    暂无已升入平台公开题库的题目
                  </div>
                ) : (
                  <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                    <table data-records="standard" className="w-full min-w-[680px] border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                          <th className="whitespace-nowrap px-3.5 py-2.5">题号</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">标题</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">难度</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {promotedProblems.map((prob) => (
                          <tr
                            key={prob.id}
                            data-testid={`teach-promoted-row-${prob.problem_code}`}
                          >
                            <td className="whitespace-nowrap px-3.5 py-2.5 font-mono font-semibold">
                              {prob.problem_code}
                            </td>
                            <td data-cell="title" className="px-3.5 py-2.5 font-medium">
                              <Link
                                href={`/problems/${prob.problem_code}`}
                                className="text-[var(--apple-ink)] hover:text-[#0055b3] dark:hover:text-[#93c5fd]"
                              >
                                {prob.title}
                              </Link>
                            </td>
                            <td className="whitespace-nowrap px-3.5 py-2.5">
                              <AppleBadge tone={problemStatusZh(prob.status).tone}>
                                {problemStatusZh(prob.status).label}
                              </AppleBadge>
                            </td>
                            <td className="whitespace-nowrap px-3.5 py-2.5">
                              <AppleBadge tone={difficultyZh(prob.difficulty).tone}>
                                {difficultyZh(prob.difficulty).label}
                              </AppleBadge>
                            </td>
                            <td data-cell="actions" className="whitespace-nowrap px-3.5 py-2.5">
                              <div className="flex items-center justify-end gap-2 whitespace-nowrap">
                                <Link
                                  href={`/problems/${prob.problem_code}`}
                                  className="inline-flex h-8 shrink-0 items-center whitespace-nowrap rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                                >
                                  查看
                                </Link>
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  data-testid={`teach-propose-edit-${prob.problem_code}`}
                                  onClick={() => setProposalTarget(prob)}
                                >
                                  提交修改提案
                                </AppleButton>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </AppleCard>

              {teachReports.length > 0 ? (
                <AppleCard data-testid="teach-data-reports-section" className="space-y-4">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
                      >
                        <AlertTriangle className="h-4 w-4" strokeWidth={1.8} />
                      </span>
                      <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                        待处理数据报错
                      </h2>
                    </div>
                    <AppleBadge tone="orange">{teachReports.length}</AppleBadge>
                  </div>

                  <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                    <table data-records="wide" className="w-full min-w-[880px] border-collapse text-left text-[13px]">
                      <thead>
                        <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                          <th className="whitespace-nowrap px-3.5 py-2.5">编号</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">题号</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">关联提交</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">原因分类</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">问题描述</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                          <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--apple-glass-border)]">
                        {teachReports.map((rep) => {
                          const statusMeta = dataIssueStatusZh(rep.status);
                          return (
                            <tr key={rep.id} data-testid={`teach-report-row-${rep.id}`}>
                              <td data-label="编号" className="apple-tabular whitespace-nowrap px-3.5 py-2.5 font-mono">
                                #{rep.id}
                              </td>
                              <td data-cell="title" className="whitespace-nowrap px-3.5 py-2.5 font-mono font-semibold">
                                {rep.problem_code}
                              </td>
                              <td data-label="关联提交" className="apple-tabular whitespace-nowrap px-3.5 py-2.5 font-mono">
                                #{rep.submission_id}
                              </td>
                              <td data-label="原因" className="whitespace-nowrap px-3.5 py-2.5">
                                <AppleBadge tone="orange">
                                  {DATA_ISSUE_REASON_ZH[rep.reason_category]}
                                </AppleBadge>
                              </td>
                              <td data-label="描述" className="px-3.5 py-2.5 text-[var(--apple-ink)]">
                                {rep.description}
                              </td>
                              <td data-label="状态" className="whitespace-nowrap px-3.5 py-2.5">
                                <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                              </td>
                              <td data-cell="actions" className="min-w-[240px] whitespace-nowrap px-3.5 py-2.5">
                                <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    disabled={govBusyKey === `teach-rep:${rep.id}`}
                                    data-testid={`teach-downgrade-report-${rep.id}`}
                                    onClick={() => void handleTeachReportTriage(rep, "downgrade")}
                                  >
                                    降级草稿
                                  </AppleButton>
                                  <AppleButton
                                    variant="primary"
                                    size="sm"
                                    disabled={govBusyKey === `teach-rep:${rep.id}`}
                                    data-testid={`teach-resolve-report-${rep.id}`}
                                    onClick={() => void handleTeachReportTriage(rep, "resolve")}
                                  >
                                    已解决
                                  </AppleButton>
                                  <AppleButton
                                    variant="secondary"
                                    size="sm"
                                    disabled={govBusyKey === `teach-rep:${rep.id}`}
                                    data-testid={`teach-dismiss-report-${rep.id}`}
                                    onClick={() => void handleTeachReportTriage(rep, "dismiss")}
                                  >
                                    忽略
                                  </AppleButton>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </AppleCard>
              ) : null}
            </>
          ) : null}

          <PromotionRequestModal
            open={promotionTarget !== null}
            problemCode={promotionTarget?.problem_code ?? ""}
            problemTitle={promotionTarget?.title ?? ""}
            actingOrgId={targetOrgId}
            onClose={() => setPromotionTarget(null)}
            onSubmitted={(req) => {
              setFeedback(
                `已向平台管理员提交公开题库审核申请 #${req.id}（${req.problem_code}）。`,
              );
            }}
          />

          <EditProposalModal
            open={proposalTarget !== null}
            problemCode={proposalTarget?.problem_code ?? ""}
            problemTitle={proposalTarget?.title ?? ""}
            initialTimeLimitMs={proposalTarget?.time_limit_ms}
            initialMemoryLimitKb={proposalTarget?.memory_limit_kb}
            actingOrgId={targetOrgId}
            onClose={() => setProposalTarget(null)}
            onSubmitted={(prop) => {
              setFeedback(`已提交修改提案 #${prop.id}（${prop.problem_code}：${prop.summary}）。`);
            }}
          />
        </>
      )}
    </motion.div>
  );
}
