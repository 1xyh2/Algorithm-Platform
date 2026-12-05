"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { WorkspaceLiveBar } from "@/components/live/WorkspaceLiveBar";
import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { TemplateInsertModal } from "@/components/TemplateInsertModal";
import { WorkspaceEditorPane } from "@/components/WorkspaceEditorPane";
import { ApiClientError, fetchProblemDetail, isAbortError } from "@/lib/api-client";
import { fetchActiveExamLock } from "@/lib/contest-api";
import {
  extractExamWorkspaceLockFromPayload,
  formatContestTimestamp,
} from "@/lib/contest-domain";
import type { CodeTemplateDetail } from "@/lib/template-domain";
import type { ProblemDetail } from "@/lib/types";
import {
  createWorkspaceFile,
  createWorkspaceFolder,
  duplicateWorkspaceNode,
  extractRestoreConflictSuggestion,
  fetchWorkspaceFile,
  fetchWorkspaceTree,
  patchWorkspaceNode,
  purgeWorkspaceNode,
  restoreWorkspaceNode,
  softDeleteWorkspaceNode,
} from "@/lib/workspace-api";
import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_LANGUAGE_ORDER,
  WORKSPACE_MAX_FOLDER_DEPTH,
  computeFolderDepthFromMap,
  defaultLanguageForFilename,
  extensionForLanguage,
  formatByteSize,
  normalizeWorkspaceLanguage,
  validateWorkspaceNodeName,
  type WorkspaceFileDetail,
  type WorkspaceLanguage,
  type WorkspaceNodeSummary,
  type WorkspaceTreePayload,
} from "@/lib/workspace-domain";
import {
  DEFAULT_WORKSPACE_POLICY_HOOKS,
  canAutoOpenInitialWorkspaceTemplate,
  createExamStatusStalenessGuard,
  isTemplateImportBlockedByExam,
  resolveWorkspaceTemplatePolicyHooks,
  type LiveShareAdapter,
  type WorkspacePolicyHooks,
} from "@/lib/workspace-seams";

import "./workspace.css";

interface WorkspaceIdeViewProps {
  initialFileId?: number | null;
  initialTemplateId?: number | null;
  policyHooks?: WorkspacePolicyHooks;
}

type ModalState =
  | { kind: "none" }
  | { kind: "create_folder"; parentId: number | null; name: string }
  | { kind: "create_file"; parentId: number | null; name: string; language: WorkspaceLanguage }
  | { kind: "rename"; node: WorkspaceNodeSummary; name: string }
  | { kind: "move"; node: WorkspaceNodeSummary; targetParentId: number | null }
  | {
      kind: "restore_conflict";
      node: WorkspaceNodeSummary;
      name: string;
      restoreToRoot: boolean;
      detail: string;
    }
  | { kind: "purge_confirm"; node: WorkspaceNodeSummary };

function isFolderDescendant(
  candidateId: number | null,
  ancestorId: number,
  nodeMap: ReadonlyMap<number, WorkspaceNodeSummary>,
): boolean {
  let cursor = candidateId;
  const seen = new Set<number>();
  while (cursor !== null) {
    if (cursor === ancestorId) {
      return true;
    }
    if (seen.has(cursor)) {
      return false;
    }
    seen.add(cursor);
    cursor = nodeMap.get(cursor)?.parent_id ?? null;
  }
  return false;
}

interface ActiveWorkspaceExamLock {
  contestId: number | null;
  contestTitle: string | null;
  endAt: string | null;
  singleDeviceLock: boolean;
}

