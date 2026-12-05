from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.community import (
    CONTENT_UPVOTE_TARGET_TYPES,
    MODERATION_ACTIONS,
    MODERATION_TARGET_TYPES,
    CodeTemplate,
    ContentUpvote,
    DiscussionReply,
    DiscussionThread,
    ModerationLog,
    TemplateComment,
)
from app.models.org_user import User, utc_now
from app.modules.orgs.quotas import is_mysql_session

_UPVOTE_TARGET_MODELS: dict[str, Any] = {
    "code_template": CodeTemplate,
    "template_comment": TemplateComment,
    "discussion_thread": DiscussionThread,
    "discussion_reply": DiscussionReply,
}


def record_moderation_log(
    db: Session,
    *,
    org_id: int,
    actor_user_id: int,
    action: str,
    target_type: str,
    target_id: int,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    created_at: dt.datetime | None = None,
) -> ModerationLog:
    if target_type not in MODERATION_TARGET_TYPES:
        raise ValueError(f"Unsupported moderation target_type: {target_type!r}")
    if action not in MODERATION_ACTIONS:
        raise ValueError(f"Unsupported moderation action: {action!r}")

    normalized_reason: str | None = None
    if reason is not None:
        trimmed = reason.strip()
        if trimmed:
            normalized_reason = trimmed[:500]

    row = ModerationLog(
        org_id=org_id,
        actor_user_id=actor_user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        reason=normalized_reason,
        metadata_json=dict(metadata or {}),
        created_at=created_at or utc_now(),
    )
    db.add(row)
    return row


def toggle_content_upvote(
    db: Session,
    *,
    org_id: int,
    user_id: int,
    target_type: str,
    target_id: int,
    upvote: bool,
    now_utc: dt.datetime | None = None,
) -> tuple[bool, int]:
    if target_type not in CONTENT_UPVOTE_TARGET_TYPES:
        raise ValueError(f"Unsupported upvote target_type: {target_type!r}")

    model_cls = _UPVOTE_TARGET_MODELS[target_type]
    mysql = is_mysql_session(db)
    if upvote:
        inserted = False
        created_ts = now_utc or utc_now()
        if mysql:
            res = db.execute(
                mysql_insert(ContentUpvote)
                .prefix_with("IGNORE")
                .values(
                    target_type=target_type,
                    target_id=target_id,
                    user_id=user_id,
                    org_id=org_id,
                    created_at=created_ts,
                )
            )
            inserted = bool(res.rowcount and res.rowcount > 0)
        else:
            try:
                with db.begin_nested():
                    db.add(
                        ContentUpvote(
                            target_type=target_type,
                            target_id=target_id,
                            user_id=user_id,
                            org_id=org_id,
                            created_at=created_ts,
                        )
                    )
                    db.flush()
                    inserted = True
            except IntegrityError:
                inserted = False

        if inserted:
            db.execute(
                update(model_cls)
                .where(model_cls.id == target_id)
                .values(upvote_count=model_cls.upvote_count + 1)
            )
            db.flush()
    else:
        deleted = db.execute(
            delete(ContentUpvote).where(
                ContentUpvote.target_type == target_type,
                ContentUpvote.target_id == target_id,
                ContentUpvote.user_id == user_id,
            )
        )
        if deleted.rowcount > 0:
            db.execute(
                update(model_cls)
                .where(model_cls.id == target_id)
                .values(
                    upvote_count=case(
                        (model_cls.upvote_count > 0, model_cls.upvote_count - 1),
                        else_=0,
                    )
                )
            )
            db.flush()

    count_stmt = select(model_cls.upvote_count).where(model_cls.id == target_id)
    if mysql:
        count_stmt = count_stmt.with_for_update(read=True)
    count = db.execute(count_stmt).scalar_one()
    return upvote, int(count)


def get_user_upvoted_target_ids(
    db: Session,
    *,
    org_id: int,
    user_id: int,
    target_type: str,
    target_ids: list[int] | tuple[int, ...],
) -> set[int]:
    if not target_ids:
        return set()
    rows = db.execute(
        select(ContentUpvote.target_id).where(
            ContentUpvote.org_id == org_id,
            ContentUpvote.user_id == user_id,
            ContentUpvote.target_type == target_type,
            ContentUpvote.target_id.in_(target_ids),
        )
    ).scalars().all()
    return {int(row) for row in rows}


def list_moderation_logs(
    db: Session,
    *,
    org_id: int,
    target_type: str | None = None,
    target_id: int | None = None,
    action: str | None = None,
    actor_user_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[tuple[ModerationLog, User | None]], int]:
    filters: list[Any] = [ModerationLog.org_id == org_id]
    if target_type:
        filters.append(ModerationLog.target_type == target_type)
    if target_id is not None:
        filters.append(ModerationLog.target_id == target_id)
    if action:
        filters.append(ModerationLog.action == action)
    if actor_user_id is not None:
        filters.append(ModerationLog.actor_user_id == actor_user_id)

    total = int(
        db.execute(
            select(func.count(ModerationLog.id)).where(*filters)
        ).scalar_one()
    )
    offset = (page - 1) * page_size
    rows = db.execute(
        select(ModerationLog, User)
        .outerjoin(User, User.id == ModerationLog.actor_user_id)
        .where(*filters)
        .order_by(ModerationLog.created_at.desc(), ModerationLog.id.desc())
        .offset(offset)
        .limit(page_size)
    ).all()
    return [(row[0], row[1]) for row in rows], total
