from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field


class TemplateAuthorSummary(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    status: str


class TemplateTopicTagItem(BaseModel):
    id: int
    slug: str
    name: str


class CodeTemplateSummary(BaseModel):
    id: int
    org_id: int
    title: str
    language: str
    notes_excerpt: str | None = None
    topic_tags: list[TemplateTopicTagItem]
    free_tags: list[str]
    visibility: Literal["org_shared", "private"]
    is_verified: bool
    verified_by: int | None = None
    verified_at: dt.datetime | None = None
    current_revision_no: int
    upvote_count: int
    my_upvoted: bool = False
    comment_count: int = 0
    author: TemplateAuthorSummary
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class CodeTemplateListResponse(BaseModel):
    items: list[CodeTemplateSummary]
    total: int
    page: int
    page_size: int


class CodeTemplateDetailResponse(BaseModel):
    id: int
    org_id: int
    title: str
    language: str
    code: str
    notes: str | None = None
    topic_tags: list[TemplateTopicTagItem]
    free_tags: list[str]
    visibility: Literal["org_shared", "private"]
    is_verified: bool
    verified_by: int | None = None
    verified_by_display_name: str | None = None
    verified_at: dt.datetime | None = None
    current_revision_no: int
    revision_count: int
    upvote_count: int
    my_upvoted: bool = False
    comment_count: int = 0
    author: TemplateAuthorSummary
    deleted_at: dt.datetime | None = None
    deleted_by: int | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_edit: bool = False
    can_delete: bool = False
    can_verify: bool = False
    can_demote: bool = False
    can_restore: bool = False


class CreateCodeTemplateRequest(BaseModel):
    title: str
    language: str
    code: str
    notes: str | None = None
    topic_tag_ids: list[int] = Field(default_factory=list)
    free_tags: list[str] = Field(default_factory=list)
    visibility: str = "private"
    change_note: str | None = None


class UpdateCodeTemplateRequest(BaseModel):
    title: str | None = None
    language: str | None = None
    code: str | None = None
    notes: str | None = None
    clear_notes: bool = False
    topic_tag_ids: list[int] | None = None
    free_tags: list[str] | None = None
    visibility: str | None = None
    change_note: str | None = None
    expected_updated_at: dt.datetime | None = None


class CodeTemplateRevisionItem(BaseModel):
    id: int
    template_id: int
    revision_no: int
    editor: TemplateAuthorSummary
    title: str
    language: str
    code: str
    notes: str | None = None
    change_note: str | None = None
    created_at: dt.datetime


class CodeTemplateRevisionListResponse(BaseModel):
    template_id: int
    current_revision_no: int
    items: list[CodeTemplateRevisionItem]


class OptionalReasonRequest(BaseModel):
    reason: str | None = None


class DemoteTemplatePrivateRequest(BaseModel):
    reason: str


class UpvoteStateResponse(BaseModel):
    target_type: Literal["code_template", "template_comment"]
    target_id: int
    upvoted: bool
    upvote_count: int


class CreateTemplateCommentRequest(BaseModel):
    content: str
    parent_comment_id: int | None = None


class TemplateCommentReplyItem(BaseModel):
    id: int
    template_id: int
    root_comment_id: int
    author: TemplateAuthorSummary
    reply_to_user: TemplateAuthorSummary | None = None
    content: str
    upvote_count: int
    my_upvoted: bool = False
    is_deleted: bool = False
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_delete: bool = False
    can_restore: bool = False


class TemplateCommentItem(BaseModel):
    id: int
    template_id: int
    root_comment_id: int | None = None
    author: TemplateAuthorSummary
    reply_to_user: TemplateAuthorSummary | None = None
    content: str
    upvote_count: int
    my_upvoted: bool = False
    is_deleted: bool = False
    deleted_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime
    can_delete: bool = False
    can_restore: bool = False
    replies: list[TemplateCommentReplyItem] = Field(default_factory=list)


class TemplateCommentListResponse(BaseModel):
    template_id: int
    total_active_count: int
    items: list[TemplateCommentItem]
