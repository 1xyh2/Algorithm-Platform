from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import inspect, select, update
from sqlalchemy.orm import Session

from app.core.clock import get_clock_now
from app.models.org_user import utc_now
from app.models.problem import MediaAsset
from app.modules.problems.asset_storage import AssetStorage

logger = logging.getLogger(__name__)


def sweep_orphan_pending_assets(
    db: Session,
    asset_storage: AssetStorage,
    *,
    now: dt.datetime | None = None,
    max_age_hours: int = 24,
    batch_size: int = 200,
) -> int:
    reference_now = (now or utc_now()).replace(tzinfo=None)
    cutoff = reference_now - dt.timedelta(hours=max_age_hours)

    candidates = db.execute(
        select(MediaAsset.id, MediaAsset.storage_rel_path)
        .where(
            MediaAsset.status == "pending",
            MediaAsset.problem_id.is_(None),
            MediaAsset.attached_target_type.is_(None),
            MediaAsset.created_at < cutoff,
        )
        .order_by(MediaAsset.created_at.asc(), MediaAsset.id.asc())
        .limit(batch_size)
    ).all()

    swept = 0
    for asset_id, storage_rel_path in candidates:
        claim = db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id == asset_id,
                MediaAsset.status == "pending",
                MediaAsset.problem_id.is_(None),
                MediaAsset.attached_target_type.is_(None),
                MediaAsset.created_at < cutoff,
            )
            .values(status="deleted")
        )
        db.commit()
        if claim.rowcount == 1:
            try:
                asset_storage.delete(storage_rel_path)
            except OSError:
                logger.warning(
                    "failed to unlink claimed orphan media asset; will retry on next sweep",
                    extra={"asset_id": asset_id},
                )
                continue
            db.execute(
                update(MediaAsset)
                .where(MediaAsset.id == asset_id, MediaAsset.status == "deleted")
                .values(storage_rel_path="")
            )
            db.commit()
            swept += 1

    retry_rows = db.execute(
        select(MediaAsset.id, MediaAsset.storage_rel_path)
        .where(
            MediaAsset.status == "deleted",
            MediaAsset.storage_rel_path != "",
        )
        .order_by(MediaAsset.id.asc())
        .limit(batch_size)
    ).all()
    for asset_id, storage_rel_path in retry_rows:
        try:
            asset_storage.delete(storage_rel_path)
        except OSError:
            logger.warning(
                "retry unlink of deleted media asset failed",
                extra={"asset_id": asset_id},
            )
            continue
        db.execute(
            update(MediaAsset)
            .where(MediaAsset.id == asset_id, MediaAsset.status == "deleted")
            .values(storage_rel_path="")
        )
        db.commit()
        swept += 1

    return swept


def run_orphan_asset_gc_once(worker_ctx: object) -> None:
    db_engine = getattr(worker_ctx, "db_engine")
    session_factory = getattr(worker_ctx, "session_factory")
    settings = getattr(worker_ctx, "settings")

    if not inspect(db_engine).has_table("media_assets"):
        return

    storage = AssetStorage(settings.assets_dir)
    now = get_clock_now(worker_ctx=worker_ctx)
    total_swept = 0
    with session_factory() as session:
        while True:
            count = sweep_orphan_pending_assets(
                session,
                storage,
                now=now,
                max_age_hours=settings.orphan_asset_max_age_hours,
            )
            total_swept += count
            if count < 200:
                break

    if total_swept > 0:
        logger.info(
            "swept orphan pending media assets",
            extra={"swept_count": total_swept},
        )
