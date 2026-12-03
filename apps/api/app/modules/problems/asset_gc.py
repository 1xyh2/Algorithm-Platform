from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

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

    orphans = (
        db.execute(
            select(MediaAsset)
            .where(
                MediaAsset.status == "pending",
                MediaAsset.created_at < cutoff,
            )
            .order_by(MediaAsset.created_at.asc(), MediaAsset.id.asc())
            .limit(batch_size)
        )
        .scalars()
        .all()
    )

    swept = 0
    for asset in orphans:
        asset_storage.delete(asset.storage_rel_path)
        asset.status = "deleted"
        swept += 1

    if swept > 0:
        db.commit()
    return swept


def run_orphan_asset_gc_once(worker_ctx: object) -> None:
    db_engine = getattr(worker_ctx, "db_engine")
    session_factory = getattr(worker_ctx, "session_factory")
    settings = getattr(worker_ctx, "settings")

    if not inspect(db_engine).has_table("media_assets"):
        return

    storage = AssetStorage(settings.assets_dir)
    total_swept = 0
    with session_factory() as session:
        while True:
            count = sweep_orphan_pending_assets(
                session,
                storage,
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
