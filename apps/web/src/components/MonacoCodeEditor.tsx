"use client";

import Editor, { loader, type OnMount } from "@monaco-editor/react";
import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";

import { isFeatureEnabled } from "@/lib/feature-flags";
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
  insertSnippetRef?: MutableRefObject<((snippet: string) => void) | null>;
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
  const [remoteLockBanner, setRemoteLockBanner] = useState<string | null>(null);

  const onSaveShortcutRef = useRef(onSaveShortcut);
  const onLiveShareReadyRef = useRef(onLiveShareReady);
  const insertSnippetPropRef = useRef(insertSnippetRef);
  const editorInstanceRef = useRef<Parameters<OnMount>[0] | null>(null);
  const resolvedAdapter = useMemo(
    () => liveShareAdapter ?? createNoOpLiveShareAdapter(),
    [liveShareAdapter],
  );
  const adapterCleanupRef = useRef<Array<() => void>>([]);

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
      insertSnippetRef.current = (snippet: string) => {
        const selection = editor.getSelection();
        const model = editor.getModel();
        if (!model) {
          return;
        }
        const range = selection ?? model.getFullModelRange();
        editor.pushUndoStop();
        editor.executeEdits("template-insert", [
          { range, text: snippet, forceMoveMarkers: true },
        ]);
        editor.pushUndoStop();
        editor.focus();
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
      for (const dispose of adapterCleanupRef.current) {
        dispose();
      }
      adapterCleanupRef.current = [];
    };
  }, []);

  const monacoLanguage = WORKSPACE_LANGUAGES[language].monacoLanguage;
  const effectiveReadOnly = readOnly || remoteLockBanner !== null;
  const showLiveSessionChrome = isFeatureEnabled("teachingBoardLive") && remoteLockBanner !== null;

  const handleMount: OnMount = (editor, monaco) => {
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
      insertSnippetPropRef.current.current = (snippet: string) => {
        const selection = editor.getSelection();
        const model = editor.getModel();
        if (!model) {
          return;
        }
        const range = selection ?? model.getFullModelRange();
        editor.pushUndoStop();
        editor.executeEdits("template-insert", [
          { range, text: snippet, forceMoveMarkers: true },
        ]);
        editor.pushUndoStop();
        editor.focus();
      };
    }

    for (const dispose of adapterCleanupRef.current) {
      dispose();
    }
    adapterCleanupRef.current = [];

    const bridge = createMonacoLiveShareBridge(editor as unknown as MonacoEditorLike, {
      baseReadOnly: readOnly,
      onRemoteLockChange: (_locked, text) => {
        setRemoteLockBanner(text);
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
      {showLiveSessionChrome ? (
        <div className="ws-remote-lock-banner" role="status">
          {remoteLockBanner}
        </div>
      ) : null}
      <Editor
        height="100%"
        path={modelPath}
        language={monacoLanguage}
        theme="algo-dark"
        value={value}
        onChange={(nextValue) => onChange(nextValue ?? "")}
        onMount={handleMount}
        loading={
          <div className="ws-monaco-loading" data-testid="monaco-loading">
            Loading Monaco Editor...
          </div>
        }
        options={{
          readOnly: effectiveReadOnly,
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
