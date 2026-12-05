import assert from "node:assert/strict";
import test from "node:test";

import {
  DELETED_REPLY_TOMBSTONE,
  DISCUSSION_MAX_REPLY_BYTES,
  buildDiscussionPatchPayload,
  getAllowedCategoriesForRole,
  getRestorableModerationTarget,
  groupTwoLevelReplies,
  mergeRelatedTemplates,
  validateDiscussionReplyInput,
  validateDiscussionThreadInput,
  type DiscussionEditSnapshot,
  type ModerationLogItem,
} from "../src/lib/discussion-domain.ts";
import type { CodeTemplateSummary } from "../src/lib/template-domain.ts";

test("getAllowedCategoriesForRole restricts announcements to teachers and admins", () => {
  assert.deepEqual(getAllowedCategoriesForRole(false), ["qa", "solution", "share"]);
  assert.deepEqual(getAllowedCategoriesForRole(true), ["qa", "solution", "share", "announcement"]);
});

test("validateDiscussionThreadInput preserves leading indentation and validates scope/role", () => {
  const indented = validateDiscussionThreadInput({
    scopeType: "org_forum",
    category: "qa",
    title: "  Code formatting question  ",
    content: "    int ans = 42;\n    return ans;\r\n",
    isTeacherOrAbove: false,
  });
  assert.equal(indented.error, null);
  assert.equal(indented.title, "Code formatting question");
  assert.equal(indented.content, "    int ans = 42;\n    return ans;");

  const studentAnnouncement = validateDiscussionThreadInput({
    scopeType: "org_forum",
    category: "announcement",
    title: "Notice",
    content: "Hello",
    isTeacherOrAbove: false,
  });
  assert.ok(studentAnnouncement.error);

  const missingProblem = validateDiscussionThreadInput({
    scopeType: "problem",
    problemCode: "   ",
    category: "qa",
    title: "Need help",
    content: "Stuck on test 3",
    isTeacherOrAbove: false,
  });
  assert.ok(missingProblem.error);
});

test("validateDiscussionReplyInput preserves 4-space indented code and rejects empty/oversized", () => {
  const valid = validateDiscussionReplyInput("    for (int i = 0; i < n; ++i) {}\n\n");
  assert.equal(valid.error, null);
  assert.equal(valid.content, "    for (int i = 0; i < n; ++i) {}");

  const empty = validateDiscussionReplyInput("   \n\t  ");
  assert.ok(empty.error);

  const tooBig = validateDiscussionReplyInput("a".repeat(DISCUSSION_MAX_REPLY_BYTES + 1));
  assert.ok(tooBig.error);
});

test("buildDiscussionPatchPayload emits only changed fields plus expected_updated_at", () => {
  const initial: DiscussionEditSnapshot = {
    scope_type: "org_forum",
    title: "Old Title",
    content: "    code();\n",
    category: "qa",
    class_id: 5,
    updated_at: "2026-12-10T10:00:00Z",
  };

  const unchanged = buildDiscussionPatchPayload(initial, {
    title: "Old Title",
    content: "    code();",
    category: "qa",
    class_id: 5,
  });
  assert.deepEqual(unchanged, { expected_updated_at: "2026-12-10T10:00:00Z" });

  const changed = buildDiscussionPatchPayload(initial, {
    title: "New Title",
    content: "    code();",
    category: "share",
    class_id: null,
  });
  assert.deepEqual(changed, {
    expected_updated_at: "2026-12-10T10:00:00Z",
    title: "New Title",
    category: "share",
    clear_class: true,
  });
});

