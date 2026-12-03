from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.auth.rbac import get_auth_context, require_super_admin
from app.modules.auth.types import AuthContext
from app.modules.problems.schemas import (
    TopicTagCreateRequest,
    TopicTagSummary,
    TopicTagUpdateRequest,
)
from app.modules.problems.service import (
    create_topic_tag,
    delete_topic_tag,
    list_topic_tags,
    update_topic_tag,
)

router = APIRouter(tags=["topic-tags"])


@router.get("/api/v1/topic-tags", response_model=list[TopicTagSummary])
def get_topic_tags(
    _ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[TopicTagSummary]:
    return list_topic_tags(db)


@router.post("/api/v1/admin/topic-tags", response_model=TopicTagSummary, status_code=201)
def admin_create_topic_tag(
    payload: TopicTagCreateRequest,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TopicTagSummary:
    return create_topic_tag(db, payload)


@router.patch("/api/v1/admin/topic-tags/{tag_id}", response_model=TopicTagSummary)
def admin_update_topic_tag(
    tag_id: int,
    payload: TopicTagUpdateRequest,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TopicTagSummary:
    return update_topic_tag(db, tag_id, payload)


@router.delete("/api/v1/admin/topic-tags/{tag_id}", status_code=204)
def admin_delete_topic_tag(
    tag_id: int,
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> Response:
    delete_topic_tag(db, tag_id)
    return Response(status_code=204)
