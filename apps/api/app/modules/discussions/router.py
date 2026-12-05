from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.db import get_db
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import require_org_scope
from app.modules.auth.types import OrgScopedAuthContext, Role
from app.modules.discussions.schemas import (
    CreateDiscussionReplyRequest,
    CreateDiscussionThreadRequest,
    DiscussionClassSummary,
    DiscussionReplyItem,
    DiscussionReplyListResponse,
    DiscussionThreadDetailResponse,
    DiscussionThreadListResponse,
    DiscussionUpvoteResponse,
    LockThreadRequest,
    OptionalReasonRequest,
    PinThreadRequest,
    ProblemDiscussionStatusResponse,
    UpdateDiscussionReplyRequest,
    UpdateDiscussionThreadRequest,
)
from app.modules.discussions.service import (
    create_discussion_reply,
    create_discussion_thread,
    enforce_not_in_exam_mode,
    get_discussion_thread_detail,
    get_problem_discussion_status,
    list_discussion_classes,
    list_discussion_replies,
    list_discussion_threads,
    register_discussion_asset_authorizers,
    restore_discussion_reply,
    restore_discussion_thread,
    set_discussion_accepted_reply,
    set_discussion_thread_locked,
    set_discussion_thread_pinned,
    soft_delete_discussion_reply,
    soft_delete_discussion_thread,
    toggle_discussion_reply_upvote,
    toggle_discussion_thread_upvote,
    update_discussion_reply,
    update_discussion_thread,
)

register_discussion_asset_authorizers()

router = APIRouter(tags=["discussions"])


def _require_discussion_org_scope(min_role: Role) -> Callable[..., OrgScopedAuthContext]:
    def _dependency(
        scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.STUDENT)),
        db: Session = Depends(get_db),
        now_utc: dt.datetime = Depends(get_now),
    ) -> OrgScopedAuthContext:
        enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
        if not scoped.auth.has_role_at_least(min_role):
            raise ApiError(403, "FORBIDDEN", "Insufficient permissions for this resource")
        return scoped

    return _dependency


def _pick_reason(query_reason: str | None, body: OptionalReasonRequest | None) -> str | None:
    if body is not None and body.reason is not None and body.reason.strip():
        return body.reason
    return query_reason


