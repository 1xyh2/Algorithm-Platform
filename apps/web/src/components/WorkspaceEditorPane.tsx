"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  AlertTriangle,
  BookMarked,
  Play,
  RotateCcw,
  Save,
  Send,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from "react";

import { CustomRunDrawer, type CustomRunPhase } from "@/components/CustomRunDrawer";
import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import {
  SubmissionStatusPanel,
  type SubmissionPhase,
} from "@/components/SubmissionStatusPanel";
import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  createCustomRun,
  customRunEventsUrl,
  customRunFileStorageKey,
  customRunProblemStorageKey,
  fetchCustomRunStatus,
  isTerminalCustomRunStatus,
  readCustomRunIO,
  writeCustomRunIO,
  type CustomRunResult,
} from "@/lib/custom-run-api";
import {
  createProblemSubmission,
  fetchSubmissionDetail,
  submissionEventsUrl,
  type SubmissionCaseResult,
  type SubmissionDetail,
  type SubmissionProgressPayload,
  type SubmissionSummary,
} from "@/lib/submission-api";
import type { ProblemSample } from "@/lib/types";
import {
  createWorkspaceFile,
  duplicateWorkspaceFile,
  ensureProblemWorkspaceFile,
  extractVersionConflictState,
  patchWorkspaceNode,
  saveWorkspaceFile,
} from "@/lib/workspace-api";
import {
  WORKSPACE_AUTOSAVE_DEBOUNCE_MS,
  WORKSPACE_LANGUAGES,
  WORKSPACE_LANGUAGE_ORDER,
  WORKSPACE_MAX_FILE_BYTES,
  buildProblemSolutionFilename,
  familyForLanguage,
  formatByteSize,
  isLanguageFamilySwitch,
  normalizeWorkspaceLanguage,
  replaceFileExtension,
  splitFilename,
  utf8ByteLength,
  type WorkspaceFileDetail,
  type WorkspaceLanguage,
  type WorkspaceNodeSummary,
  type WorkspaceSaveState,
} from "@/lib/workspace-domain";
import {
  clearEmergencyDraft,
  readEmergencyDraft,
  workspaceFileDraftKey,
  workspaceProblemDraftKey,
  writeEmergencyDraft,
  type WorkspaceEmergencyDraft,
} from "@/lib/workspace-drafts";
import {
  DEFAULT_WORKSPACE_POLICY_HOOKS,
  shouldShowTemplateInsertButton,
  type LiveShareAdapter,
  type WorkspacePolicyHooks,
} from "@/lib/workspace-seams";

export interface LazyProblemTarget {
  id: number;
  problem_code: string;
}

export interface WorkspaceEditorPaneProps {
  userId: number;
  file: WorkspaceFileDetail | null;
  reloadToken?: number;
  lazyProblem?: LazyProblemTarget | null;
  problemSamples?: ProblemSample[];
  preferredLanguage: WorkspaceLanguage;
  actingOrgId?: number | null;
  headerLeftSlot?: ReactNode;
  headerRightSlot?: ReactNode;
  footerActionSlot?: ReactNode;
  policyHooks?: WorkspacePolicyHooks;
  liveShareAdapter?: LiveShareAdapter;
  onLiveShareReady?: (bridge: LiveShareAdapter) => void;
  onFileMaterialized?: (detail: WorkspaceFileDetail) => void;
  onFileUpdated?: (detail: WorkspaceFileDetail) => void;
  onNodePatched?: (node: WorkspaceNodeSummary) => void;
  onSubmissionCreated?: (summary: SubmissionSummary) => void;
  onSubmissionFinished?: (detail: SubmissionDetail) => void;
  onInspectSubmissionDetail?: (detail: SubmissionDetail) => void;
  onReportDataIssue?: (detail: SubmissionDetail) => void;
  flushSaveRef?: MutableRefObject<(() => Promise<WorkspaceFileDetail | null>) | null>;
  insertSnippetRef?: MutableRefObject<((snippet: string) => boolean) | null>;
}

const POLL_FALLBACK_INTERVAL_MS = 500;
const POLL_FALLBACK_MAX_MS = 90_000;
const SUBMISSION_POLL_MAX_MS = 180_000;

function upsertLiveCaseResult(
  existing: SubmissionCaseResult[],
  incoming: SubmissionCaseResult,
): SubmissionCaseResult[] {
  const idx = existing.findIndex((item) => item.case_id === incoming.case_id);
  if (idx >= 0) {
    const copy = existing.slice();
    copy[idx] = incoming;
    return copy;
  }
  return [...existing, incoming];
}

