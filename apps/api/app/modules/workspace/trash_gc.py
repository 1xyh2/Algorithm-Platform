from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import delete, exists, inspect, select
from sqlalchemy.orm import Session, aliased

from app.models.org_user import User, utc_now
from app.models.workspace import WorkspaceNode

logger = logging.getLogger(__name__)


def purge_expired_trash_nodes(
    db: Session,
    *,
    now: dt.datetime | None = None,
    retention_days: int = 30,
    batch_size: int = 200,
) -> int:
    if batch_size <= 0:
        return 0

    reference_now = (now or utc_now()).replace(tzinfo=None)
    cutoff = reference_now - dt.timedelta(days=retention_days)
    child_alias = aliased(WorkspaceNode)

    user_ids = list(
        db.execute(
            select(WorkspaceNode.user_id)
            .where(
                WorkspaceNode.deleted_at.is_not(None),
                WorkspaceNode.deleted_at < cutoff,
            )
            .distinct()
            .order_by(WorkspaceNode.user_id.asc())
            .limit(batch_size)
        )
        .scalars()
        .all()
    )

    total_purged = 0
    for uid in user_ids:
        if total_purged >= batch_size:
            break
        if db.in_transaction():
            db.rollback()
        db.expire_all()
        db.execute(select(User.id).where(User.id == uid).with_for_update()).scalar_one_or_none()

        while total_purged < batch_size:
            remaining = batch_size - total_purged
            leaf_ids = list(
                db.execute(
                    select(WorkspaceNode.id)
                    .where(
                        WorkspaceNode.user_id == uid,
                        WorkspaceNode.deleted_at.is_not(None),
                        WorkspaceNode.deleted_at < cutoff,
                        ~exists(
                            select(child_alias.id).where(child_alias.parent_id == WorkspaceNode.id)
                        ),
                    )
                    .order_by(WorkspaceNode.deleted_at.asc(), WorkspaceNode.id.asc())
                    .limit(remaining)
                )
                .scalars()
                .all()
            )
            if not leaf_ids:
                break

            result = db.execute(
                delete(WorkspaceNode).where(
                    WorkspaceNode.user_id == uid,
                    WorkspaceNode.id.in_(leaf_ids),
                    WorkspaceNode.deleted_at.is_not(None),
                    WorkspaceNode.deleted_at < cutoff,
                )
            )
            deleted_now = int(result.rowcount or 0)
            if deleted_now <= 0:
                break
            total_purged += deleted_now

        db.commit()

    return total_purged


def run_workspace_trash_gc_once(worker_ctx: object) -> None:
    db_engine = getattr(worker_ctx, "db_engine")
    session_factory = getattr(worker_ctx, "session_factory")
    settings = getattr(worker_ctx, "settings")

    if not inspect(db_engine).has_table("workspace_nodes"):
        return

    total_purged = 0
    with session_factory() as session:
        while True:
            purged = purge_expired_trash_nodes(
                session,
                retention_days=settings.workspace_trash_retention_days,
                batch_size=200,
            )
            total_purged += purged
            if purged < 200:
                break

    if total_purged > 0:
        logger.info(
            "purged expired workspace trash nodes",
            extra={"purged_count": total_purged},
        )
