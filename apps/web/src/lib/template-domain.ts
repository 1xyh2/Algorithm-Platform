import {
  WORKSPACE_LANGUAGES,
  WORKSPACE_MAX_NAME_LENGTH,
  extensionForLanguage,
  isWorkspaceLanguage,
  utf8ByteLength,
  validateWorkspaceNodeName,
  type WorkspaceLanguage,
} from "./workspace-domain.ts";

export type TemplateVisibility = "org_shared" | "private";
export type TemplateVisibilityFilter = "all" | TemplateVisibility;
export type TemplateSort = "updated" | "upvotes" | "verified";

export const TEMPLATE_MAX_TITLE_LENGTH = 160;
export const TEMPLATE_MAX_CODE_BYTES = 128 * 1024;
export const TEMPLATE_MIN_TOPIC_TAGS = 1;
export const TEMPLATE_MAX_TOPIC_TAGS = 3;
export const TEMPLATE_MAX_FREE_TAGS = 5;
export const TEMPLATE_MAX_FREE_TAG_LENGTH = 32;
export const TEMPLATE_MAX_FREE_TAGS_TEXT_LENGTH = 255;

export interface TemplateAuthorSummary {
  id: number;
  username: string;
  display_name: string;
  role: string;
  status: string;
}

export interface TemplateTopicTagItem {
  id: number;
  slug: string;
  name: string;
}