test("groupTwoLevelReplies tombstones deleted roots with live children and hides orphaned deleted items", () => {
  const flat = [
    { id: 1, root_reply_id: null, content: "Root 1", is_deleted: true },
    { id: 2, root_reply_id: 1, content: "Live child of 1", is_deleted: false },
    { id: 3, root_reply_id: 1, content: "Deleted child of 1", is_deleted: true },
    { id: 4, root_reply_id: null, content: "Orphan deleted root", is_deleted: true },
    { id: 5, root_reply_id: null, content: "Live root", is_deleted: false },
  ];

  const publicTree = groupTwoLevelReplies(flat, false);
  assert.equal(publicTree.length, 2);
  assert.equal(publicTree[0].root.id, 1);
  assert.equal(publicTree[0].tombstoned, true);
  assert.equal(publicTree[0].root.content, DELETED_REPLY_TOMBSTONE);
  assert.deepEqual(
    publicTree[0].children.map((c) => c.id),
    [2],
  );
  assert.equal(publicTree[1].root.id, 5);

  const adminTree = groupTwoLevelReplies(flat, true);
  assert.equal(adminTree.length, 3);
  assert.deepEqual(
    adminTree[0].children.map((c) => [c.id, c.content]),
    [
      [2, "Live child of 1"],
      [3, DELETED_REPLY_TOMBSTONE],
    ],
  );
  assert.equal(adminTree[1].root.id, 4);
  assert.equal(adminTree[1].root.content, DELETED_REPLY_TOMBSTONE);
});

test("getRestorableModerationTarget resolves thread, reply, template, and template_comment restore targets", () => {
  const base: Omit<ModerationLogItem, "action" | "target_type" | "target_id" | "metadata"> = {
    id: 1,
    org_id: 10,
    actor_user_id: 2,
    actor_username: "teacher",
    actor_display_name: "Teacher",
    reason: "test",
    created_at: "2026-12-10T10:00:00Z",
  };

  assert.deepEqual(
    getRestorableModerationTarget({
      ...base,
      action: "delete_thread",
      target_type: "discussion_thread",
      target_id: 11,
      metadata: {},
    }),
    { kind: "discussion_thread", threadId: 11 },
  );

  assert.deepEqual(
    getRestorableModerationTarget({
      ...base,
      action: "delete_reply",
      target_type: "discussion_reply",
      target_id: 22,
      metadata: { thread_id: 11 },
    }),
    { kind: "discussion_reply", threadId: 11, replyId: 22 },
  );

  assert.deepEqual(
    getRestorableModerationTarget({
      ...base,
      action: "delete_template",
      target_type: "code_template",
      target_id: 33,
      metadata: {},
    }),
    { kind: "code_template", templateId: 33 },
  );

  assert.deepEqual(
    getRestorableModerationTarget({
      ...base,
      action: "delete_template_comment",
      target_type: "template_comment",
      target_id: 44,
      metadata: { template_id: 33 },
    }),
    { kind: "template_comment", templateId: 33, commentId: 44 },
  );

  assert.equal(
    getRestorableModerationTarget({
      ...base,
      action: "pin_thread",
      target_type: "discussion_thread",
      target_id: 11,
      metadata: {},
    }),
    null,
  );
});

test("mergeRelatedTemplates deduplicates across tags and prioritizes verified then upvotes", () => {
  const mk = (
    id: number,
    is_verified: boolean,
    upvote_count: number,
    updated_at: string,
  ): CodeTemplateSummary => ({
    id,
    org_id: 1,
    title: `T${id}`,
    language: "cpp20",
    notes_excerpt: null,
    topic_tags: [],
    free_tags: [],
    visibility: "org_shared",
    is_verified,
    verified_by: null,
    verified_at: null,
    current_revision_no: 1,
    upvote_count,
    my_upvoted: false,
    comment_count: 0,
    author: { id: 1, username: "u", display_name: "U", role: "teacher", status: "active" },
    deleted_at: null,
    created_at: updated_at,
    updated_at,
  });

  const merged = mergeRelatedTemplates(
    [
      [mk(1, false, 10, "2026-12-10T01:00:00Z"), mk(2, true, 3, "2026-12-10T01:00:00Z")],
      [mk(2, true, 3, "2026-12-10T01:00:00Z"), mk(3, true, 8, "2026-12-10T01:00:00Z")],
    ],
    6,
  );
  assert.deepEqual(
    merged.map((t) => t.id),
    [3, 2, 1],
  );
});
