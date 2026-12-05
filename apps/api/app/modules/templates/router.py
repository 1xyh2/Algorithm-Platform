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
from app.modules.templates.schemas import (
    CodeTemplateDetailResponse,
    CodeTemplateListResponse,
    CodeTemplateRevisionListResponse,
    CreateCodeTemplateRequest,
    CreateTemplateCommentRequest,
    DemoteTemplatePrivateRequest,
    OptionalReasonRequest,
    TemplateCommentItem,
    TemplateCommentListResponse,
    UpdateCodeTemplateRequest,
    UpvoteStateResponse,
)
from app.modules.templates.service import (
    create_code_template,
    create_template_comment,
    demote_code_template_private,
    enforce_not_in_exam_mode,
    get_code_template_detail,
    list_code_template_revisions,
    list_code_templates,
    list_template_comments,
    register_template_asset_authorizers,
    restore_code_template,
    restore_template_comment,
    rollback_code_template_revision,
    set_code_template_verified,
    soft_delete_code_template,
    soft_delete_template_comment,
    toggle_code_template_upvote,
    toggle_template_comment_upvote,
    update_code_template,
)

register_template_asset_authorizers()

router = APIRouter(prefix="/api/v1/templates", tags=["code-templates"])


def _require_template_org_scope(min_role: Role) -> Callable[..., OrgScopedAuthContext]:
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


@router.get("", response_model=CodeTemplateListResponse)
def get_templates(
    q: str | None = Query(default=None),
    language: str | None = Query(default=None),
    topic_tag_id: int | None = Query(default=None, ge=1),
    free_tag: str | None = Query(default=None),
    visibility: str = Query(default="all"),
    verified_only: bool = Query(default=False),
    author_id: int | None = Query(default=None, ge=1),
    sort: str = Query(default="updated"),
    include_deleted: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateListResponse:
    return list_code_templates(
        db,
        scoped=scoped,
        now_utc=now_utc,
        q=q,
        language=language,
        topic_tag_id=topic_tag_id,
        free_tag=free_tag,
        visibility=visibility,
        verified_only=verified_only,
        author_id=author_id,
        sort=sort,
        include_deleted=include_deleted,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=CodeTemplateDetailResponse, status_code=201)
def post_template(
    payload: CreateCodeTemplateRequest,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return create_code_template(db, scoped=scoped, payload=payload, now_utc=now_utc)


@router.get("/{template_id}", response_model=CodeTemplateDetailResponse)
def get_template(
    template_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return get_code_template_detail(db, scoped=scoped, template_id=template_id, now_utc=now_utc)


@router.patch("/{template_id}", response_model=CodeTemplateDetailResponse)
def patch_template(
    template_id: int,
    payload: UpdateCodeTemplateRequest,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return update_code_template(
        db,
        scoped=scoped,
        template_id=template_id,
        payload=payload,
        now_utc=now_utc,
    )


@router.delete("/{template_id}")
def delete_template(
    template_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> dict[str, Any]:
    return soft_delete_code_template(
        db,
        scoped=scoped,
        template_id=template_id,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post("/{template_id}/restore", response_model=CodeTemplateDetailResponse)
def post_restore_template(
    template_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return restore_code_template(
        db,
        scoped=scoped,
        template_id=template_id,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.get("/{template_id}/revisions", response_model=CodeTemplateRevisionListResponse)
def get_template_revisions(
    template_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateRevisionListResponse:
    return list_code_template_revisions(
        db,
        scoped=scoped,
        template_id=template_id,
        now_utc=now_utc,
    )


@router.post(
    "/{template_id}/revisions/{rev_no}/rollback",
    response_model=CodeTemplateDetailResponse,
)
def post_rollback_template_revision(
    template_id: int,
    rev_no: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return rollback_code_template_revision(
        db,
        scoped=scoped,
        template_id=template_id,
        revision_no=rev_no,
        now_utc=now_utc,
    )


@router.post("/{template_id}/verify", response_model=CodeTemplateDetailResponse)
def post_verify_template(
    template_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return set_code_template_verified(
        db,
        scoped=scoped,
        template_id=template_id,
        verified=True,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.delete("/{template_id}/verify", response_model=CodeTemplateDetailResponse)
def delete_verify_template(
    template_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return set_code_template_verified(
        db,
        scoped=scoped,
        template_id=template_id,
        verified=False,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post("/{template_id}/demote-private", response_model=CodeTemplateDetailResponse)
def post_demote_template_private(
    template_id: int,
    payload: DemoteTemplatePrivateRequest,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> CodeTemplateDetailResponse:
    return demote_code_template_private(
        db,
        scoped=scoped,
        template_id=template_id,
        reason=payload.reason,
        now_utc=now_utc,
    )


@router.post("/{template_id}/upvote", response_model=UpvoteStateResponse)
def post_upvote_template(
    template_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> UpvoteStateResponse:
    return toggle_code_template_upvote(
        db,
        scoped=scoped,
        template_id=template_id,
        upvote=True,
        now_utc=now_utc,
    )


@router.delete("/{template_id}/upvote", response_model=UpvoteStateResponse)
def delete_upvote_template(
    template_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> UpvoteStateResponse:
    return toggle_code_template_upvote(
        db,
        scoped=scoped,
        template_id=template_id,
        upvote=False,
        now_utc=now_utc,
    )


@router.get("/{template_id}/comments", response_model=TemplateCommentListResponse)
def get_comments(
    template_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TemplateCommentListResponse:
    return list_template_comments(db, scoped=scoped, template_id=template_id, now_utc=now_utc)


@router.post("/{template_id}/comments", response_model=TemplateCommentItem, status_code=201)
def post_comment(
    template_id: int,
    payload: CreateTemplateCommentRequest,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TemplateCommentItem:
    return create_template_comment(
        db,
        scoped=scoped,
        template_id=template_id,
        payload=payload,
        now_utc=now_utc,
    )


@router.delete("/{template_id}/comments/{comment_id}")
def delete_comment(
    template_id: int,
    comment_id: int,
    reason: str | None = Query(default=None),
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> dict[str, Any]:
    return soft_delete_template_comment(
        db,
        scoped=scoped,
        template_id=template_id,
        comment_id=comment_id,
        reason=_pick_reason(reason, body),
        now_utc=now_utc,
    )


@router.post(
    "/{template_id}/comments/{comment_id}/restore",
    response_model=TemplateCommentItem,
)
def post_restore_comment(
    template_id: int,
    comment_id: int,
    body: OptionalReasonRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TemplateCommentItem:
    return restore_template_comment(
        db,
        scoped=scoped,
        template_id=template_id,
        comment_id=comment_id,
        reason=body.reason if body is not None else None,
        now_utc=now_utc,
    )


@router.post(
    "/{template_id}/comments/{comment_id}/upvote",
    response_model=UpvoteStateResponse,
)
def post_upvote_comment(
    template_id: int,
    comment_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> UpvoteStateResponse:
    return toggle_template_comment_upvote(
        db,
        scoped=scoped,
        template_id=template_id,
        comment_id=comment_id,
        upvote=True,
        now_utc=now_utc,
    )


@router.delete(
    "/{template_id}/comments/{comment_id}/upvote",
    response_model=UpvoteStateResponse,
)
def delete_upvote_comment(
    template_id: int,
    comment_id: int,
    scoped: OrgScopedAuthContext = Depends(_require_template_org_scope(Role.STUDENT)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> UpvoteStateResponse:
    return toggle_template_comment_upvote(
        db,
        scoped=scoped,
        template_id=template_id,
        comment_id=comment_id,
        upvote=False,
        now_utc=now_utc,
    )