export function WorkspaceIdeView({
  initialFileId = null,
  initialTemplateId = null,
  policyHooks = DEFAULT_WORKSPACE_POLICY_HOOKS,
}: WorkspaceIdeViewProps) {
  const { user, actingOrg, actingOrgId } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";
  const preferredLanguage = normalizeWorkspaceLanguage(user.preferred_language);

  const [examLock, setExamLock] = useState<ActiveWorkspaceExamLock | null>(null);
  const [inActiveExam, setInActiveExam] = useState<boolean>(false);
  const [examStatusResolved, setExamStatusResolved] = useState<boolean>(user.role !== "student");
  const inActiveExamRef = useRef<boolean>(false);
  const examStatusGuardRef = useRef(createExamStatusStalenessGuard(false));
  const [tree, setTree] = useState<WorkspaceTreePayload | null>(null);
  const [loadingTree, setLoadingTree] = useState(true);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [sidebarTab, setSidebarTab] = useState<"files" | "trash">("files");
  const [expandedFolders, setExpandedFolders] = useState<Record<number, boolean>>({});

  const [selectedFileId, setSelectedFileId] = useState<number | null>(initialFileId);
  const [activeFile, setActiveFile] = useState<WorkspaceFileDetail | null>(null);
  const [fileReloadToken, setFileReloadToken] = useState(0);
  const [loadingFile, setLoadingFile] = useState(false);
  const [fileError, setFileError] = useState<string | null>(null);

  const [modal, setModal] = useState<ModalState>({ kind: "none" });
  const [modalError, setModalError] = useState<string | null>(null);
  const [modalBusy, setModalBusy] = useState(false);

  const [showProblemDrawer, setShowProblemDrawer] = useState(false);
  const [previewProblem, setPreviewProblem] = useState<ProblemDetail | null>(null);
  const [loadingProblem, setLoadingProblem] = useState(false);
  const [problemDrawerError, setProblemDrawerError] = useState<string | null>(null);
  const [liveShareBridge, setLiveShareBridge] = useState<LiveShareAdapter | null>(null);

  const [templateModal, setTemplateModal] = useState<
    null | { mode: "picker" } | { mode: "direct"; templateId: number }
  >(null);
  const initialTemplateHandledRef = useRef<number | null>(null);
  const flushSaveRef = useRef<(() => Promise<WorkspaceFileDetail | null>) | null>(null);
  const insertSnippetRef = useRef<((snippet: string) => void) | null>(null);
  const fileLoadSeqRef = useRef(0);

  useEffect(() => {
    if (!activeFile || examLock !== null) {
      setLiveShareBridge(null);
    }
  }, [activeFile, examLock]);

  const isTreeLocked = policyHooks.isWorkspaceTreeLocked || examLock !== null;
  const effectiveInActiveExam = inActiveExam || Boolean(policyHooks.isInActiveExam);
  const isTemplateImportBlocked =
    !examStatusResolved ||
    isTemplateImportBlockedByExam({ in_active_exam: effectiveInActiveExam }, policyHooks);

  const openTemplatePicker = useCallback(() => {
    if (
      inActiveExamRef.current ||
      effectiveInActiveExam ||
      isTreeLocked ||
      !examStatusResolved
    ) {
      setTemplateModal(null);
      return;
    }
    setTemplateModal({ mode: "picker" });
  }, [effectiveInActiveExam, examStatusResolved, isTreeLocked]);

  const effectivePolicyHooks = useMemo<WorkspacePolicyHooks>(
    () =>
      resolveWorkspaceTemplatePolicyHooks(policyHooks, {
        isTreeLocked,
        inActiveExam: effectiveInActiveExam,
        examStatusResolved,
        openTemplatePicker,
      }),
    [effectiveInActiveExam, examStatusResolved, isTreeLocked, openTemplatePicker, policyHooks],
  );

  const applyActiveExamStatus = useCallback(
    (activeExam: boolean, requestSeq?: number): boolean => {
      if (requestSeq !== undefined) {
        if (!examStatusGuardRef.current.shouldApply(requestSeq, activeExam)) {
          return false;
        }
      } else if (activeExam) {
        examStatusGuardRef.current.latchActiveExam();
      } else {
        const seq = examStatusGuardRef.current.beginRequest();
        examStatusGuardRef.current.shouldApply(seq, false);
      }
      inActiveExamRef.current = activeExam;
      setInActiveExam(activeExam);
      setExamStatusResolved(true);
      if (activeExam) {
        setTemplateModal(null);
      }
      return true;
    },
    [],
  );

  useEffect(() => {
    if (effectiveInActiveExam || isTreeLocked) {
      setTemplateModal(null);
      return;
    }
    if (
      initialTemplateId !== null &&
      canAutoOpenInitialWorkspaceTemplate({
        loadingTree,
        examStatusResolved,
        inActiveExam: effectiveInActiveExam,
        isTreeLocked,
        initialTemplateId,
        handledTemplateId: initialTemplateHandledRef.current,
      })
    ) {
      initialTemplateHandledRef.current = initialTemplateId;
      setTemplateModal({ mode: "direct", templateId: initialTemplateId });
    }
  }, [
    effectiveInActiveExam,
    examStatusResolved,
    initialTemplateId,
    isTreeLocked,
    loadingTree,
  ]);

  const verifyTemplateImportAllowed = useCallback(async (): Promise<boolean> => {
    if (
      inActiveExamRef.current ||
      effectiveInActiveExam ||
      isTreeLocked ||
      !examStatusResolved
    ) {
      setTemplateModal(null);
      return false;
    }
    if (user.role === "student") {
      const requestSeq = examStatusGuardRef.current.beginRequest();
      try {
        const lockStatus = await fetchActiveExamLock();
        const activeExam = Boolean(lockStatus.in_active_exam);
        const applied = applyActiveExamStatus(activeExam, requestSeq);
        if (!applied) {
          if (examStatusGuardRef.current.isActiveExam() || inActiveExamRef.current) {
            setTemplateModal(null);
          }
          return false;
        }
        if (lockStatus.is_locked) {
          setExamLock({
            contestId: lockStatus.contest_id,
            contestTitle: lockStatus.contest_title,
            endAt: lockStatus.end_at,
            singleDeviceLock: lockStatus.single_device_lock,
          });
          setTree(null);
          setActiveFile(null);
          setSelectedFileId(null);
          setTreeError(null);
        }
        if (activeExam) {
          setTemplateModal(null);
          return false;
        }
      } catch {
        setTemplateModal(null);
        return false;
      }
    }
    return !inActiveExamRef.current && !examStatusGuardRef.current.isActiveExam();
  }, [applyActiveExamStatus, effectiveInActiveExam, examStatusResolved, isTreeLocked, user.role]);

  const handleInsertTemplateIntoActive = useCallback(
    async (template: CodeTemplateDetail): Promise<boolean> => {
      const allowed = await verifyTemplateImportAllowed();
      if (!allowed) {
        return false;
      }
      insertSnippetRef.current?.(template.code);
      return true;
    },
    [verifyTemplateImportAllowed],
  );

  const refreshTree = useCallback(
    async (signal?: AbortSignal): Promise<WorkspaceTreePayload | null> => {
      try {
        if (user.role === "student") {
          const requestSeq = examStatusGuardRef.current.beginRequest();
          const lockStatus = await fetchActiveExamLock(signal);
          const activeExam = Boolean(lockStatus.in_active_exam);
          applyActiveExamStatus(activeExam, requestSeq);
          if (lockStatus.is_locked) {
            setExamLock({
              contestId: lockStatus.contest_id,
              contestTitle: lockStatus.contest_title,
              endAt: lockStatus.end_at,
              singleDeviceLock: lockStatus.single_device_lock,
            });
            setTree(null);
            setActiveFile(null);
            setSelectedFileId(null);
            setTreeError(null);
            return null;
          }
          setExamLock(null);
        } else {
          applyActiveExamStatus(false);
        }
        const nextTree = await fetchWorkspaceTree(signal);
        setExamLock(null);
        setTree(nextTree);
        setTreeError(null);
        setExpandedFolders((prev) => {
          const next = { ...prev };
          for (const node of nextTree.nodes) {
            if (node.node_type === "folder" && next[node.id] === undefined) {
              next[node.id] = true;
            }
          }
          return next;
        });
        return nextTree;
      } catch (err: unknown) {
        if (isAbortError(err)) {
          return null;
        }
        if (err instanceof ApiClientError) {
          const lockNotice = extractExamWorkspaceLockFromPayload(err.code, err.payload);
          if (lockNotice) {
            applyActiveExamStatus(true);
            setExamLock({
              contestId: lockNotice.contestId,
              contestTitle: lockNotice.contestTitle,
              endAt: lockNotice.endAt,
              singleDeviceLock: false,
            });
            setTree(null);
            setActiveFile(null);
            setSelectedFileId(null);
            setTreeError(null);
            return null;
          }
        }
        setTreeError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Failed to load workspace tree",
        );
        return null;
      } finally {
        setLoadingTree(false);
      }
    },
    [applyActiveExamStatus, user.role],
  );

  const openFileById = useCallback(async (nodeId: number, flushCurrent = true) => {
    if (flushCurrent && flushSaveRef.current) {
      await flushSaveRef.current();
    }
    const seq = ++fileLoadSeqRef.current;
    setSelectedFileId(nodeId);
    setLoadingFile(true);
    setFileError(null);
    try {
      const detail = await fetchWorkspaceFile(nodeId);
      if (seq !== fileLoadSeqRef.current) {
        return;
      }
      setActiveFile(detail);
      setFileReloadToken((n) => n + 1);
    } catch (err: unknown) {
      if (seq !== fileLoadSeqRef.current || isAbortError(err)) {
        return;
      }
      if (err instanceof ApiClientError) {
        const lockNotice = extractExamWorkspaceLockFromPayload(err.code, err.payload);
        if (lockNotice) {
          applyActiveExamStatus(true);
          setExamLock({
            contestId: lockNotice.contestId,
            contestTitle: lockNotice.contestTitle,
            endAt: lockNotice.endAt,
            singleDeviceLock: false,
          });
          setTree(null);
          setActiveFile(null);
          setSelectedFileId(null);
          setFileError(null);
          return;
        }
      }
      setActiveFile(null);
      setFileError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to open file",
      );
    } finally {
      if (seq === fileLoadSeqRef.current) {
        setLoadingFile(false);
      }
    }
  }, [applyActiveExamStatus]);

  useEffect(() => {
    const controller = new AbortController();
    refreshTree(controller.signal).then((loadedTree) => {
      if (!loadedTree || controller.signal.aborted) {
        return;
      }
      const activeFiles = loadedTree.nodes.filter((n) => n.node_type === "file");
      if (initialFileId && activeFiles.some((f) => f.id === initialFileId)) {
        void openFileById(initialFileId, false);
      } else if (activeFiles.length > 0) {
        void openFileById(activeFiles[0].id, false);
      }
    });
    return () => controller.abort();
  }, [initialFileId, openFileById, refreshTree]);

  useEffect(() => {
    if (user.role !== "student") {
      return;
    }
    let cancelled = false;
    const checkLock = async () => {
      const requestSeq = examStatusGuardRef.current.beginRequest();
      try {
        const lockStatus = await fetchActiveExamLock();
        if (cancelled) {
          return;
        }
        const activeExam = Boolean(lockStatus.in_active_exam);
        if (!applyActiveExamStatus(activeExam, requestSeq)) {
          return;
        }
        if (lockStatus.is_locked) {
          setExamLock({
            contestId: lockStatus.contest_id,
            contestTitle: lockStatus.contest_title,
            endAt: lockStatus.end_at,
            singleDeviceLock: lockStatus.single_device_lock,
          });
          setTree(null);
          setActiveFile(null);
          setSelectedFileId(null);
          setTreeError(null);
        }
      } catch {
      }
    };
    const intervalId = window.setInterval(() => {
      void checkLock();
    }, 10000);
    const onFocusOrVisible = () => {
      if (document.visibilityState === "visible") {
        void checkLock();
      }
    };
    window.addEventListener("focus", onFocusOrVisible);
    document.addEventListener("visibilitychange", onFocusOrVisible);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
      window.removeEventListener("focus", onFocusOrVisible);
      document.removeEventListener("visibilitychange", onFocusOrVisible);
    };
  }, [applyActiveExamStatus, user.role]);

  const activeProblemCode = activeFile?.node.problem_code ?? null;

  useEffect(() => {
    if (!activeProblemCode) {
      setPreviewProblem(null);
      setProblemDrawerError(null);
      setLoadingProblem(false);
      return;
    }
    const controller = new AbortController();
    setLoadingProblem(true);
    setProblemDrawerError(null);
    fetchProblemDetail(
      activeProblemCode,
      isSuperAdmin ? actingOrgId : undefined,
      controller.signal,
    )
      .then((detail) => {
        if (!controller.signal.aborted) {
          setPreviewProblem(detail);
          setLoadingProblem(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setPreviewProblem(null);
        setProblemDrawerError(
          err instanceof ApiClientError || err instanceof Error
            ? err.message
            : "Unable to load problem statement",
        );
        setLoadingProblem(false);
      });
    return () => controller.abort();
  }, [actingOrgId, activeProblemCode, isSuperAdmin]);

  const boundProblemSamples = useMemo(() => {
    if (!previewProblem || previewProblem.problem_code !== activeProblemCode) {
      return [];
    }
    const stmtWithSamples = previewProblem.statements.find((stmt) => stmt.samples.length > 0);
    return stmtWithSamples?.samples ?? [];
  }, [activeProblemCode, previewProblem]);

  const activeNodeMap = useMemo(() => {
    const map = new Map<number, WorkspaceNodeSummary>();
    for (const node of tree?.nodes ?? []) {
      map.set(node.id, node);
    }
    return map;
  }, [tree]);

  const childrenByParent = useMemo(() => {
    const grouped = new Map<number | null, WorkspaceNodeSummary[]>();
    for (const node of tree?.nodes ?? []) {
      const list = grouped.get(node.parent_id) ?? [];
      list.push(node);
      grouped.set(node.parent_id, list);
    }
    for (const list of grouped.values()) {
      list.sort((a, b) => {
        if (a.node_type !== b.node_type) {
          return a.node_type === "folder" ? -1 : 1;
        }
        return a.name.localeCompare(b.name);
      });
    }
    return grouped;
  }, [tree]);

  const folderOptions = useMemo(() => {
    const folders = (tree?.nodes ?? []).filter((n) => n.node_type === "folder");
    folders.sort((a, b) => a.path.localeCompare(b.path));
    return folders;
  }, [tree]);

  const trashRootItems = useMemo(() => {
    const trashNodes = tree?.trash ?? [];
    const trashIds = new Set(trashNodes.map((n) => n.id));
    return trashNodes.filter((n) => n.parent_id === null || !trashIds.has(n.parent_id));
  }, [tree]);

  const handleFileUpdated = useCallback(
    (updated: WorkspaceFileDetail) => {
      setActiveFile((prev) =>
        prev && prev.node.id === updated.node.id ? updated : prev,
      );
      void refreshTree();
    },
    [refreshTree],
  );

  const handleFileMaterialized = useCallback(
    (created: WorkspaceFileDetail) => {
      setSelectedFileId(created.node.id);
      setActiveFile(created);
      void refreshTree();
    },
    [refreshTree],
  );

  const handleNodePatched = useCallback(
    (patched: WorkspaceNodeSummary) => {
      setActiveFile((prev) =>
        prev && prev.node.id === patched.id ? { ...prev, node: patched } : prev,
      );
      void refreshTree();
    },
    [refreshTree],
  );

  const handleCreateFileFromTemplate = useCallback(
    async (template: CodeTemplateDetail, filename: string): Promise<boolean> => {
      const allowed = await verifyTemplateImportAllowed();
      if (!allowed) {
        return false;
      }
      const created = await createWorkspaceFile({
        name: filename,
        parent_id: null,
        language: template.language,
        content: template.code,
      });
      setSelectedFileId(created.node.id);
      setActiveFile(created);
      setFileReloadToken((n) => n + 1);
      await refreshTree();
      return true;
    },
    [refreshTree, verifyTemplateImportAllowed],
  );

  const openCreateFolderModal = (parentId: number | null) => {
    setModalError(null);
    setModal({ kind: "create_folder", parentId, name: "" });
  };

  const openCreateFileModal = (parentId: number | null, lang: WorkspaceLanguage = preferredLanguage) => {
    setModalError(null);
    setModal({
      kind: "create_file",
      parentId,
      name: `solution${extensionForLanguage(lang)}`,
      language: lang,
    });
  };

  const handleQuickDuplicate = async (node: WorkspaceNodeSummary) => {
    setTreeError(null);
    try {
      const result = await duplicateWorkspaceNode(node.id);
      if (result.file) {
        setSelectedFileId(result.file.node.id);
        setActiveFile(result.file);
        setFileReloadToken((n) => n + 1);
      }
      await refreshTree();
    } catch (err: unknown) {
      setTreeError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : `Failed to duplicate ${node.node_type}`,
      );
    }
  };

  const handleSoftDelete = async (node: WorkspaceNodeSummary) => {
    try {
      const result = await softDeleteWorkspaceNode(node.id);
      const deletedSet = new Set(result.deleted_ids);
      if (selectedFileId !== null && deletedSet.has(selectedFileId)) {
        setSelectedFileId(null);
        setActiveFile(null);
        setShowProblemDrawer(false);
      }
      await refreshTree();
    } catch (err: unknown) {
      setTreeError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to move item to Trash",
      );
    }
  };

  const handleRestore = async (node: WorkspaceNodeSummary) => {
    setTreeError(null);
    try {
      await restoreWorkspaceNode(node.id);
      await refreshTree();
    } catch (err: unknown) {
      const suggestion = extractRestoreConflictSuggestion(err);
      if (suggestion) {
        setModalError(null);
        setModal({
          kind: "restore_conflict",
          node,
          name: suggestion.suggestedName,
          restoreToRoot: false,
          detail:
            err instanceof Error
              ? err.message
              : "An active item with this name already exists.",
        });
        return;
      }
      setTreeError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to restore item",
      );
    }
  };

  const handleModalSubmit = async () => {
    setModalError(null);
    if (modal.kind === "none") {
      return;
    }

    if (modal.kind === "create_folder") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, "folder");
      if (validation) {
        setModalError(validation);
        return;
      }
      setModalBusy(true);
      try {
        await createWorkspaceFolder({ name: trimmed, parent_id: modal.parentId });
        setModal({ kind: "none" });
        await refreshTree();
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to create folder");
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "create_file") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, "file");
      if (validation) {
        setModalError(validation);
        return;
      }
      setModalBusy(true);
      try {
        const created = await createWorkspaceFile({
          name: trimmed,
          parent_id: modal.parentId,
          language: modal.language,
        });
        setModal({ kind: "none" });
        setSelectedFileId(created.node.id);
        setActiveFile(created);
        await refreshTree();
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to create file");
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "rename") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, modal.node.node_type);
      if (validation) {
        setModalError(validation);
        return;
      }
      setModalBusy(true);
      try {
        const patched = await patchWorkspaceNode(modal.node.id, { name: trimmed });
        setModal({ kind: "none" });
        handleNodePatched(patched);
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to rename item");
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "move") {
      setModalBusy(true);
      try {
        const patched = await patchWorkspaceNode(modal.node.id, {
          parent_id: modal.targetParentId,
        });
        setModal({ kind: "none" });
        handleNodePatched(patched);
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to move item");
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "restore_conflict") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, modal.node.node_type);
      if (validation) {
        setModalError(validation);
        return;
      }
      setModalBusy(true);
      try {
        await restoreWorkspaceNode(modal.node.id, {
          name: trimmed,
          restore_to_root: modal.restoreToRoot,
        });
        setModal({ kind: "none" });
        await refreshTree();
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to restore item");
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "purge_confirm") {
      setModalBusy(true);
      try {
        await purgeWorkspaceNode(modal.node.id);
        setModal({ kind: "none" });
        await refreshTree();
      } catch (err: unknown) {
        setModalError(err instanceof Error ? err.message : "Failed to purge item");
      } finally {
        setModalBusy(false);
      }
    }
  };

  const renderTreeNodes = (parentId: number | null, depth: number) => {
    const items = childrenByParent.get(parentId) ?? [];
    return items.map((node) => {
      const isFolder = node.node_type === "folder";
      const isExpanded = Boolean(expandedFolders[node.id]);
      const isSelected = !isFolder && selectedFileId === node.id;
      const folderDepth = isFolder ? depth + 1 : depth;
      const canAddSubfolder = !isTreeLocked && folderDepth < WORKSPACE_MAX_FOLDER_DEPTH;

      return (
        <div key={node.id}>
          <div
            className={`ws-tree-row${isSelected ? " selected" : ""}`}
            style={{ paddingLeft: `${8 + depth * 14}px` }}
            data-testid={`ws-node-${node.id}`}
            data-node-name={node.name}
            data-node-type={node.node_type}
          >
            <button
              type="button"
              className="ws-tree-main"
              onClick={() => {
                if (isFolder) {
                  setExpandedFolders((prev) => ({ ...prev, [node.id]: !prev[node.id] }));
                } else {
                  void openFileById(node.id);
                }
              }}
            >
              <span className="mono" style={{ color: isFolder ? "#60a5fa" : "#94a3b8" }}>
                {isFolder ? (isExpanded ? "▾" : "▸") : "•"}
              </span>
              <span className="ws-tree-name" title={node.path}>
                {node.name}
              </span>
              {node.problem_code ? (
                <span className="ws-problem-tag" title={node.problem_title ?? node.problem_code}>
                  {node.problem_code}
                </span>
              ) : null}
            </button>

            {!isTreeLocked ? (
              <div className="ws-tree-actions">
                {isFolder ? (
                  <>
                    <button
                      type="button"
                      className="ws-icon-btn"
                      title="New file inside folder"
                      aria-label={`New file in ${node.name}`}
                      data-testid={`ws-action-new-file-${node.id}`}
                      onClick={() => openCreateFileModal(node.id)}
                    >
                      +F
                    </button>
                    <button
                      type="button"
                      className="ws-icon-btn"
                      title={
                        canAddSubfolder
                          ? "New subfolder"
                          : `Maximum depth ${WORKSPACE_MAX_FOLDER_DEPTH} reached`
                      }
                      aria-label={`New folder in ${node.name}`}
                      data-testid={`ws-action-new-folder-${node.id}`}
                      disabled={!canAddSubfolder}
                      onClick={() => openCreateFolderModal(node.id)}
                    >
                      +D
                    </button>
                  </>
                ) : null}
                <button
                  type="button"
                  className="ws-icon-btn"
                  title={isFolder ? "Duplicate folder" : "Duplicate file"}
                  aria-label={`Duplicate ${node.name}`}
                  data-testid={`ws-action-duplicate-${node.id}`}
                  onClick={() => void handleQuickDuplicate(node)}
                >
                  Dup
                </button>
                <button
                  type="button"
                  className="ws-icon-btn"
                  title="Rename"
                  aria-label={`Rename ${node.name}`}
                  data-testid={`ws-action-rename-${node.id}`}
                  onClick={() => {
                    setModalError(null);
                    setModal({ kind: "rename", node, name: node.name });
                  }}
                >
                  Ren
                </button>
                <button
                  type="button"
                  className="ws-icon-btn"
                  title="Move"
                  aria-label={`Move ${node.name}`}
                  data-testid={`ws-action-move-${node.id}`}
                  onClick={() => {
                    setModalError(null);
                    setModal({ kind: "move", node, targetParentId: node.parent_id });
                  }}
                >
                  Mv
                </button>
                <button
                  type="button"
                  className="ws-icon-btn danger"
                  title="Move to Trash"
                  aria-label={`Delete ${node.name}`}
                  data-testid={`ws-action-delete-${node.id}`}
                  onClick={() => void handleSoftDelete(node)}
                >
                  Del
                </button>
              </div>
            ) : null}
          </div>

          {isFolder && isExpanded ? renderTreeNodes(node.id, depth + 1) : null}
        </div>
      );
    });
  };

  const quota = tree?.quota;

  return (
    <div
      className="ws-shell"
      data-testid="workspace-ide-view"
      data-tree-locked={isTreeLocked ? "true" : "false"}
    >
      <div className="ws-topbar">
        <div className="ws-topbar-left">
          <h1 className="ws-title">Coding Workspace</h1>
          {quota ? (
            <span className="ws-quota-pill" data-testid="workspace-quota-meter">
              {quota.file_count} / {quota.max_files} files ·{" "}
              {formatByteSize(quota.total_size_bytes)} / {formatByteSize(quota.max_total_bytes)}
            </span>
          ) : null}
        </div>
        <div className="ws-topbar-right">
          {!isTreeLocked ? (
            <>
              <button
                type="button"
                className="ws-btn ws-btn-primary"
                data-testid="workspace-new-file-btn"
                onClick={() => openCreateFileModal(null)}
              >
                New File
              </button>
              <button
                type="button"
                className="ws-btn"
                data-testid="workspace-new-folder-btn"
                onClick={() => openCreateFolderModal(null)}
              >
                New Folder
              </button>
            </>
          ) : null}
          <button
            type="button"
            className="ws-btn"
            data-testid="workspace-refresh-btn"
            onClick={() => void refreshTree()}
          >
            Refresh
          </button>
        </div>
      </div>

      <WorkspaceLiveBar
        userRole={user.role}
        examLocked={examLock !== null}
        liveShareBridge={liveShareBridge}
        activeFileKey={activeFile ? `file:${activeFile.node.id}` : null}
        activeFileName={activeFile?.node.name ?? null}
        activeLanguage={
          activeFile ? normalizeWorkspaceLanguage(activeFile.node.language) : preferredLanguage
        }
        activeProblemCode={activeFile?.node.problem_code ?? null}
        fallbackCode={activeFile?.content ?? ""}
      />

      {examLock ? (
        <div className="ws-exam-lock-banner" role="status" data-testid="workspace-exam-lock-banner">
          <div>
            <strong>Exam Mode Workspace Lock Active:</strong>{" "}
            {examLock.contestTitle
              ? `You are currently in "${examLock.contestTitle}". `
              : "You are currently in an active Exam Mode contest. "}
            External workspace files are locked until the exam ends
            {examLock.endAt ? ` (${formatContestTimestamp(examLock.endAt, tz)})` : ""}. Use the
            in-contest editor and Custom Run inside your exam.
          </div>
          <Link
            href={examLock.contestId ? `/contests/${examLock.contestId}` : "/contests"}
            className="ws-btn ws-btn-primary"
            data-testid="workspace-return-to-exam-link"
          >
            Return to Active Exam
          </Link>
        </div>
      ) : null}

      {treeError ? (
        <div className="ws-error-bar" role="alert" data-testid="workspace-tree-error">
          {treeError}
        </div>
      ) : null}

      <div className="ws-body">
        <aside className="ws-sidebar" aria-label="Workspace file tree">
          {examLock ? (
            <div className="ws-exam-lock-sidebar" data-testid="workspace-tree-locked-panel">
              <strong style={{ color: "#fecaca" }}>File Tree Locked</strong>
              <p style={{ margin: 0, color: "#cbd5e1", lineHeight: 1.5 }}>
                Browsing or editing external Coding Workspace files and Trash is disabled while your
                Exam Mode contest is running.
              </p>
              <Link
                href={examLock.contestId ? `/contests/${examLock.contestId}` : "/contests"}
                className="ws-btn ws-btn-primary"
              >
                Go to Exam Problems
              </Link>
            </div>
          ) : (
            <>
              <div className="ws-sidebar-tabs" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === "files"}
                  className={`ws-tab-btn${sidebarTab === "files" ? " active" : ""}`}
                  data-testid="workspace-tab-files"
                  onClick={() => setSidebarTab("files")}
                >
                  Files ({tree?.quota.active_file_count ?? 0})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === "trash"}
                  className={`ws-tab-btn${sidebarTab === "trash" ? " active" : ""}`}
                  data-testid="workspace-tab-trash"
                  onClick={() => setSidebarTab("trash")}
                >
                  Trash ({tree?.trash.length ?? 0})
                </button>
              </div>

              <div className="ws-tree-scroll">
                {loadingTree ? (
                  <div style={{ padding: 12, color: "#94a3b8", fontSize: 12.5 }}>
                    Loading files...
                  </div>
                ) : sidebarTab === "files" ? (
                  (tree?.nodes.length ?? 0) === 0 ? (
                    <div
                      style={{ padding: 14, color: "#94a3b8", fontSize: 12.5 }}
                      data-testid="workspace-tree-empty"
                    >
                      No files yet. Create a file or start coding from any problem page.
                    </div>
                  ) : (
                    <div data-testid="workspace-file-tree">{renderTreeNodes(null, 0)}</div>
                  )
                ) : (
                  <div data-testid="workspace-trash-list">
                    <div style={{ padding: "4px 6px 10px", fontSize: 11.5, color: "#94a3b8" }}>
                      Trash items count toward your file and storage quota until purged or
                      automatically removed after 30 days.
                    </div>
                    {trashRootItems.length === 0 ? (
                      <div style={{ padding: 10, color: "#94a3b8", fontSize: 12.5 }}>
                        Trash is empty.
                      </div>
                    ) : (
                      trashRootItems.map((item) => (
                        <div
                          key={item.id}
                          className="ws-trash-card"
                          data-testid={`ws-trash-item-${item.id}`}
                          data-node-name={item.name}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                            <strong style={{ fontSize: 12.5, color: "#f1f5f9" }}>
                              {item.name}
                            </strong>
                            <span className="ws-trash-meta">({item.node_type})</span>
                          </div>
                          <div className="ws-trash-meta mono">{item.path}</div>
                          {item.deleted_at ? (
                            <div className="ws-trash-meta">
                              Deleted {new Date(item.deleted_at).toLocaleString()}
                            </div>
                          ) : null}
                          {!isTreeLocked ? (
                            <div style={{ display: "flex", gap: 6 }}>
                              <button
                                type="button"
                                className="ws-btn"
                                data-testid={`ws-trash-restore-${item.id}`}
                                onClick={() => void handleRestore(item)}
                              >
                                Restore
                              </button>
                              <button
                                type="button"
                                className="ws-btn ws-btn-danger"
                                data-testid={`ws-trash-purge-${item.id}`}
                                onClick={() => {
                                  setModalError(null);
                                  setModal({ kind: "purge_confirm", node: item });
                                }}
                              >
                                Purge Permanently
                              </button>
                            </div>
                          ) : null}
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>
            </>
          )}
        </aside>

        {examLock ? (
          <div className="ws-editor-column" data-testid="workspace-exam-locked-editor">
            <div className="ws-exam-lock-editor-header">
              <span>External Workspace Editor Locked (Exam Mode)</span>
              <span className="mono">403 EXAM_MODE_WORKSPACE_LOCKED</span>
            </div>
            <MonacoCodeEditor
              value={
                "// External Coding Workspace is locked while your Exam Mode contest is running.\n// Return to the active exam to write code, run Custom Run, and submit.\n"
              }
              language={preferredLanguage}
              modelPath={`exam-locked-workspace${extensionForLanguage(preferredLanguage)}`}
              readOnly={true}
              onChange={() => undefined}
              policyHooks={effectivePolicyHooks}
            />
          </div>
        ) : loadingFile ? (
          <div className="ws-empty-state">Loading file...</div>
        ) : activeFile ? (
          <WorkspaceEditorPane
            userId={user.id}
            file={activeFile}
            reloadToken={fileReloadToken}
            problemSamples={boundProblemSamples}
            preferredLanguage={preferredLanguage}
            actingOrgId={isSuperAdmin ? actingOrgId : undefined}
            policyHooks={effectivePolicyHooks}
            onLiveShareReady={setLiveShareBridge}
            flushSaveRef={flushSaveRef}
            insertSnippetRef={insertSnippetRef}
            onFileMaterialized={handleFileMaterialized}
            onFileUpdated={handleFileUpdated}
            onNodePatched={handleNodePatched}
            headerRightSlot={
              activeFile.node.problem_code ? (
                <>
                  <button
                    type="button"
                    className="ws-btn"
                    data-testid="workspace-toggle-problem-drawer"
                    onClick={() => setShowProblemDrawer((v) => !v)}
                  >
                    {showProblemDrawer
                      ? "Hide Statement"
                      : `Preview ${activeFile.node.problem_code}`}
                  </button>
                  <Link
                    href={`/problems/${activeFile.node.problem_code}`}
                    className="ws-btn"
                    data-testid="workspace-open-problem-view-link"
                  >
                    Open in Problem View
                  </Link>
                </>
              ) : null
            }
          />
        ) : (
          <div className="ws-empty-state" data-testid="workspace-no-file-selected">
            {fileError ? (
              <div className="ws-error-bar" role="alert">
                {fileError}
              </div>
            ) : null}
            <h2 style={{ margin: 0, fontSize: 18 }}>Select or create a source file</h2>
            <p style={{ margin: 0, color: "#94a3b8", maxWidth: 460 }}>
              Organize solutions across folders (up to {WORKSPACE_MAX_FOLDER_DEPTH} levels deep) or
              open any problem statement to start coding with lazy file binding.
            </p>
            {!isTreeLocked ? (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "center" }}>
                <button
                  type="button"
                  className="ws-btn ws-btn-primary"
                  onClick={() => openCreateFileModal(null, "cpp20")}
                >
                  New C++20 File
                </button>
                <button
                  type="button"
                  className="ws-btn"
                  onClick={() => openCreateFileModal(null, "python3")}
                >
                  New Python 3 File
                </button>
                <button
                  type="button"
                  className="ws-btn"
                  onClick={() => openCreateFileModal(null, "java21")}
                >
                  New Java 21 File
                </button>
                <button
                  type="button"
                  className="ws-btn"
                  onClick={() => openCreateFileModal(null, "go")}
                >
                  New Go File
                </button>
              </div>
            ) : null}
          </div>
        )}

        {showProblemDrawer && activeProblemCode ? (
          <aside className="ws-problem-drawer" data-testid="workspace-problem-drawer">
            <div className="ws-drawer-header">
              <strong className="mono">{activeProblemCode}</strong>
              <div style={{ display: "flex", gap: 6 }}>
                <Link
                  href={`/problems/${activeProblemCode}`}
                  className="btn btn-sm btn-primary"
                  data-testid="drawer-open-problem-link"
                >
                  Open in Problem View
                </Link>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setShowProblemDrawer(false)}
                >
                  Close
                </button>
              </div>
            </div>
            <div className="ws-drawer-body">
              {loadingProblem ? (
                <p className="muted-note">Loading problem statement...</p>
              ) : problemDrawerError || !previewProblem ? (
                <div className="card error-card">
                  <p>{problemDrawerError ?? "Problem statement unavailable."}</p>
                </div>
              ) : (
                <ProblemStatementPanel problem={previewProblem} />
              )}
            </div>
          </aside>
        ) : null}
      </div>

      {modal.kind !== "none" ? (
        <div className="ws-modal-backdrop" role="dialog" aria-modal="true" data-testid="workspace-modal">
          <div className="ws-modal">
            {modal.kind === "create_folder" ? (
              <>
                <h2>New Folder</h2>
                <label className="ws-modal-field">
                  <span>Folder name</span>
                  <input
                    type="text"
                    className="ws-input"
                    data-testid="ws-modal-name-input"
                    autoFocus
                    value={modal.name}
                    placeholder="e.g. GraphTheory"
                    onChange={(event) => setModal({ ...modal, name: event.target.value })}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        void handleModalSubmit();
                      }
                    }}
                  />
                </label>
                <label className="ws-modal-field">
                  <span>Parent folder</span>
                  <select
                    className="ws-select"
                    data-testid="ws-modal-parent-select"
                    value={modal.parentId === null ? "" : String(modal.parentId)}
                    onChange={(event) =>
                      setModal({
                        ...modal,
                        parentId: event.target.value ? Number(event.target.value) : null,
                      })
                    }
                  >
                    <option value="">/ (Workspace Root)</option>
                    {folderOptions
                      .filter(
                        (f) =>
                          computeFolderDepthFromMap(f.id, activeNodeMap) <
                          WORKSPACE_MAX_FOLDER_DEPTH,
                      )
                      .map((f) => (
                        <option key={f.id} value={String(f.id)}>
                          /{f.path}
                        </option>
                      ))}
                  </select>
                </label>
              </>
            ) : null}

            {modal.kind === "create_file" ? (
              <>
                <h2>New File</h2>
                <label className="ws-modal-field">
                  <span>Language</span>
                  <select
                    className="ws-select"
                    data-testid="ws-modal-language-select"
                    value={modal.language}
                    onChange={(event) => {
                      const nextLang = event.target.value as WorkspaceLanguage;
                      const currentStem = modal.name.replace(/\.[^.]+$/, "") || "solution";
                      setModal({
                        ...modal,
                        language: nextLang,
                        name: `${currentStem}${extensionForLanguage(nextLang)}`,
                      });
                    }}
                  >
                    {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                      <option key={langId} value={langId}>
                        {WORKSPACE_LANGUAGES[langId].label} ({WORKSPACE_LANGUAGES[langId].extension})
                      </option>
                    ))}
                  </select>
                </label>
                <label className="ws-modal-field">
                  <span>File name</span>
                  <input
                    type="text"
                    className="ws-input"
                    data-testid="ws-modal-name-input"
                    autoFocus
                    value={modal.name}
                    onChange={(event) => {
                      const nextName = event.target.value;
                      const inferred = defaultLanguageForFilename(nextName);
                      setModal({
                        ...modal,
                        name: nextName,
                        language:
                          inferred &&
                          WORKSPACE_LANGUAGES[inferred].family !==
                            WORKSPACE_LANGUAGES[modal.language].family
                            ? inferred
                            : modal.language,
                      });
                    }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        void handleModalSubmit();
                      }
                    }}
                  />
                </label>
                <label className="ws-modal-field">
                  <span>Parent folder</span>
                  <select
                    className="ws-select"
                    data-testid="ws-modal-parent-select"
                    value={modal.parentId === null ? "" : String(modal.parentId)}
                    onChange={(event) =>
                      setModal({
                        ...modal,
                        parentId: event.target.value ? Number(event.target.value) : null,
                      })
                    }
                  >
                    <option value="">/ (Workspace Root)</option>
                    {folderOptions.map((f) => (
                      <option key={f.id} value={String(f.id)}>
                        /{f.path}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            ) : null}

            {modal.kind === "rename" ? (
              <>
                <h2>Rename {modal.node.node_type === "folder" ? "Folder" : "File"}</h2>
                <label className="ws-modal-field">
                  <span>New name</span>
                  <input
                    type="text"
                    className="ws-input"
                    data-testid="ws-modal-name-input"
                    autoFocus
                    value={modal.name}
                    onChange={(event) => setModal({ ...modal, name: event.target.value })}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        void handleModalSubmit();
                      }
                    }}
                  />
                </label>
              </>
            ) : null}

            {modal.kind === "move" ? (
              <>
                <h2>Move {modal.node.name}</h2>
                <label className="ws-modal-field">
                  <span>Destination folder</span>
                  <select
                    className="ws-select"
                    data-testid="ws-modal-parent-select"
                    value={modal.targetParentId === null ? "" : String(modal.targetParentId)}
                    onChange={(event) =>
                      setModal({
                        ...modal,
                        targetParentId: event.target.value ? Number(event.target.value) : null,
                      })
                    }
                  >
                    <option value="">/ (Workspace Root)</option>
                    {folderOptions
                      .filter(
                        (f) =>
                          modal.node.node_type === "file" ||
                          !isFolderDescendant(f.id, modal.node.id, activeNodeMap),
                      )
                      .map((f) => (
                        <option key={f.id} value={String(f.id)}>
                          /{f.path}
                        </option>
                      ))}
                  </select>
                </label>
              </>
            ) : null}

            {modal.kind === "restore_conflict" ? (
              <>
                <h2>Name conflict on restore</h2>
                <p>{modal.detail}</p>
                <label className="ws-modal-field">
                  <span>Restore as</span>
                  <input
                    type="text"
                    className="ws-input"
                    data-testid="ws-modal-name-input"
                    autoFocus
                    value={modal.name}
                    onChange={(event) => setModal({ ...modal, name: event.target.value })}
                  />
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5 }}>
                  <input
                    type="checkbox"
                    checked={modal.restoreToRoot}
                    onChange={(event) =>
                      setModal({ ...modal, restoreToRoot: event.target.checked })
                    }
                  />
                  <span>Restore to workspace root</span>
                </label>
              </>
            ) : null}

            {modal.kind === "purge_confirm" ? (
              <>
                <h2>Permanently purge item?</h2>
                <p>
                  This permanently deletes <strong>{modal.node.name}</strong> and frees its file and
                  storage quota. Historical submissions are unaffected.
                </p>
              </>
            ) : null}

            {modalError ? (
              <div className="ws-error-bar" role="alert" data-testid="ws-modal-error">
                {modalError}
              </div>
            ) : null}

            <div className="ws-modal-actions">
              <button
                type="button"
                className="ws-btn"
                disabled={modalBusy}
                onClick={() => setModal({ kind: "none" })}
              >
                Cancel
              </button>
              <button
                type="button"
                className={`ws-btn ${modal.kind === "purge_confirm" ? "ws-btn-danger" : "ws-btn-primary"}`}
                data-testid="ws-modal-confirm-btn"
                disabled={modalBusy}
                onClick={() => void handleModalSubmit()}
              >
                {modalBusy
                  ? "Working..."
                  : modal.kind === "purge_confirm"
                    ? "Purge Permanently"
                    : "Confirm"}
              </button>
            </div>
          </div>
        </div>
      ) : null}
      {templateModal && !isTemplateImportBlocked ? (
        <TemplateInsertModal
          mode={templateModal.mode}
          initialTemplateId={templateModal.mode === "direct" ? templateModal.templateId : null}
          hasActiveFile={activeFile !== null}
          activeLanguage={activeFile?.node.language ?? preferredLanguage}
          actingOrgId={isSuperAdmin ? actingOrgId : undefined}
          inActiveExam={effectiveInActiveExam}
          onExamModeBlocked={() => applyActiveExamStatus(true)}
          onClose={() => setTemplateModal(null)}
          onInsertIntoActiveFile={handleInsertTemplateIntoActive}
          onCreateFileFromTemplate={handleCreateFileFromTemplate}
        />
      ) : null}
    </div>
  );
}
