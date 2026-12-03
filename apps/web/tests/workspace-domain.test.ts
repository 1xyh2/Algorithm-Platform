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
  createMonacoLiveShareBridge,
  createNoOpLiveShareAdapter,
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
