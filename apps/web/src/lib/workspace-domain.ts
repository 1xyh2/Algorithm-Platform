export type WorkspaceNodeType = "folder" | "file";
export type WorkspaceLanguage = "cpp17" | "cpp20" | "python3" | "java21" | "go";
export type LanguageFamily = "cpp" | "python" | "java" | "go";

export const WORKSPACE_MAX_FOLDER_DEPTH = 5;
export const WORKSPACE_MAX_FILES = 300;
export const WORKSPACE_MAX_FILE_BYTES = 128 * 1024;
export const WORKSPACE_MAX_TOTAL_BYTES = 10 * 1024 * 1024;
export const WORKSPACE_MAX_NAME_LENGTH = 128;
export const WORKSPACE_AUTOSAVE_DEBOUNCE_MS = 1500;

export interface WorkspaceLanguageSpec {
  id: WorkspaceLanguage;
  family: LanguageFamily;
  extension: ".cpp" | ".py" | ".java" | ".go";
  monacoLanguage: "cpp" | "python" | "java" | "go";
  label: string;
  shortLabel: string;
  filenameHint?: string;
  starterCode: string;
}

export const WORKSPACE_LANGUAGES: Readonly<Record<WorkspaceLanguage, WorkspaceLanguageSpec>> =
  Object.freeze({
    cpp20: {
      id: "cpp20",
      family: "cpp",
      extension: ".cpp",
      monacoLanguage: "cpp",
      label: "C++20",
      shortLabel: "C++20",
      starterCode: [
        "#include <iostream>",
        "",
        "int main() {",
        "    std::ios::sync_with_stdio(false);",
        "    std::cin.tie(nullptr);",
        "",
        "    return 0;",
        "}",
        "",
      ].join("\n"),
    },
    cpp17: {
      id: "cpp17",
      family: "cpp",
      extension: ".cpp",
      monacoLanguage: "cpp",
      label: "C++17",
      shortLabel: "C++17",
      starterCode: [
        "#include <iostream>",
        "",
        "int main() {",
        "    std::ios::sync_with_stdio(false);",
        "    std::cin.tie(nullptr);",
        "",
        "    return 0;",
        "}",
        "",
      ].join("\n"),
    },
    python3: {
      id: "python3",
      family: "python",
      extension: ".py",
      monacoLanguage: "python",
      label: "Python 3",
      shortLabel: "Py3",
      starterCode: [
        "import sys",
        "",
        "",
        "def main() -> None:",
        "    data = sys.stdin.read().split()",
        "    _ = data",
        "",
        "",
        'if __name__ == "__main__":',
        "    main()",
        "",
      ].join("\n"),
    },
    java21: {
      id: "java21",
      family: "java",
      extension: ".java",
      monacoLanguage: "java",
      label: "Java 21",
      shortLabel: "Java 21",
      filenameHint: "Compiled as Main.java",
      starterCode: [
        "import java.io.BufferedReader;",
        "import java.io.InputStreamReader;",
        "",
        "public class Main {",
        "    public static void main(String[] args) throws Exception {",
        "        BufferedReader br = new BufferedReader(new InputStreamReader(System.in));",
        "        String line = br.readLine();",
        "    }",
        "}",
        "",
      ].join("\n"),
    },
    go: {
      id: "go",
      family: "go",
      extension: ".go",
      monacoLanguage: "go",
      label: "Go",
      shortLabel: "Go",
      starterCode: [
        "package main",
        "",
        "import (",
        '\t"bufio"',
        '\t"os"',
        ")",
        "",
        "func main() {",
        "\tin := bufio.NewReader(os.Stdin)",
        "\t_ = in",
        "}",
        "",
      ].join("\n"),
    },
  });

export const WORKSPACE_LANGUAGE_ORDER: readonly WorkspaceLanguage[] = Object.freeze([
  "cpp20",
  "cpp17",
  "python3",
  "java21",
  "go",
]);

const EXTENSION_TO_DEFAULT_LANG: Readonly<Record<string, WorkspaceLanguage>> = Object.freeze({
  ".cpp": "cpp20",
  ".py": "python3",
  ".java": "java21",
  ".go": "go",
});

