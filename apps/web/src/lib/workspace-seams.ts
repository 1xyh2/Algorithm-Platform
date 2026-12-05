export const ANNOTATION_COLORS = [
  "amber",
  "red",
  "blue",
  "green",
  "purple",
  "rose",
  "sky",
  "emerald",
] as const;

export type AnnotationColor = (typeof ANNOTATION_COLORS)[number];

const ANNOTATION_COLOR_SET = new Set<string>(ANNOTATION_COLORS);

export function normalizeAnnotationColor(value?: string | null): AnnotationColor {
  const normalized = typeof value === "string" ? value.trim().toLowerCase() : "";
  return ANNOTATION_COLOR_SET.has(normalized) ? (normalized as AnnotationColor) : "amber";
}

export interface RemoteAnnotation {
  id: string;
  startLineNumber: number;
  endLineNumber: number;
  message: string;
  authorName?: string;
  color?: AnnotationColor | string;
  cursorLine?: number;
  cursorColumn?: number;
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
  getValue?: () => string;
  applyFullDocumentRemoteEdit?: (nextText: string) => boolean;
  focus?: () => void;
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

export function computeFullTextRange(text: string): RemoteEditRange {
  const lines = text.split(/\r?\n/);
  const endLineNumber = Math.max(1, lines.length);
  const lastLine = lines[endLineNumber - 1] ?? "";
  return {
    startLineNumber: 1,
    startColumn: 1,
    endLineNumber,
    endColumn: lastLine.length + 1,
  };
}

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
    getValue: () => "",
    applyFullDocumentRemoteEdit: () => false,
    focus: () => {},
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
    getFullModelRange?: () => RemoteEditRange;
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
  focus?: () => void;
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
  let remoteLocked = false;

  const withRemoteWriteUnlocked = <T,>(fn: () => T): T => {
    const needsTemporaryUnlock = remoteLocked && !baseReadOnly;
    if (needsTemporaryUnlock) {
      editor.updateOptions({ readOnly: false });
    }
    try {
      return fn();
    } finally {
      if (needsTemporaryUnlock) {
        editor.updateOptions({ readOnly: true });
      }
    }
  };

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
      const nextDecorations: Array<Record<string, unknown>> = [];
      for (const ann of annotations) {
        const color = ann.color ? normalizeAnnotationColor(ann.color) : null;
        const author = ann.authorName?.trim() || "Teacher";
        const startLine = Math.max(1, ann.startLineNumber);
        const endLine = Math.max(startLine, ann.endLineNumber);
        nextDecorations.push({
          range: {
            startLineNumber: startLine,
            startColumn: 1,
            endLineNumber: endLine,
            endColumn: 1,
          },
          options: {
            isWholeLine: true,
            className: color
              ? `ws-remote-annotation-line ws-remote-annotation-line-${color}`
              : "ws-remote-annotation-line",
            glyphMarginClassName: color
              ? `ws-remote-annotation-glyph ws-remote-annotation-glyph-${color}`
              : "ws-remote-annotation-glyph",
            hoverMessage: {
              value: `**${author}**: ${ann.message}`,
            },
            glyphMarginHoverMessage: {
              value: `**${author}**: ${ann.message}`,
            },
          },
        });
        if (
          typeof ann.cursorLine === "number" &&
          Number.isInteger(ann.cursorLine) &&
          ann.cursorLine >= 1
        ) {
          const cursorColumn =
            typeof ann.cursorColumn === "number" &&
            Number.isInteger(ann.cursorColumn) &&
            ann.cursorColumn >= 1
              ? ann.cursorColumn
              : 1;
          nextDecorations.push({
            range: {
              startLineNumber: ann.cursorLine,
              startColumn: cursorColumn,
              endLineNumber: ann.cursorLine,
              endColumn: cursorColumn + 1,
            },
            options: {
              className: color
                ? `ws-remote-cursor-marker ws-remote-cursor-marker-${color}`
                : "ws-remote-cursor-marker",
              hoverMessage: {
                value: `${author} cursor`,
              },
            },
          });
        }
      }
      decorationsCollection.set(nextDecorations);
    },

    setRemoteEditLock(locked, bannerText) {
      remoteLocked = locked;
      editor.updateOptions({ readOnly: baseReadOnly || locked });
      options.onRemoteLockChange?.(locked, locked ? (bannerText ?? "Remote edit lock active") : null);
    },

    applyRemoteEdits(edits) {
      if (edits.length === 0) {
        return;
      }
      withRemoteWriteUnlocked(() => {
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
      });
    },

    getValue() {
      return editor.getModel()?.getValue() ?? "";
    },

    applyFullDocumentRemoteEdit(nextText) {
      const model = editor.getModel();
      if (!model) {
        return false;
      }
      const currentText = model.getValue();
      if (currentText === nextText) {
        return false;
      }
      const range = model.getFullModelRange?.() ?? computeFullTextRange(currentText);
      return withRemoteWriteUnlocked(() => {
        editor.pushUndoStop();
        const applied = editor.executeEdits("live-share-remote", [
          {
            range,
            text: nextText,
            forceMoveMarkers: true,
          },
        ]);
        editor.pushUndoStop();
        return applied;
      });
    },

    focus() {
      editor.focus?.();
    },
  };
}
