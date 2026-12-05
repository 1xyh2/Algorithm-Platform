"use client";

import Editor, { loader, type OnMount } from "@monaco-editor/react";
import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";

import { WORKSPACE_LANGUAGES, type WorkspaceLanguage } from "@/lib/workspace-domain";
import {
  DEFAULT_WORKSPACE_POLICY_HOOKS,
  createMonacoLiveShareBridge,
  createNoOpLiveShareAdapter,
  type LiveShareAdapter,
  type MonacoEditorLike,
  type WorkspacePolicyHooks,
} from "@/lib/workspace-seams";

let monacoLoaderConfigured = false;

function ensureOfflineMonacoLoader(): void {
  if (typeof window === "undefined" || monacoLoaderConfigured) {
    return;
  }
  loader.config({
    paths: {
      vs: "/monaco/vs",
    },
  });
  monacoLoaderConfigured = true;
}

export interface MonacoCodeEditorProps {
  value: string;
  language: WorkspaceLanguage;
  modelPath: string;
  readOnly?: boolean;
  onChange: (nextValue: string) => void;
  onSaveShortcut?: () => void;
  liveShareAdapter?: LiveShareAdapter;
  onLiveShareReady?: (bridge: LiveShareAdapter) => void;
  insertSnippetRef?: MutableRefObject<((snippet: string) => boolean) | null>;
  policyHooks?: WorkspacePolicyHooks;
}

