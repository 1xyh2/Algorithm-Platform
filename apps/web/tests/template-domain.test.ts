import assert from "node:assert/strict";
import test from "node:test";

import {
  TEMPLATE_MAX_CODE_BYTES,
  buildTemplatePatchPayload,
  buildTemplateWorkspaceFilename,
  computeLineDiff,
  getTemplateBadgeLabel,
  normalizeFreeTagsInput,
  validateTemplateFormInput,
  type TemplateEditSnapshot,
} from "../src/lib/template-domain.ts";
import { validateWorkspaceNodeName } from "../src/lib/workspace-domain.ts";
import {
  canAutoOpenInitialWorkspaceTemplate,
  createExamStatusStalenessGuard,
  isTemplateImportBlockedByExam,
  reconcileTemplateImportState,
  resolveWorkspaceTemplatePolicyHooks,
  shouldShowTemplateInsertButton,
} from "../src/lib/workspace-seams.ts";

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

test("Exam Mode in_active_exam=true with is_locked=false hides and blocks template import and clears state", () => {
  assert.equal(
    isTemplateImportBlockedByExam({ in_active_exam: true, is_locked: false }),
    true,
  );
  assert.equal(
    isTemplateImportBlockedByExam({ in_active_exam: false, is_locked: false }),
    false,
  );

  let pickerOpened = 0;
  const examHooks = resolveWorkspaceTemplatePolicyHooks(
    { isWorkspaceTreeLocked: false },
    {
      isTreeLocked: false,
      inActiveExam: true,
      examStatusResolved: true,
      openTemplatePicker: () => {
        pickerOpened += 1;
      },
    },
  );
  assert.equal(examHooks.isWorkspaceTreeLocked, false);
  assert.equal(examHooks.isInActiveExam, true);
  assert.equal(examHooks.onInsertTemplate, undefined);
  assert.equal(shouldShowTemplateInsertButton(examHooks), false);

  assert.equal(
    canAutoOpenInitialWorkspaceTemplate({
      loadingTree: false,
      examStatusResolved: true,
      inActiveExam: true,
      isTreeLocked: false,
      initialTemplateId: 42,
      handledTemplateId: null,
    }),
    false,
  );

  const cleared = reconcileTemplateImportState(
    {
      modal: { mode: "direct", templateId: 42 },
      preloadedTemplate: { id: 42, code: "int fast_pow() { return 1; }" },
    },
    true,
  );
  assert.deepEqual(cleared, { modal: null, preloadedTemplate: null });

  const normalHooks = resolveWorkspaceTemplatePolicyHooks(
    { isWorkspaceTreeLocked: false },
    {
      isTreeLocked: false,
      inActiveExam: false,
      examStatusResolved: true,
      openTemplatePicker: () => {
        pickerOpened += 1;
      },
    },
  );
  assert.equal(shouldShowTemplateInsertButton(normalHooks), true);
  normalHooks.onInsertTemplate?.("");
  assert.equal(pickerOpened, 1);

  assert.equal(
    canAutoOpenInitialWorkspaceTemplate({
      loadingTree: false,
      examStatusResolved: true,
      inActiveExam: false,
      isTreeLocked: false,
      initialTemplateId: 42,
      handledTemplateId: null,
    }),
    true,
  );
});

test("buildTemplatePatchPayload sends diff-only fields and omits unchanged visibility", () => {
  const initial: TemplateEditSnapshot = {
    title: "Segment Tree",
    language: "cpp20",
    code: "struct SegTree {};",
    notes: "Original notes",
    topic_tag_ids: [2, 1],
    free_tags: ["segtree", "lazy"],
    visibility: "org_shared",
    updated_at: "2026-12-05T10:00:00.123000",
  };

  const notesOnlyPatch = buildTemplatePatchPayload(initial, {
    title: "Segment Tree",
    language: "cpp20",
    code: "struct SegTree {};",
    notes: "Updated notes with complexity",
    topic_tag_ids: [1, 2],
    free_tags: ["segtree", "lazy"],
    visibility: "org_shared",
    change_note: "Clarified notes",
  });
  assert.deepEqual(notesOnlyPatch, {
    expected_updated_at: "2026-12-05T10:00:00.123000",
    notes: "Updated notes with complexity",
    change_note: "Clarified notes",
  });
  assert.equal("visibility" in notesOnlyPatch, false);
  assert.equal("title" in notesOnlyPatch, false);
  assert.equal("code" in notesOnlyPatch, false);
  assert.equal("topic_tag_ids" in notesOnlyPatch, false);

  const clearNotesPatch = buildTemplatePatchPayload(initial, {
    title: "Segment Tree",
    language: "cpp20",
    code: "struct SegTree {};",
    notes: "   ",
    topic_tag_ids: [2, 1],
    free_tags: ["segtree", "lazy"],
    visibility: "org_shared",
  });
  assert.deepEqual(clearNotesPatch, {
    expected_updated_at: "2026-12-05T10:00:00.123000",
    clear_notes: true,
  });
  assert.equal("visibility" in clearNotesPatch, false);

  const explicitVisibilityPatch = buildTemplatePatchPayload(initial, {
    title: "Segment Tree",
    language: "cpp20",
    code: "struct SegTree {};",
    notes: "Original notes",
    topic_tag_ids: [2, 1],
    free_tags: ["segtree", "lazy"],
    visibility: "private",
  });
  assert.deepEqual(explicitVisibilityPatch, {
    expected_updated_at: "2026-12-05T10:00:00.123000",
    visibility: "private",
  });

  const commaTagInitial: TemplateEditSnapshot = {
    ...initial,
    free_tags: ["Graph, BFS"],
    free_tags_raw: "Graph, BFS",
  };
  const titleOnlyCommaTagPatch = buildTemplatePatchPayload(commaTagInitial, {
    title: "Breadth-first search",
    language: "cpp20",
    code: "struct SegTree {};",
    notes: "Original notes",
    topic_tag_ids: [2, 1],
    free_tags: ["Graph", "BFS"],
    free_tags_raw: "Graph, BFS",
    visibility: "org_shared",
  });
  assert.deepEqual(titleOnlyCommaTagPatch, {
    expected_updated_at: "2026-12-05T10:00:00.123000",
    title: "Breadth-first search",
  });
  assert.equal("free_tags" in titleOnlyCommaTagPatch, false);
});

test("exam status staleness guard ignores older responses after newer active-exam update", () => {
  assert.equal(
    isTemplateImportBlockedByExam({ in_active_exam: false, is_locked: true }),
    false,
  );
  const guard = createExamStatusStalenessGuard(false);
  const oldConfirmReq = guard.beginRequest();
  const newerPollReq = guard.beginRequest();
  assert.equal(guard.shouldApply(newerPollReq, true), true);
  assert.equal(guard.isActiveExam(), true);
  assert.equal(guard.shouldApply(oldConfirmReq, false), false);
  assert.equal(guard.isActiveExam(), true);
});
