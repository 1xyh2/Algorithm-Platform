"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  Code2,
  Copy,
  ExternalLink,
  FileCode2,
  FilePlus2,
  Folder,
  FolderInput,
  FolderOpen,
  FolderPlus,
  Lock,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  RefreshCw,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { WorkspaceLiveBar } from "@/components/live/WorkspaceLiveBar";
import { MonacoCodeEditor } from "@/components/MonacoCodeEditor";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { TemplateInsertModal } from "@/components/TemplateInsertModal";
import { WorkspaceEditorPane } from "@/components/WorkspaceEditorPane";
import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  fetchProblemDetail,
  getLocalizedApiError,
  isAbortError,
} from "@/lib/api-client";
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
  WORKSPACE_MAX_NAME_LENGTH,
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

function localizeNodeNameValidation(validationError: string): string {
  if (validationError.includes("empty")) {
    return "名称不能为空且首尾不能包含空格";
  }
  if (validationError.includes("at most")) {
    return `名称长度不能超过 ${WORKSPACE_MAX_NAME_LENGTH} 个字符`;
  }
  if (validationError.includes("cannot contain '/'")) {
    return "名称不能包含路径分隔符或上级目录符号";
  }
  if (validationError.includes("control characters")) {
    return "名称不能包含控制字符";
  }
  if (validationError.includes("must end with")) {
    return "文件名必须以 .cpp、.py、.java 或 .go 结尾";
  }
  return "名称格式不合法";
}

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
  const insertSnippetRef = useRef<((snippet: string) => boolean) | null>(null);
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
      return insertSnippetRef.current?.(template.code) ?? false;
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
        setTreeError(getLocalizedApiError(err, "加载工作区文件树失败"));
        return null;
      } finally {
        setLoadingTree(false);
      }
    },
    [applyActiveExamStatus, user.role],
  );

  const openFileById = useCallback(
    async (nodeId: number, flushCurrent = true) => {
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
        setFileError(getLocalizedApiError(err, "打开文件失败"));
      } finally {
        if (seq === fileLoadSeqRef.current) {
          setLoadingFile(false);
        }
      }
    },
    [applyActiveExamStatus],
  );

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
        // Ignore transient exam lock check errors.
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
        setProblemDrawerError(getLocalizedApiError(err, "无法加载题目题面"));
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

  const openCreateFileModal = (
    parentId: number | null,
    lang: WorkspaceLanguage = preferredLanguage,
  ) => {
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
        getLocalizedApiError(err, node.node_type === "folder" ? "复制文件夹失败" : "复制文件失败"),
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
      setTreeError(getLocalizedApiError(err, "移入回收站失败"));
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
          detail: "目标路径已存在同名项目，请修改名称或选择恢复至根目录。",
        });
        return;
      }
      setTreeError(getLocalizedApiError(err, "恢复项目失败"));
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
        setModalError(localizeNodeNameValidation(validation));
        return;
      }
      setModalBusy(true);
      try {
        await createWorkspaceFolder({ name: trimmed, parent_id: modal.parentId });
        setModal({ kind: "none" });
        await refreshTree();
      } catch (err: unknown) {
        setModalError(getLocalizedApiError(err, "创建文件夹失败"));
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "create_file") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, "file");
      if (validation) {
        setModalError(localizeNodeNameValidation(validation));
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
        setModalError(getLocalizedApiError(err, "创建文件失败"));
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "rename") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, modal.node.node_type);
      if (validation) {
        setModalError(localizeNodeNameValidation(validation));
        return;
      }
      setModalBusy(true);
      try {
        const patched = await patchWorkspaceNode(modal.node.id, { name: trimmed });
        setModal({ kind: "none" });
        handleNodePatched(patched);
      } catch (err: unknown) {
        setModalError(getLocalizedApiError(err, "重命名失败"));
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
        setModalError(getLocalizedApiError(err, "移动项目失败"));
      } finally {
        setModalBusy(false);
      }
      return;
    }

    if (modal.kind === "restore_conflict") {
      const trimmed = modal.name.trim();
      const validation = validateWorkspaceNodeName(trimmed, modal.node.node_type);
      if (validation) {
        setModalError(localizeNodeNameValidation(validation));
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
        setModalError(getLocalizedApiError(err, "恢复项目失败"));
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
        setModalError(getLocalizedApiError(err, "永久删除失败"));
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
            style={{ paddingLeft: `${8 + depth * 14}px` }}
            data-testid={`ws-node-${node.id}`}
            data-node-name={node.name}
            data-node-type={node.node_type}
            className={`group flex items-center gap-1 rounded-xl py-1.5 pr-1.5 text-[13px] transition-colors select-none ${
              isSelected
                ? "bg-[var(--apple-blue-soft)] font-medium text-[var(--apple-blue)]"
                : "text-[var(--apple-ink)] hover:bg-[var(--apple-surface-secondary)]"
            }`}
          >
            <button
              type="button"
              onClick={() => {
                if (isFolder) {
                  setExpandedFolders((prev) => ({ ...prev, [node.id]: !prev[node.id] }));
                } else {
                  void openFileById(node.id);
                }
              }}
              className="ws-tree-main flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 overflow-hidden border-0 bg-transparent p-0 text-left text-inherit"
            >
              {isFolder ? (
                <>
                  {isExpanded ? (
                    <ChevronDown
                      className="h-3.5 w-3.5 shrink-0 text-[var(--apple-ink-tertiary)]"
                      strokeWidth={1.8}
                    />
                  ) : (
                    <ChevronRight
                      className="h-3.5 w-3.5 shrink-0 text-[var(--apple-ink-tertiary)]"
                      strokeWidth={1.8}
                    />
                  )}
                  {isExpanded ? (
                    <FolderOpen
                      className="h-4 w-4 shrink-0 text-[var(--apple-blue)]"
                      strokeWidth={1.8}
                    />
                  ) : (
                    <Folder
                      className="h-4 w-4 shrink-0 text-[var(--apple-blue)]"
                      strokeWidth={1.8}
                    />
                  )}
                </>
              ) : (
                <FileCode2
                  className={`h-4 w-4 shrink-0 ${
                    isSelected ? "text-[var(--apple-blue)]" : "text-[var(--apple-ink-secondary)]"
                  }`}
                  strokeWidth={1.8}
                />
              )}
              <span title={node.path} className="truncate">
                {node.name}
              </span>
              {node.problem_code ? (
                <span
                  title={node.problem_title ?? node.problem_code}
                  className="shrink-0 rounded-md bg-[var(--apple-blue-soft)] px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-[var(--apple-blue)]"
                >
                  {node.problem_code}
                </span>
              ) : null}
            </button>

            {!isTreeLocked ? (
              <div className="flex shrink-0 items-center gap-0.5">
                {isFolder ? (
                  <>
                    <button
                      type="button"
                      title="在此文件夹新建文件"
                      aria-label={`在 ${node.name} 中新建文件`}
                      data-testid={`ws-action-new-file-${node.id}`}
                      onClick={() => openCreateFileModal(node.id)}
                      className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)]"
                    >
                      <FilePlus2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                    </button>
                    <button
                      type="button"
                      title={
                        canAddSubfolder
                          ? "新建子文件夹"
                          : `已达到最大目录层级（${WORKSPACE_MAX_FOLDER_DEPTH} 层）`
                      }
                      aria-label={`在 ${node.name} 中新建文件夹`}
                      data-testid={`ws-action-new-folder-${node.id}`}
                      disabled={!canAddSubfolder}
                      onClick={() => openCreateFolderModal(node.id)}
                      className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)] disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <FolderPlus className="h-3.5 w-3.5" strokeWidth={1.8} />
                    </button>
                  </>
                ) : null}
                <button
                  type="button"
                  title={isFolder ? "复制文件夹" : "复制文件"}
                  aria-label={`复制 ${node.name}`}
                  data-testid={`ws-action-duplicate-${node.id}`}
                  onClick={() => void handleQuickDuplicate(node)}
                  className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)]"
                >
                  <Copy className="h-3.5 w-3.5" strokeWidth={1.8} />
                </button>
                <button
                  type="button"
                  title="重命名"
                  aria-label={`重命名 ${node.name}`}
                  data-testid={`ws-action-rename-${node.id}`}
                  onClick={() => {
                    setModalError(null);
                    setModal({ kind: "rename", node, name: node.name });
                  }}
                  className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)]"
                >
                  <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                </button>
                <button
                  type="button"
                  title="移动"
                  aria-label={`移动 ${node.name}`}
                  data-testid={`ws-action-move-${node.id}`}
                  onClick={() => {
                    setModalError(null);
                    setModal({ kind: "move", node, targetParentId: node.parent_id });
                  }}
                  className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)]"
                >
                  <FolderInput className="h-3.5 w-3.5" strokeWidth={1.8} />
                </button>
                <button
                  type="button"
                  title="移入回收站"
                  aria-label={`删除 ${node.name}`}
                  data-testid={`ws-action-delete-${node.id}`}
                  onClick={() => void handleSoftDelete(node)}
                  className="cursor-pointer rounded-md p-1 text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-red-soft)] hover:text-[var(--apple-red)]"
                >
                  <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                </button>
              </div>
            ) : null}
          </div>

          {isFolder && isExpanded ? renderTreeNodes(node.id, depth + 1) : null}
        </div>
      );
    });
  };

  const [treeCollapsed, setTreeCollapsed] = useState(false);
  const quota = tree?.quota;

  return (
    <div
      data-testid="workspace-ide-view"
      data-tree-locked={isTreeLocked ? "true" : "false"}
      className="flex flex-1 flex-col bg-[var(--apple-canvas)] text-[var(--apple-ink)] lg:h-full lg:min-h-0 lg:overflow-hidden"
    >
      <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b px-4 py-2">
        <div className="flex flex-wrap items-center gap-2.5">
          {!isTreeLocked ? (
            <AppleButton
              variant="ghost"
              size="sm"
              aria-label={treeCollapsed ? "展开文件树" : "收起文件树"}
              aria-expanded={!treeCollapsed}
              aria-controls="workspace-files"
              onClick={() => setTreeCollapsed(!treeCollapsed)}
            >
              {treeCollapsed ? <PanelLeftOpen className="h-5 w-5" /> : <PanelLeftClose className="h-5 w-5" />}
            </AppleButton>
          ) : null}
          <h1 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
            在线编程
          </h1>
          {quota ? (
            <AppleBadge
              tone="neutral"
              data-testid="workspace-quota-meter"
              className="apple-tabular max-w-full font-mono whitespace-normal!"
            >
              {quota.file_count} / {quota.max_files} 文件 ·{" "}
              {formatByteSize(quota.total_size_bytes)} / {formatByteSize(quota.max_total_bytes)}
            </AppleBadge>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {!isTreeLocked ? (
            <>
              <AppleButton
                variant="primary"
                size="sm"
                data-testid="workspace-new-file-btn"
                onClick={() => openCreateFileModal(null)}
              >
                <FilePlus2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>新建文件</span>
              </AppleButton>
              <AppleButton
                variant="secondary"
                size="sm"
                data-testid="workspace-new-folder-btn"
                onClick={() => openCreateFolderModal(null)}
              >
                <FolderPlus className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>新建文件夹</span>
              </AppleButton>
            </>
          ) : null}
          <AppleButton
            variant="secondary"
            size="sm"
            data-testid="workspace-refresh-btn"
            onClick={() => void refreshTree()}
          >
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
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
        <div
          role="status"
          data-testid="workspace-exam-lock-banner"
          className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
        >
          <div className="flex items-center gap-2">
            <Lock className="h-4 w-4 shrink-0" strokeWidth={1.8} />
            <span>
              考试模式工作区已锁定：
              {examLock.contestTitle
                ? `当前正在参加「${examLock.contestTitle}」`
                : "当前处于进行中的考试模式比赛"}
              {examLock.endAt ? `（截止 ${formatContestTimestamp(examLock.endAt, tz)}）` : ""}
              ，请在考试页面内编写代码、自测运行与提交。
            </span>
          </div>
          <Link
            href={examLock.contestId ? `/contests/${examLock.contestId}` : "/contests"}
            data-testid="workspace-return-to-exam-link"
            className="inline-flex h-8 items-center rounded-full bg-[var(--apple-red)] px-3.5 text-[12.5px] font-semibold text-white transition-opacity hover:opacity-90"
          >
            返回进行中的考试
          </Link>
        </div>
      ) : null}

      {treeError ? (
        <div
          role="alert"
          data-testid="workspace-tree-error"
          className="shrink-0 border-b border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--apple-red)]"
        >
          {treeError}
        </div>
      ) : null}

      <div className="flex flex-1 flex-col lg:min-h-0 lg:flex-row lg:overflow-hidden">
        <aside
          id="workspace-files"
          hidden={treeCollapsed && !isTreeLocked}
          aria-label="工作区文件树"
          className="apple-glass-thick flex w-full shrink-0 flex-col border-b lg:min-h-0 lg:w-[250px] xl:w-[276px] lg:border-r lg:border-b-0"
        >
          {examLock ? (
            <div
              data-testid="workspace-tree-locked-panel"
              className="space-y-3 p-4 text-[13px] text-[var(--apple-ink-secondary)]"
            >
              <div className="flex items-center gap-2 font-semibold text-[var(--apple-red)]">
                <Lock className="h-4 w-4" strokeWidth={1.8} />
                <span>文件树已锁定</span>
              </div>
              <p className="text-[13px] leading-relaxed text-[var(--apple-ink-secondary)]">
                考试模式进行期间，外部在线编程文件与回收站暂不可访问。
              </p>
              <Link
                href={examLock.contestId ? `/contests/${examLock.contestId}` : "/contests"}
                className="inline-flex h-8 items-center rounded-full bg-[var(--apple-blue)] px-3.5 text-[12.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-hover)]"
              >
                前往考试题目
              </Link>
            </div>
          ) : (
            <>
              <div
                role="tablist"
                aria-label="文件列表切换"
                className="grid grid-cols-2 gap-1 border-b border-[var(--apple-glass-border)] p-2"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === "files"}
                  data-testid="workspace-tab-files"
                  onClick={() => setSidebarTab("files")}
                  className={`apple-tabular cursor-pointer rounded-xl px-2.5 py-1.5 text-[12.5px] font-medium transition-colors ${
                    sidebarTab === "files"
                      ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                      : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  文件 ({tree?.quota.active_file_count ?? 0})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={sidebarTab === "trash"}
                  data-testid="workspace-tab-trash"
                  onClick={() => setSidebarTab("trash")}
                  className={`apple-tabular cursor-pointer rounded-xl px-2.5 py-1.5 text-[12.5px] font-medium transition-colors ${
                    sidebarTab === "trash"
                      ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                      : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  回收站 ({tree?.trash.length ?? 0})
                </button>
              </div>

              <div className="max-h-[260px] flex-1 overflow-y-auto p-2 lg:max-h-none">
                {loadingTree ? (
                  <div className="px-3 py-6 text-center text-[13px] text-[var(--apple-ink-secondary)]">
                    正在加载文件...
                  </div>
                ) : sidebarTab === "files" ? (
                  (tree?.nodes.length ?? 0) === 0 ? (
                    <div
                      data-testid="workspace-tree-empty"
                      data-ui-state="empty"
                      className="px-3 py-8 text-center text-[13px] text-[var(--apple-ink-secondary)]"
                    >
                      暂无代码文件
                    </div>
                  ) : (
                    <div data-testid="workspace-file-tree" className="space-y-0.5">
                      {renderTreeNodes(null, 0)}
                    </div>
                  )
                ) : (
                  <div data-testid="workspace-trash-list" className="space-y-2">
                    {trashRootItems.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="px-3 py-8 text-center text-[13px] text-[var(--apple-ink-secondary)]"
                      >
                        回收站为空
                      </div>
                    ) : (
                      trashRootItems.map((item) => (
                        <div
                          key={item.id}
                          data-testid={`ws-trash-item-${item.id}`}
                          data-node-name={item.name}
                          className="space-y-2 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] p-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <strong className="truncate text-[13px] font-semibold text-[var(--apple-ink)]">
                              {item.name}
                            </strong>
                            <AppleBadge tone="neutral">
                              {item.node_type === "folder" ? "文件夹" : "文件"}
                            </AppleBadge>
                          </div>
                          <div
                            data-ui-meta
                            className="truncate font-mono text-[11.5px] text-[var(--apple-ink-secondary)]"
                          >
                            {item.path}
                          </div>
                          {item.deleted_at ? (
                            <div
                              data-ui-meta
                              className="apple-tabular text-[11px] text-[var(--apple-ink-tertiary)]"
                            >
                              删除于 {new Date(item.deleted_at).toLocaleString("zh-CN")}
                            </div>
                          ) : null}
                          {!isTreeLocked ? (
                            <div className="flex items-center gap-1.5 pt-0.5">
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                data-testid={`ws-trash-restore-${item.id}`}
                                onClick={() => void handleRestore(item)}
                                className="!h-7 !px-2.5 !text-[12px]"
                              >
                                <RotateCcw className="h-3 w-3" strokeWidth={1.8} />
                                <span>恢复</span>
                              </AppleButton>
                              <AppleButton
                                variant="danger"
                                size="sm"
                                data-testid={`ws-trash-purge-${item.id}`}
                                onClick={() => {
                                  setModalError(null);
                                  setModal({ kind: "purge_confirm", node: item });
                                }}
                                className="!h-7 !px-2.5 !text-[12px]"
                              >
                                <Trash2 className="h-3 w-3" strokeWidth={1.8} />
                                <span>永久删除</span>
                              </AppleButton>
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
          <div
            data-testid="workspace-exam-locked-editor"
            className="flex min-h-[460px] flex-1 flex-col bg-[var(--apple-surface)] lg:min-h-0"
          >
            <div className="flex items-center justify-between gap-2 border-b border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--apple-red)]">
              <span>外部编辑器已锁定（考试模式）</span>
              <AppleBadge tone="red">仅限考场内作答</AppleBadge>
            </div>
            <MonacoCodeEditor
              value={
                "// 当前处于考试模式，外部在线编程工作区已锁定。\n// 请返回正在进行的考试页面编写代码、自测运行与提交。\n"
              }
              language={preferredLanguage}
              modelPath={`exam-locked-workspace${extensionForLanguage(preferredLanguage)}`}
              readOnly={true}
              onChange={() => undefined}
              policyHooks={effectivePolicyHooks}
            />
          </div>
        ) : loadingFile ? (
          <div className="flex flex-1 items-center justify-center p-10 text-[14px] text-[var(--apple-ink-secondary)]">
            正在加载文件...
          </div>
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
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    data-testid="workspace-toggle-problem-drawer"
                    onClick={() => setShowProblemDrawer((v) => !v)}
                    className="!h-8 !rounded-lg !px-2.5 !text-[12px]"
                  >
                    <BookOpen className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
                    <span>
                      {showProblemDrawer ? "隐藏题面" : `预览 ${activeFile.node.problem_code}`}
                    </span>
                  </AppleButton>
                  <Link
                    href={`/problems/${activeFile.node.problem_code}`}
                    data-testid="workspace-open-problem-view-link"
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
                  >
                    <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>打开题目页</span>
                  </Link>
                </>
              ) : null
            }
          />
        ) : (
          <div
            data-testid="workspace-no-file-selected"
            className="flex flex-1 flex-col items-center justify-center gap-5 p-8 text-center"
          >
            {fileError ? (
              <div
                role="alert"
                className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
              >
                {fileError}
              </div>
            ) : null}
            <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
              <Code2 className="h-7 w-7" strokeWidth={1.7} />
            </div>
            <h2 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
              选择或新建代码文件
            </h2>
            {!isTreeLocked ? (
              <div className="flex flex-wrap items-center justify-center gap-2">
                <AppleButton
                  variant="primary"
                  size="sm"
                  onClick={() => openCreateFileModal(null, "cpp20")}
                >
                  新建 C++20 文件
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  onClick={() => openCreateFileModal(null, "python3")}
                >
                  新建 Python 3 文件
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  onClick={() => openCreateFileModal(null, "java21")}
                >
                  新建 Java 21 文件
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  onClick={() => openCreateFileModal(null, "go")}
                >
                  新建 Go 文件
                </AppleButton>
              </div>
            ) : null}
          </div>
        )}

        <AnimatePresence>
          {showProblemDrawer && activeProblemCode ? (
            <motion.aside
              key="workspace-problem-drawer"
              initial={{ opacity: 0, x: 24 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: 24 }}
              transition={APPLE_SPRING_DEFAULT}
              data-testid="workspace-problem-drawer"
              className="flex w-full shrink-0 flex-col border-t border-[var(--apple-glass-border)] bg-[var(--apple-canvas)] lg:min-h-0 lg:w-[440px] lg:max-w-[46vw] lg:border-t-0 lg:border-l"
            >
              <div className="apple-glass-thick flex shrink-0 items-center justify-between gap-2 border-b px-4 py-2.5">
                <AppleBadge tone="blue" className="font-mono">
                  {activeProblemCode}
                </AppleBadge>
                <div className="flex items-center gap-1.5">
                  <Link
                    href={`/problems/${activeProblemCode}`}
                    data-testid="drawer-open-problem-link"
                    className="inline-flex h-8 items-center gap-1.5 rounded-full bg-[var(--apple-blue)] px-3 text-[12.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-hover)]"
                  >
                    <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>打开题目页</span>
                  </Link>
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    aria-label="关闭题面预览"
                    onClick={() => setShowProblemDrawer(false)}
                  >
                    <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                    <span>关闭</span>
                  </AppleButton>
                </div>
              </div>
              <div className="flex-1 overflow-y-auto p-4 lg:min-h-0">
                {loadingProblem ? (
                  <div className="py-10 text-center text-[13.5px] text-[var(--apple-ink-secondary)]">
                    正在加载题面...
                  </div>
                ) : problemDrawerError || !previewProblem ? (
                  <div
                    role="alert"
                    className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
                  >
                    {problemDrawerError ?? "题面暂不可用"}
                  </div>
                ) : (
                  <ProblemStatementPanel problem={previewProblem} />
                )}
              </div>
            </motion.aside>
          ) : null}
        </AnimatePresence>
      </div>

      <AnimatePresence>
        {modal.kind !== "none" ? (
          <motion.div
            key="workspace-modal-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-label="工作区操作"
            data-testid="workspace-modal"
            onClick={(event) => {
              if (event.target === event.currentTarget && !modalBusy) {
                setModal({ kind: "none" });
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
              {modal.kind === "create_folder" ? (
                <>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    新建文件夹
                  </h2>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      文件夹名称
                    </span>
                    <input
                      type="text"
                      data-testid="ws-modal-name-input"
                      autoFocus
                      value={modal.name}
                      placeholder="例如：图论专题"
                      onChange={(event) => setModal({ ...modal, name: event.target.value })}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          void handleModalSubmit();
                        }
                      }}
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </label>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      所在目录
                    </span>
                    <select
                      data-testid="ws-modal-parent-select"
                      value={modal.parentId === null ? "" : String(modal.parentId)}
                      onChange={(event) =>
                        setModal({
                          ...modal,
                          parentId: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                    >
                      <option value="">/（工作区根目录）</option>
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
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    新建文件
                  </h2>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      编程语言
                    </span>
                    <select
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
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                    >
                      {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                        <option key={langId} value={langId}>
                          {WORKSPACE_LANGUAGES[langId].label} ({WORKSPACE_LANGUAGES[langId].extension})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">文件名</span>
                    <input
                      type="text"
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
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </label>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      所在目录
                    </span>
                    <select
                      data-testid="ws-modal-parent-select"
                      value={modal.parentId === null ? "" : String(modal.parentId)}
                      onChange={(event) =>
                        setModal({
                          ...modal,
                          parentId: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                    >
                      <option value="">/（工作区根目录）</option>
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
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    {modal.node.node_type === "folder" ? "重命名文件夹" : "重命名文件"}
                  </h2>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">新名称</span>
                    <input
                      type="text"
                      data-testid="ws-modal-name-input"
                      autoFocus
                      value={modal.name}
                      onChange={(event) => setModal({ ...modal, name: event.target.value })}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          void handleModalSubmit();
                        }
                      }}
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </label>
                </>
              ) : null}

              {modal.kind === "move" ? (
                <>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    移动 {modal.node.name}
                  </h2>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      目标目录
                    </span>
                    <select
                      data-testid="ws-modal-parent-select"
                      value={modal.targetParentId === null ? "" : String(modal.targetParentId)}
                      onChange={(event) =>
                        setModal({
                          ...modal,
                          targetParentId: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                    >
                      <option value="">/（工作区根目录）</option>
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
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    恢复时存在同名冲突
                  </h2>
                  <p className="text-[13.5px] leading-relaxed text-[var(--apple-ink-secondary)]">
                    {modal.detail}
                  </p>
                  <label className="block space-y-1.5">
                    <span className="text-[13px] font-medium text-[var(--apple-ink)]">
                      恢复为新名称
                    </span>
                    <input
                      type="text"
                      data-testid="ws-modal-name-input"
                      autoFocus
                      value={modal.name}
                      onChange={(event) => setModal({ ...modal, name: event.target.value })}
                      className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 font-mono text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                    />
                  </label>
                  <label className="flex cursor-pointer items-center gap-2 text-[13px] text-[var(--apple-ink)]">
                    <input
                      type="checkbox"
                      checked={modal.restoreToRoot}
                      onChange={(event) =>
                        setModal({ ...modal, restoreToRoot: event.target.checked })
                      }
                      className="h-4 w-4 rounded accent-[var(--apple-blue)]"
                    />
                    <span>恢复至工作区根目录</span>
                  </label>
                </>
              ) : null}

              {modal.kind === "purge_confirm" ? (
                <>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    确认永久删除？
                  </h2>
                  <p className="text-[13.5px] leading-relaxed text-[var(--apple-ink-secondary)]">
                    此操作将永久删除{" "}
                    <strong className="text-[var(--apple-ink)]">{modal.node.name}</strong>{" "}
                    并释放对应文件及存储配额，历史提交记录不受影响。
                  </p>
                </>
              ) : null}

              {modalError ? (
                <div
                  role="alert"
                  data-testid="ws-modal-error"
                  className="rounded-xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
                >
                  {modalError}
                </div>
              ) : null}

              <div className="flex items-center justify-end gap-2 pt-1">
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={modalBusy}
                  onClick={() => setModal({ kind: "none" })}
                >
                  取消
                </AppleButton>
                <AppleButton
                  variant={modal.kind === "purge_confirm" ? "danger" : "primary"}
                  size="sm"
                  data-testid="ws-modal-confirm-btn"
                  disabled={modalBusy}
                  onClick={() => void handleModalSubmit()}
                >
                  {modalBusy
                    ? "处理中..."
                    : modal.kind === "purge_confirm"
                      ? "永久删除"
                      : "确认"}
                </AppleButton>
              </div>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>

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
