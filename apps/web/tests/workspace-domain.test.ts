import assert from "node:assert/strict";
import test from "node:test";

import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_MAX_FILE_BYTES,
  buildProblemSolutionFilename,
  defaultLanguageForFilename,
  isLanguageFamilySwitch,
  replaceFileExtension,
  utf8ByteLength,
  validateWorkspaceNodeName,
} from "../src/lib/workspace-domain.ts";
import {
  DEFAULT_WORKSPACE_POLICY_HOOKS,
  computeFullTextRange,
  createMonacoLiveShareBridge,
  createNoOpLiveShareAdapter,
  normalizeAnnotationColor,
  type MonacoEditorLike,
} from "../src/lib/workspace-seams.ts";

test("extension-to-language mapping and language family switching", () => {
  assert.equal(defaultLanguageForFilename("main.cpp"), "cpp20");
  assert.equal(defaultLanguageForFilename("solve.py"), "python3");
  assert.equal(defaultLanguageForFilename("Solution.java"), "java21");
  assert.equal(defaultLanguageForFilename("main.go"), "go");
  assert.equal(defaultLanguageForFilename("readme.md"), null);

  assert.equal(isLanguageFamilySwitch("cpp20", "cpp17"), false);
  assert.equal(isLanguageFamilySwitch("cpp20", "python3"), true);
  assert.equal(isLanguageFamilySwitch("java21", "go"), true);

  assert.equal(replaceFileExtension("P1001_solution.cpp", "python3"), "P1001_solution.py");
  assert.equal(replaceFileExtension("main.py", "java21"), "main.java");
  assert.equal(buildProblemSolutionFilename("P1001", "cpp20"), "P1001_solution.cpp");
  assert.equal(buildProblemSolutionFilename("P1001", "java21"), "P1001_solution.java");
  assert.equal(WORKSPACE_LANGUAGES.java21.filenameHint, "Compiled as Main.java");
  assert.match(WORKSPACE_LANGUAGES.java21.starterCode, /public class Main/);
});

test("workspace node name and UTF-8 byte validators", () => {
  assert.equal(validateWorkspaceNodeName("P1001_solution.cpp", "file"), null);
  assert.equal(validateWorkspaceNodeName("Graph Templates", "folder"), null);

  assert.ok(validateWorkspaceNodeName("", "file"));
  assert.ok(validateWorkspaceNodeName("bad/name.cpp", "file"));
  assert.ok(validateWorkspaceNodeName("bad\\name.cpp", "file"));
  assert.ok(validateWorkspaceNodeName("bad..name.cpp", "file"));
  assert.ok(validateWorkspaceNodeName("bad\u0007.cpp", "file"));
  assert.ok(validateWorkspaceNodeName("notes.txt", "file"));
  assert.ok(validateWorkspaceNodeName(".cpp", "file"));
  assert.ok(validateWorkspaceNodeName("..", "folder"));

  assert.equal(utf8ByteLength("你好"), 6);
  assert.equal(WORKSPACE_MAX_FILE_BYTES, 131072);
});

test("no-op LiveShareAdapter and default WorkspacePolicyHooks honor Phase 1A seams", () => {
  assert.equal(DEFAULT_WORKSPACE_POLICY_HOOKS.isWorkspaceTreeLocked, false);
  assert.equal(DEFAULT_WORKSPACE_POLICY_HOOKS.onInsertTemplate, undefined);

  const noop = createNoOpLiveShareAdapter();
  const disposeContent = noop.onContentChange(() => {});
  const disposeCursor = noop.onCursorChange(() => {});
  assert.doesNotThrow(() => {
    noop.applyRemoteAnnotations([
      { id: "a1", startLineNumber: 1, endLineNumber: 2, message: "check loop", authorName: "Lin" },
    ]);
    noop.setRemoteEditLock(true, "Teacher editing");
    noop.applyRemoteEdits([{ range: { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 1 }, text: "// hi\n" }]);
    disposeContent();
    disposeCursor();
  });
});

