"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { BilingualOriginalReferencePane } from "@/components/BilingualOriginalReferencePane";
import { EditProposalModal } from "@/components/EditProposalModal";
import { MarkdownLatexEditor } from "@/components/MarkdownLatexEditor";
import { PromotionRequestModal } from "@/components/PromotionRequestModal";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { TestBundlePanel } from "@/components/TestBundlePanel";
import { TopicTagManager } from "@/components/TopicTagManager";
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
import { isFeatureEnabled } from "@/lib/feature-flags";
import { DATA_ISSUE_REASON_LABELS, dataIssueStatusBadgeClass } from "@/lib/governance-domain";
import {
  findChineseStatement,
  findOriginalStatement,
  formatLanguageName,
  isActiveTranslationStatus,
  isChineseLang,
  translationStatusBadgeClass,
  translationStatusLabel,
} from "@/lib/translation-domain";
import type {
  DataIssueReportItem,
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
        return { value: null, error: `${label} time override must be an integer (100-60000 ms).` };
      }
      const parsedTime = Number.parseInt(rawTime, 10);
      if (parsedTime < 100 || parsedTime > 60000) {
        return {
          value: null,
          error: `${label} time override must be between 100 and 60000 ms.`,
        };
      }
      entry.time_limit_ms = parsedTime;
    }

    if (rawMem !== "") {
      if (!/^\d+$/.test(rawMem)) {
        return {
          value: null,
          error: `${label} memory override must be an integer (16384-4194304 KiB).`,
        };
      }
      const parsedMem = Number.parseInt(rawMem, 10);
      if (parsedMem < 16384 || parsedMem > 4194304) {
        return {
          value: null,
          error: `${label} memory override must be between 16384 and 4194304 KiB.`,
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
    Record<string, { is_original: boolean; is_stale: boolean; translation_source: TranslationSource | null }>
  >({});
  const [dirtyLangs, setDirtyLangs] = useState<Record<string, boolean>>({});
  const [activeLang, setActiveLang] = useState("zh");
  const [showOriginalReference, setShowOriginalReference] = useState(true);

  const [translationStatus, setTranslationStatus] = useState<TranslationStatusResponse | null>(null);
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
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to load problems",
      );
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
              ? `AI 翻译草稿已生成 (${refreshed.problem_code})，请根据校验提示精修后保存。`
              : `AI 中文译文已生成 (${refreshed.problem_code})，可对照原题面进一步编辑。`,
          );
          void loadList();
        }
      } catch (err: unknown) {
        if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
          return;
        }
        setTranslationError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load translation status",
        );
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
        setError(err instanceof Error ? err.message : "Failed to load problem details");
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
  }, [bilingualEnabled, editingCode, editorOpen, loadTranslationStatus, switchingOrg, translationStatus?.status]);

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
      setTranslationError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Failed to trigger AI translation",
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
  const editorOriginalStatement = useMemo(
    () => findOriginalStatement(statements),
    [statements],
  );
  const editorZhStatement = useMemo(
    () => findChineseStatement(statements),
    [statements],
  );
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
        setFeedback(`Updated ${saved.problem_code} (${saved.title}).`);
      } else {
        saved =
          mode === "admin"
            ? await createAdminProblem(payload, controller.signal)
            : await createTeachProblem(payload, targetOrgId, controller.signal);
        if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
          return;
        }
        setFeedback(`Created ${saved.problem_code} (${saved.title}) as Draft.`);
      }
      setEditorOpen(false);
      setEditingCode(null);
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setFormError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to save problem",
      );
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
      setFeedback(`Published ${updated.problem_code}.`);
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Publish failed",
      );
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
          ? `Archived ${updated.problem_code}.`
          : `Restored ${updated.problem_code} to Draft.`,
      );
      await loadList();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof Error ? err.message : "Action failed");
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
        `Queued ${res.queued_count} practice submission(s) on low lane for ${res.problem_code} (bundle v${res.bundle_version}).`,
      );
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to trigger practice rejudge",
      );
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
      setFeedback(`Demoted ${problemCode} back to org_only.`);
      await loadList();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to demote problem",
      );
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
          ? `Downgraded ${rep.problem_code} to draft from report #${rep.id}.`
          : `Marked report #${rep.id} as ${action === "resolve" ? "resolved" : "dismissed"}.`,
      );
      await loadList();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to triage report",
      );
    } finally {
      setGovBusyKey(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Teaching · Problems" />;
  }

  return (
    <div className="section-stack" data-testid={`problem-manager-${mode}`}>
      <div className="page-header">
        <div>
          <h1 className="page-title">
            {mode === "admin" ? "Platform Admin · Public Problems" : "Teaching · Problems"}
          </h1>
          <p className="page-subtitle">
            {mode === "admin"
              ? "Manage Platform Public problems, draft queue, and the controlled two-level topic tag taxonomy."
              : `Author and manage Org Only & Private problems${actingOrg ? ` for ${actingOrg.name}` : user.org_name ? ` for ${user.org_name}` : ""}.`}
          </p>
        </div>

        <div className="row-actions">
          {mode === "admin" ? (
            <div className="row-actions" role="tablist" aria-label="Admin problem bank tabs">
              <button
                type="button"
                role="tab"
                aria-selected={adminTab === "problems"}
                className={`btn btn-sm ${adminTab === "problems" ? "btn-primary" : ""}`}
                onClick={() => setAdminTab("problems")}
              >
                Problems
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={adminTab === "tags"}
                data-testid="admin-topic-tags-tab"
                className={`btn btn-sm ${adminTab === "tags" ? "btn-primary" : ""}`}
                onClick={() => setAdminTab("tags")}
              >
                Topic Tags
              </button>
            </div>
          ) : null}

          {adminTab === "problems" ? (
            <>
              <Link
                href={mode === "admin" ? "/admin/problems/import" : "/teach/problems/import"}
                className="btn"
                data-testid="import-problems-link"
              >
                Import Problems
              </Link>
              <button
                type="button"
                className="btn btn-primary"
                data-testid="create-problem-btn"
                onClick={openCreateForm}
              >
                New Problem
              </button>
            </>
          ) : null}
        </div>
      </div>

      {mode === "admin" && adminTab === "tags" ? (
        <TopicTagManager />
      ) : (
        <>
          {feedback ? (
            <div className="alert alert-success" role="status" data-testid="problem-manager-feedback">
              {feedback}
            </div>
          ) : null}
          {error ? (
            <div className="alert alert-danger" role="alert">
              {error}
            </div>
          ) : null}

          {editorOpen ? (
            <section className="card" data-testid="problem-authoring-form">
              <div className="card-header-row">
                <h2 className="section-heading" style={{ margin: 0 }}>
                  {editingCode ? `Edit Problem ${editingCode}` : "Create New Problem"}
                </h2>
                <button type="button" className="btn btn-sm" onClick={closeEditor}>
                  Close Editor
                </button>
              </div>

              {formError ? (
                <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
                  {formError}
                </div>
              ) : null}

              <form className="form-stack" onSubmit={(e) => void handleSaveProblem(e)}>
                <div className="form-grid">
                  <div className="field">
                    <label htmlFor="prob-visibility">Visibility</label>
                    <select
                      id="prob-visibility"
                      className="select"
                      value={visibility}
                      data-testid="problem-visibility-select"
                      onChange={(e) => setVisibility(e.target.value as ProblemVisibility)}
                    >
                      {mode === "admin" ? (
                        <option value="platform_public">Platform Public</option>
                      ) : null}
                      <option value="org_only">Org Only</option>
                      <option value="private">Private (Author Only)</option>
                    </select>
                  </div>

                  <div className="field">
                    <label htmlFor="prob-difficulty">Difficulty</label>
                    <select
                      id="prob-difficulty"
                      className="select"
                      value={difficulty}
                      data-testid="problem-difficulty-select"
                      onChange={(e) => setDifficulty(e.target.value as ProblemDifficulty)}
                    >
                      <option value="easy">Easy</option>
                      <option value="medium">Medium</option>
                      <option value="hard">Hard</option>
                    </select>
                  </div>

                  <div className="field">
                    <label htmlFor="prob-platform">Source Platform</label>
                    <select
                      id="prob-platform"
                      className="select"
                      value={sourcePlatform}
                      onChange={(e) => setSourcePlatform(e.target.value as SourcePlatform)}
                    >
                      <option value="local">Local / Custom</option>
                      <option value="luogu">Luogu</option>
                      <option value="codeforces">Codeforces</option>
                      <option value="atcoder">AtCoder</option>
                    </select>
                  </div>

                  <div className="field">
                    <label htmlFor="prob-external-id">External ID (optional)</label>
                    <input
                      id="prob-external-id"
                      className="input mono"
                      value={externalId}
                      placeholder="1000A / P1000 / abc300_a"
                      onChange={(e) => setExternalId(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-source-url">Source URL (optional, http/https)</label>
                    <input
                      id="prob-source-url"
                      className="input"
                      value={sourceUrl}
                      placeholder="https://codeforces.com/problemset/problem/1000/A"
                      onChange={(e) => setSourceUrl(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-source-diff">Source Difficulty (optional)</label>
                    <input
                      id="prob-source-diff"
                      className="input"
                      value={sourceDifficulty}
                      placeholder="CF 1400 / 普及/提高-"
                      onChange={(e) => setSourceDifficulty(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-series">Contest Series (optional)</label>
                    <input
                      id="prob-series"
                      className="input"
                      value={contestSeries}
                      placeholder="CSP-S / NOIP / CF Div.2"
                      onChange={(e) => setContestSeries(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-year">Contest Year (optional)</label>
                    <input
                      id="prob-year"
                      type="number"
                      className="input"
                      value={contestYear}
                      placeholder="2025"
                      onChange={(e) => setContestYear(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-time-limit">C++ Time Limit (ms)</label>
                    <input
                      id="prob-time-limit"
                      type="number"
                      className="input mono"
                      min={100}
                      max={30000}
                      required
                      value={timeLimitMs}
                      onChange={(e) => setTimeLimitMs(e.target.value)}
                    />
                  </div>

                  <div className="field">
                    <label htmlFor="prob-mem-limit">C++ Memory Limit (KiB)</label>
                    <input
                      id="prob-mem-limit"
                      type="number"
                      className="input mono"
                      min={16384}
                      max={2097152}
                      required
                      value={memoryLimitKb}
                      onChange={(e) => setMemoryLimitKb(e.target.value)}
                    />
                  </div>
                </div>

                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={strictLimits}
                    data-testid="problem-strict-limits-checkbox"
                    onChange={(e) => setStrictLimits(e.target.checked)}
                  />
                  <span>Strict 1x limits across all languages (disable default multipliers)</span>
                </label>

                {!strictLimits ? (
                  <div
                    className="override-section"
                    data-testid="language-limit-overrides-section"
                  >
                    <div className="field">
                      <label>Per-Language Limit Overrides (optional)</label>
                      <p className="muted-note">
                        Leave blank to apply default language multipliers to the C++ baseline limits.
                      </p>
                    </div>
                    <div className="override-grid">
                      {OVERRIDE_LANGUAGES.map((lang) => {
                        const baseTime = Number.parseInt(timeLimitMs, 10) || 1000;
                        const baseMem = Number.parseInt(memoryLimitKb, 10) || 262144;
                        const defaultTime = Math.round(baseTime * lang.timeMult);
                        const defaultMem = Math.round(baseMem * lang.memMult);
                        return (
                          <div key={lang.key} className="override-card">
                            <strong className="mono" style={{ fontSize: 12.5 }}>
                              {lang.label}
                            </strong>
                            <div className="override-inputs">
                              <div className="field">
                                <label htmlFor={`prob-override-${lang.key}-time`}>Time (ms)</label>
                                <input
                                  id={`prob-override-${lang.key}-time`}
                                  type="number"
                                  className="input mono"
                                  min={100}
                                  max={60000}
                                  placeholder={String(defaultTime)}
                                  data-testid={`override-${lang.key}-time`}
                                  value={languageOverrides[lang.key].time_limit_ms}
                                  onChange={(e) =>
                                    updateLanguageOverride(lang.key, "time_limit_ms", e.target.value)
                                  }
                                />
                              </div>
                              <div className="field">
                                <label htmlFor={`prob-override-${lang.key}-memory`}>
                                  Memory (KiB)
                                </label>
                                <input
                                  id={`prob-override-${lang.key}-memory`}
                                  type="number"
                                  className="input mono"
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
                                />
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                <div className="field">
                  <label>Topic Tags ({selectedTagIds.length} selected)</label>
                  <div className="tag-picker-box">
                    {tagGroups.map(({ category, children }) => (
                      <div key={category.id} className="tag-picker-group">
                        <div className="tag-picker-cat">{category.name}</div>
                        <div className="row-actions" style={{ gap: 6 }}>
                          {children.map((child) => {
                            const selected = selectedTagIds.includes(child.id);
                            return (
                              <button
                                key={child.id}
                                type="button"
                                className={`btn btn-sm ${selected ? "btn-primary" : ""}`}
                                onClick={() => toggleTagId(child.id)}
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

                <div className="statement-editor-section">
                  {editingCode && bilingualEnabled && isForeignOriginalProblem ? (
                    <div
                      className="translation-workbench-bar"
                      data-testid="bilingual-translation-panel"
                    >
                      {zhIsStale ? (
                        <div
                          className="alert alert-warning"
                          role="status"
                          data-testid="translation-stale-banner"
                        >
                          <div className="card-header-row" style={{ marginBottom: 4 }}>
                            <strong>
                              译文已过期 / Translation Stale (translation_stale)
                            </strong>
                            <div className="row-actions">
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                data-testid="stale-retranslate-btn"
                                disabled={
                                  translationTriggering ||
                                  isActiveTranslationStatus(translationStatus?.status) ||
                                  translationStatus?.llm_configured === false
                                }
                                onClick={() => void handleTriggerAiTranslation()}
                              >
                                重新 AI 翻译 / Re-translate
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                data-testid="stale-edit-zh-btn"
                                onClick={() => {
                                  setActiveLang("zh");
                                  setShowOriginalReference(true);
                                }}
                              >
                                编辑中文译文 / Edit Chinese
                              </button>
                            </div>
                          </div>
                          <div>
                            原题面 ({editorOriginalStatement.lang.toUpperCase()}) 已重新导入更新，当前中文译文已保留且未被覆盖。请核对原题面后重新翻译或保存手工精修以清除过期标记。
                          </div>
                        </div>
                      ) : null}

                      <div className="card-header-row" style={{ marginBottom: 0 }}>
                        <div className="row-actions">
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            data-testid="one-click-ai-translate-btn"
                            disabled={
                              translationTriggering ||
                              isActiveTranslationStatus(translationStatus?.status) ||
                              translationStatus?.llm_configured === false
                            }
                            onClick={() => void handleTriggerAiTranslation()}
                          >
                            {translationTriggering ||
                            isActiveTranslationStatus(translationStatus?.status)
                              ? "正在 AI 翻译..."
                              : "一键 AI 翻译 / One-Click AI Translate"}
                          </button>
                          {translationStatus ? (
                            <span
                              className={translationStatusBadgeClass(translationStatus.status)}
                              data-testid="translation-status-badge"
                            >
                              {translationStatusLabel(translationStatus.status)}
                            </span>
                          ) : null}
                          {zhMeta?.translation_source ? (
                            <span
                              className="badge"
                              data-testid="translation-source-badge"
                            >
                              {zhMeta.translation_source === "manual"
                                ? "人工精修 (manual)"
                                : "AI DeepSeek (ai_deepseek)"}
                            </span>
                          ) : null}
                        </div>

                        <div className="row-actions">
                          {isChineseLang(activeStatement.lang) ? (
                            <button
                              type="button"
                              className="btn btn-sm"
                              data-testid="toggle-original-ref-btn"
                              onClick={() => setShowOriginalReference((prev) => !prev)}
                            >
                              {showOriginalReference
                                ? "隐藏原题面对照 / Hide Original"
                                : "对照原题面 / Compare Original"}
                            </button>
                          ) : null}
                        </div>
                      </div>

                      {translationStatus?.llm_configured === false ? (
                        <p className="muted-note">
                          LLM 网关未配置（请设置 LLM_BASE_URL 与 LLM_API_KEY 后再使用一键 AI 翻译）。
                        </p>
                      ) : null}

                      {isActiveTranslationStatus(translationStatus?.status) ? (
                        <p className="muted-note" data-testid="translation-progress-note">
                          后台翻译任务执行中（已锁定当前题目防重复计费，冻结样例 I/O 并自动校验 LaTeX 与图片链接）...
                        </p>
                      ) : null}

                      {translationError ? (
                        <div
                          className="alert alert-danger"
                          role="alert"
                          data-testid="translation-error-alert"
                        >
                          {translationError}
                        </div>
                      ) : translationStatus?.status === "failed" &&
                        translationStatus.error_message ? (
                        <div
                          className="alert alert-danger"
                          role="alert"
                          data-testid="translation-error-alert"
                        >
                          {translationStatus.error_code
                            ? `[${translationStatus.error_code}] `
                            : ""}
                          {translationStatus.error_message}
                        </div>
                      ) : null}

                      {translationStatus && translationStatus.translation_warnings.length > 0 ? (
                        <div
                          className="alert alert-warning"
                          role="status"
                          data-testid="translation-warnings-callout"
                        >
                          <strong>
                            翻译校验警告（已保存草稿，请手工精修后点击 Save Changes）：
                          </strong>
                          <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                            {translationStatus.translation_warnings.map((warn, idx) => (
                              <li key={idx}>{warn}</li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  <div className="card-header-row">
                    <div className="row-actions">
                      <strong style={{ fontSize: 14 }}>Statement Languages:</strong>
                      {statements.map((stmt) => (
                        <div key={stmt.lang} className="row-actions" style={{ gap: 4 }}>
                          <button
                            type="button"
                            data-testid={`editor-lang-tab-${stmt.lang}`}
                            className={`btn btn-sm ${
                              stmt.lang === activeStatement.lang ? "btn-primary" : ""
                            }`}
                            onClick={() => setActiveLang(stmt.lang)}
                          >
                            {formatLanguageName(stmt.lang)}
                            {statementMeta[stmt.lang]?.is_original ? " · 原" : ""}
                          </button>
                          {statements.length > 1 && !statementMeta[stmt.lang]?.is_original ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost"
                              title={`Remove ${stmt.lang}`}
                              onClick={() => removeLanguage(stmt.lang)}
                            >
                              ×
                            </button>
                          ) : null}
                        </div>
                      ))}
                    </div>

                    <div className="row-actions">
                      {!statements.some((s) => s.lang === "en") ? (
                        <button
                          type="button"
                          className="btn btn-sm"
                          data-testid="add-lang-en-btn"
                          onClick={() => addSecondLanguage("en")}
                        >
                          + Add English (en)
                        </button>
                      ) : null}
                      {!statements.some((s) => s.lang === "zh") ? (
                        <button
                          type="button"
                          className="btn btn-sm"
                          data-testid="add-lang-zh-btn"
                          onClick={() => addSecondLanguage("zh")}
                        >
                          + Add 中文 (zh)
                        </button>
                      ) : null}
                    </div>
                  </div>

                  <div
                    className={
                      bilingualEnabled &&
                      isForeignOriginalProblem &&
                      isChineseLang(activeStatement.lang) &&
                      showOriginalReference &&
                      editorOriginalStatement
                        ? "bilingual-workbench"
                        : undefined
                    }
                    data-testid={
                      bilingualEnabled &&
                      isForeignOriginalProblem &&
                      isChineseLang(activeStatement.lang) &&
                      showOriginalReference &&
                      editorOriginalStatement
                        ? "bilingual-workbench"
                        : undefined
                    }
                  >
                    {bilingualEnabled &&
                    isForeignOriginalProblem &&
                    isChineseLang(activeStatement.lang) &&
                    showOriginalReference &&
                    editorOriginalStatement ? (
                      <BilingualOriginalReferencePane statement={editorOriginalStatement} />
                    ) : null}
                    <div className="form-stack">
                    <div className="field">
                      <label htmlFor={`stmt-title-${activeStatement.lang}`}>
                        Title ({activeStatement.lang})
                      </label>
                      <input
                        id={`stmt-title-${activeStatement.lang}`}
                        className="input"
                        required
                        value={activeStatement.title}
                        placeholder="e.g. 线段树区间求和 / Range Sum Query"
                        data-testid={`stmt-title-${activeStatement.lang}`}
                        onChange={(e) => updateActiveStatement({ title: e.target.value })}
                      />
                    </div>

                    <MarkdownLatexEditor
                      id={`stmt-desc-${activeStatement.lang}`}
                      label={`Description (${activeStatement.lang})`}
                      value={activeStatement.description_md}
                      onChange={(next) => updateActiveStatement({ description_md: next })}
                      placeholder="Write problem description using Markdown and $LaTeX$..."
                      rows={8}
                      allowImageUpload
                      actingOrgId={mode === "admin" ? null : targetOrgId}
                      testIdPrefix={`stmt-desc-${activeStatement.lang}`}
                    />

                    <MarkdownLatexEditor
                      id={`stmt-input-${activeStatement.lang}`}
                      label={`Input Format (${activeStatement.lang})`}
                      value={activeStatement.input_format_md}
                      onChange={(next) => updateActiveStatement({ input_format_md: next })}
                      placeholder="Describe input format..."
                      rows={4}
                      allowImageUpload={false}
                      testIdPrefix={`stmt-input-${activeStatement.lang}`}
                    />

                    <MarkdownLatexEditor
                      id={`stmt-output-${activeStatement.lang}`}
                      label={`Output Format (${activeStatement.lang})`}
                      value={activeStatement.output_format_md}
                      onChange={(next) => updateActiveStatement({ output_format_md: next })}
                      placeholder="Describe output format..."
                      rows={4}
                      allowImageUpload={false}
                      testIdPrefix={`stmt-output-${activeStatement.lang}`}
                    />

                    <MarkdownLatexEditor
                      id={`stmt-constraints-${activeStatement.lang}`}
                      label={`Constraints & Hints (${activeStatement.lang})`}
                      value={activeStatement.constraints_and_hints_md}
                      onChange={(next) =>
                        updateActiveStatement({ constraints_and_hints_md: next })
                      }
                      placeholder="$1 \le n \le 10^5$"
                      rows={4}
                      allowImageUpload={false}
                      testIdPrefix={`stmt-constraints-${activeStatement.lang}`}
                    />

                    <div className="field">
                      <div className="card-header-row" style={{ marginBottom: 6 }}>
                        <label>Samples ({activeStatement.lang})</label>
                        <button type="button" className="btn btn-sm" onClick={addSample}>
                          + Add Sample
                        </button>
                      </div>
                      <div className="section-stack" style={{ gap: 10 }}>
                        {activeStatement.samples.map((sample, idx) => (
                          <div key={idx} className="sample-editor-card">
                            <div className="card-header-row" style={{ marginBottom: 8 }}>
                              <strong>Sample #{idx + 1}</strong>
                              {activeStatement.samples.length > 1 ? (
                                <button
                                  type="button"
                                  className="btn btn-sm btn-danger"
                                  onClick={() => removeSample(idx)}
                                >
                                  Remove
                                </button>
                              ) : null}
                            </div>
                            <div className="sample-grid">
                              <div className="field">
                                <label htmlFor={`sample-in-${activeStatement.lang}-${idx}`}>
                                  Input
                                </label>
                                <textarea
                                  id={`sample-in-${activeStatement.lang}-${idx}`}
                                  className="md-textarea mono"
                                  rows={3}
                                  value={sample.input}
                                  onChange={(e) => updateSample(idx, { input: e.target.value })}
                                />
                              </div>
                              <div className="field">
                                <label htmlFor={`sample-out-${activeStatement.lang}-${idx}`}>
                                  Output
                                </label>
                                <textarea
                                  id={`sample-out-${activeStatement.lang}-${idx}`}
                                  className="md-textarea mono"
                                  rows={3}
                                  value={sample.output}
                                  onChange={(e) => updateSample(idx, { output: e.target.value })}
                                />
                              </div>
                            </div>
                            <div className="field" style={{ marginTop: 8 }}>
                              <label htmlFor={`sample-exp-${activeStatement.lang}-${idx}`}>
                                Explanation (optional Markdown)
                              </label>
                              <input
                                id={`sample-exp-${activeStatement.lang}-${idx}`}
                                className="input"
                                value={sample.explanation ?? ""}
                                onChange={(e) =>
                                  updateSample(idx, { explanation: e.target.value })
                                }
                              />
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                  </div>
                </div>

                <div className="row-actions">
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={submitting}
                    data-testid="save-problem-submit"
                  >
                    {submitting
                      ? "Saving..."
                      : editingCode
                        ? "Save Changes"
                        : "Create Problem Draft"}
                  </button>
                  <button type="button" className="btn" onClick={closeEditor}>
                    Cancel
                  </button>
                </div>
              </form>
            </section>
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

          <section className="card">
            <div className="card-header-row">
              <h2 className="section-heading" style={{ margin: 0 }}>
                Managed Problems {listData ? `(${listData.total})` : ""}
              </h2>
              <div className="row-actions">
                <input
                  className="inline-input"
                  value={searchQuery}
                  placeholder="Filter by code or title..."
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
                <select
                  className="inline-input"
                  value={statusFilter}
                  aria-label="Filter by status"
                  onChange={(e) => setStatusFilter(e.target.value as ProblemStatus | "")}
                >
                  <option value="">All Statuses</option>
                  <option value="draft">Draft</option>
                  <option value="published">Published</option>
                  <option value="archived">Archived</option>
                </select>
                <label className="checkbox-row">
                  <input
                    type="checkbox"
                    checked={missingDataOnly}
                    onChange={(e) => setMissingDataOnly(e.target.checked)}
                  />
                  <span>Missing Test Data Only</span>
                </label>
              </div>
            </div>

            {loading && !listData ? (
              <p className="muted-note">Loading managed problems...</p>
            ) : listData && listData.items.length === 0 ? (
              <p className="muted-note">No problems found. Click &ldquo;New Problem&rdquo; to author one.</p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Code</th>
                      <th>Title</th>
                      <th>Status</th>
                      <th>Test Data</th>
                      <th>Visibility</th>
                      <th>Difficulty</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(listData?.items ?? []).map((item) => (
                      <tr key={item.id} data-testid={`managed-problem-row-${item.problem_code}`}>
                        <td className="mono" style={{ fontWeight: 700 }}>
                          {item.problem_code}
                        </td>
                        <td>
                          <div className="row-actions" style={{ gap: 6 }}>
                            <Link
                              href={`/problems/${item.problem_code}`}
                              className="text-link"
                              style={{ fontWeight: 600 }}
                            >
                              {item.title}
                            </Link>
                            {bilingualEnabled &&
                            item.original_lang &&
                            !isChineseLang(item.original_lang) ? (
                              <span className="badge mono">
                                {item.original_lang.toUpperCase()}
                                {item.has_zh_translation ? " → ZH" : ""}
                              </span>
                            ) : null}
                            {bilingualEnabled && item.translation_stale ? (
                              <span
                                className="badge badge-warning"
                                data-testid={`problem-stale-badge-${item.problem_code}`}
                              >
                                译文过期
                              </span>
                            ) : null}
                          </div>
                        </td>
                        <td>
                          <span
                            className={`badge ${
                              item.status === "published"
                                ? "badge-success"
                                : item.status === "draft"
                                  ? "badge-warning"
                                  : ""
                            }`}
                          >
                            {item.status}
                          </span>
                        </td>
                        <td>
                          {item.has_test_bundle ? (
                            <span className="badge badge-success">Ready</span>
                          ) : (
                            <span className="badge badge-danger">Missing Test Data</span>
                          )}
                        </td>
                        <td>
                          <span className="badge">{item.visibility}</span>
                        </td>
                        <td>
                          <span className="badge">{item.difficulty}</span>
                        </td>
                        <td>
                          <div className="row-actions">
                            <Link
                              href={`/problems/${item.problem_code}`}
                              className="btn btn-sm"
                              data-testid={`view-problem-${item.problem_code}`}
                            >
                              View
                            </Link>
                            <button
                              type="button"
                              className="btn btn-sm"
                              data-testid={`manage-bundles-${item.problem_code}`}
                              onClick={() => {
                                setEditorOpen(false);
                                setBundleTargetCode(item.problem_code);
                              }}
                            >
                              Test Data
                            </button>
                            {isFeatureEnabled("aiTestcaseGenerator") ? (
                              <Link
                                href={
                                  mode === "admin"
                                    ? `/admin/problems/${item.problem_code}/testdata`
                                    : `/teach/problems/${item.problem_code}/testdata`
                                }
                                className="btn btn-sm"
                                data-testid={`testdata-studio-${item.problem_code}`}
                              >
                                AI Generator
                              </Link>
                            ) : null}
                            {item.status === "draft" ? (
                              <button
                                type="button"
                                className={`btn btn-sm ${
                                  item.has_test_bundle ? "btn-primary" : ""
                                }`}
                                data-testid={`publish-problem-${item.problem_code}`}
                                onClick={() => void handlePublish(item.problem_code)}
                              >
                                Publish
                              </button>
                            ) : null}
                            {bilingualEnabled &&
                            item.original_lang &&
                            !isChineseLang(item.original_lang) ? (
                              <button
                                type="button"
                                className="btn btn-sm"
                                data-testid={`translate-problem-${item.problem_code}`}
                                onClick={() => {
                                  setBundleTargetCode(null);
                                  void openEditForm(
                                    item.problem_code,
                                    item.has_zh_translation ? "zh" : item.original_lang ?? undefined,
                                  );
                                }}
                              >
                                {item.translation_stale
                                  ? "重新翻译"
                                  : item.has_zh_translation
                                    ? "译文编辑"
                                    : "AI 翻译"}
                              </button>
                            ) : null}
                            <button
                              type="button"
                              className="btn btn-sm"
                              data-testid={`edit-problem-${item.problem_code}`}
                              onClick={() => {
                                setBundleTargetCode(null);
                                void openEditForm(item.problem_code);
                              }}
                            >
                              Edit
                            </button>
                            {governanceEnabled &&
                            mode === "teach" &&
                            item.visibility === "org_only" &&
                            item.status === "published" &&
                            item.has_test_bundle ? (
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                data-testid={`request-promotion-${item.problem_code}`}
                                onClick={() => setPromotionTarget(item)}
                              >
                                Request Promotion
                              </button>
                            ) : null}
                            {governanceEnabled && mode === "admin" && item.has_test_bundle ? (
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={govBusyKey === `rejudge:${item.problem_code}`}
                                data-testid={`rejudge-problem-${item.problem_code}`}
                                onClick={() => void handleAdminRejudge(item.problem_code)}
                              >
                                Rejudge
                              </button>
                            ) : null}
                            {governanceEnabled &&
                            mode === "admin" &&
                            item.visibility === "platform_public" &&
                            item.origin_org_id !== null ? (
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={govBusyKey === `demote:${item.problem_code}`}
                                data-testid={`demote-problem-${item.problem_code}`}
                                onClick={() => void handleAdminDemote(item.problem_code)}
                              >
                                Demote
                              </button>
                            ) : null}
                            <button
                              type="button"
                              className={`btn btn-sm ${
                                item.status === "archived" ? "" : "btn-danger"
                              }`}
                              onClick={() =>
                                void handleArchiveToggle(item.problem_code, item.status)
                              }
                            >
                              {item.status === "archived" ? "Restore" : "Archive"}
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {governanceEnabled && mode === "teach" ? (
            <>
              <section className="card" data-testid="teach-promoted-problems-section">
                <div className="card-header-row">
                  <h2 className="section-heading" style={{ marginBottom: 0 }}>
                    Promoted Platform Public Problems ({promotedProblems.length})
                  </h2>
                  <span className="muted-note">
                    Direct writes are managed by Platform Admin. Submit Edit Proposals for errata.
                  </span>
                </div>
                {promotedProblems.length === 0 ? (
                  <p className="muted-note">
                    No organization problems have been promoted to Platform Public yet.
                  </p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Code</th>
                          <th>Title</th>
                          <th>Status</th>
                          <th>Difficulty</th>
                          <th>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {promotedProblems.map((prob) => (
                          <tr
                            key={prob.id}
                            data-testid={`teach-promoted-row-${prob.problem_code}`}
                          >
                            <td className="mono" style={{ fontWeight: 700 }}>
                              {prob.problem_code}
                            </td>
                            <td>
                              <Link href={`/problems/${prob.problem_code}`} className="text-link">
                                {prob.title}
                              </Link>
                            </td>
                            <td>
                              <span
                                className={`badge ${
                                  prob.status === "published"
                                    ? "badge-success"
                                    : prob.status === "draft"
                                      ? "badge-warning"
                                      : ""
                                }`}
                              >
                                {prob.status}
                              </span>
                            </td>
                            <td>
                              <span className="badge">{prob.difficulty}</span>
                            </td>
                            <td>
                              <div className="row-actions">
                                <Link
                                  href={`/problems/${prob.problem_code}`}
                                  className="btn btn-sm"
                                >
                                  View
                                </Link>
                                <button
                                  type="button"
                                  className="btn btn-sm btn-primary"
                                  data-testid={`teach-propose-edit-${prob.problem_code}`}
                                  onClick={() => setProposalTarget(prob)}
                                >
                                  Propose Edit
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {teachReports.length > 0 ? (
                <section className="card" data-testid="teach-data-reports-section">
                  <div className="card-header-row">
                    <h2 className="section-heading" style={{ marginBottom: 0 }}>
                      Open Data Issue Reports ({teachReports.length})
                    </h2>
                  </div>
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>ID</th>
                          <th>Problem</th>
                          <th>Submission</th>
                          <th>Reason</th>
                          <th>Description</th>
                          <th>Status</th>
                          <th>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {teachReports.map((rep) => (
                          <tr key={rep.id} data-testid={`teach-report-row-${rep.id}`}>
                            <td className="mono">#{rep.id}</td>
                            <td className="mono">{rep.problem_code}</td>
                            <td className="mono">#{rep.submission_id}</td>
                            <td>
                              <span className="badge badge-warning">
                                {DATA_ISSUE_REASON_LABELS[rep.reason_category]}
                              </span>
                            </td>
                            <td>{rep.description}</td>
                            <td>
                              <span className={`badge ${dataIssueStatusBadgeClass(rep.status)}`}>
                                {rep.status}
                              </span>
                            </td>
                            <td>
                              <div className="row-actions">
                                <button
                                  type="button"
                                  className="btn btn-sm btn-danger"
                                  disabled={govBusyKey === `teach-rep:${rep.id}`}
                                  data-testid={`teach-downgrade-report-${rep.id}`}
                                  onClick={() => void handleTeachReportTriage(rep, "downgrade")}
                                >
                                  Downgrade
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm btn-primary"
                                  disabled={govBusyKey === `teach-rep:${rep.id}`}
                                  data-testid={`teach-resolve-report-${rep.id}`}
                                  onClick={() => void handleTeachReportTriage(rep, "resolve")}
                                >
                                  Resolve
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={govBusyKey === `teach-rep:${rep.id}`}
                                  data-testid={`teach-dismiss-report-${rep.id}`}
                                  onClick={() => void handleTeachReportTriage(rep, "dismiss")}
                                >
                                  Dismiss
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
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
                `Submitted promotion request #${req.id} for ${req.problem_code} to Platform Admin.`,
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
              setFeedback(
                `Submitted edit proposal #${prop.id} ("${prop.summary}") for ${prop.problem_code}.`,
              );
            }}
          />
        </>
      )}
    </div>
  );
}
