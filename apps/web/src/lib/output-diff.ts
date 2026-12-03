export interface OutputDiffLine {
  lineNumber: number;
  expected: string | null;
  actual: string | null;
  matches: boolean;
}

export interface StandardOutputDiffResult {
  isMatch: boolean;
  expectedLines: string[];
  actualLines: string[];
  lines: OutputDiffLine[];
  firstMismatchLine: number | null;
}

export function normalizeStandardOutputLines(raw: string): string[] {
  if (raw.length === 0) {
    return [];
  }
  const normalized = raw.replace(/\r\n/g, "\n");
  const lines = normalized.split("\n").map((line) => line.replace(/[ \t]+$/, ""));
  while (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  return lines;
}

export function compareStandardOutput(
  expectedRaw: string,
  actualRaw: string,
): StandardOutputDiffResult {
  const expectedLines = normalizeStandardOutputLines(expectedRaw);
  const actualLines = normalizeStandardOutputLines(actualRaw);
  const total = Math.max(expectedLines.length, actualLines.length);

  const lines: OutputDiffLine[] = [];
  let firstMismatchLine: number | null = null;

  for (let i = 0; i < total; i += 1) {
    const expected = i < expectedLines.length ? expectedLines[i] : null;
    const actual = i < actualLines.length ? actualLines[i] : null;
    const matches = expected === actual;
    if (!matches && firstMismatchLine === null) {
      firstMismatchLine = i + 1;
    }
    lines.push({
      lineNumber: i + 1,
      expected,
      actual,
      matches,
    });
  }

  return {
    isMatch: firstMismatchLine === null,
    expectedLines,
    actualLines,
    lines,
    firstMismatchLine,
  };
}
