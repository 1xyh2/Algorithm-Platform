export interface RemoteAnnotation {
  id: string;
  startLineNumber: number;
  endLineNumber: number;
  message: string;
  authorName: string;
}

export interface RemoteEditRange {
  startLineNumber: number;
  startColumn: number;
  endLineNumber: number;
  endColumn: number;
}

export interface RemoteTextEdit {
  range: RemoteEditRange | unknown;
  text: string;
}

export interface LiveShareAdapter {
  onContentChange(cb: (content: string, version: number) => void): () => void;
  onCursorChange(cb: (line: number, column: number) => void): () => void;
  applyRemoteAnnotations(annotations: RemoteAnnotation[]): void;
  setRemoteEditLock(locked: boolean, bannerText?: string): void;
  applyRemoteEdits(edits: RemoteTextEdit[]): void;
}

export interface WorkspacePolicyHooks {
  isWorkspaceTreeLocked: boolean;
  isInActiveExam?: boolean;
  onInsertTemplate?: (code: string) => void;
}

export const DEFAULT_WORKSPACE_POLICY_HOOKS: Readonly<WorkspacePolicyHooks> = Object.freeze({
  isWorkspaceTreeLocked: false,
  isInActiveExam: false,
});

export interface WorkspaceExamTemplateStatus {
  in_active_exam: boolean;
  is_locked?: boolean;
}

export function isTemplateImportBlockedByExam(
  examStatus: WorkspaceExamTemplateStatus | null | undefined,
  policyHooks?: Pick<WorkspacePolicyHooks, "isInActiveExam">,
): boolean {
  return Boolean(examStatus?.in_active_exam) || Boolean(policyHooks?.isInActiveExam);
}

export interface ExamStatusStalenessGuard {
  beginRequest(): number;
  latchActiveExam(): number;
  shouldApply(requestSeq: number, nextInActiveExam: boolean): boolean;
  isActiveExam(): boolean;
}

export function createExamStatusStalenessGuard(initialInActiveExam = false): ExamStatusStalenessGuard {
  let latestSeq = 0;
  let activeExam = initialInActiveExam;
  return {
    beginRequest() {
      latestSeq += 1;
      return latestSeq;
    },
    latchActiveExam() {
      latestSeq += 1;
      activeExam = true;
      return latestSeq;
    },
    shouldApply(requestSeq: number, nextInActiveExam: boolean) {
      if (requestSeq < latestSeq) {
        return false;
      }
      latestSeq = requestSeq;
      activeExam = nextInActiveExam;
      return true;
    },
    isActiveExam() {
      return activeExam;
    },
  };
}

export function resolveWorkspaceTemplatePolicyHooks(
  policyHooks: WorkspacePolicyHooks,
  state: {
    isTreeLocked: boolean;
    inActiveExam: boolean;
    examStatusResolved?: boolean;
    openTemplatePicker: () => void;
  },
): WorkspacePolicyHooks {
  const effectiveInActiveExam = Boolean(state.inActiveExam) || Boolean(policyHooks.isInActiveExam);
  const templateBlocked =
    state.isTreeLocked || effectiveInActiveExam || state.examStatusResolved === false;
  return {
    ...policyHooks,
    isWorkspaceTreeLocked: state.isTreeLocked,
    isInActiveExam: effectiveInActiveExam,
    onInsertTemplate: templateBlocked
      ? undefined
      : (policyHooks.onInsertTemplate ?? state.openTemplatePicker),
  };
}

export function shouldShowTemplateInsertButton(policyHooks: WorkspacePolicyHooks): boolean {
  return (
    !policyHooks.isWorkspaceTreeLocked &&
    !policyHooks.isInActiveExam &&
    typeof policyHooks.onInsertTemplate === "function"
  );
}

export function canAutoOpenInitialWorkspaceTemplate(params: {
  loadingTree: boolean;
  examStatusResolved: boolean;
  inActiveExam: boolean;
  isTreeLocked: boolean;
  initialTemplateId: number | null;
  handledTemplateId: number | null;
}): boolean {
  if (
    params.loadingTree ||
    !params.examStatusResolved ||
    params.inActiveExam ||
    params.isTreeLocked ||
    !params.initialTemplateId ||
    params.handledTemplateId === params.initialTemplateId
  ) {
    return false;
  }
  return true;
}

