import assert from "node:assert/strict";
import test from "node:test";

import {
  compareStandardOutput,
  normalizeStandardOutputLines,
} from "../src/lib/output-diff.ts";

test("exact match and trailing whitespace or newline normalization", () => {
  const exact = compareStandardOutput("15\n", "15\n");
  assert.equal(exact.isMatch, true);
  assert.equal(exact.firstMismatchLine, null);
  assert.equal(exact.lines.length, 1);

  const trailingSpacesAndCrlf = compareStandardOutput(
    "1 2 3\n4 5\n",
    "1 2 3   \t\r\n4 5\t \r\n\n  \n",
  );
  assert.equal(trailingSpacesAndCrlf.isMatch, true);
  assert.equal(trailingSpacesAndCrlf.firstMismatchLine, null);
  assert.deepEqual(trailingSpacesAndCrlf.actualLines, ["1 2 3", "4 5"]);

  const noTrailingNewline = compareStandardOutput("42\n", "42");
  assert.equal(noTrailingNewline.isMatch, true);
});

test("leading whitespace and interior blank lines are preserved", () => {
  const leadingSpace = compareStandardOutput("42\n", " 42\n");
  assert.equal(leadingSpace.isMatch, false);
  assert.equal(leadingSpace.firstMismatchLine, 1);
  assert.equal(leadingSpace.lines[0].expected, "42");
  assert.equal(leadingSpace.lines[0].actual, " 42");

  const interiorBlank = compareStandardOutput("a\n\nb\n", "a\nb\n");
  assert.equal(interiorBlank.isMatch, false);
  assert.equal(interiorBlank.firstMismatchLine, 2);
});

test("mismatches report exact line numbers and missing lines", () => {
  const mismatch = compareStandardOutput("10\n20\n30\n", "10\n99\n");
  assert.equal(mismatch.isMatch, false);
  assert.equal(mismatch.firstMismatchLine, 2);
  assert.equal(mismatch.lines.length, 3);
  assert.equal(mismatch.lines[0].matches, true);
  assert.equal(mismatch.lines[1].matches, false);
  assert.equal(mismatch.lines[1].expected, "20");
  assert.equal(mismatch.lines[1].actual, "99");
  assert.equal(mismatch.lines[2].matches, false);
  assert.equal(mismatch.lines[2].expected, "30");
  assert.equal(mismatch.lines[2].actual, null);
});

test("empty and whitespace-only outputs normalize to empty line arrays", () => {
  assert.deepEqual(normalizeStandardOutputLines(""), []);
  assert.deepEqual(normalizeStandardOutputLines("   \t\r\n\n\t "), []);
  const emptyMatch = compareStandardOutput("", "\n  \n");
  assert.equal(emptyMatch.isMatch, true);
  assert.equal(emptyMatch.lines.length, 0);

  const emptyVsNonEmpty = compareStandardOutput("", "0\n");
  assert.equal(emptyVsNonEmpty.isMatch, false);
  assert.equal(emptyVsNonEmpty.firstMismatchLine, 1);
});
