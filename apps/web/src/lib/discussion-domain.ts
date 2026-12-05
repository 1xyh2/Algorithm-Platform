import { utf8ByteLength } from "./workspace-domain.ts";
import type { CodeTemplateSummary } from "./template-domain.ts";

export type DiscussionScopeType = "problem" | "org_forum";
export type DiscussionScopeFilter = "all" | DiscussionScopeType;
export type DiscussionCategory = "qa" | "solution" | "share" | "announcement";
export type DiscussionSort = "activity" | "newest" | "upvotes";
export type ModerationTargetType =
  | "discussion_thread"
  | "discussion_reply"
  | "code_template"
  | "template_comment";

export const DISCUSSION_MAX_TITLE_LENGTH = 200;
export const DISCUSSION_MAX_CONTENT_BYTES = 64 * 1024;
export const DISCUSSION_MAX_REPLY_BYTES = 16 * 1024;
export const PROBLEM_DISCUSSION_LOCKED_CODE = "PROBLEM_DISCUSSION_LOCKED_BY_CONTEST";
export const PROBLEM_DISCUSSION_LOCKED_MESSAGE = "该题目正在本机构比赛中，讨论区暂已锁定";
export const DELETED_REPLY_TOMBSTONE = "[Deleted]";

export const DISCUSSION_CATEGORY_META: Record<
  DiscussionCategory,
  { label: string; tone: "qa" | "solution" | "share" | "announcement" }
> = {
  qa: { label: "Q&A", tone: "qa" },
  solution: { label: "Solution", tone: "solution" },
  share: { label: "Share", tone: "share" },
  announcement: { label: "Announcement", tone: "announcement" },
};

export const DISCUSSION_CATEGORY_ORDER: readonly DiscussionCategory[] = [
  "qa",
  "solution",
  "share",
  "announcement",
];

export const MODERATION_ACTION_LABELS: Record<string, string> = {
  delete_thread: "Deleted Thread",
  restore_thread: "Restored Thread",
  lock_thread: "Locked Thread",
  unlock_thread: "Unlocked Thread",
  pin_thread: "Pinned Thread",
  unpin_thread: "Unpinned Thread",
  accept_reply: "Accepted Answer",
  clear_accepted_reply: "Cleared Accepted Answer",
  delete_reply: "Deleted Reply",
  restore_reply: "Restored Reply",
  delete_template: "Deleted Template",
  restore_template: "Restored Template",
  verify_template: "Verified Template",
  unverify_template: "Unverified Template",
  demote_template_private: "Demoted Template to Private",
  delete_template_comment: "Deleted Template Comment",
  restore_template_comment: "Restored Template Comment",
};

export interface DiscussionAuthorSummary {
  id: number;
  username: string;
  display_name: string;
  role: string;
  status: string;
}

export interface DiscussionProblemSummary {
  id: number;
  problem_code: string;
  title: string;
}

export interface DiscussionClassSummary {
  id: number;
  name: string;
  status: string;
}

export interface ProblemDiscussionStatus {
  problem_id: number;
  problem_code: string;
  locked_by_active_contest: boolean;
  message: string | null;
}