export interface CodeTemplateSummary {
  id: number;
  org_id: number;
  title: string;
  language: WorkspaceLanguage;
  notes_excerpt: string | null;
  topic_tags: TemplateTopicTagItem[];
  free_tags: string[];
  visibility: TemplateVisibility;
  is_verified: boolean;
  verified_by: number | null;
  verified_at: string | null;
  current_revision_no: number;
  upvote_count: number;
  my_upvoted: boolean;
  comment_count: number;
  author: TemplateAuthorSummary;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CodeTemplateListResponse {
  items: CodeTemplateSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface CodeTemplateDetail {
  id: number;
  org_id: number;
  title: string;
  language: WorkspaceLanguage;
  code: string;
  notes: string | null;
  topic_tags: TemplateTopicTagItem[];
  free_tags: string[];
  visibility: TemplateVisibility;
  is_verified: boolean;
  verified_by: number | null;
  verified_by_display_name: string | null;
  verified_at: string | null;
  current_revision_no: number;
  revision_count: number;
  upvote_count: number;
  my_upvoted: boolean;
  comment_count: number;
  author: TemplateAuthorSummary;
  deleted_at: string | null;
  deleted_by: number | null;
  created_at: string;
  updated_at: string;
  can_edit: boolean;
  can_delete: boolean;
  can_verify: boolean;
  can_demote: boolean;
  can_restore: boolean;
}

export interface CodeTemplateRevision {
  id: number;
  template_id: number;
  revision_no: number;
  editor: TemplateAuthorSummary;
  title: string;
  language: WorkspaceLanguage;
  code: string;
  notes: string | null;
  change_note: string | null;
  created_at: string;
}

export interface CodeTemplateRevisionListResponse {
  template_id: number;
  current_revision_no: number;
  items: CodeTemplateRevision[];
}

export interface UpvoteStateResponse {
  target_type: "code_template" | "template_comment";
  target_id: number;
  upvoted: boolean;
  upvote_count: number;
}

export interface TemplateCommentReply {
  id: number;
  template_id: number;
  root_comment_id: number;
  author: TemplateAuthorSummary;
  reply_to_user: TemplateAuthorSummary | null;
  content: string;
  upvote_count: number;
  my_upvoted: boolean;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  can_delete: boolean;
  can_restore: boolean;
}

export interface TemplateCommentItem {
  id: number;
  template_id: number;
  root_comment_id: number | null;
  author: TemplateAuthorSummary;
  reply_to_user?: TemplateAuthorSummary | null;
  content: string;
  upvote_count: number;
  my_upvoted: boolean;
  is_deleted: boolean;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  can_delete: boolean;
  can_restore: boolean;
  replies: TemplateCommentReply[];
}

export interface TemplateCommentListResponse {
  template_id: number;
  total_active_count: number;
  items: TemplateCommentItem[];
}

export interface CreateCodeTemplatePayload {
  title: string;
  language: WorkspaceLanguage;
  code: string;
  notes?: string | null;
  topic_tag_ids: number[];
  free_tags: string[];
  visibility: TemplateVisibility;
  change_note?: string | null;
}

export interface UpdateCodeTemplatePayload {
  title?: string;
  language?: WorkspaceLanguage;
  code?: string;
  notes?: string | null;
  clear_notes?: boolean;
  topic_tag_ids?: number[];
  free_tags?: string[];
  visibility?: TemplateVisibility;
  change_note?: string | null;
  expected_updated_at?: string;
}

export interface TemplateEditSnapshot {
  title: string;
  language: WorkspaceLanguage;
  code: string;
  notes: string;
  topic_tag_ids: number[];
  free_tags: string[];
  free_tags_raw?: string;
  visibility: TemplateVisibility;
  updated_at: string;
}

export interface TemplateEditDraft {
  title: string;
  language: WorkspaceLanguage;
  code: string;
  notes: string;
  topic_tag_ids: number[];
  free_tags: string[];
  free_tags_raw?: string;
  visibility: TemplateVisibility;
  change_note?: string;
}

export function buildTemplatePatchPayload(
  initial: TemplateEditSnapshot,
  draft: TemplateEditDraft,
): UpdateCodeTemplatePayload {
  const payload: UpdateCodeTemplatePayload = {
    expected_updated_at: initial.updated_at,
  };

  const trimmedTitle = draft.title.trim();
  if (trimmedTitle !== initial.title.trim()) {
    payload.title = trimmedTitle;
  }

  if (draft.language !== initial.language) {
    payload.language = draft.language;
  }

  if (draft.code !== initial.code) {
    payload.code = draft.code;
  }

  const initialNotesTrimmed = initial.notes.trim();
  const draftNotesTrimmed = draft.notes.trim();
  if (draft.notes !== initial.notes && (initialNotesTrimmed !== "" || draftNotesTrimmed !== "")) {
    if (!draftNotesTrimmed) {
      payload.clear_notes = true;
    } else {
      payload.notes = draft.notes;
    }
  }

  const initialTagSet = [...new Set(initial.topic_tag_ids)].sort((a, b) => a - b);
  const draftTagSet = [...new Set(draft.topic_tag_ids)].sort((a, b) => a - b);
  const tagsChanged =
    initialTagSet.length !== draftTagSet.length ||
    initialTagSet.some((id, idx) => id !== draftTagSet[idx]);
  if (tagsChanged) {
    payload.topic_tag_ids = [...draft.topic_tag_ids];
  }

  const initialFreeTagsRaw = initial.free_tags_raw ?? initial.free_tags.join(", ");
  const freeTagsRawUnchanged =
    draft.free_tags_raw !== undefined && draft.free_tags_raw === initialFreeTagsRaw;
  const freeTagsChanged =
    !freeTagsRawUnchanged &&
    (initial.free_tags.length !== draft.free_tags.length ||
      initial.free_tags.some((tag, idx) => tag !== draft.free_tags[idx]));
  if (freeTagsChanged) {
    payload.free_tags = [...draft.free_tags];
  }

  if (draft.visibility !== initial.visibility) {
    payload.visibility = draft.visibility;
  }

  const trimmedChangeNote = (draft.change_note ?? "").trim();
  if (trimmedChangeNote) {
    payload.change_note = trimmedChangeNote;
  }

  return payload;
}

export interface DiffLine {
  kind: "context" | "added" | "removed";
  oldLineNo: number | null;
  newLineNo: number | null;
  text: string;
}

export function normalizeFreeTagsInput(raw: string | readonly string[]): {
  tags: string[];
  error: string | null;
} {
  const parts = Array.isArray(raw) ? raw : String(raw).split(/[,，\n]+/);
  const tags: string[] = [];
  const seen = new Set<string>();

  for (const rawPart of parts) {
    const cleaned = rawPart.trim().replace(/\s+/g, " ");
    if (!cleaned) {
      continue;
    }
    if (cleaned.length > TEMPLATE_MAX_FREE_TAG_LENGTH) {
      return {
        tags,
        error: `Each free tag must be at most ${TEMPLATE_MAX_FREE_TAG_LENGTH} characters.`,
      };
    }
    const lower = cleaned.toLowerCase();
    if (!seen.has(lower)) {
      seen.add(lower);
      tags.push(cleaned);
    }
  }

  if (tags.length > TEMPLATE_MAX_FREE_TAGS) {
    return {
      tags: tags.slice(0, TEMPLATE_MAX_FREE_TAGS),
      error: `At most ${TEMPLATE_MAX_FREE_TAGS} free tags are allowed.`,
    };
  }
  if (tags.join(" ").length > TEMPLATE_MAX_FREE_TAGS_TEXT_LENGTH) {
    return {
      tags,
      error: `Combined free tags must be at most ${TEMPLATE_MAX_FREE_TAGS_TEXT_LENGTH} characters.`,
    };
  }
  return { tags, error: null };
}

export function validateTemplateFormInput(input: {
  title: string;
  language: string;
  code: string;
  topicTagIds: readonly number[];
  freeTagsRaw: string | readonly string[];
}): string | null {
  const title = input.title.trim();
  if (!title) {
    return "Template title is required.";
  }
  if (title.length > TEMPLATE_MAX_TITLE_LENGTH) {
    return `Template title must be at most ${TEMPLATE_MAX_TITLE_LENGTH} characters.`;
  }
  if (!isWorkspaceLanguage(input.language)) {
    return "Please select a supported programming language.";
  }
  if (!input.code.trim()) {
    return "Template source code is required.";
  }
  if (utf8ByteLength(input.code) > TEMPLATE_MAX_CODE_BYTES) {
    return "Template source code exceeds the 128 KiB UTF-8 limit.";
  }
  const uniqueTags = new Set(input.topicTagIds);
  if (uniqueTags.size < TEMPLATE_MIN_TOPIC_TAGS || uniqueTags.size > TEMPLATE_MAX_TOPIC_TAGS) {
    return `Select between ${TEMPLATE_MIN_TOPIC_TAGS} and ${TEMPLATE_MAX_TOPIC_TAGS} topic tags.`;
  }
  const freeTagCheck = normalizeFreeTagsInput(input.freeTagsRaw);
  if (freeTagCheck.error) {
    return freeTagCheck.error;
  }
  return null;
}

export function buildTemplateWorkspaceFilename(
  title: string,
  language: WorkspaceLanguage,
  templateId?: number,
): string {
  const ext = extensionForLanguage(language);
  const cleanedStem = title
    .trim()
    .replace(/[/\\:*?"<>|]/g, "_")
    .replace(/\.\.+/g, "_")
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/\s+/g, "_")
    .replace(/^_+|_+$/g, "");
  const maxStem = Math.max(1, WORKSPACE_MAX_NAME_LENGTH - ext.length);
  const fallbackStem = templateId ? `template_${templateId}` : "template";
  const stem = (cleanedStem || fallbackStem).slice(0, maxStem);
  const candidate = `${stem}${ext}`;
  if (validateWorkspaceNodeName(candidate, "file") === null) {
    return candidate;
  }
  return `${fallbackStem}${ext}`;
}

export function getTemplateBadgeLabel(template: {
  visibility: TemplateVisibility;
  is_verified: boolean;
}): { label: string; tone: "verified" | "community" | "private" } {
  if (template.visibility === "private") {
    return { label: "Private", tone: "private" };
  }
  if (template.is_verified) {
    return { label: "Teacher Verified", tone: "verified" };
  }
  return { label: "Member Contribution", tone: "community" };
}

export function formatTemplateLanguageLabel(language: WorkspaceLanguage): string {
  return WORKSPACE_LANGUAGES[language]?.label ?? language;
}

export function computeLineDiff(beforeText: string, afterText: string): DiffLine[] {
  const beforeLines = beforeText === "" ? [] : beforeText.split("\n");
  const afterLines = afterText === "" ? [] : afterText.split("\n");
  const m = beforeLines.length;
  const n = afterLines.length;

  if (m === 0 && n === 0) {
    return [];
  }

  if (m * n > 250_000) {
    const out: DiffLine[] = [];
    for (let i = 0; i < m; i += 1) {
      out.push({ kind: "removed", oldLineNo: i + 1, newLineNo: null, text: beforeLines[i] });
    }
    for (let j = 0; j < n; j += 1) {
      out.push({ kind: "added", oldLineNo: null, newLineNo: j + 1, text: afterLines[j] });
    }
    return out;
  }

  const dp: Uint32Array[] = Array.from({ length: m + 1 }, () => new Uint32Array(n + 1));
  for (let i = m - 1; i >= 0; i -= 1) {
    const row = dp[i];
    const nextRow = dp[i + 1];
    for (let j = n - 1; j >= 0; j -= 1) {
      if (beforeLines[i] === afterLines[j]) {
        row[j] = nextRow[j + 1] + 1;
      } else {
        row[j] = nextRow[j] >= row[j + 1] ? nextRow[j] : row[j + 1];
      }
    }
  }

  const result: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (beforeLines[i] === afterLines[j]) {
      result.push({ kind: "context", oldLineNo: i + 1, newLineNo: j + 1, text: beforeLines[i] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      result.push({ kind: "removed", oldLineNo: i + 1, newLineNo: null, text: beforeLines[i] });
      i += 1;
    } else {
      result.push({ kind: "added", oldLineNo: null, newLineNo: j + 1, text: afterLines[j] });
      j += 1;
    }
  }
  while (i < m) {
    result.push({ kind: "removed", oldLineNo: i + 1, newLineNo: null, text: beforeLines[i] });
    i += 1;
  }
  while (j < n) {
    result.push({ kind: "added", oldLineNo: null, newLineNo: j + 1, text: afterLines[j] });
    j += 1;
  }
  return result;
}