export function reconcileTemplateImportState<TModal, TPayload>(
  state: { modal: TModal | null; preloadedTemplate: TPayload | null },
  inActiveExam: boolean,
): { modal: TModal | null; preloadedTemplate: TPayload | null } {
  if (inActiveExam) {
    return { modal: null, preloadedTemplate: null };
  }
  return state;
}

export function createNoOpLiveShareAdapter(): LiveShareAdapter {
  return {
    onContentChange: () => () => {},
    onCursorChange: () => () => {},
    applyRemoteAnnotations: () => {},
    setRemoteEditLock: () => {},
    applyRemoteEdits: () => {},
  };
}

export interface MonacoDecorationsCollectionLike {
  set(newDecorations: ReadonlyArray<Record<string, unknown>>): string[];
  clear(): void;
}

export interface MonacoEditorLike {
  getModel(): {
    getValue(): string;
    getAlternativeVersionId(): number;
  } | null;
  onDidChangeModelContent(listener: () => void): { dispose(): void };
  onDidChangeCursorPosition(listener: (event: { position: { lineNumber: number; column: number } }) => void): {
    dispose(): void;
  };
  createDecorationsCollection(
    decorations?: ReadonlyArray<Record<string, unknown>>,
  ): MonacoDecorationsCollectionLike;
  updateOptions(options: { readOnly?: boolean }): void;
  pushUndoStop(): boolean;
  executeEdits(
    source: string | null | undefined,
    edits: ReadonlyArray<{ range: unknown; text: string | null; forceMoveMarkers?: boolean }>,
  ): boolean;
}

export interface MonacoBridgeOptions {
  baseReadOnly?: boolean;
  onRemoteLockChange?: (locked: boolean, bannerText: string | null) => void;
}

export function createMonacoLiveShareBridge(
  editor: MonacoEditorLike,
  options: MonacoBridgeOptions = {},
): LiveShareAdapter {
  let decorationsCollection: MonacoDecorationsCollectionLike | null = null;
  const baseReadOnly = Boolean(options.baseReadOnly);

  return {
    onContentChange(cb) {
      const disposable = editor.onDidChangeModelContent(() => {
        const model = editor.getModel();
        if (!model) {
          return;
        }
        cb(model.getValue(), model.getAlternativeVersionId());
      });
      return () => disposable.dispose();
    },

    onCursorChange(cb) {
      const disposable = editor.onDidChangeCursorPosition((event) => {
        cb(event.position.lineNumber, event.position.column);
      });
      return () => disposable.dispose();
    },

    applyRemoteAnnotations(annotations) {
      if (!decorationsCollection) {
        decorationsCollection = editor.createDecorationsCollection();
      }
      if (annotations.length === 0) {
        decorationsCollection.clear();
        return;
      }
      decorationsCollection.set(
        annotations.map((ann) => ({
          range: {
            startLineNumber: ann.startLineNumber,
            startColumn: 1,
            endLineNumber: ann.endLineNumber,
            endColumn: 1,
          },
          options: {
            isWholeLine: true,
            className: "ws-remote-annotation-line",
            glyphMarginClassName: "ws-remote-annotation-glyph",
            hoverMessage: {
              value: `**${ann.authorName}**: ${ann.message}`,
            },
          },
        })),
      );
    },

    setRemoteEditLock(locked, bannerText) {
      editor.updateOptions({ readOnly: baseReadOnly || locked });
      options.onRemoteLockChange?.(locked, locked ? (bannerText ?? "Remote edit lock active") : null);
    },

    applyRemoteEdits(edits) {
      if (edits.length === 0) {
        return;
      }
      editor.pushUndoStop();
      editor.executeEdits(
        "live-share-remote",
        edits.map((edit) => ({
          range: edit.range,
          text: edit.text,
          forceMoveMarkers: true,
        })),
      );
      editor.pushUndoStop();
    },
  };
}