export function MonacoCodeEditor({
  value,
  language,
  modelPath,
  readOnly = false,
  onChange,
  onSaveShortcut,
  liveShareAdapter,
  onLiveShareReady,
  insertSnippetRef,
  policyHooks = DEFAULT_WORKSPACE_POLICY_HOOKS,
}: MonacoCodeEditorProps) {
  ensureOfflineMonacoLoader();

  const [ready, setReady] = useState(false);
  const [remoteLock, setRemoteLock] = useState<{ banner: string; frozenValue: string } | null>(
    null,
  );

  const onSaveShortcutRef = useRef(onSaveShortcut);
  const onLiveShareReadyRef = useRef(onLiveShareReady);
  const latestValueRef = useRef(value);
  const editorRef = useRef<MonacoEditorLike | null>(null);
  const insertSnippetPropRef = useRef(insertSnippetRef);
  const editorInstanceRef = useRef<Parameters<OnMount>[0] | null>(null);
  const resolvedAdapter = useMemo(
    () => liveShareAdapter ?? createNoOpLiveShareAdapter(),
    [liveShareAdapter],
  );
  const adapterCleanupRef = useRef<Array<() => void>>([]);

  latestValueRef.current = value;

  useEffect(() => {
    onSaveShortcutRef.current = onSaveShortcut;
  }, [onSaveShortcut]);

  useEffect(() => {
    onLiveShareReadyRef.current = onLiveShareReady;
  }, [onLiveShareReady]);

  useEffect(() => {
    insertSnippetPropRef.current = insertSnippetRef;
    const editor = editorInstanceRef.current;
    if (insertSnippetRef && editor) {
      insertSnippetRef.current = (snippet: string): boolean => {
        if (effectiveReadOnlyRef.current) {
          return false;
        }
        const selection = editor.getSelection();
        const model = editor.getModel();
        if (!model) {
          return false;
        }
        const range = selection ?? model.getFullModelRange();
        editor.pushUndoStop();
        const applied = editor.executeEdits("template-insert", [
          { range, text: snippet, forceMoveMarkers: true },
        ]);
        editor.pushUndoStop();
        if (!applied) {
          return false;
        }
        editor.focus();
        return true;
      };
    }
    return () => {
      if (insertSnippetRef) {
        insertSnippetRef.current = null;
      }
    };
  }, [insertSnippetRef]);

  useEffect(() => {
    return () => {
      editorRef.current = null;
      for (const dispose of adapterCleanupRef.current) {
        dispose();
      }
      adapterCleanupRef.current = [];
    };
  }, []);

  const monacoLanguage = WORKSPACE_LANGUAGES[language].monacoLanguage;
  const effectiveReadOnly = readOnly || remoteLock !== null;
  const effectiveReadOnlyRef = useRef(effectiveReadOnly);
  effectiveReadOnlyRef.current = effectiveReadOnly;
  const editorPropValue = remoteLock !== null ? remoteLock.frozenValue : value;

  useEffect(() => {
    editorRef.current?.updateOptions({ readOnly: effectiveReadOnly });
  }, [effectiveReadOnly]);

  const handleMount: OnMount = (editor, monaco) => {
    editorRef.current = editor as unknown as MonacoEditorLike;
    monaco.editor.defineTheme("algo-dark", {
      base: "vs-dark",
      inherit: true,
      rules: [],
      colors: {
        "editor.background": "#0f172a",
        "editorGutter.background": "#0f172a",
        "editorLineNumber.foreground": "#475569",
        "editorLineNumber.activeForeground": "#94a3b8",
        "editor.lineHighlightBackground": "#1e293b80",
        "editor.selectionBackground": "#1d4ed855",
      },
    });
    monaco.editor.setTheme("algo-dark");

    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      onSaveShortcutRef.current?.();
    });

    editorInstanceRef.current = editor;
    if (insertSnippetPropRef.current) {
      insertSnippetPropRef.current.current = (snippet: string): boolean => {
        if (effectiveReadOnlyRef.current) {
          return false;
        }
        const selection = editor.getSelection();
        const model = editor.getModel();
        if (!model) {
          return false;
        }
        const range = selection ?? model.getFullModelRange();
        editor.pushUndoStop();
        const applied = editor.executeEdits("template-insert", [
          { range, text: snippet, forceMoveMarkers: true },
        ]);
        editor.pushUndoStop();
        if (!applied) {
          return false;
        }
        editor.focus();
        return true;
      };
    }

    for (const dispose of adapterCleanupRef.current) {
      dispose();
    }
    adapterCleanupRef.current = [];

    const bridge = createMonacoLiveShareBridge(editor as unknown as MonacoEditorLike, {
      baseReadOnly: readOnly,
      onRemoteLockChange: (locked, text) => {
        if (locked && text !== null) {
          setRemoteLock((prev) => ({
            banner: text,
            frozenValue: prev ? prev.frozenValue : latestValueRef.current,
          }));
        } else {
          setRemoteLock(null);
        }
      },
    });

    adapterCleanupRef.current.push(
      resolvedAdapter.onContentChange(() => {}),
      resolvedAdapter.onCursorChange(() => {}),
    );
    onLiveShareReadyRef.current?.(bridge);
    setReady(true);
  };

  return (
    <div
      className="ws-monaco-host"
      data-testid="monaco-code-editor"
      data-monaco-ready={ready ? "true" : "false"}
      data-monaco-language={monacoLanguage}
      data-tree-locked={policyHooks.isWorkspaceTreeLocked ? "true" : "false"}
    >
      {remoteLock !== null ? (
        <div
          className="ws-remote-lock-banner"
          role="status"
          data-testid="monaco-remote-lock-banner"
        >
          {remoteLock.banner}
        </div>
      ) : null}
      <Editor
        height="100%"
        path={modelPath}
        language={monacoLanguage}
        theme="algo-dark"
        value={editorPropValue}
        onChange={(nextValue) => onChange(nextValue ?? "")}
        onMount={handleMount}
        loading={
          <div className="ws-monaco-loading" data-testid="monaco-loading">
            Loading Monaco Editor...
          </div>
        }
        options={{
          readOnly: effectiveReadOnly,
          glyphMargin: true,
          fontSize: 14,
          lineHeight: 22,
          fontFamily:
            'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace',
          minimap: { enabled: false },
          scrollBeyondLastLine: false,
          automaticLayout: true,
          tabSize: 4,
          insertSpaces: language !== "go",
          smoothScrolling: true,
          cursorBlinking: "smooth",
          renderWhitespace: "selection",
          padding: { top: 12, bottom: 16 },
        }}
      />
    </div>
  );
}
