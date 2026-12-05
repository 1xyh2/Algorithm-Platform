from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field


class DiscussionAuthorSummary(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    status: str


class DiscussionProblemSummary(BaseModel):
    id: int
    problem_code: str
    title: str


class DiscussionClassSummary(BaseModel):
    id: int
    name: str
    status: str


class ProblemDiscussionStatusResponse(BaseModel):
    problem_id: int
    problem_code: str
    locked_by_active_contest: bool
    message: str | None = None


class DiscussionThreadSummary(BaseModel):
    id: int
    org_id: int
    scope_type: Literal["problem", "org_forum"]
    problem_id: int | None = None
    problem: DiscussionProblemSummary | None = None
    class_id: int | None = None
    classroom: DiscussionClassSummary | None = None
    category: Literal["qa", "solution", "share", "announcement"]
    title: str
    content_excerpt: str
    is_pinned: bool
    is_locked: bool
    accepted_reply_id: int | None = None
    reply_count: int
    upvote_count: int
    my_upvoted: bool = False
    locked_by_active_contest: bool = False
    author: DiscussionAuthorSummary
    last_activity_at: dt.datetime
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class DiscussionThreadListResponse(BaseModel):
    items: list[DiscussionThreadSummary]
    total: int
    page: int
    page_size: int
    locked_by_active_contest: bool = False
    lock_message: str | None = None


class DiscussionThreadDetailResponse(BaseModel):
    id: int
    org_id: int
    scope_type: Literal["problem", "org_forum"]
    problem_id: int | None = None
    problem: DiscussionProblemSummary | None = None
    class_id: int | None = None
    classroom: DiscussionClassSummary | None = None
    category: Literal["qa", "solution", "share", "announcement"]
    title: str
    content: str
    is_pinned: bool
    is_locked: bool
    accepted_reply_id: int | None = None
    reply_count: int
    upvote_count: int
    my_upvoted: bool = False
    locked_by_active_contest: bool = False
    lock_message: str | None = None
    author: DiscussionAuthorSummary
    last_activity_at: dt.datetime
    deleted_at: dt.datetime | None = None
    deleted_by: int | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_edit: bool = False
    can_delete: bool = False
    can_reply: bool = False
    can_pin: bool = False
    can_lock: bool = False
    can_accept_reply: bool = False
    can_restore: bool = False


class CreateDiscussionThreadRequest(BaseModel):
    scope_type: str
    problem_id: int | None = None
    problem_code: str | None = None
    class_id: int | None = None
    category: str = "qa"
    title: str
    content: str


class UpdateDiscussionThreadRequest(BaseModel):
    title: str | None = None
    content: str | None = None
    category: str | None = None
    class_id: int | None = None
    clear_class: bool = False
    expected_updated_at: dt.datetime | None = None


class DiscussionReplyChildItem(BaseModel):
    id: int
    thread_id: int
    root_reply_id: int
    author: DiscussionAuthorSummary
    reply_to_user: DiscussionAuthorSummary | None = None
    content: str
    upvote_count: int
    my_upvoted: bool = False
    is_accepted: bool = False
    is_deleted: bool = False
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_edit: bool = False
    can_delete: bool = False
    can_restore: bool = False
    can_accept: bool = False


class DiscussionReplyItem(BaseModel):
    id: int
    thread_id: int
    root_reply_id: int | None = None
    author: DiscussionAuthorSummary
    reply_to_user: DiscussionAuthorSummary | None = None
    content: str
    upvote_count: int
    my_upvoted: bool = False
    is_accepted: bool = False
    is_deleted: bool = False
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_edit: bool = False
    can_delete: bool = False
    can_restore: bool = False
    can_accept: bool = False
    replies: list[DiscussionReplyChildItem] = Field(default_factory=list)


class DiscussionReplyListResponse(BaseModel):
    thread_id: int
    accepted_reply_id: int | None = None
    total_active_count: int
    items: list[DiscussionReplyItem]


class CreateDiscussionReplyRequest(BaseModel):
    content: str
    parent_reply_id: int | None = None


class UpdateDiscussionReplyRequest(BaseModel):
    content: str
    expected_updated_at: dt.datetime | None = None


class PinThreadRequest(BaseModel):
    is_pinned: bool
    reason: str | None = None


class LockThreadRequest(BaseModel):
    is_locked: bool
    reason: str | None = None


class OptionalReasonRequest(BaseModel):
    reason: str | None = None


class DiscussionUpvoteResponse(BaseModel):
    target_type: Literal["discussion_thread", "discussion_reply"]
    target_id: int
    upvoted: bool
    upvote_count: int
