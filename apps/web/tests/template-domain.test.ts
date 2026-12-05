import assert from "node:assert/strict";
import test from "node:test";

import {
  TEMPLATE_MAX_CODE_BYTES,
  buildTemplateWorkspaceFilename,
  computeLineDiff,
  getTemplateBadgeLabel,
  normalizeFreeTagsInput,
  validateTemplateFormInput,
} from "../src/lib/template-domain.ts";
import { validateWorkspaceNodeName } from "../src/lib/workspace-domain.ts";

test("normalizeFreeTagsInput trims, deduplicates case-insensitively, and enforces max 5 tags", () => {
  const ok = normalizeFreeTagsInput("  Lazy Prop ,  lazy prop,  线段树 ,  DP  ");
  assert.equal(ok.error, null);
  assert.deepEqual(ok.tags, ["Lazy Prop", "线段树", "DP"]);

  const tooMany = normalizeFreeTagsInput("a, b, c, d, e, f");
  assert.ok(tooMany.error);

  const tooLong = normalizeFreeTagsInput("x".repeat(33));
  assert.ok(tooLong.error);
});

test("validateTemplateFormInput validates code size, topic tags count, and free tags", () => {
  assert.equal(
    validateTemplateFormInput({
      title: "Segment Tree",
      language: "cpp20",
      code: "int main() { return 0; }",
      topicTagIds: [1, 2],
      freeTagsRaw: "lazy, segtree",
    }),
    null,
  );

  assert.ok(
    validateTemplateFormInput({
      title: "   ",
      language: "cpp20",
      code: "int main() {}",
      topicTagIds: [1],
      freeTagsRaw: "",
    }),
  );

  assert.ok(
    validateTemplateFormInput({
      title: "Too few tags",
      language: "cpp20",
      code: "int main() {}",
      topicTagIds: [],
      freeTagsRaw: "",
    }),
  );

  assert.ok(
    validateTemplateFormInput({
      title: "Too many tags",
      language: "cpp20",
      code: "int main() {}",
      topicTagIds: [1, 2, 3, 4],
      freeTagsRaw: "",
    }),
  );

  assert.ok(
    validateTemplateFormInput({
      title: "Oversized",
      language: "cpp20",
      code: "a".repeat(TEMPLATE_MAX_CODE_BYTES + 1),
      topicTagIds: [1],
      freeTagsRaw: "",
    }),
  );
});

test("buildTemplateWorkspaceFilename sanitizes titles into valid workspace filenames", () => {
  const cases: Array<[string, "cpp20" | "python3" | "java21" | "go", number]> = [
    ["Segment Tree / Lazy..Prop", "cpp20", 12],
    ["并查集 DSU: 按秩合并", "python3", 7],
    ["///...", "java21", 5],
    ["Dijkstra Shortest Path", "go", 9],
  ];
  for (const [title, lang, id] of cases) {
    const filename = buildTemplateWorkspaceFilename(title, lang, id);
    assert.equal(
      validateWorkspaceNodeName(filename, "file"),
      null,
      `expected valid workspace filename for ${title}: ${filename}`,
    );
  }
});

test("getTemplateBadgeLabel distinguishes Teacher Verified, Member Contribution, and Private", () => {
  assert.deepEqual(getTemplateBadgeLabel({ visibility: "org_shared", is_verified: true }), {
    label: "Teacher Verified",
    tone: "verified",
  });
  assert.deepEqual(getTemplateBadgeLabel({ visibility: "org_shared", is_verified: false }), {
    label: "Member Contribution",
    tone: "community",
  });
  assert.deepEqual(getTemplateBadgeLabel({ visibility: "private", is_verified: false }), {
    label: "Private",
    tone: "private",
  });
});

test("computeLineDiff produces accurate line-level additions, removals, and context", () => {
  const before = ["int a = 1;", "int b = 2;", "return a + b;"].join("\n");
  const after = ["int a = 1;", "long long b = 2;", "long long c = 3;", "return a + b + c;"].join("\n");
  const diff = computeLineDiff(before, after);

  assert.equal(diff[0].kind, "context");
  assert.equal(diff[0].text, "int a = 1;");
  assert.ok(diff.some((line) => line.kind === "removed" && line.text === "int b = 2;"));
  assert.ok(diff.some((line) => line.kind === "added" && line.text === "long long b = 2;"));
  assert.ok(diff.some((line) => line.kind === "added" && line.text === "long long c = 3;"));
});
