import { apiFetch } from "@/lib/api-client";
import type {
  CreateDiscussionThreadPayload,
  DiscussionCategory,
  DiscussionClassSummary,
  DiscussionReplyItem,
  DiscussionReplyListResponse,
  DiscussionScopeFilter,
  DiscussionSort,
  DiscussionThreadDetail,
  DiscussionThreadListResponse,
  DiscussionUpvoteResponse,
  ModerationLogListResponse,
  ModerationTargetType,
  ProblemDiscussionStatus,
  UpdateDiscussionThreadPayload,
} from "@/lib/discussion-domain";

export interface FetchDiscussionsParams {
  scope_type?: DiscussionScopeFilter;
  problem_id?: number | null;
  problem_code?: string;
  class_id?: number | null;
  category?: DiscussionCategory | "";
  q?: string;
  author_id?: number | null;
  sort?: DiscussionSort;
  include_deleted?: boolean;
  page?: number;
  page_size?: number;
}

export interface FetchModerationLogsParams {
  target_type?: ModerationTargetType | "";
  target_id?: number | null;
  action?: string;
  actor_user_id?: number | null;
  page?: number;
  page_size?: number;
}

export function fetchProblemDiscussionStatus(
  problemCode: string,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ProblemDiscussionStatus> {
  return apiFetch<ProblemDiscussionStatus>(
    `/api/v1/problems/${encodeURIComponent(problemCode)}/discussion-status`,
    { actingOrgId, signal },
  );
}

export function fetchDiscussionClasses(
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DiscussionClassSummary[]> {
  return apiFetch<DiscussionClassSummary[]>("/api/v1/discussions/classes", {
    actingOrgId,
    signal,
  });
}

export function fetchDiscussions(
  params: FetchDiscussionsParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DiscussionThreadListResponse> {
  const qs = new URLSearchParams();
  if (params.scope_type) {
    qs.set("scope_type", params.scope_type);
  }
  if (params.problem_id) {
    qs.set("problem_id", String(params.problem_id));
  }
  if (params.problem_code && params.problem_code.trim()) {
    qs.set("problem_code", params.problem_code.trim());
  }
  if (params.class_id) {
    qs.set("class_id", String(params.class_id));
  }
  if (params.category) {
    qs.set("category", params.category);
  }
  if (params.q && params.q.trim()) {
    qs.set("q", params.q.trim());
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
  return apiFetch<DiscussionThreadListResponse>(`/api/v1/discussions${suffix}`, {
    actingOrgId,
    signal,
  });
}

export function fetchDiscussionDetail(
  threadId: number,
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(`/api/v1/discussions/${threadId}`, {
    actingOrgId,
    signal,
  });
}

export function createDiscussion(
  payload: CreateDiscussionThreadPayload,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>("/api/v1/discussions", {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function updateDiscussion(
  threadId: number,
  payload: UpdateDiscussionThreadPayload,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(`/api/v1/discussions/${threadId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function softDeleteDiscussion(
  threadId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<{ id: number; deleted_at: string }> {
  return apiFetch<{ id: number; deleted_at: string }>(`/api/v1/discussions/${threadId}`, {
    method: "DELETE",
    body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
    actingOrgId,
  });
}

export function restoreDiscussion(
  threadId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(`/api/v1/discussions/${threadId}/restore`, {
    method: "POST",
    body: reason && reason.trim() ? { reason: reason.trim() } : {},
    actingOrgId,
  });
}

export function pinDiscussion(
  threadId: number,
  isPinned: boolean,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(`/api/v1/discussions/${threadId}/pin`, {
    method: "POST",
    body: {
      is_pinned: isPinned,
      reason: reason && reason.trim() ? reason.trim() : null,
    },
    actingOrgId,
  });
}

export function lockDiscussion(
  threadId: number,
  isLocked: boolean,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(`/api/v1/discussions/${threadId}/lock`, {
    method: "POST",
    body: {
      is_locked: isLocked,
      reason: reason && reason.trim() ? reason.trim() : null,
    },
    actingOrgId,
  });
}

export function toggleDiscussionUpvote(
  threadId: number,
  upvote: boolean,
  actingOrgId?: number | null,
): Promise<DiscussionUpvoteResponse> {
  return apiFetch<DiscussionUpvoteResponse>(`/api/v1/discussions/${threadId}/upvote`, {
    method: upvote ? "POST" : "DELETE",
    actingOrgId,
  });
}

export function fetchDiscussionReplies(
  threadId: number,
  options: { include_deleted?: boolean } = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<DiscussionReplyListResponse> {
  const qs = new URLSearchParams();
  if (options.include_deleted) {
    qs.set("include_deleted", "true");
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<DiscussionReplyListResponse>(`/api/v1/discussions/${threadId}/replies${suffix}`, {
    actingOrgId,
    signal,
  });
}

export function createDiscussionReply(
  threadId: number,
  payload: { content: string; parent_reply_id?: number | null },
  actingOrgId?: number | null,
): Promise<DiscussionReplyItem> {
  return apiFetch<DiscussionReplyItem>(`/api/v1/discussions/${threadId}/replies`, {
    method: "POST",
    body: payload,
    actingOrgId,
  });
}

export function updateDiscussionReply(
  threadId: number,
  replyId: number,
  payload: { content: string; expected_updated_at?: string },
  actingOrgId?: number | null,
): Promise<DiscussionReplyItem> {
  return apiFetch<DiscussionReplyItem>(`/api/v1/discussions/${threadId}/replies/${replyId}`, {
    method: "PATCH",
    body: payload,
    actingOrgId,
  });
}

export function softDeleteDiscussionReply(
  threadId: number,
  replyId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<{ id: number; thread_id: number; deleted_at: string; reply_count: number }> {
  return apiFetch<{ id: number; thread_id: number; deleted_at: string; reply_count: number }>(
    `/api/v1/discussions/${threadId}/replies/${replyId}`,
    {
      method: "DELETE",
      body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
      actingOrgId,
    },
  );
}

export function restoreDiscussionReply(
  threadId: number,
  replyId: number,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<DiscussionReplyItem> {
  return apiFetch<DiscussionReplyItem>(
    `/api/v1/discussions/${threadId}/replies/${replyId}/restore`,
    {
      method: "POST",
      body: reason && reason.trim() ? { reason: reason.trim() } : {},
      actingOrgId,
    },
  );
}

export function toggleDiscussionReplyUpvote(
  threadId: number,
  replyId: number,
  upvote: boolean,
  actingOrgId?: number | null,
): Promise<DiscussionUpvoteResponse> {
  return apiFetch<DiscussionUpvoteResponse>(
    `/api/v1/discussions/${threadId}/replies/${replyId}/upvote`,
    {
      method: upvote ? "POST" : "DELETE",
      actingOrgId,
    },
  );
}

export function setDiscussionAcceptedReply(
  threadId: number,
  replyId: number,
  accept: boolean,
  reason?: string | null,
  actingOrgId?: number | null,
): Promise<DiscussionThreadDetail> {
  return apiFetch<DiscussionThreadDetail>(
    `/api/v1/discussions/${threadId}/accept-reply/${replyId}`,
    {
      method: accept ? "POST" : "DELETE",
      body: reason && reason.trim() ? { reason: reason.trim() } : undefined,
      actingOrgId,
    },
  );
}

export function fetchModerationLogs(
  params: FetchModerationLogsParams = {},
  actingOrgId?: number | null,
  signal?: AbortSignal,
): Promise<ModerationLogListResponse> {
  const qs = new URLSearchParams();
  if (params.target_type) {
    qs.set("target_type", params.target_type);
  }
  if (params.target_id) {
    qs.set("target_id", String(params.target_id));
  }
  if (params.action) {
    qs.set("action", params.action);
  }
  if (params.actor_user_id) {
    qs.set("actor_user_id", String(params.actor_user_id));
  }
  if (params.page) {
    qs.set("page", String(params.page));
  }
  if (params.page_size) {
    qs.set("page_size", String(params.page_size));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<ModerationLogListResponse>(`/api/v1/moderation/logs${suffix}`, {
    actingOrgId,
    signal,
  });
}