@router.get(
    "/api/v1/problems/{problem_code}/discussion-status",
    response_model=ProblemDiscussionStatusResponse,
)
def get_problem_discussion_status_endpoint(
    problem_code: str,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDiscussionStatusResponse:
    return get_problem_discussion_status(
        db,
        scoped=scoped,
        problem_code=problem_code,
        now_utc=now_utc,
    )


@router.get("/api/v1/discussions/classes", response_model=list[DiscussionClassSummary])
def get_discussion_classes_endpoint(
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> list[DiscussionClassSummary]:
    return list_discussion_classes(db, scoped=scoped, now_utc=now_utc)


@router.get("/api/v1/discussions", response_model=DiscussionThreadListResponse)
def get_discussions(
    scope_type: str = Query(default="all"),
    problem_id: int | None = Query(default=None, ge=1),
    problem_code: str | None = Query(default=None),
    class_id: int | None = Query(default=None, ge=1),
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    author_id: int | None = Query(default=None, ge=1),
    sort: str = Query(default="activity"),
    include_deleted: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadListResponse:
    return list_discussion_threads(
        db,
        scoped=scoped,
        now_utc=now_utc,
        scope_type=scope_type,
        problem_id=problem_id,
        problem_code=problem_code,
        class_id=class_id,
        category=category,
        q=q,
        author_id=author_id,
        sort=sort,
        include_deleted=include_deleted,
        page=page,
        page_size=page_size,
    )


@router.post("/api/v1/discussions", response_model=DiscussionThreadDetailResponse, status_code=201)
def post_discussion(
    payload: CreateDiscussionThreadRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return create_discussion_thread(db, scoped=scoped, payload=payload, now_utc=now_utc)


@router.get("/api/v1/discussions/{thread_id}", response_model=DiscussionThreadDetailResponse)
def get_discussion(
    thread_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return get_discussion_thread_detail(db, scoped=scoped, thread_id=thread_id, now_utc=now_utc)


@router.patch("/api/v1/discussions/{thread_id}", response_model=DiscussionThreadDetailResponse)
def patch_discussion(
    thread_id: int,
    payload: UpdateDiscussionThreadRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return update_discussion_thread(
        db,
        scoped=scoped,
        thread_id=thread_id,
        payload=payload,
        now_utc=now_utc,
    )


@router.delete("/api/v1/discussions/{thread_id}")
def delete_discussion(
    thread_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> dict[str, Any]:
    return soft_delete_discussion_thread(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/restore",
    response_model=DiscussionThreadDetailResponse,
)
def post_restore_discussion(
    thread_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return restore_discussion_thread(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/pin",
    response_model=DiscussionThreadDetailResponse,
)
def post_pin_discussion(
    thread_id: int,
    payload: PinThreadRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return set_discussion_thread_pinned(
        db,
        scoped=scoped,
        thread_id=thread_id,
        is_pinned=payload.is_pinned,
        reason=payload.reason,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/lock",
    response_model=DiscussionThreadDetailResponse,
)
def post_lock_discussion(
    thread_id: int,
    payload: LockThreadRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return set_discussion_thread_locked(
        db,
        scoped=scoped,
        thread_id=thread_id,
        is_locked=payload.is_locked,
        reason=payload.reason,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/accept-reply/{reply_id}",
    response_model=DiscussionThreadDetailResponse,
)
def post_accept_reply(
    thread_id: int,
    reply_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return set_discussion_accepted_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        accept=True,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.delete(
    "/api/v1/discussions/{thread_id}/accept-reply/{reply_id}",
    response_model=DiscussionThreadDetailResponse,
)
def delete_accept_reply(
    thread_id: int,
    reply_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionThreadDetailResponse:
    return set_discussion_accepted_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        accept=False,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/upvote",
    response_model=DiscussionUpvoteResponse,
)
def post_upvote_discussion(
    thread_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionUpvoteResponse:
    return toggle_discussion_thread_upvote(
        db,
        scoped=scoped,
        thread_id=thread_id,
        upvote=True,
        now_utc=now_utc,
    )


@router.delete(
    "/api/v1/discussions/{thread_id}/upvote",
    response_model=DiscussionUpvoteResponse,
)
def delete_upvote_discussion(
    thread_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionUpvoteResponse:
    return toggle_discussion_thread_upvote(
        db,
        scoped=scoped,
        thread_id=thread_id,
        upvote=False,
        now_utc=now_utc,
    )


@router.get(
    "/api/v1/discussions/{thread_id}/replies",
    response_model=DiscussionReplyListResponse,
)
def get_discussion_replies(
    thread_id: int,
    include_deleted: bool = Query(default=False),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionReplyListResponse:
    return list_discussion_replies(
        db,
        scoped=scoped,
        thread_id=thread_id,
        include_deleted=include_deleted,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/replies",
    response_model=DiscussionReplyItem,
    status_code=201,
)
def post_discussion_reply(
    thread_id: int,
    payload: CreateDiscussionReplyRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionReplyItem:
    return create_discussion_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        payload=payload,
        now_utc=now_utc,
    )


@router.patch(
    "/api/v1/discussions/{thread_id}/replies/{reply_id}",
    response_model=DiscussionReplyItem,
)
def patch_discussion_reply(
    thread_id: int,
    reply_id: int,
    payload: UpdateDiscussionReplyRequest,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionReplyItem:
    return update_discussion_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        payload=payload,
        now_utc=now_utc,
    )


@router.delete("/api/v1/discussions/{thread_id}/replies/{reply_id}")
def delete_discussion_reply(
    thread_id: int,
    reply_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> dict[str, Any]:
    return soft_delete_discussion_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/replies/{reply_id}/restore",
    response_model=DiscussionReplyItem,
)
def post_restore_discussion_reply(
    thread_id: int,
    reply_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionReplyItem:
    return restore_discussion_reply(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/discussions/{thread_id}/replies/{reply_id}/upvote",
    response_model=DiscussionUpvoteResponse,
)
def post_upvote_discussion_reply(
    thread_id: int,
    reply_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionUpvoteResponse:
    return toggle_discussion_reply_upvote(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        upvote=True,
        now_utc=now_utc,
    )


@router.delete(
    "/api/v1/discussions/{thread_id}/replies/{reply_id}/upvote",
    response_model=DiscussionUpvoteResponse,
)
def delete_upvote_discussion_reply(
    thread_id: int,
    reply_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_discussion_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> DiscussionUpvoteResponse:
    return toggle_discussion_reply_upvote(
        db,
        scoped=scoped,
        thread_id=thread_id,
        reply_id=reply_id,
        upvote=False,
        now_utc=now_utc,
    )