test("createMonacoLiveShareBridge wires decorations, remote lock, events, and undo-safe edits", () => {
  const listeners: {
    content: (() => void) | null;
    cursor: ((e: { position: { lineNumber: number; column: number } }) => void) | null;
  } = { content: null, cursor: null };
  const decorationSets: Array<ReadonlyArray<Record<string, unknown>>> = [];
  let decorationCleared = 0;
  let readOnlyState = false;
  const calls: string[] = [];

  const fakeEditor: MonacoEditorLike = {
    getModel: () => ({
      getValue: () => "int main() {}",
      getAlternativeVersionId: () => 7,
    }),
    onDidChangeModelContent: (listener) => {
      listeners.content = listener;
      return { dispose: () => { listeners.content = null; } };
    },
    onDidChangeCursorPosition: (listener) => {
      listeners.cursor = listener;
      return { dispose: () => { listeners.cursor = null; } };
    },
    createDecorationsCollection: () => ({
      set: (decorations) => {
        decorationSets.push(decorations);
        return decorations.map((_, i) => `dec-${i}`);
      },
      clear: () => {
        decorationCleared += 1;
      },
    }),
    updateOptions: (opts) => {
      if (typeof opts.readOnly === "boolean") {
        readOnlyState = opts.readOnly;
      }
    },
    pushUndoStop: () => {
      calls.push("pushUndoStop");
      return true;
    },
    executeEdits: (source, edits) => {
      calls.push(`executeEdits:${source}:${edits.length}`);
      return true;
    },
  };

  let lockBanner: string | null = null;
  const bridge = createMonacoLiveShareBridge(fakeEditor, {
    baseReadOnly: false,
    onRemoteLockChange: (_locked, text) => {
      lockBanner = text;
    },
  });

  const observedContent: Array<[string, number]> = [];
  const offContent = bridge.onContentChange((val, ver) => observedContent.push([val, ver]));
  listeners.content?.();
  assert.deepEqual(observedContent, [["int main() {}", 7]]);
  offContent();

  const observedCursors: Array<[number, number]> = [];
  const offCursor = bridge.onCursorChange((line, col) => observedCursors.push([line, col]));
  listeners.cursor?.({ position: { lineNumber: 3, column: 9 } });
  assert.deepEqual(observedCursors, [[3, 9]]);
  offCursor();

  bridge.applyRemoteAnnotations([
    { id: "r1", startLineNumber: 2, endLineNumber: 4, message: "Use long long", authorName: "Coach" },
  ]);
  assert.equal(decorationSets.length, 1);
  assert.equal(decorationSets[0].length, 1);
  bridge.applyRemoteAnnotations([]);
  assert.equal(decorationCleared, 1);

  bridge.setRemoteEditLock(true, "Teacher has floor control");
  assert.equal(readOnlyState, true);
  assert.equal(lockBanner, "Teacher has floor control");
  bridge.setRemoteEditLock(false);
  assert.equal(readOnlyState, false);
  assert.equal(lockBanner, null);

  bridge.applyRemoteEdits([
    {
      range: { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 1 },
      text: "// remote\n",
    },
  ]);
  assert.deepEqual(calls, ["pushUndoStop", "executeEdits:live-share-remote:1", "pushUndoStop"]);
});