export function WorkspaceEditorPane({
  userId,
  file,
  reloadToken = 0,
  lazyProblem = null,
  problemSamples = [],
  preferredLanguage,
  actingOrgId = null,
  headerLeftSlot,
  headerRightSlot,
  footerActionSlot,
  policyHooks = DEFAULT_WORKSPACE_POLICY_HOOKS,
  liveShareAdapter,
  onLiveShareReady,
  onFileMaterialized,
  onFileUpdated,
  onNodePatched,
  onSubmissionCreated,
  onSubmissionFinished,
  onInspectSubmissionDetail,
  onReportDataIssue,
  flushSaveRef,
  insertSnippetRef,
}: WorkspaceEditorPaneProps) {
  const initialLang = file?.node.language ?? preferredLanguage;
  const [content, setContent] = useState<string>(
    () => file?.content ?? WORKSPACE_LANGUAGES[initialLang].starterCode,
  );
  const [language, setLanguage] = useState<WorkspaceLanguage>(initialLang);
  const [saveState, setSaveState] = useState<WorkspaceSaveState>(() => ({
    kind: "saved",
    savedAt: file?.updated_at ?? null,
  }));
  const [recoverableDraft, setRecoverableDraft] = useState<WorkspaceEmergencyDraft | null>(null);
  const [pendingLanguageSwitch, setPendingLanguageSwitch] = useState<WorkspaceLanguage | null>(
    null,
  );
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [consoleOpen, setConsoleOpen] = useState(false);
  const [runPhase, setRunPhase] = useState<CustomRunPhase>({ kind: "idle" });
  const [customStdin, setCustomStdin] = useState<string>("");
  const [customExpectedOutput, setCustomExpectedOutput] = useState<string>("");
  const [submissionPanelOpen, setSubmissionPanelOpen] = useState(false);
  const [submissionPhase, setSubmissionPhase] = useState<SubmissionPhase>({ kind: "idle" });
  const [inspectedSubmission, setInspectedSubmission] = useState<SubmissionDetail | null>(null);

  const activeTargetKey = file
    ? `file:${file.node.id}`
    : lazyProblem
      ? `lazy:${lazyProblem.id}`
      : "empty";
  const boundProblemId = file?.node.problem_id ?? lazyProblem?.id ?? null;
  const boundProblemCode = file?.node.problem_code ?? lazyProblem?.problem_code ?? null;

  const customStdinRef = useRef<string>(customStdin);
  const customExpectedRef = useRef<string>(customExpectedOutput);
  const runEpochRef = useRef<number>(0);
  const eventSourceRef = useRef<EventSource | null>(null);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const subEpochRef = useRef<number>(0);
  const subEventSourceRef = useRef<EventSource | null>(null);
  const subPollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const subAbortRef = useRef<AbortController | null>(null);
  const prevRunScopeRef = useRef<{
    targetKey: string;
    fileId: number | null;
    problemId: number | null;
    userId: number;
    actingOrgId: number | null;
  } | null>(null);

  customStdinRef.current = customStdin;
  customExpectedRef.current = customExpectedOutput;

  const fileRef = useRef<WorkspaceFileDetail | null>(file);
  const lazyProblemRef = useRef<LazyProblemTarget | null>(lazyProblem);
  const preferredLanguageRef = useRef<WorkspaceLanguage>(preferredLanguage);
  const reloadTokenRef = useRef<number>(reloadToken);
  const contentRef = useRef<string>(content);
  const languageRef = useRef<WorkspaceLanguage>(language);
  const expectedVersionRef = useRef<number>(file?.version ?? 1);
  const localEditSeqRef = useRef<number>(0);
  const dirtyRef = useRef<boolean>(false);
  const saveStateRef = useRef<WorkspaceSaveState>(saveState);
  const activeKeyRef = useRef<string>(activeTargetKey);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inFlightPromiseRef = useRef<Promise<WorkspaceFileDetail | null> | null>(null);
  const pendingFollowupRef = useRef<boolean>(false);
  const pendingCopyCarryoverRef = useRef<{
    nodeId: number;
    content: string;
    language: WorkspaceLanguage;
  } | null>(null);
  const scheduleAutoSaveRef = useRef<(() => void) | null>(null);
  const flushSaveInternalRef = useRef<() => Promise<WorkspaceFileDetail | null>>(
    async () => null,
  );

  const onFileMaterializedRef = useRef(onFileMaterialized);
  const onFileUpdatedRef = useRef(onFileUpdated);
  const onNodePatchedRef = useRef(onNodePatched);
  const onSubmissionCreatedRef = useRef(onSubmissionCreated);
  const onSubmissionFinishedRef = useRef(onSubmissionFinished);

  fileRef.current = file;
  lazyProblemRef.current = lazyProblem;
  preferredLanguageRef.current = preferredLanguage;
  reloadTokenRef.current = reloadToken;

  const updateSaveState = useCallback((next: WorkspaceSaveState) => {
    saveStateRef.current = next;
    setSaveState(next);
  }, []);

  useEffect(() => {
    onFileMaterializedRef.current = onFileMaterialized;
    onFileUpdatedRef.current = onFileUpdated;
    onNodePatchedRef.current = onNodePatched;
    onSubmissionCreatedRef.current = onSubmissionCreated;
    onSubmissionFinishedRef.current = onSubmissionFinished;
  }, [
    onFileMaterialized,
    onFileUpdated,
    onNodePatched,
    onSubmissionCreated,
    onSubmissionFinished,
  ]);

  const cancelDebounce = useCallback(() => {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
  }, []);

  const scheduleAutoSave = useCallback(() => {
    cancelDebounce();
    debounceTimerRef.current = setTimeout(() => {
      debounceTimerRef.current = null;
      void flushSaveInternalRef.current();
    }, WORKSPACE_AUTOSAVE_DEBOUNCE_MS);
  }, [cancelDebounce]);

  const currentDraftKey = useCallback(
    (langOverride?: WorkspaceLanguage): string | null => {
      const currentFile = fileRef.current;
      if (currentFile) {
        return workspaceFileDraftKey(userId, currentFile.node.id);
      }
      const lp = lazyProblemRef.current;
      if (lp) {
        return workspaceProblemDraftKey(userId, lp.id, langOverride ?? languageRef.current);
      }
      return null;
    },
    [userId],
  );

  const loadedTargetRef = useRef<{
    key: string;
    reloadToken: number;
    userId: number;
  } | null>(null);

  useEffect(() => {
    const loaded = loadedTargetRef.current;
    if (
      loaded !== null &&
      loaded.key === activeTargetKey &&
      loaded.reloadToken === reloadToken &&
      loaded.userId === userId
    ) {
      return;
    }

    loadedTargetRef.current = { key: activeTargetKey, reloadToken, userId };
    activeKeyRef.current = activeTargetKey;

    const currentFile = fileRef.current;
    const currentLazy = lazyProblemRef.current;
    const currentPreferred = preferredLanguageRef.current;

    cancelDebounce();
    pendingFollowupRef.current = false;
    setPendingLanguageSwitch(null);
    setActionError(null);

    if (currentFile) {
      const carryover =
        pendingCopyCarryoverRef.current &&
        pendingCopyCarryoverRef.current.nodeId === currentFile.node.id
          ? pendingCopyCarryoverRef.current
          : null;
      pendingCopyCarryoverRef.current = null;
      const nextLang = carryover
        ? carryover.language
        : normalizeWorkspaceLanguage(currentFile.node.language);
      const nextContent = carryover ? carryover.content : currentFile.content;
      setContent(nextContent);
      contentRef.current = nextContent;
      setLanguage(nextLang);
      languageRef.current = nextLang;
      expectedVersionRef.current = currentFile.version;
      if (carryover) {
        localEditSeqRef.current = 1;
        dirtyRef.current = true;
        setRecoverableDraft(null);
        updateSaveState({ kind: "unsaved" });
        scheduleAutoSaveRef.current?.();
      } else {
        localEditSeqRef.current = 0;
        dirtyRef.current = false;
        updateSaveState({ kind: "saved", savedAt: currentFile.updated_at });
        const draft = readEmergencyDraft(workspaceFileDraftKey(userId, currentFile.node.id));
        if (draft && draft.content !== currentFile.content) {
          setRecoverableDraft(draft);
        } else {
          setRecoverableDraft(null);
        }
      }
    } else if (currentLazy) {
      const starter = WORKSPACE_LANGUAGES[currentPreferred].starterCode;
      setLanguage(currentPreferred);
      languageRef.current = currentPreferred;
      setContent(starter);
      contentRef.current = starter;
      expectedVersionRef.current = 1;
      localEditSeqRef.current = 0;
      dirtyRef.current = false;
      updateSaveState({ kind: "saved", savedAt: null });

      const draft = readEmergencyDraft(
        workspaceProblemDraftKey(userId, currentLazy.id, currentPreferred),
      );
      if (draft && draft.content !== starter) {
        setRecoverableDraft(draft);
      } else {
        setRecoverableDraft(null);
      }
    } else {
      setRecoverableDraft(null);
    }
  }, [activeTargetKey, cancelDebounce, reloadToken, updateSaveState, userId]);

  useEffect(() => {
    if (!file) {
      return;
    }
    const nextLang = normalizeWorkspaceLanguage(file.node.language);
    if (nextLang !== languageRef.current) {
      setLanguage(nextLang);
      languageRef.current = nextLang;
    }
  }, [file]);

  const flushSave = useCallback(async (): Promise<WorkspaceFileDetail | null> => {
    cancelDebounce();
    const isConflict = () => saveStateRef.current.kind === "conflict";

    if (isConflict()) {
      return null;
    }

    if (inFlightPromiseRef.current) {
      pendingFollowupRef.current = true;
      await inFlightPromiseRef.current;
      if (inFlightPromiseRef.current) {
        await inFlightPromiseRef.current;
      }
      if (isConflict() || saveStateRef.current.kind === "error") {
        return null;
      }
      if (dirtyRef.current) {
        return flushSaveInternalRef.current();
      }
      return fileRef.current;
    }

    const currentFile = fileRef.current;
    const currentLazy = lazyProblemRef.current;
    if (!currentFile && !currentLazy) {
      return null;
    }
    if (currentFile && !dirtyRef.current) {
      return currentFile;
    }
    if (!currentFile && !dirtyRef.current) {
      return null;
    }

    const saveSeq = localEditSeqRef.current;
    const snapshotContent = contentRef.current;
    const snapshotLang = languageRef.current;
    const snapshotKey = activeKeyRef.current;
    const snapshotExpectedVersion = expectedVersionRef.current;

    if (utf8ByteLength(snapshotContent) > WORKSPACE_MAX_FILE_BYTES) {
      updateSaveState({
        kind: "error",
        message: `文件大小超过上限 ${formatByteSize(WORKSPACE_MAX_FILE_BYTES)}`,
      });
      return null;
    }

    updateSaveState({ kind: "saving" });
    setActionError(null);

    const run = (async (): Promise<WorkspaceFileDetail | null> => {
      try {
        if (!currentFile && currentLazy) {
          const created = await ensureProblemWorkspaceFile(
            currentLazy.problem_code,
            {
              language: snapshotLang,
              content: snapshotContent,
              create_new: false,
            },
            actingOrgId,
          );
          if (activeKeyRef.current !== snapshotKey) {
            return created;
          }
          clearEmergencyDraft(workspaceProblemDraftKey(userId, currentLazy.id, snapshotLang));
          const materializedKey = `file:${created.node.id}`;
          fileRef.current = created;
          expectedVersionRef.current = created.version;
          activeKeyRef.current = materializedKey;
          loadedTargetRef.current = {
            key: materializedKey,
            reloadToken: reloadTokenRef.current,
            userId,
          };

          const hasNewerLocalEdits = localEditSeqRef.current > saveSeq;
          dirtyRef.current = hasNewerLocalEdits;
          if (!hasNewerLocalEdits) {
            clearEmergencyDraft(workspaceFileDraftKey(userId, created.node.id));
            updateSaveState({ kind: "saved", savedAt: created.updated_at });
          } else {
            writeEmergencyDraft(workspaceFileDraftKey(userId, created.node.id), {
              content: contentRef.current,
              baseVersion: created.version,
              language: languageRef.current,
              updatedAt: new Date().toISOString(),
            });
            updateSaveState({ kind: "unsaved" });
          }
          setRecoverableDraft(null);
          onFileMaterializedRef.current?.(created);
          return created;
        }

        if (!currentFile) {
          return null;
        }

        const saved = await saveWorkspaceFile(currentFile.node.id, {
          content: snapshotContent,
          expected_version: snapshotExpectedVersion,
          language: snapshotLang,
        });
        if (activeKeyRef.current !== snapshotKey) {
          return saved;
        }

        fileRef.current = saved;
        expectedVersionRef.current = saved.version;
        const hasNewerLocalEdits = localEditSeqRef.current > saveSeq;
        dirtyRef.current = hasNewerLocalEdits;

        if (!hasNewerLocalEdits) {
          clearEmergencyDraft(workspaceFileDraftKey(userId, saved.node.id));
          updateSaveState({ kind: "saved", savedAt: saved.updated_at });
        } else {
          writeEmergencyDraft(workspaceFileDraftKey(userId, saved.node.id), {
            content: contentRef.current,
            baseVersion: saved.version,
            language: languageRef.current,
            updatedAt: new Date().toISOString(),
          });
          updateSaveState({ kind: "unsaved" });
        }
        setRecoverableDraft(null);
        onFileUpdatedRef.current?.(saved);
        return saved;
      } catch (err: unknown) {
        if (activeKeyRef.current !== snapshotKey) {
          return null;
        }
        const conflict = extractVersionConflictState(err);
        if (conflict) {
          updateSaveState({ kind: "conflict", serverState: conflict });
          return null;
        }
        updateSaveState({
          kind: "error",
          message: getLocalizedApiError(err, "保存文件失败"),
        });
        return null;
      } finally {
        inFlightPromiseRef.current = null;
        const sameTarget =
          activeKeyRef.current === snapshotKey ||
          (snapshotKey.startsWith("lazy:") && activeKeyRef.current.startsWith("file:"));
        if (
          sameTarget &&
          dirtyRef.current &&
          saveStateRef.current.kind !== "conflict" &&
          saveStateRef.current.kind !== "error"
        ) {
          if (pendingFollowupRef.current) {
            pendingFollowupRef.current = false;
            void flushSaveInternalRef.current();
          } else {
            scheduleAutoSave();
          }
        } else {
          pendingFollowupRef.current = false;
        }
      }
    })();

    inFlightPromiseRef.current = run;
    return run;
  }, [actingOrgId, cancelDebounce, scheduleAutoSave, updateSaveState, userId]);

  flushSaveInternalRef.current = flushSave;

  useEffect(() => {
    if (flushSaveRef) {
      flushSaveRef.current = flushSave;
      return () => {
        flushSaveRef.current = null;
      };
    }
    return undefined;
  }, [flushSave, flushSaveRef]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void flushSaveInternalRef.current();
      }
    };
    const handleVisibility = () => {
      if (document.visibilityState === "hidden" && dirtyRef.current) {
        void flushSaveInternalRef.current();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("visibilitychange", handleVisibility);
      cancelDebounce();
    };
  }, [cancelDebounce]);

  const handleEditorChange = useCallback(
    (nextValue: string) => {
      if (nextValue === contentRef.current) {
        return;
      }
      localEditSeqRef.current += 1;
      setContent(nextValue);
      contentRef.current = nextValue;
      dirtyRef.current = true;
      setRecoverableDraft(null);

      const draftKey = currentDraftKey();
      if (draftKey) {
        writeEmergencyDraft(draftKey, {
          content: nextValue,
          baseVersion: expectedVersionRef.current,
          language: languageRef.current,
          updatedAt: new Date().toISOString(),
        });
      }

      if (saveStateRef.current.kind !== "conflict") {
        updateSaveState({ kind: "unsaved" });
        scheduleAutoSave();
      }
    },
    [currentDraftKey, scheduleAutoSave, updateSaveState],
  );

  const handleExplicitSave = useCallback(async () => {
    if (!fileRef.current && lazyProblemRef.current) {
      dirtyRef.current = true;
    }
    await flushSave();
  }, [flushSave]);

  const handleApplyDraft = useCallback(() => {
    if (!recoverableDraft) {
      return;
    }
    const draft = recoverableDraft;
    const currentFile = fileRef.current;

    cancelDebounce();
    localEditSeqRef.current += 1;
    setContent(draft.content);
    contentRef.current = draft.content;
    dirtyRef.current = true;
    setRecoverableDraft(null);

    if (currentFile) {
      const validBaseVersion =
        Number.isInteger(draft.baseVersion) && draft.baseVersion >= 1
          ? draft.baseVersion
          : null;
      if (validBaseVersion !== null) {
        expectedVersionRef.current = validBaseVersion;
      }

      if (validBaseVersion === null || validBaseVersion !== currentFile.version) {
        if (validBaseVersion === null) {
          updateSaveState({ kind: "conflict", serverState: currentFile });
          return;
        }
        updateSaveState({ kind: "unsaved" });
        void flushSaveInternalRef.current();
        return;
      }

      updateSaveState({ kind: "unsaved" });
      scheduleAutoSave();
      return;
    }

    const draftLang = normalizeWorkspaceLanguage(draft.language);
    setLanguage(draftLang);
    languageRef.current = draftLang;
    updateSaveState({ kind: "unsaved" });
    scheduleAutoSave();
  }, [cancelDebounce, recoverableDraft, scheduleAutoSave, updateSaveState]);

  const handleDiscardDraft = useCallback(() => {
    const key = currentDraftKey();
    if (key) {
      clearEmergencyDraft(key);
    }
    setRecoverableDraft(null);
  }, [currentDraftKey]);

  const handleConflictLoadLatest = useCallback(() => {
    if (saveState.kind !== "conflict") {
      return;
    }
    const latest = saveState.serverState;
    cancelDebounce();
    localEditSeqRef.current += 1;
    setContent(latest.content);
    contentRef.current = latest.content;
    expectedVersionRef.current = latest.version;
    fileRef.current = latest;
    dirtyRef.current = false;
    const key = workspaceFileDraftKey(userId, latest.node.id);
    clearEmergencyDraft(key);
    setRecoverableDraft(null);
    updateSaveState({ kind: "saved", savedAt: latest.updated_at });
    onFileUpdatedRef.current?.(latest);
  }, [cancelDebounce, saveState, updateSaveState, userId]);

  const handleConflictForceOverwrite = useCallback(async () => {
    if (saveState.kind !== "conflict" || !fileRef.current) {
      return;
    }
    const saveSeq = localEditSeqRef.current;
    const snapshotContent = contentRef.current;
    const snapshotLang = languageRef.current;
    setActionBusy(true);
    setActionError(null);
    try {
      const saved = await saveWorkspaceFile(fileRef.current.node.id, {
        content: snapshotContent,
        expected_version: saveState.serverState.version,
        force_overwrite: true,
        language: snapshotLang,
      });
      fileRef.current = saved;
      expectedVersionRef.current = saved.version;
      const hasNewerLocalEdits = localEditSeqRef.current > saveSeq;
      dirtyRef.current = hasNewerLocalEdits;
      if (!hasNewerLocalEdits) {
        clearEmergencyDraft(workspaceFileDraftKey(userId, saved.node.id));
        updateSaveState({ kind: "saved", savedAt: saved.updated_at });
      } else {
        writeEmergencyDraft(workspaceFileDraftKey(userId, saved.node.id), {
          content: contentRef.current,
          baseVersion: saved.version,
          language: languageRef.current,
          updatedAt: new Date().toISOString(),
        });
        updateSaveState({ kind: "unsaved" });
        scheduleAutoSave();
      }
      setRecoverableDraft(null);
      onFileUpdatedRef.current?.(saved);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "强制覆盖失败"));
    } finally {
      setActionBusy(false);
    }
  }, [saveState, scheduleAutoSave, updateSaveState, userId]);

  scheduleAutoSaveRef.current = scheduleAutoSave;

  const handleConflictSaveAsCopy = useCallback(async () => {
    if (saveState.kind !== "conflict" || !fileRef.current) {
      return;
    }
    setActionBusy(true);
    setActionError(null);
    const saveSeq = localEditSeqRef.current;
    try {
      const origId = fileRef.current.node.id;
      const copy = await duplicateWorkspaceFile(origId, {
        content: contentRef.current,
        language: languageRef.current,
      });
      clearEmergencyDraft(workspaceFileDraftKey(userId, origId));
      if (localEditSeqRef.current > saveSeq) {
        const liveContent = contentRef.current;
        const liveLang = languageRef.current;
        writeEmergencyDraft(workspaceFileDraftKey(userId, copy.node.id), {
          content: liveContent,
          baseVersion: copy.version,
          language: liveLang,
          updatedAt: new Date().toISOString(),
        });
        pendingCopyCarryoverRef.current = {
          nodeId: copy.node.id,
          content: liveContent,
          language: liveLang,
        };
        dirtyRef.current = true;
        updateSaveState({ kind: "unsaved" });
      } else {
        dirtyRef.current = false;
        updateSaveState({ kind: "saved", savedAt: copy.updated_at });
      }
      onFileMaterializedRef.current?.(copy);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "另存副本失败"));
    } finally {
      setActionBusy(false);
    }
  }, [saveState, updateSaveState, userId]);

  const applySameFamilyLanguage = useCallback(
    async (targetLang: WorkspaceLanguage) => {
      const currentFile = fileRef.current;
      if (!currentFile) {
        const prevStarter = WORKSPACE_LANGUAGES[languageRef.current].starterCode;
        setLanguage(targetLang);
        languageRef.current = targetLang;
        if (!dirtyRef.current || contentRef.current === prevStarter) {
          const nextStarter = WORKSPACE_LANGUAGES[targetLang].starterCode;
          setContent(nextStarter);
          contentRef.current = nextStarter;
        }
        return;
      }

      setActionBusy(true);
      setActionError(null);
      try {
        const updatedNode = await patchWorkspaceNode(
          currentFile.node.id,
          { language: targetLang },
          actingOrgId,
        );
        setLanguage(targetLang);
        languageRef.current = targetLang;
        fileRef.current = { ...currentFile, node: updatedNode };
        onNodePatchedRef.current?.(updatedNode);
      } catch (err: unknown) {
        setActionError(getLocalizedApiError(err, "切换语言失败"));
      } finally {
        setActionBusy(false);
      }
    },
    [actingOrgId],
  );

  const handleLanguageSelect = useCallback(
    (targetLang: WorkspaceLanguage) => {
      if (targetLang === languageRef.current) {
        return;
      }
      if (!fileRef.current) {
        const prevStarter = WORKSPACE_LANGUAGES[languageRef.current].starterCode;
        const wasStarter = contentRef.current === prevStarter;
        setLanguage(targetLang);
        languageRef.current = targetLang;
        if (!dirtyRef.current || wasStarter) {
          const nextStarter = WORKSPACE_LANGUAGES[targetLang].starterCode;
          setContent(nextStarter);
          contentRef.current = nextStarter;
        }
        if (lazyProblemRef.current) {
          const draft = readEmergencyDraft(
            workspaceProblemDraftKey(userId, lazyProblemRef.current.id, targetLang),
          );
          if (draft && draft.content !== contentRef.current) {
            setRecoverableDraft(draft);
          } else {
            setRecoverableDraft(null);
          }
        }
        return;
      }

      if (!isLanguageFamilySwitch(languageRef.current, targetLang)) {
        void applySameFamilyLanguage(targetLang);
        return;
      }
      setPendingLanguageSwitch(targetLang);
    },
    [applySameFamilyLanguage, userId],
  );

  const handleConfirmRenameAndSwitch = useCallback(async () => {
    if (!pendingLanguageSwitch || !fileRef.current) {
      return;
    }
    const targetLang = pendingLanguageSwitch;
    const currentFile = fileRef.current;
    const nextName = replaceFileExtension(currentFile.node.name, targetLang);
    setActionBusy(true);
    setActionError(null);
    try {
      const updatedNode = await patchWorkspaceNode(
        currentFile.node.id,
        { name: nextName, language: targetLang },
        actingOrgId,
      );
      setLanguage(targetLang);
      languageRef.current = targetLang;
      fileRef.current = { ...currentFile, node: updatedNode };
      setPendingLanguageSwitch(null);
      onNodePatchedRef.current?.(updatedNode);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "修改扩展名并切换语言失败"));
    } finally {
      setActionBusy(false);
    }
  }, [actingOrgId, pendingLanguageSwitch]);

  const handleConfirmCreateNewLangFile = useCallback(async () => {
    if (!pendingLanguageSwitch || !fileRef.current) {
      return;
    }
    const targetLang = pendingLanguageSwitch;
    const currentFile = fileRef.current;
    setActionBusy(true);
    setActionError(null);
    try {
      if (dirtyRef.current && saveStateRef.current.kind !== "conflict") {
        await flushSave();
      }
      let created: WorkspaceFileDetail;
      if (currentFile.node.problem_id !== null && currentFile.node.problem_code) {
        created = await ensureProblemWorkspaceFile(
          currentFile.node.problem_code,
          { language: targetLang, create_new: true },
          actingOrgId,
        );
      } else {
        const baseName = replaceFileExtension(currentFile.node.name, targetLang);
        const { stem, extension } = splitFilename(baseName);
        let attemptName = baseName;
        let suffix = 2;
        while (true) {
          try {
            created = await createWorkspaceFile({
              name: attemptName,
              parent_id: currentFile.node.parent_id,
              language: targetLang,
              problem_id: currentFile.node.problem_id,
            });
            break;
          } catch (err: unknown) {
            if (err instanceof ApiClientError && err.status === 409 && suffix <= 20) {
              attemptName = `${stem}_${suffix}${extension}`;
              suffix += 1;
              continue;
            }
            throw err;
          }
        }
      }
      setPendingLanguageSwitch(null);
      onFileMaterializedRef.current?.(created);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "创建目标语言文件失败"));
    } finally {
      setActionBusy(false);
    }
  }, [actingOrgId, flushSave, pendingLanguageSwitch]);

  const cleanupActiveRun = useCallback(() => {
    runEpochRef.current += 1;
    if (eventSourceRef.current !== null) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (runAbortRef.current !== null) {
      runAbortRef.current.abort();
      runAbortRef.current = null;
    }
  }, []);

  const cleanupActiveSubmission = useCallback(() => {
    subEpochRef.current += 1;
    if (subEventSourceRef.current !== null) {
      subEventSourceRef.current.close();
      subEventSourceRef.current = null;
    }
    if (subPollTimerRef.current !== null) {
      clearTimeout(subPollTimerRef.current);
      subPollTimerRef.current = null;
    }
    if (subAbortRef.current !== null) {
      subAbortRef.current.abort();
      subAbortRef.current = null;
    }
  }, []);

  const currentRunStorageKey = useCallback((): string | null => {
    const currentFile = fileRef.current;
    if (currentFile) {
      return customRunFileStorageKey(userId, currentFile.node.id);
    }
    const lp = lazyProblemRef.current;
    if (lp) {
      return customRunProblemStorageKey(userId, lp.id);
    }
    return null;
  }, [userId]);

  useEffect(() => {
    const currentFileId = file?.node.id ?? null;
    const prev = prevRunScopeRef.current;
    const isSameOrg = prev !== null && prev.actingOrgId === actingOrgId && prev.userId === userId;
    const isLazyMaterialization =
      isSameOrg &&
      prev.fileId === null &&
      prev.problemId !== null &&
      currentFileId !== null &&
      boundProblemId === prev.problemId;

    prevRunScopeRef.current = {
      targetKey: activeTargetKey,
      fileId: currentFileId,
      problemId: boundProblemId,
      userId,
      actingOrgId,
    };

    if (isLazyMaterialization && currentFileId !== null) {
      writeCustomRunIO(customRunFileStorageKey(userId, currentFileId), {
        stdin: customStdinRef.current,
        expectedOutput: customExpectedRef.current,
      });
      return;
    }

    if (prev !== null && prev.targetKey === activeTargetKey && isSameOrg) {
      return;
    }

    cleanupActiveRun();
    cleanupActiveSubmission();
    setRunPhase({ kind: "idle" });
    setSubmissionPhase({ kind: "idle" });
    setSubmissionPanelOpen(false);
    setInspectedSubmission(null);

    const key =
      currentFileId !== null
        ? customRunFileStorageKey(userId, currentFileId)
        : boundProblemId !== null
          ? customRunProblemStorageKey(userId, boundProblemId)
          : null;
    if (key) {
      const stored = readCustomRunIO(key);
      setCustomStdin(stored.stdin);
      setCustomExpectedOutput(stored.expectedOutput);
    } else {
      setCustomStdin("");
      setCustomExpectedOutput("");
    }
  }, [
    actingOrgId,
    activeTargetKey,
    boundProblemId,
    cleanupActiveRun,
    cleanupActiveSubmission,
    file?.node.id,
    userId,
  ]);

  useEffect(() => {
    return () => {
      cleanupActiveRun();
      cleanupActiveSubmission();
    };
  }, [cleanupActiveRun, cleanupActiveSubmission]);

  const handleCustomStdinChange = useCallback(
    (nextStdin: string) => {
      setCustomStdin(nextStdin);
      customStdinRef.current = nextStdin;
      const key = currentRunStorageKey();
      if (key) {
        writeCustomRunIO(key, {
          stdin: nextStdin,
          expectedOutput: customExpectedRef.current,
        });
      }
    },
    [currentRunStorageKey],
  );

  const handleCustomExpectedChange = useCallback(
    (nextExpected: string) => {
      setCustomExpectedOutput(nextExpected);
      customExpectedRef.current = nextExpected;
      const key = currentRunStorageKey();
      if (key) {
        writeCustomRunIO(key, {
          stdin: customStdinRef.current,
          expectedOutput: nextExpected,
        });
      }
    },
    [currentRunStorageKey],
  );

  const handleApplySample = useCallback(
    (sample: ProblemSample) => {
      setConsoleOpen(true);
      setCustomStdin(sample.input);
      setCustomExpectedOutput(sample.output);
      customStdinRef.current = sample.input;
      customExpectedRef.current = sample.output;
      const key = currentRunStorageKey();
      if (key) {
        writeCustomRunIO(key, {
          stdin: sample.input,
          expectedOutput: sample.output,
        });
      }
    },
    [currentRunStorageKey],
  );

  const startPollingFallback = useCallback(
    (jobId: string, epoch: number, timeLimitMs: number, memoryLimitKb: number) => {
      if (runEpochRef.current !== epoch) {
        return;
      }
      if (eventSourceRef.current !== null) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
      setRunPhase((prev) =>
        prev.kind === "finished"
          ? prev
          : {
              kind: "waiting",
              jobId,
              status: prev.kind === "waiting" ? prev.status : "queued",
              transport: "polling",
              timeLimitMs,
              memoryLimitKb,
            },
      );

      const startedAt = Date.now();
      const pollOnce = async () => {
        if (runEpochRef.current !== epoch) {
          return;
        }
        const controller = new AbortController();
        runAbortRef.current = controller;
        try {
          const snapshot = await fetchCustomRunStatus(jobId, controller.signal);
          if (runEpochRef.current !== epoch) {
            return;
          }
          if (isTerminalCustomRunStatus(snapshot.status)) {
            runAbortRef.current = null;
            setRunPhase({ kind: "finished", result: snapshot, transport: "polling" });
            return;
          }
          setRunPhase({
            kind: "waiting",
            jobId,
            status: snapshot.status === "running" ? "running" : "queued",
            transport: "polling",
            timeLimitMs: snapshot.time_limit_ms,
            memoryLimitKb: snapshot.memory_limit_kb,
          });
        } catch (err: unknown) {
          if (runEpochRef.current !== epoch || isAbortError(err)) {
            return;
          }
          if (err instanceof ApiClientError && (err.status === 401 || err.status === 404)) {
            setRunPhase({
              kind: "error",
              message: getLocalizedApiError(err, "获取自测运行结果失败"),
            });
            return;
          }
        }
        if (runEpochRef.current !== epoch) {
          return;
        }
        if (Date.now() - startedAt >= POLL_FALLBACK_MAX_MS) {
          setRunPhase({
            kind: "error",
            message: "等待自测运行结果超时，请重试。",
          });
          return;
        }
        pollTimerRef.current = setTimeout(() => {
          pollTimerRef.current = null;
          void pollOnce();
        }, POLL_FALLBACK_INTERVAL_MS);
      };

      void pollOnce();
    },
    [],
  );

  const handleCustomRun = useCallback(async () => {
    if (!fileRef.current && !lazyProblemRef.current) {
      return;
    }
    setConsoleOpen(true);
    cleanupActiveRun();
    const epoch = runEpochRef.current;

    const readSaveState = (): WorkspaceSaveState => saveStateRef.current;
    const conflictMessage =
      "检测到版本冲突，请先处理冲突（加载最新版本、强制覆盖或另存为副本）后再自测运行。";

    const preRunSaveState = readSaveState();
    if (preRunSaveState.kind === "conflict") {
      setRunPhase({ kind: "error", message: conflictMessage });
      return;
    }

    setRunPhase({ kind: "submitting" });

    const needsPreRunSave =
      dirtyRef.current ||
      inFlightPromiseRef.current !== null ||
      preRunSaveState.kind === "unsaved" ||
      preRunSaveState.kind === "saving" ||
      preRunSaveState.kind === "error";

    let savedSnapshot: WorkspaceFileDetail | null = fileRef.current;

    if (needsPreRunSave) {
      const saved = await flushSaveInternalRef.current();
      if (runEpochRef.current !== epoch) {
        return;
      }
      const postSaveState = readSaveState();
      if (postSaveState.kind === "conflict") {
        setRunPhase({ kind: "error", message: conflictMessage });
        return;
      }
      if (saved === null || postSaveState.kind === "error") {
        const reason =
          postSaveState.kind === "error" ? postSaveState.message : "工作区变更未能保存";
        setRunPhase({
          kind: "error",
          message: `保存未完成，无法自测运行：${reason}`,
        });
        return;
      }
      savedSnapshot = saved;
    }

    const activeProblemId =
      savedSnapshot?.node.problem_id ??
      fileRef.current?.node.problem_id ??
      lazyProblemRef.current?.id ??
      null;
    const runSourceCode = savedSnapshot ? savedSnapshot.content : contentRef.current;
    const runLanguage = savedSnapshot
      ? normalizeWorkspaceLanguage(savedSnapshot.node.language)
      : languageRef.current;
    const controller = new AbortController();
    runAbortRef.current = controller;

    try {
      const created = await createCustomRun(
        {
          language: runLanguage,
          source_code: runSourceCode,
          stdin: customStdinRef.current,
          problem_id: activeProblemId,
        },
        actingOrgId,
        controller.signal,
      );
      if (runEpochRef.current !== epoch) {
        return;
      }
      runAbortRef.current = null;

      setRunPhase({
        kind: "waiting",
        jobId: created.job_id,
        status: "queued",
        transport: "sse",
        timeLimitMs: created.time_limit_ms,
        memoryLimitKb: created.memory_limit_kb,
      });

      if (typeof EventSource === "undefined") {
        startPollingFallback(
          created.job_id,
          epoch,
          created.time_limit_ms,
          created.memory_limit_kb,
        );
        return;
      }

      const source = new EventSource(customRunEventsUrl(created.job_id), {
        withCredentials: true,
      });
      eventSourceRef.current = source;
      let terminalSeen = false;

      const handlePayloadEvent = (rawEvent: Event) => {
        if (runEpochRef.current !== epoch || terminalSeen) {
          return;
        }
        const data = (rawEvent as MessageEvent<string>).data;
        if (typeof data !== "string" || !data) {
          return;
        }
        try {
          const parsed = JSON.parse(data) as CustomRunResult;
          if (isTerminalCustomRunStatus(parsed.status)) {
            terminalSeen = true;
            source.close();
            if (eventSourceRef.current === source) {
              eventSourceRef.current = null;
            }
            setRunPhase({ kind: "finished", result: parsed, transport: "sse" });
            return;
          }
          setRunPhase({
            kind: "waiting",
            jobId: created.job_id,
            status: parsed.status === "running" ? "running" : "queued",
            transport: "sse",
            timeLimitMs: parsed.time_limit_ms ?? created.time_limit_ms,
            memoryLimitKb: parsed.memory_limit_kb ?? created.memory_limit_kb,
          });
        } catch {
          return;
        }
      };

      const switchToPolling = () => {
        if (runEpochRef.current !== epoch || terminalSeen) {
          return;
        }
        source.close();
        if (eventSourceRef.current === source) {
          eventSourceRef.current = null;
        }
        startPollingFallback(
          created.job_id,
          epoch,
          created.time_limit_ms,
          created.memory_limit_kb,
        );
      };

      source.addEventListener("status", handlePayloadEvent);
      source.addEventListener("result", handlePayloadEvent);
      source.addEventListener("timeout", switchToPolling);
      source.onerror = switchToPolling;
    } catch (err: unknown) {
      if (runEpochRef.current !== epoch || isAbortError(err)) {
        return;
      }
      runAbortRef.current = null;
      if (err instanceof ApiClientError) {
        const suffix =
          err.status === 429 && err.retryAfter ? `（请 ${err.retryAfter} 秒后重试）` : "";
        setRunPhase({
          kind: "error",
          message: `${getLocalizedApiError(err, "发起自测运行失败")}${suffix}`,
          retryAfterSeconds: err.retryAfter,
        });
      } else {
        setRunPhase({
          kind: "error",
          message: getLocalizedApiError(err, "发起自测运行失败"),
        });
      }
    }
  }, [actingOrgId, cleanupActiveRun, startPollingFallback]);

  const startSubmissionPollingFallback = useCallback(
    (submissionId: number, epoch: number, totalCases: number) => {
      if (subEpochRef.current !== epoch) {
        return;
      }
      if (subEventSourceRef.current !== null) {
        subEventSourceRef.current.close();
        subEventSourceRef.current = null;
      }
      setSubmissionPhase((prev) =>
        prev.kind === "finished"
          ? prev
          : {
              kind: "waiting",
              submissionId,
              status: prev.kind === "waiting" ? prev.status : "pending",
              passedCases: prev.kind === "waiting" ? prev.passedCases : 0,
              judgedCases: prev.kind === "waiting" ? prev.judgedCases : 0,
              totalCases: prev.kind === "waiting" ? prev.totalCases : totalCases,
              liveCases: prev.kind === "waiting" ? prev.liveCases : [],
              transport: "polling",
            },
      );

      const startedAt = Date.now();
      const pollOnce = async () => {
        if (subEpochRef.current !== epoch) {
          return;
        }
        const controller = new AbortController();
        subAbortRef.current = controller;
        try {
          const snapshot = await fetchSubmissionDetail(
            submissionId,
            actingOrgId,
            controller.signal,
          );
          if (subEpochRef.current !== epoch) {
            return;
          }
          if (snapshot.is_terminal || snapshot.status === "finished") {
            subAbortRef.current = null;
            setSubmissionPhase({
              kind: "finished",
              result: snapshot,
              transport: "polling",
            });
            onSubmissionFinishedRef.current?.(snapshot);
            return;
          }
          setSubmissionPhase({
            kind: "waiting",
            submissionId,
            status: snapshot.status,
            passedCases: snapshot.passed_cases ?? 0,
            judgedCases: (snapshot.case_results ?? []).length,
            totalCases: snapshot.total_cases,
            liveCases: snapshot.case_results ?? [],
            transport: "polling",
          });
        } catch (err: unknown) {
          if (subEpochRef.current !== epoch || isAbortError(err)) {
            return;
          }
          if (err instanceof ApiClientError && (err.status === 401 || err.status === 404)) {
            setSubmissionPhase({
              kind: "error",
              message: getLocalizedApiError(err, "获取提交评测状态失败"),
            });
            return;
          }
        }
        if (subEpochRef.current !== epoch) {
          return;
        }
        if (Date.now() - startedAt >= SUBMISSION_POLL_MAX_MS) {
          setSubmissionPhase({
            kind: "error",
            message: "等待评测结果超时，请在提交记录中查看进度。",
          });
          return;
        }
        subPollTimerRef.current = setTimeout(() => {
          subPollTimerRef.current = null;
          void pollOnce();
        }, POLL_FALLBACK_INTERVAL_MS);
      };

      void pollOnce();
    },
    [actingOrgId],
  );

  const handleSubmitSolution = useCallback(async () => {
    const initialProblemCode =
      fileRef.current?.node.problem_code ?? lazyProblemRef.current?.problem_code ?? null;
    if (!initialProblemCode) {
      return;
    }

    setSubmissionPanelOpen(true);
    cleanupActiveSubmission();
    const epoch = subEpochRef.current;

    const readSaveState = (): WorkspaceSaveState => saveStateRef.current;
    const conflictMessage =
      "检测到版本冲突，请先处理冲突（加载最新版本、强制覆盖或另存为副本）后再提交评测。";

    const preSubmitSaveState = readSaveState();
    if (preSubmitSaveState.kind === "conflict") {
      setSubmissionPhase({ kind: "error", message: conflictMessage });
      return;
    }

    setSubmissionPhase({ kind: "submitting" });

    const needsPreSubmitSave =
      dirtyRef.current ||
      inFlightPromiseRef.current !== null ||
      preSubmitSaveState.kind === "unsaved" ||
      preSubmitSaveState.kind === "saving" ||
      preSubmitSaveState.kind === "error" ||
      (!fileRef.current && lazyProblemRef.current !== null);

    let savedSnapshot: WorkspaceFileDetail | null = fileRef.current;

    if (needsPreSubmitSave) {
      if (!fileRef.current && lazyProblemRef.current) {
        dirtyRef.current = true;
      }
      const saved = await flushSaveInternalRef.current();
      if (subEpochRef.current !== epoch) {
        return;
      }
      const postSaveState = readSaveState();
      if (postSaveState.kind === "conflict") {
        setSubmissionPhase({ kind: "error", message: conflictMessage });
        return;
      }
      if (saved === null || postSaveState.kind === "error") {
        const reason =
          postSaveState.kind === "error" ? postSaveState.message : "工作区变更未能保存";
        setSubmissionPhase({
          kind: "error",
          message: `保存未完成，无法提交评测：${reason}`,
        });
        return;
      }
      savedSnapshot = saved;
    }

    const targetProblemCode =
      savedSnapshot?.node.problem_code ??
      fileRef.current?.node.problem_code ??
      lazyProblemRef.current?.problem_code ??
      initialProblemCode;
    const submitSourceCode = savedSnapshot ? savedSnapshot.content : contentRef.current;
    const submitLanguage = savedSnapshot
      ? normalizeWorkspaceLanguage(savedSnapshot.node.language)
      : languageRef.current;

    const controller = new AbortController();
    subAbortRef.current = controller;

    try {
      const created = await createProblemSubmission(
        targetProblemCode,
        {
          language: submitLanguage,
          source_code: submitSourceCode,
        },
        actingOrgId,
        controller.signal,
      );
      if (subEpochRef.current !== epoch) {
        return;
      }
      subAbortRef.current = null;
      onSubmissionCreatedRef.current?.(created);

      setSubmissionPhase({
        kind: "waiting",
        submissionId: created.id,
        status: created.status,
        passedCases: created.passed_cases ?? 0,
        judgedCases: 0,
        totalCases: created.total_cases,
        liveCases: [],
        transport: "sse",
      });

      if (typeof EventSource === "undefined") {
        startSubmissionPollingFallback(created.id, epoch, created.total_cases);
        return;
      }

      const source = new EventSource(submissionEventsUrl(created.id), {
        withCredentials: true,
      });
      subEventSourceRef.current = source;
      let terminalSeen = false;

      const handleProgressEvent = (rawEvent: Event) => {
        if (subEpochRef.current !== epoch || terminalSeen) {
          return;
        }
        const data = (rawEvent as MessageEvent<string>).data;
        if (typeof data !== "string" || !data) {
          return;
        }
        try {
          const parsed = JSON.parse(data) as SubmissionProgressPayload;
          setSubmissionPhase((prev) => {
            if (prev.kind === "finished") {
              return prev;
            }
            const prevCases = prev.kind === "waiting" ? prev.liveCases : [];
            const nextCases = parsed.case
              ? upsertLiveCaseResult(prevCases, parsed.case)
              : prevCases;
            return {
              kind: "waiting",
              submissionId: created.id,
              status: parsed.status ?? "judging",
              passedCases: parsed.passed_cases ?? 0,
              judgedCases: parsed.judged_cases ?? nextCases.length,
              totalCases: parsed.total_cases ?? created.total_cases,
              liveCases: nextCases,
              transport: "sse",
            };
          });
        } catch {
          return;
        }
      };

      const handleResultEvent = (rawEvent: Event) => {
        if (subEpochRef.current !== epoch || terminalSeen) {
          return;
        }
        const data = (rawEvent as MessageEvent<string>).data;
        if (typeof data !== "string" || !data) {
          return;
        }
        try {
          const parsed = JSON.parse(data) as SubmissionDetail;
          terminalSeen = true;
          source.close();
          if (subEventSourceRef.current === source) {
            subEventSourceRef.current = null;
          }
          setSubmissionPhase({
            kind: "finished",
            result: parsed,
            transport: "sse",
          });
          onSubmissionFinishedRef.current?.(parsed);
        } catch {
          return;
        }
      };

      const switchToPolling = () => {
        if (subEpochRef.current !== epoch || terminalSeen) {
          return;
        }
        source.close();
        if (subEventSourceRef.current === source) {
          subEventSourceRef.current = null;
        }
        startSubmissionPollingFallback(created.id, epoch, created.total_cases);
      };

      source.addEventListener("progress", handleProgressEvent);
      source.addEventListener("result", handleResultEvent);
      source.addEventListener("timeout", switchToPolling);
      source.onerror = switchToPolling;
    } catch (err: unknown) {
      if (subEpochRef.current !== epoch || isAbortError(err)) {
        return;
      }
      subAbortRef.current = null;
      if (err instanceof ApiClientError) {
        const suffix =
          err.status === 429 && err.retryAfter ? `（请 ${err.retryAfter} 秒后重试）` : "";
        setSubmissionPhase({
          kind: "error",
          message: `${getLocalizedApiError(err, "提交代码失败")}${suffix}`,
          retryAfterSeconds: err.retryAfter,
        });
      } else {
        setSubmissionPhase({
          kind: "error",
          message: getLocalizedApiError(err, "提交代码失败"),
        });
      }
    }
  }, [actingOrgId, cleanupActiveSubmission, startSubmissionPollingFallback]);

  const isCustomRunning = runPhase.kind === "submitting" || runPhase.kind === "waiting";
  const isSubmittingSolution =
    submissionPhase.kind === "submitting" || submissionPhase.kind === "waiting";
  const contentBytes = useMemo(() => utf8ByteLength(content), [content]);
  const langSpec = WORKSPACE_LANGUAGES[language];
  const isCpp = familyForLanguage(language) === "cpp";

  const displayPath = file
    ? file.node.path
    : lazyProblem
      ? buildProblemSolutionFilename(lazyProblem.problem_code, language)
      : "";

  const modelPath = file
    ? `workspace://${file.node.id}/${file.node.name}`
    : lazyProblem
      ? `workspace://lazy/${lazyProblem.id}/${buildProblemSolutionFilename(lazyProblem.problem_code, language)}`
      : "workspace://empty";

  const saveIndicatorText =
    saveState.kind === "saved"
      ? file
        ? "已保存"
        : "尚未保存"
      : saveState.kind === "unsaved"
        ? "未保存"
        : saveState.kind === "saving"
          ? "保存中..."
          : saveState.kind === "conflict"
            ? "版本冲突"
            : "保存失败";

  const saveBadgeTone =
    saveState.kind === "saved"
      ? "green"
      : saveState.kind === "unsaved"
        ? "orange"
        : saveState.kind === "saving"
          ? "blue"
          : "red";

  const monacoInsertRef = useRef<((snippet: string) => boolean) | null>(null);

  useEffect(() => {
    if (!insertSnippetRef) {
      return undefined;
    }
    insertSnippetRef.current = (snippet: string): boolean => {
      if (monacoInsertRef.current) {
        return monacoInsertRef.current(snippet);
      }
      const prev = contentRef.current;
      const next = prev ? `${prev}\n${snippet}` : snippet;
      handleEditorChange(next);
      return true;
    };
    return () => {
      insertSnippetRef.current = null;
    };
  }, [handleEditorChange, insertSnippetRef]);

  const showTemplateHook = shouldShowTemplateInsertButton(policyHooks);

  return (
    <div
      data-testid="workspace-editor-pane"
      className="flex min-h-[480px] min-w-0 flex-1 flex-col bg-[var(--apple-surface)] lg:min-h-0 lg:overflow-hidden"
    >
      <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-1.5 border-b px-3 py-1.5">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          {headerLeftSlot}
          {!headerLeftSlot && displayPath ? (
            <span
              title={displayPath}
              data-testid="editor-file-path"
              className="max-w-[180px] truncate font-mono text-[12.5px] font-semibold text-[var(--apple-ink)]"
            >
              {displayPath}
            </span>
          ) : null}

          <select
            aria-label="选择编程语言"
            data-testid="workspace-language-select"
            value={language}
            disabled={actionBusy}
            onChange={(event) => handleLanguageSelect(event.target.value as WorkspaceLanguage)}
            className="h-7.5 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 text-[12px] font-medium text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)]"
          >
            {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
              <option key={langId} value={langId}>
                {WORKSPACE_LANGUAGES[langId].label}
              </option>
            ))}
          </select>

          {isCpp ? (
            <div
              role="group"
              aria-label="C++ 标准"
              className="inline-flex items-center rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
            >
              <button
                type="button"
                data-testid="cpp-std-cpp17"
                disabled={actionBusy}
                onClick={() => handleLanguageSelect("cpp17")}
                className={`cursor-pointer rounded-md px-2 py-0.5 text-[11.5px] font-semibold transition-colors ${
                  language === "cpp17"
                    ? "bg-[var(--apple-blue)] text-white"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                C++17
              </button>
              <button
                type="button"
                data-testid="cpp-std-cpp20"
                disabled={actionBusy}
                onClick={() => handleLanguageSelect("cpp20")}
                className={`cursor-pointer rounded-md px-2 py-0.5 text-[11.5px] font-semibold transition-colors ${
                  language === "cpp20"
                    ? "bg-[var(--apple-blue)] text-white"
                    : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                C++20
              </button>
            </div>
          ) : null}

          {langSpec.filenameHint ? (
            <AppleBadge tone="blue" data-testid="java-filename-hint" className="font-mono">
              编译入口：Main.java
            </AppleBadge>
          ) : null}

          {showTemplateHook ? (
            <AppleButton
              variant="secondary"
              size="sm"
              data-testid="workspace-insert-template-btn"
              onClick={() => {
                if (policyHooks.isInActiveExam || policyHooks.isWorkspaceTreeLocked) {
                  return;
                }
                policyHooks.onInsertTemplate?.(contentRef.current);
              }}
              className="!h-8 !rounded-lg !px-2.5 !text-[12px]"
            >
              <BookMarked className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
              <span>插入模板</span>
            </AppleButton>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <span
            data-testid="workspace-save-indicator"
            data-save-state={saveState.kind}
            className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap ${
              saveBadgeTone === "green"
                ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                : saveBadgeTone === "orange"
                  ? "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]"
                  : saveBadgeTone === "blue"
                    ? "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
                    : "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
            }`}
          >
            {saveIndicatorText}
          </span>

          <AppleButton
            variant="secondary"
            size="sm"
            data-testid="workspace-save-btn"
            disabled={actionBusy || saveState.kind === "saving" || saveState.kind === "conflict"}
            onClick={() => void handleExplicitSave()}
            className="!h-8 !rounded-lg !px-2.5 !text-[12px]"
          >
            <Save className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>保存</span>
          </AppleButton>

          <AppleButton
            variant="primary"
            size="sm"
            data-testid="custom-run-btn"
            disabled={actionBusy || isCustomRunning || (!file && !lazyProblem)}
            onClick={() => void handleCustomRun()}
            className="!h-8 !rounded-lg !bg-[#146c2e] !px-3 !text-[12px] !text-white !shadow-none hover:!bg-[#0f5a25]"
          >
            <Play className="h-3 w-3 fill-current" strokeWidth={2} />
            <span>{isCustomRunning ? "运行中..." : "自测运行"}</span>
          </AppleButton>

          {boundProblemCode ? (
            <AppleButton
              variant="primary"
              size="sm"
              data-testid="problem-submit-btn"
              disabled={actionBusy || isSubmittingSolution || saveState.kind === "conflict"}
              onClick={() => void handleSubmitSolution()}
              className="!h-8 !rounded-lg !px-3 !text-[12px]"
            >
              <Send className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{isSubmittingSolution ? "评测中..." : "提交评测"}</span>
            </AppleButton>
          ) : null}

          {headerRightSlot}
        </div>
      </div>

      {saveState.kind === "conflict" ? (
        <div
          role="alert"
          data-testid="workspace-conflict-bar"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-orange)]/30 bg-[var(--apple-orange-soft)] px-4 py-2.5 text-[12.5px] text-[var(--apple-orange)]"
        >
          <div className="flex items-center gap-2 font-medium">
            <AlertTriangle className="h-4 w-4 shrink-0" strokeWidth={1.8} />
            <span>
              检测到版本冲突：其他标签页已将该文件更新至{" "}
              <span className="font-mono font-semibold">v{saveState.serverState.version}</span>
              ，你的本地修改仍保留在编辑器中。
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <AppleButton
              variant="secondary"
              size="sm"
              data-testid="conflict-load-latest-btn"
              disabled={actionBusy}
              onClick={handleConflictLoadLatest}
              className="!h-7 !text-[12px]"
            >
              加载最新版本
            </AppleButton>
            <AppleButton
              variant="danger"
              size="sm"
              data-testid="conflict-force-overwrite-btn"
              disabled={actionBusy}
              onClick={() => void handleConflictForceOverwrite()}
              className="!h-7 !text-[12px]"
            >
              强制覆盖
            </AppleButton>
            <AppleButton
              variant="primary"
              size="sm"
              data-testid="conflict-save-copy-btn"
              disabled={actionBusy}
              onClick={() => void handleConflictSaveAsCopy()}
              className="!h-7 !text-[12px]"
            >
              另存为副本
            </AppleButton>
          </div>
        </div>
      ) : null}

      {recoverableDraft && saveState.kind !== "conflict" ? (
        <div
          role="status"
          data-testid="workspace-draft-recovery-bar"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-blue)]/25 bg-[var(--apple-blue-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--apple-blue)]"
        >
          <span className="flex items-center gap-2">
            <RotateCcw className="h-3.5 w-3.5 shrink-0" strokeWidth={1.8} />
            <span>
              检测到未保存的本地草稿（{new Date(recoverableDraft.updatedAt).toLocaleString("zh-CN")}）
              {file && recoverableDraft.baseVersion !== file.version
                ? `，基于 v${recoverableDraft.baseVersion}，服务端当前为 v${file.version}`
                : ""}
            </span>
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <AppleButton
              variant="primary"
              size="sm"
              data-testid="draft-apply-btn"
              onClick={handleApplyDraft}
              className="!h-7 !text-[12px]"
            >
              恢复本地草稿
            </AppleButton>
            <AppleButton
              variant="secondary"
              size="sm"
              data-testid="draft-discard-btn"
              onClick={handleDiscardDraft}
              className="!h-7 !text-[12px]"
            >
              丢弃草稿
            </AppleButton>
          </div>
        </div>
      ) : null}

      {saveState.kind === "error" || actionError ? (
        <div
          role="alert"
          data-testid="workspace-editor-error"
          className="shrink-0 border-b border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--apple-red)]"
        >
          {actionError ?? (saveState.kind === "error" ? saveState.message : "")}
        </div>
      ) : null}

      <MonacoCodeEditor
        value={content}
        language={language}
        modelPath={modelPath}
        onChange={handleEditorChange}
        onSaveShortcut={() => void handleExplicitSave()}
        liveShareAdapter={liveShareAdapter}
        onLiveShareReady={onLiveShareReady}
        insertSnippetRef={monacoInsertRef}
        policyHooks={policyHooks}
      />

      <SubmissionStatusPanel
        phase={submissionPhase}
        open={submissionPanelOpen}
        onToggleOpen={() => setSubmissionPanelOpen((v) => !v)}
        onDismiss={() => {
          cleanupActiveSubmission();
          setSubmissionPhase({ kind: "idle" });
          setSubmissionPanelOpen(false);
        }}
        onInspectDetail={(detail) => {
          if (onInspectSubmissionDetail) {
            onInspectSubmissionDetail(detail);
          } else {
            setInspectedSubmission(detail);
          }
        }}
        onReportDataIssue={onReportDataIssue}
      />

      <CustomRunDrawer
        open={consoleOpen}
        onToggleOpen={() => setConsoleOpen((v) => !v)}
        phase={runPhase}
        samples={problemSamples}
        stdin={customStdin}
        expectedOutput={customExpectedOutput}
        onStdinChange={handleCustomStdinChange}
        onExpectedOutputChange={handleCustomExpectedChange}
        onApplySample={handleApplySample}
        onRun={() => void handleCustomRun()}
        runDisabled={actionBusy || (!file && !lazyProblem)}
      />

      {inspectedSubmission ? (
        <SubmissionDetailDrawer
          submission={inspectedSubmission}
          onClose={() => setInspectedSubmission(null)}
          onReportDataIssue={onReportDataIssue}
        />
      ) : null}

      <div
        data-testid="workspace-action-footer"
        className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-2 border-t px-3.5 py-1.5 text-[12px] text-[var(--apple-ink-secondary)]"
      >
        <div className="apple-tabular flex flex-wrap items-center gap-3">
          <span className="max-w-[240px] truncate font-mono">{displayPath}</span>
          {file ? <span className="font-mono">v{file.version}</span> : <span>待创建草稿</span>}
          <span className="font-mono">
            {formatByteSize(contentBytes)} / {formatByteSize(WORKSPACE_MAX_FILE_BYTES)}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span>⌘S 保存</span>
          {footerActionSlot}
        </div>
      </div>

      <AnimatePresence>
        {pendingLanguageSwitch && file ? (
          <motion.div
            key="language-switch-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="切换编程语言"
            data-testid="language-switch-modal"
            onClick={(event) => {
              if (event.target === event.currentTarget && !actionBusy) {
                setPendingLanguageSwitch(null);
              }
            }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              transition={APPLE_SPRING_DEFAULT}
              onClick={(event) => event.stopPropagation()}
              className="apple-glass-thick w-full max-w-[460px] space-y-4 rounded-[22px] border p-5 shadow-[var(--apple-shadow-float)]"
            >
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                切换编程语言？
              </h2>
              <p className="text-[13.5px] leading-relaxed text-[var(--apple-ink-secondary)]">
                当前文件 <strong className="text-[var(--apple-ink)]">{file.node.name}</strong>{" "}
                使用扩展名{" "}
                <span className="font-mono text-[var(--apple-ink)]">
                  {WORKSPACE_LANGUAGES[language].extension}
                </span>
                ，切换至{" "}
                <strong className="text-[var(--apple-ink)]">
                  {WORKSPACE_LANGUAGES[pendingLanguageSwitch].label}
                </strong>{" "}
                需使用{" "}
                <span className="font-mono text-[var(--apple-ink)]">
                  {WORKSPACE_LANGUAGES[pendingLanguageSwitch].extension}
                </span>
                。
              </p>
              <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={actionBusy}
                  onClick={() => setPendingLanguageSwitch(null)}
                >
                  取消
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  data-testid="lang-switch-new-file-btn"
                  disabled={actionBusy}
                  onClick={() => void handleConfirmCreateNewLangFile()}
                >
                  新建目标语言文件
                </AppleButton>
                <AppleButton
                  variant="primary"
                  size="sm"
                  data-testid="lang-switch-rename-btn"
                  disabled={actionBusy}
                  onClick={() => void handleConfirmRenameAndSwitch()}
                >
                  修改扩展名并切换
                </AppleButton>
              </div>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}
