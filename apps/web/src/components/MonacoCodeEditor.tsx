"use client";

import Editor, { loader, type OnMount } from "@monaco-editor/react";
import { Lock } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";

import { useTheme } from "@/components/ui/ThemeProvider";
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

  const { resolvedTheme } = useTheme();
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
  const monacoRef = useRef<Parameters<OnMount>[1] | null>(null);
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
      monacoRef.current = null;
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
  const activeMonacoTheme = ready
    ? resolvedTheme === "dark"
      ? "apple-dark"
      : "apple-light"
    : resolvedTheme === "dark"
      ? "vs-dark"
      : "vs";

  useEffect(() => {
    editorRef.current?.updateOptions({ readOnly: effectiveReadOnly });
  }, [effectiveReadOnly]);

  useEffect(() => {
    if (ready && monacoRef.current) {
      monacoRef.current.editor.setTheme(resolvedTheme === "dark" ? "apple-dark" : "apple-light");
    }
  }, [ready, resolvedTheme]);

  const handleMount: OnMount = (editor, monaco) => {
    editorRef.current = editor as unknown as MonacoEditorLike;
    monacoRef.current = monaco;

    monaco.editor.defineTheme("apple-light", {
      base: "vs",
      inherit: true,
      rules: [],
      colors: {
        "editor.background": "#ffffff",
        "editorGutter.background": "#ffffff",
        "editorLineNumber.foreground": "#86868b",
        "editorLineNumber.activeForeground": "#1d1d1f",
        "editor.lineHighlightBackground": "#f5f5f7",
        "editor.selectionBackground": "#0071e326",
      },
    });

    monaco.editor.defineTheme("apple-dark", {
      base: "vs-dark",
      inherit: true,
      rules: [],
      colors: {
        "editor.background": "#1c1c1e",
        "editorGutter.background": "#1c1c1e",
        "editorLineNumber.foreground": "#6e6e73",
        "editorLineNumber.activeForeground": "#f5f5f7",
        "editor.lineHighlightBackground": "#2c2c2e99",
        "editor.selectionBackground": "#0a84ff3d",
      },
    });

    monaco.editor.setTheme(resolvedTheme === "dark" ? "apple-dark" : "apple-light");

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
      data-testid="monaco-code-editor"
      data-monaco-ready={ready ? "true" : "false"}
      data-monaco-language={monacoLanguage}
      data-tree-locked={policyHooks.isWorkspaceTreeLocked ? "true" : "false"}
      className="relative flex min-h-[340px] min-w-0 flex-1 flex-col bg-[var(--apple-surface)] lg:min-h-[180px]"
    >
      {remoteLock !== null ? (
        <div
          role="status"
          data-testid="monaco-remote-lock-banner"
          className="flex items-center gap-2 border-b border-[var(--apple-purple)]/25 bg-[var(--apple-purple-soft)] px-3.5 py-2 text-[12.5px] font-medium text-[var(--apple-purple)]"
        >
          <Lock className="h-3.5 w-3.5 shrink-0" strokeWidth={1.8} />
          <span>{remoteLock.banner}</span>
        </div>
      ) : null}
      <div className="relative min-h-[340px] min-w-0 flex-1 overflow-hidden lg:min-h-0">
        <Editor
          height="100%"
          path={modelPath}
          language={monacoLanguage}
          theme={activeMonacoTheme}
          value={editorPropValue}
          onChange={(nextValue) => onChange(nextValue ?? "")}
          onMount={handleMount}
          loading={
            <div
              data-testid="monaco-loading"
              className="flex h-full min-h-[240px] items-center justify-center bg-[var(--apple-surface)] text-[13px] text-[var(--apple-ink-secondary)]"
            >
              正在加载代码编辑器...
            </div>
          }
          options={{
            readOnly: effectiveReadOnly,
            glyphMargin: true,
            fontSize: 14,
            lineHeight: 22,
            fontFamily:
              'ui-monospace, "SF Mono", SFMono-Regular, Menlo, Monaco, Consolas, monospace',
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
    </div>
  );
}