test("createMonacoLiveShareBridge renders multi-color annotations, cursor markers, and undo-safe full-document edits", () => {
  const decorationSets: Array<ReadonlyArray<Record<string, unknown>>> = [];
  const executedEdits: Array<{ source: string | null | undefined; range: unknown; text: string | null }> = [];
  let modelText = "int a = 1;\nint b = 2;";

  const fakeEditor: MonacoEditorLike = {
    getModel: () => ({
      getValue: () => modelText,
      getAlternativeVersionId: () => 2,
    }),
    onDidChangeModelContent: () => ({ dispose: () => {} }),
    onDidChangeCursorPosition: () => ({ dispose: () => {} }),
    createDecorationsCollection: () => ({
      set: (decorations) => {
        decorationSets.push(decorations);
        return decorations.map((_, i) => `dec-${i}`);
      },
      clear: () => {},
    }),
    updateOptions: () => {},
    pushUndoStop: () => true,
    executeEdits: (source, edits) => {
      for (const edit of edits) {
        executedEdits.push({ source, range: edit.range, text: edit.text });
        if (typeof edit.text === "string") {
          modelText = edit.text;
        }
      }
      return true;
    },
  };

  assert.equal(normalizeAnnotationColor("RED"), "red");
  assert.equal(normalizeAnnotationColor("unknown"), "amber");
  assert.deepEqual(computeFullTextRange("a\nbc"), {
    startLineNumber: 1,
    startColumn: 1,
    endLineNumber: 2,
    endColumn: 3,
  });

  const bridge = createMonacoLiveShareBridge(fakeEditor);
  bridge.applyRemoteAnnotations([
    {
      id: "ann-1",
      startLineNumber: 2,
      endLineNumber: 3,
      message: "Check overflow",
      color: "red",
      cursorLine: 2,
      cursorColumn: 5,
    },
  ]);

  assert.equal(decorationSets.length, 1);
  assert.equal(decorationSets[0].length, 2);
  const lineDec = decorationSets[0][0] as { options: { className: string; glyphMarginClassName: string; hoverMessage: { value: string } } };
  assert.match(lineDec.options.className, /ws-remote-annotation-line-red/);
  assert.match(lineDec.options.glyphMarginClassName, /ws-remote-annotation-glyph-red/);
  assert.match(lineDec.options.hoverMessage.value, /Teacher/);

  const cursorDec = decorationSets[0][1] as { range: { startLineNumber: number; startColumn: number }; options: { className: string } };
  assert.equal(cursorDec.range.startLineNumber, 2);
  assert.equal(cursorDec.range.startColumn, 5);
  assert.match(cursorDec.options.className, /ws-remote-cursor-marker-red/);

  assert.equal(bridge.applyFullDocumentRemoteEdit?.(modelText), false);
  assert.equal(executedEdits.length, 0);

  assert.equal(bridge.applyFullDocumentRemoteEdit?.("long long a = 1;\nlong long b = 2;"), true);
  assert.equal(executedEdits.length, 1);
  assert.equal(executedEdits[0].source, "live-share-remote");
  assert.deepEqual(executedEdits[0].range, {
    startLineNumber: 1,
    startColumn: 1,
    endLineNumber: 2,
    endColumn: 11,
  });
  assert.equal(bridge.getValue?.(), "long long a = 1;\nlong long b = 2;");
});

test("createMonacoLiveShareBridge applies undo-safe remote edits while remote readOnly lock is active", () => {
  let readOnly = false;
  let modelText = "int x = 1;";
  let undoStops = 0;

  const strictReadOnlyEditor: MonacoEditorLike = {
    getModel: () => ({
      getValue: () => modelText,
      getAlternativeVersionId: () => 3,
    }),
    onDidChangeModelContent: () => ({ dispose: () => {} }),
    onDidChangeCursorPosition: () => ({ dispose: () => {} }),
    createDecorationsCollection: () => ({ set: () => [], clear: () => {} }),
    updateOptions: (opts) => {
      if (typeof opts.readOnly === "boolean") {
        readOnly = opts.readOnly;
      }
    },
    pushUndoStop: () => {
      if (readOnly) {
        return false;
      }
      undoStops += 1;
      return true;
    },
    executeEdits: (_source, edits) => {
      if (readOnly) {
        return false;
      }
      for (const edit of edits) {
        if (typeof edit.text === "string") {
          modelText = edit.text;
        }
      }
      return true;
    },
  };

  const bridge = createMonacoLiveShareBridge(strictReadOnlyEditor);
  bridge.setRemoteEditLock(true, "Teacher editing");
  assert.equal(readOnly, true);

  const ok = bridge.applyFullDocumentRemoteEdit?.("long long x = 1;");
  assert.equal(ok, true);
  assert.equal(modelText, "long long x = 1;");
  assert.equal(undoStops, 2);
  assert.equal(readOnly, true, "lock must be restored immediately after remote edit");

  bridge.setRemoteEditLock(false);
  assert.equal(readOnly, false);
});