export interface WorkspaceNodeSummary {
  id: number;
  parent_id: number | null;
  node_type: WorkspaceNodeType;
  name: string;
  path: string;
  language: WorkspaceLanguage | null;
  problem_id: number | null;
  problem_code: string | null;
  problem_title: string | null;
  version: number;
  size_bytes: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceQuotaSummary {
  file_count: number;
  active_file_count: number;
  trash_file_count: number;
  max_files: number;
  total_size_bytes: number;
  max_total_bytes: number;
  max_file_bytes: number;
  max_depth: number;
}

export interface WorkspaceTreePayload {
  nodes: WorkspaceNodeSummary[];
  trash: WorkspaceNodeSummary[];
  quota: WorkspaceQuotaSummary;
}

export interface WorkspaceFileDetail {
  node: WorkspaceNodeSummary;
  content: string;
  version: number;
  size_bytes: number;
  sha256: string;
  updated_at: string;
}

export type WorkspaceSaveState =
  | { kind: "saved"; savedAt: string | null }
  | { kind: "unsaved" }
  | { kind: "saving" }
  | { kind: "error"; message: string }
  | { kind: "conflict"; serverState: WorkspaceFileDetail };

export function isWorkspaceLanguage(value: string | null | undefined): value is WorkspaceLanguage {
  return value !== null && value !== undefined && Object.prototype.hasOwnProperty.call(WORKSPACE_LANGUAGES, value);
}

export function normalizeWorkspaceLanguage(value: string | null | undefined): WorkspaceLanguage {
  return isWorkspaceLanguage(value) ? value : "cpp20";
}

export function splitFilename(name: string): { stem: string; extension: string } {
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) {
    return { stem: name, extension: "" };
  }
  return { stem: name.slice(0, dot), extension: name.slice(dot) };
}

export function extensionForLanguage(language: WorkspaceLanguage): ".cpp" | ".py" | ".java" | ".go" {
  return WORKSPACE_LANGUAGES[language].extension;
}

export function familyForLanguage(language: WorkspaceLanguage): LanguageFamily {
  return WORKSPACE_LANGUAGES[language].family;
}

export function defaultLanguageForFilename(filename: string): WorkspaceLanguage | null {
  const { extension } = splitFilename(filename);
  return EXTENSION_TO_DEFAULT_LANG[extension] ?? null;
}

export function isLanguageFamilySwitch(
  currentLanguage: WorkspaceLanguage,
  targetLanguage: WorkspaceLanguage,
): boolean {
  return familyForLanguage(currentLanguage) !== familyForLanguage(targetLanguage);
}

export function replaceFileExtension(
  filename: string,
  targetLanguage: WorkspaceLanguage,
): string {
  const { stem } = splitFilename(filename);
  const nextExt = extensionForLanguage(targetLanguage);
  const maxStemLen = WORKSPACE_MAX_NAME_LENGTH - nextExt.length;
  return `${stem.slice(0, Math.max(1, maxStemLen))}${nextExt}`;
}

export function buildProblemSolutionFilename(
  problemCode: string,
  language: WorkspaceLanguage,
): string {
  return `${problemCode.trim()}_solution${extensionForLanguage(language)}`;
}

export function validateWorkspaceNodeName(
  rawName: string,
  nodeType: WorkspaceNodeType,
): string | null {
  if (!rawName || rawName !== rawName.trim()) {
    return "Name must not be empty or have leading/trailing spaces.";
  }
  if (rawName.length > WORKSPACE_MAX_NAME_LENGTH) {
    return `Name must be at most ${WORKSPACE_MAX_NAME_LENGTH} characters.`;
  }
  if (
    rawName === "." ||
    rawName === ".." ||
    rawName.includes("..") ||
    rawName.includes("/") ||
    rawName.includes("\\")
  ) {
    return "Name cannot contain '/', '\\', or '..'.";
  }
  for (let i = 0; i < rawName.length; i += 1) {
    const code = rawName.charCodeAt(i);
    if (code < 0x20 || code === 0x7f) {
      return "Name cannot contain control characters.";
    }
  }
  if (nodeType === "file") {
    const { stem, extension } = splitFilename(rawName);
    if (!stem || !EXTENSION_TO_DEFAULT_LANG[extension]) {
      return "File must end with .cpp, .py, .java, or .go.";
    }
  }
  return null;
}

export function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

export function formatByteSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return `${kb >= 100 ? kb.toFixed(0) : kb.toFixed(1)} KiB`;
  }
  const mb = kb / 1024;
  return `${mb.toFixed(2)} MiB`;
}

export function computeFolderDepthFromMap(
  folderId: number | null,
  nodeMap: ReadonlyMap<number, WorkspaceNodeSummary>,
): number {
  let depth = 0;
  let cursor = folderId;
  const seen = new Set<number>();
  while (cursor !== null) {
    if (seen.has(cursor)) {
      break;
    }
    seen.add(cursor);
    depth += 1;
    cursor = nodeMap.get(cursor)?.parent_id ?? null;
  }
  return depth;
}