export interface DiscussionThreadSummary {
  id: number;
  org_id: number;
  scope_type: DiscussionScopeType;
  problem_id: number | null;
  problem: DiscussionProblemSummary | null;
  class_id: number | null;
  classroom: DiscussionClassSummary | null;
  category: DiscussionCategory;
  title: string;
  content_excerpt: string;
  is_pinned: boolean;
  is_locked: boolean;
  accepted_reply_id: number | null;
  reply_count: number;
  upvote_count: number;
  my_upvoted: boolean;
  locked_by_active_contest: boolean;
  author: DiscussionAuthorSummary;
  last_activity_at: string;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DiscussionThreadListResponse {
  items: DiscussionThreadSummary[];
  total: number;
  page: number;
  page_size: number;
  locked_by_active_contest: boolean;
  lock_message: string | null;
}

export interface DiscussionThreadDetail {
  id: number;
  org_id: number;
  scope_type: DiscussionScopeType;
  problem_id: number | null;
  problem: DiscussionProblemSummary | null;
  class_id: number | null;
  classroom: DiscussionClassSummary | null;
  category: DiscussionCategory;
  title: string;
  content: string;
  is_pinned: boolean;
  is_locked: boolean;
  accepted_reply_id: number | null;
  reply_count: number;
  upvote_count: number;
  my_upvoted: boolean;
  locked_by_active_contest: boolean;
  lock_message: string | null;
  author: DiscussionAuthorSummary;
  last_activity_at: string;
  deleted_at: string | null;
  deleted_by: number | null;
  created_at: string;
  updated_at: string;
  can_edit: boolean;
  can_delete: boolean;
  can_reply: boolean;
  can_pin: boolean;
  can_lock: boolean;
  can_accept_reply: boolean;
  can_restore: boolean;
}

export interface DiscussionReplyChild {
  id: number;
  thread_id: number;
  root_reply_id: number;
  author: DiscussionAuthorSummary;
  reply_to_user: DiscussionAuthorSummary | null;
  content: string;
  upvote_count: number;
  my_upvoted: boolean;
  is_accepted: boolean;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  can_edit: boolean;
  can_delete: boolean;
  can_restore: boolean;
  can_accept: boolean;
}

export interface DiscussionReplyItem {
  id: number;
  thread_id: number;
  root_reply_id: number | null;
  author: DiscussionAuthorSummary;
  reply_to_user?: DiscussionAuthorSummary | null;
  content: string;
  upvote_count: number;
  my_upvoted: boolean;
  is_accepted: boolean;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  can_edit: boolean;
  can_delete: boolean;
  can_restore: boolean;
  can_accept: boolean;
  replies: DiscussionReplyChild[];
}

export interface DiscussionReplyListResponse {
  thread_id: number;
  accepted_reply_id: number | null;
  total_active_count: number;
  items: DiscussionReplyItem[];
}

export interface DiscussionUpvoteResponse {
  target_type: "discussion_thread" | "discussion_reply";
  target_id: number;
  upvoted: boolean;
  upvote_count: number;
}

export interface ModerationLogItem {
  id: number;
  org_id: number;
  actor_user_id: number;
  actor_username: string | null;
  actor_display_name: string | null;
  action: string;
  target_type: ModerationTargetType;
  target_id: number;
  reason: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface ModerationLogListResponse {
  items: ModerationLogItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface CreateDiscussionThreadPayload {
  scope_type: DiscussionScopeType;
  problem_id?: number | null;
  problem_code?: string | null;
  class_id?: number | null;
  category: DiscussionCategory;
  title: string;
  content: string;
}

export interface UpdateDiscussionThreadPayload {
  title?: string;
  content?: string;
  category?: DiscussionCategory;
  class_id?: number | null;
  clear_class?: boolean;
  expected_updated_at?: string;
}

export interface DiscussionEditSnapshot {
  scope_type: DiscussionScopeType;
  title: string;
  content: string;
  category: DiscussionCategory;
  class_id: number | null;
  updated_at: string;
}

export interface DiscussionEditDraft {
  title: string;
  content: string;
  category: DiscussionCategory;
  class_id: number | null;
}

export interface FlatReplyNode {
  id: number;
  root_reply_id: number | null;
  content: string;
  is_deleted: boolean;
}

export interface GroupedReplyBranch<T extends FlatReplyNode> {
  root: T;
  tombstoned: boolean;
  children: T[];
}

export type RestorableModerationTarget =
  | { kind: "discussion_thread"; threadId: number }
  | { kind: "discussion_reply"; threadId: number; replyId: number }
  | { kind: "code_template"; templateId: number }
  | { kind: "template_comment"; templateId: number; commentId: number };

export function getAllowedCategoriesForRole(isTeacherOrAbove: boolean): DiscussionCategory[] {
  return isTeacherOrAbove
    ? [...DISCUSSION_CATEGORY_ORDER]
    : DISCUSSION_CATEGORY_ORDER.filter((cat) => cat !== "announcement");
}

export function normalizePreservingIndent(raw: string): string {
  return raw.replace(/[\r\n]+$/, "");
}

export function validateDiscussionThreadInput(input: {
  scopeType: DiscussionScopeType;
  problemCode?: string | null;
  problemId?: number | null;
  category: DiscussionCategory;
  title: string;
  content: string;
  isTeacherOrAbove: boolean;
}): { title: string; content: string; error: string | null } {
  const title = input.title.trim();
  const content = normalizePreservingIndent(input.content);
  if (!title) {
    return { title, content, error: "Discussion title is required." };
  }
  if (title.length > DISCUSSION_MAX_TITLE_LENGTH) {
    return {
      title,
      content,
      error: `Discussion title must be at most ${DISCUSSION_MAX_TITLE_LENGTH} characters.`,
    };
  }
  if (!input.content.trim()) {
    return { title, content, error: "Discussion content is required." };
  }
  if (utf8ByteLength(content) > DISCUSSION_MAX_CONTENT_BYTES) {
    return {
      title,
      content,
      error: "Discussion content exceeds the 64 KiB UTF-8 limit.",
    };
  }
  if (input.category === "announcement" && !input.isTeacherOrAbove) {
    return {
      title,
      content,
      error: "Only Teachers or Admins may post announcements.",
    };
  }
  if (
    input.scopeType === "problem" &&
    !input.problemId &&
    !(input.problemCode && input.problemCode.trim())
  ) {
    return {
      title,
      content,
      error: "Problem code is required for a Problem Discussion.",
    };
  }
  return { title, content, error: null };
}

export function validateDiscussionReplyInput(rawContent: string): {
  content: string;
  error: string | null;
} {
  if (!rawContent.trim()) {
    return { content: "", error: "Reply content is required." };
  }
  const content = normalizePreservingIndent(rawContent);
  if (utf8ByteLength(content) > DISCUSSION_MAX_REPLY_BYTES) {
    return {
      content,
      error: "Reply content exceeds the 16 KiB UTF-8 limit.",
    };
  }
  return { content, error: null };
}

export function buildDiscussionPatchPayload(
  initial: DiscussionEditSnapshot,
  draft: DiscussionEditDraft,
): UpdateDiscussionThreadPayload {
  const payload: UpdateDiscussionThreadPayload = {
    expected_updated_at: initial.updated_at,
  };
  const nextTitle = draft.title.trim();
  if (nextTitle !== initial.title.trim()) {
    payload.title = nextTitle;
  }
  const nextContent = normalizePreservingIndent(draft.content);
  if (nextContent !== normalizePreservingIndent(initial.content)) {
    payload.content = nextContent;
  }
  if (draft.category !== initial.category) {
    payload.category = draft.category;
  }
  if (initial.scope_type === "org_forum" && draft.class_id !== initial.class_id) {
    if (draft.class_id === null) {
      payload.clear_class = true;
    } else {
      payload.class_id = draft.class_id;
    }
  }
  return payload;
}

export function groupTwoLevelReplies<T extends FlatReplyNode>(
  flatReplies: readonly T[],
  includeDeleted = false,
): GroupedReplyBranch<T>[] {
  const roots: T[] = [];
  const childrenByRoot = new Map<number, T[]>();

  for (const reply of flatReplies) {
    if (reply.root_reply_id === null) {
      roots.push(reply);
    } else {
      const bucket = childrenByRoot.get(reply.root_reply_id) ?? [];
      bucket.push(reply);
      childrenByRoot.set(reply.root_reply_id, bucket);
    }
  }

  const branches: GroupedReplyBranch<T>[] = [];
  for (const root of roots) {
    const rawChildren = childrenByRoot.get(root.id) ?? [];
    const hasLiveChild = rawChildren.some((c) => !c.is_deleted);
    const visibleChildren = includeDeleted
      ? rawChildren
      : rawChildren.filter((c) => !c.is_deleted);

    if (root.is_deleted && !hasLiveChild && !includeDeleted) {
      continue;
    }
    branches.push({
      root: root.is_deleted ? { ...root, content: DELETED_REPLY_TOMBSTONE } : root,
      tombstoned: root.is_deleted,
      children: visibleChildren.map((child) =>
        child.is_deleted ? { ...child, content: DELETED_REPLY_TOMBSTONE } : child,
      ),
    });
  }
  return branches;
}

export function getRestorableModerationTarget(
  log: ModerationLogItem,
): RestorableModerationTarget | null {
  if (log.action === "delete_thread" && log.target_type === "discussion_thread") {
    return { kind: "discussion_thread", threadId: log.target_id };
  }
  if (log.action === "delete_reply" && log.target_type === "discussion_reply") {
    const rawThreadId = log.metadata?.thread_id;
    const threadId = typeof rawThreadId === "number" ? rawThreadId : Number(rawThreadId);
    if (Number.isInteger(threadId) && threadId > 0) {
      return { kind: "discussion_reply", threadId, replyId: log.target_id };
    }
    return null;
  }
  if (log.action === "delete_template" && log.target_type === "code_template") {
    return { kind: "code_template", templateId: log.target_id };
  }
  if (log.action === "delete_template_comment" && log.target_type === "template_comment") {
    const rawTplId = log.metadata?.template_id;
    const templateId = typeof rawTplId === "number" ? rawTplId : Number(rawTplId);
    if (Number.isInteger(templateId) && templateId > 0) {
      return { kind: "template_comment", templateId, commentId: log.target_id };
    }
    return null;
  }
  return null;
}

export function mergeRelatedTemplates(
  batches: readonly (readonly CodeTemplateSummary[])[],
  maxItems = 6,
): CodeTemplateSummary[] {
  const byId = new Map<number, CodeTemplateSummary>();
  for (const batch of batches) {
    for (const item of batch) {
      if (!byId.has(item.id)) {
        byId.set(item.id, item);
      }
    }
  }
  return [...byId.values()]
    .sort((a, b) => {
      if (a.is_verified !== b.is_verified) {
        return a.is_verified ? -1 : 1;
      }
      if (a.upvote_count !== b.upvote_count) {
        return b.upvote_count - a.upvote_count;
      }
      return b.updated_at.localeCompare(a.updated_at);
    })
    .slice(0, maxItems);
}
