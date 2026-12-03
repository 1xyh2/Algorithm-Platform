"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from "react";

import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ApiClientError } from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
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
  flushSaveRef?: MutableRefObject<(() => Promise<WorkspaceFileDetail | null>) | null>;
}

export function WorkspaceEditorPane({
  userId,
  file,
  reloadToken = 0,
  lazyProblem = null,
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
  flushSaveRef,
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

  const activeTargetKey = file
    ? `file:${file.node.id}`
    : lazyProblem
      ? `lazy:${lazyProblem.id}`
      : "empty";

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
  }, [onFileMaterialized, onFileUpdated, onNodePatched]);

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
      if (dirtyRef.current && !isConflict()) {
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
        message: `File size exceeds maximum ${formatByteSize(WORKSPACE_MAX_FILE_BYTES)}.`,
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
        const message =
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to save file";
        updateSaveState({ kind: "error", message });
        return null;
      } finally {
        inFlightPromiseRef.current = null;
        const sameTarget =
          activeKeyRef.current === snapshotKey ||
          (snapshotKey.startsWith("lazy:") && activeKeyRef.current.startsWith("file:"));
        if (sameTarget && dirtyRef.current && saveStateRef.current.kind !== "conflict") {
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
      setActionError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Force overwrite failed",
      );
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
      setActionError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to save conflict copy",
      );
    } finally {
      setActionBusy(false);
    }
  }, [saveState, scheduleAutoSave, updateSaveState, userId]);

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
        setActionError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to switch language",
        );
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
      setActionError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to rename file extension",
      );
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
      setActionError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to create file for target language",
      );
    } finally {
      setActionBusy(false);
    }
  }, [actingOrgId, flushSave, pendingLanguageSwitch]);

  const contentBytes = useMemo(() => utf8ByteLength(content), [content]);
  const langSpec = WORKSPACE_LANGUAGES[language];
  const isCpp = familyForLanguage(language) === "cpp";

  const displayPath = file
    ? file.node.path
    : lazyProblem
      ? `Problems/${buildProblemSolutionFilename(lazyProblem.problem_code, language)}`
      : "";

  const modelPath = file
    ? `workspace://${file.node.id}/${file.node.name}`
    : lazyProblem
      ? `workspace://lazy/${lazyProblem.id}/${buildProblemSolutionFilename(lazyProblem.problem_code, language)}`
      : "workspace://empty";

  const saveIndicatorText =
    saveState.kind === "saved"
      ? file
        ? "Saved"
        : "Not saved yet"
      : saveState.kind === "unsaved"
        ? "Unsaved changes"
        : saveState.kind === "saving"
          ? "Saving..."
          : saveState.kind === "conflict"
            ? "Conflict"
            : "Save failed";

  const showTemplateHook =
    isFeatureEnabled("communityAndTemplates") && typeof policyHooks.onInsertTemplate === "function";

  return (
    <div className="ws-editor-column" data-testid="workspace-editor-pane">
      <div className="ws-editor-toolbar">
        <div className="ws-editor-toolbar-group">
          {headerLeftSlot}
          {!headerLeftSlot && displayPath ? (
            <span className="ws-file-crumb" title={displayPath} data-testid="editor-file-path">
              {displayPath}
            </span>
          ) : null}

          <select
            aria-label="Editor language"
            data-testid="workspace-language-select"
            className="ws-select"
            value={language}
            disabled={actionBusy}
            onChange={(event) => handleLanguageSelect(event.target.value as WorkspaceLanguage)}
          >
            {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
              <option key={langId} value={langId}>
                {WORKSPACE_LANGUAGES[langId].label}
              </option>
            ))}
          </select>

          {isCpp ? (
            <div className="ws-pill-group" role="group" aria-label="C++ standard">
              <button
                type="button"
                className={`ws-pill-btn${language === "cpp17" ? " active" : ""}`}
                data-testid="cpp-std-cpp17"
                disabled={actionBusy}
                onClick={() => handleLanguageSelect("cpp17")}
              >
                C++17
              </button>
              <button
                type="button"
                className={`ws-pill-btn${language === "cpp20" ? " active" : ""}`}
                data-testid="cpp-std-cpp20"
                disabled={actionBusy}
                onClick={() => handleLanguageSelect("cpp20")}
              >
                C++20
              </button>
            </div>
          ) : null}

          {langSpec.filenameHint ? (
            <span className="ws-hint-chip" data-testid="java-filename-hint">
              {langSpec.filenameHint}
            </span>
          ) : null}

          {showTemplateHook ? (
            <button
              type="button"
              className="ws-btn"
              onClick={() => policyHooks.onInsertTemplate?.(contentRef.current)}
            >
              Insert Template
            </button>
          ) : null}
        </div>

        <div className="ws-editor-toolbar-group">
          <span
            className={`ws-save-badge ${saveState.kind}`}
            data-testid="workspace-save-indicator"
            data-save-state={saveState.kind}
          >
            {saveIndicatorText}
          </span>
          <button
            type="button"
            className="ws-btn ws-btn-primary"
            data-testid="workspace-save-btn"
            disabled={actionBusy || saveState.kind === "saving" || saveState.kind === "conflict"}
            onClick={() => void handleExplicitSave()}
          >
            Save
          </button>
          {headerRightSlot}
        </div>
      </div>

      {saveState.kind === "conflict" ? (
        <div className="ws-conflict-bar" role="alert" data-testid="workspace-conflict-bar">
          <div>
            <strong>Version conflict detected.</strong> Another tab updated this file to version{" "}
            <span className="mono">v{saveState.serverState.version}</span>. Your local edits are
            preserved below.
          </div>
          <div className="ws-editor-toolbar-group">
            <button
              type="button"
              className="ws-btn"
              data-testid="conflict-load-latest-btn"
              disabled={actionBusy}
              onClick={handleConflictLoadLatest}
            >
              Load Latest
            </button>
            <button
              type="button"
              className="ws-btn ws-btn-warning"
              data-testid="conflict-force-overwrite-btn"
              disabled={actionBusy}
              onClick={() => void handleConflictForceOverwrite()}
            >
              Force Overwrite
            </button>
            <button
              type="button"
              className="ws-btn ws-btn-primary"
              data-testid="conflict-save-copy-btn"
              disabled={actionBusy}
              onClick={() => void handleConflictSaveAsCopy()}
            >
              Save as Copy
            </button>
          </div>
        </div>
      ) : null}

      {recoverableDraft && saveState.kind !== "conflict" ? (
        <div className="ws-draft-bar" role="status" data-testid="workspace-draft-recovery-bar">
          <span>
            Unsaved offline draft found in this browser (
            {new Date(recoverableDraft.updatedAt).toLocaleString()}).
            {file && recoverableDraft.baseVersion !== file.version
              ? ` Draft is based on v${recoverableDraft.baseVersion}; server is at v${file.version}.`
              : ""}
          </span>
          <div className="ws-editor-toolbar-group">
            <button
              type="button"
              className="ws-btn ws-btn-primary"
              data-testid="draft-apply-btn"
              onClick={handleApplyDraft}
            >
              Apply Local Draft
            </button>
            <button
              type="button"
              className="ws-btn"
              data-testid="draft-discard-btn"
              onClick={handleDiscardDraft}
            >
              Discard Draft
            </button>
          </div>
        </div>
      ) : null}

      {saveState.kind === "error" || actionError ? (
        <div className="ws-error-bar" role="alert" data-testid="workspace-editor-error">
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
        policyHooks={policyHooks}
      />

      <div className="ws-footer" data-testid="workspace-action-footer">
        <div className="ws-editor-toolbar-group">
          <span className="mono">{displayPath}</span>
          {file ? <span className="mono">v{file.version}</span> : <span>Lazy draft</span>}
          <span className="mono">
            {formatByteSize(contentBytes)} / {formatByteSize(WORKSPACE_MAX_FILE_BYTES)}
          </span>
        </div>
        <div className="ws-editor-toolbar-group">
          <span>Ctrl/Cmd+S to save</span>
          {footerActionSlot}
        </div>
      </div>

      {pendingLanguageSwitch && file ? (
        <div className="ws-modal-backdrop" role="dialog" aria-modal="true" data-testid="language-switch-modal">
          <div className="ws-modal">
            <h2>Switch language family?</h2>
            <p>
              <strong>{file.node.name}</strong> uses{" "}
              <span className="mono">{WORKSPACE_LANGUAGES[language].extension}</span>. Switching to{" "}
              <strong>{WORKSPACE_LANGUAGES[pendingLanguageSwitch].label}</strong> requires{" "}
              <span className="mono">{WORKSPACE_LANGUAGES[pendingLanguageSwitch].extension}</span>.
            </p>
            <div className="ws-modal-actions">
              <button
                type="button"
                className="ws-btn"
                disabled={actionBusy}
                onClick={() => setPendingLanguageSwitch(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="ws-btn"
                data-testid="lang-switch-new-file-btn"
                disabled={actionBusy}
                onClick={() => void handleConfirmCreateNewLangFile()}
              >
                Create new file
              </button>
              <button
                type="button"
                className="ws-btn ws-btn-primary"
                data-testid="lang-switch-rename-btn"
                disabled={actionBusy}
                onClick={() => void handleConfirmRenameAndSwitch()}
              >
                Rename extension &amp; switch
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
