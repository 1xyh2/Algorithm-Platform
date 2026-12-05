import { apiFetch } from "@/lib/api-client";
import type {
  CodeTemplateDetail,
  CodeTemplateListResponse,
  CodeTemplateRevisionListResponse,
  CreateCodeTemplatePayload,
  TemplateCommentItem,
  TemplateCommentListResponse,
  TemplateSort,
  TemplateVisibilityFilter,
  UpdateCodeTemplatePayload,
  UpvoteStateResponse,
} from "@/lib/template-domain";
import type { WorkspaceLanguage } from "@/lib/workspace-domain";

export interface FetchCodeTemplatesParams {
  q?: string;
  language?: WorkspaceLanguage | "";
  topic_tag_id?: number | null;
  free_tag?: string;
  visibility?: TemplateVisibilityFilter;
  verified_only?: boolean;
  author_id?: number | null;
  sort?: TemplateSort;
  include_deleted?: boolean;
  page?: number;
  page_size?: number;
}

export function fetchCodeTemplates(
  params: FetchCodeTemplatesParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<CodeTemplateListResponse> {
  const qs = new URLSearchParams();
  if (params.q && params.q.trim()) {
    qs.set("q", params.q.trim());
  }
  if (params.language) {
    qs.set("language", params.language);
  }
  if (params.topic_tag_id) {
    qs.set("topic_tag_id", String(params.topic_tag_id));
  }
  if (params.free_tag && params.free_tag.trim()) {
    qs.set("free_tag", params.free_tag.trim());
  }
  if (params.visibility) {
    qs.set("visibility", params.visibility);
  }
  if (params.verified_only) {
    qs.set("verified_only", "true");
  }
  if (params.author_id) {
    qs.set("author_id", String(params.author_id));
  }
  if (params.sort) {
    qs.set("sort", params.sort);
  }
  if (params.include_deleted) {
    qs.set("include_deleted", "true");
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<CodeTemplateListResponse>(`/api/v1/templates${suffix}`, {
    actingOrgId,
    signal,
  });
}

export function fetchCodeTemplateDetail(
  templateId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(`/api/v1/templates/${templateId}`, {
    actingOrgId,
    signal,
  });
}

export function createCodeTemplate(
  payload: CreateCodeTemplatePayload,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>("/api/v1/templates", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function updateCodeTemplate(
  templateId: number,
  payload: UpdateCodeTemplatePayload,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(`/api/v1/templates/${templateId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function softDeleteCodeTemplate(
  templateId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<{ id: number; deleted_at: string }> {
  return apiFetch<{ id: number; deleted_at: string }>(`/api/v1/templates/${templateId}`, {
    method: "DELETE",
    body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
    actingOrgId,
  });
}

export function restoreCodeTemplate(
  templateId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(`/api/v1/templates/${templateId}/restore`, {
    method: "POST",
    body: reason && reason.trim() ? { reason: reason.trim() } : {},
    actingOrgId,
  });
}

export function fetchCodeTemplateRevisions(
  templateId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<CodeTemplateRevisionListResponse> {
  return apiFetch<CodeTemplateRevisionListResponse>(`/api/v1/templates/${templateId}/revisions`, {
    actingOrgId,
    signal,
  });
}

export function rollbackCodeTemplateRevision(
  templateId: number,
  revNo: number,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(
    `/api/v1/templates/${templateId}/revisions/${revNo}/rollback`,
    {
      method: "POST",
      actingOrgId,
    },
  );
}

export function verifyCodeTemplate(
  templateId: number,
  verified: boolean,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(`/api/v1/templates/${templateId}/verify`, {
    method: verified ? "POST" : "DELETE",
    body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
    actingOrgId,
  });
}

export function demoteCodeTemplatePrivate(
  templateId: number,
  reason: string,
  actingOrgId?: number | null,
): Promise<CodeTemplateDetail> {
  return apiFetch<CodeTemplateDetail>(`/api/v1/templates/${templateId}/demote-private`, {
    method: "POST",
    body: { reason },
    actingOrgId,
  });
}

export function toggleCodeTemplateUpvote(
  templateId: number,
  upvote: boolean,
  actingOrgId?: number | null,
): Promise<UpvoteStateResponse> {
  return apiFetch<UpvoteStateResponse>(`/api/v1/templates/${templateId}/upvote`, {
    method: upvote ? "POST" : "DELETE",
    actingOrgId,
  });
}

export function fetchTemplateComments(
  templateId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<TemplateCommentListResponse> {
  return apiFetch<TemplateCommentListResponse>(`/api/v1/templates/${templateId}/comments`, {
    actingOrgId,
    signal,
  });
}

export function createTemplateComment(
  templateId: number,
  payload: { content: string; parent_comment_id?: number | null },
  actingOrgId?: number | null,
): Promise<TemplateCommentItem> {
  return apiFetch<TemplateCommentItem>(`/api/v1/templates/${templateId}/comments`, {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function deleteTemplateComment(
  templateId: number,
  commentId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<{ id: number; template_id: number; deleted_at: string }> {
  return apiFetch<{ id: number; template_id: number; deleted_at: string }>(
    `/api/v1/templates/${templateId}/comments/${commentId}`,
    {
      method: "DELETE",
      body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
      actingOrgId,
    },
  );
}

export function restoreTemplateComment(
  templateId: number,
  commentId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<TemplateCommentItem> {
  return apiFetch<TemplateCommentItem>(
    `/api/v1/templates/${templateId}/comments/${commentId}/restore`,
    {
      method: "POST",
      body: reason && reason.trim() ? { reason: reason.trim() } : {},
      actingOrgId,
    },
  );
}

export function toggleTemplateCommentUpvote(
  templateId: number,
  commentId: number,
  upvote: boolean,
  actingOrgId?: number | null,
): Promise<UpvoteStateResponse> {
  return apiFetch<UpvoteStateResponse>(
    `/api/v1/templates/${templateId}/comments/${commentId}/upvote`,
    {
      method: upvote ? "POST" : "DELETE",
      actingOrgId,
    },
  );
}
