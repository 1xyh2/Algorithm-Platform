from __future__ import annotations

import datetime as dt
import logging

from redis import Redis
from sqlalchemy import delete, inspect, select
from sqlalchemy.orm import Session

from app.core.clock import get_clock_now, normalize_utc_naive
from app.models.live_session import LiveSession, LiveWhiteboardSnapshot
from app.models.org_user import utc_now
from app.modules.live_sessions.redis_store import SyncLiveSessionStore
from app.modules.live_sessions.service import end_live_session_internal
from app.modules.orgs.quotas import is_mysql_session

logger = logging.getLogger(__name__)


def sweep_stale_live_sessions(
    db: Session,
    redis_realtime: Redis | None,
    *,
    now: dt.datetime | None = None,
    max_duration_seconds: int = 4 * 3600,
    teacher_idle_seconds: int = 30 * 60,
    retention_days: int = 30,
    batch_size: int = 100,
) -> list[tuple[str, str]]:
    reference_now = normalize_utc_naive(now) if now is not None else normalize_utc_naive(utc_now())
    max_duration_cutoff = reference_now - dt.timedelta(seconds=max_duration_seconds)
    teacher_idle_cutoff = reference_now - dt.timedelta(seconds=teacher_idle_seconds)

    candidates = (
        db.execute(
            select(LiveSession.id)
            .where(LiveSession.status == "active")
            .order_by(LiveSession.started_at.asc(), LiveSession.id.asc())
            .limit(batch_size)
        )
        .scalars()
        .all()
    )
    if not candidates:
        return []

    store = SyncLiveSessionStore(redis_realtime) if redis_realtime is not None else None
    ended: list[tuple[str, str]] = []

    for session_id in candidates:
        stmt = (
            select(LiveSession)
            .where(LiveSession.id == session_id)
            .execution_options(populate_existing=True)
        )
        if is_mysql_session(db):
            stmt = stmt.with_for_update()
        sess = db.execute(stmt).scalar_one_or_none()
        if sess is None or sess.status != "active":
            db.rollback()
            continue

        reason: str | None = None
        if sess.started_at <= max_duration_cutoff:
            reason = "timeout_4h"
        elif sess.last_teacher_seen_at <= teacher_idle_cutoff:
            online_teachers = 0
            if store is not None:
                try:
                    online_teachers = store.count_online_teachers(sess.public_id)
                except Exception:
                    online_teachers = 0
            if online_teachers == 0:
                reason = "teacher_idle_30m"

        if reason is None:
            db.rollback()
            continue

        already_ended, _snap_id = end_live_session_internal(
            db,
            session=sess,
            end_reason=reason,
            ended_by_user_id=None,
            redis_realtime=redis_realtime,
            retention_days=retention_days,
            now_utc=reference_now,
            close_code=1000,
            save_auto_snapshot=True,
            commit=True,
        )
        if not already_ended:
            ended.append((sess.public_id, reason))

    return ended


def purge_expired_whiteboard_snapshots(
    db: Session,
    *,
    now: dt.datetime | None = None,
    batch_size: int = 200,
) -> int:
    reference_now = normalize_utc_naive(now) if now is not None else normalize_utc_naive(utc_now())
    expired_ids = (
        db.execute(
            select(LiveWhiteboardSnapshot.id)
            .where(LiveWhiteboardSnapshot.expires_at <= reference_now)
            .order_by(LiveWhiteboardSnapshot.expires_at.asc(), LiveWhiteboardSnapshot.id.asc())
            .limit(batch_size)
        )
        .scalars()
        .all()
    )
    if not expired_ids:
        return 0
    res = db.execute(
        delete(LiveWhiteboardSnapshot).where(LiveWhiteboardSnapshot.id.in_(expired_ids))
    )
    db.commit()
    return int(res.rowcount or 0)


def run_live_session_watchdog_once(worker_ctx: object) -> None:
    db_engine = getattr(worker_ctx, "db_engine")
    session_factory = getattr(worker_ctx, "session_factory")
    settings = getattr(worker_ctx, "settings")
    redis_clients = getattr(worker_ctx, "redis_clients")

    if not inspect(db_engine).has_table("live_sessions"):
        return

    now = get_clock_now(worker_ctx=worker_ctx)
    redis_realtime = getattr(redis_clients, "effective_realtime", redis_clients.cache)
    with session_factory() as db:
        ended = sweep_stale_live_sessions(
            db,
            redis_realtime,
            now=now,
            max_duration_seconds=settings.live_session_max_duration_seconds,
            teacher_idle_seconds=settings.live_session_teacher_idle_seconds,
            retention_days=settings.whiteboard_snapshot_retention_days,
        )
    if ended:
        logger.info(
            "live session watchdog auto-ended stale sessions",
            extra={"ended_count": len(ended), "sessions": ended},
        )


def run_whiteboard_snapshot_gc_once(worker_ctx: object) -> None:
    db_engine = getattr(worker_ctx, "db_engine")
    session_factory = getattr(worker_ctx, "session_factory")

    if not inspect(db_engine).has_table("live_whiteboard_snapshots"):
        return

    now = get_clock_now(worker_ctx=worker_ctx)
    total_purged = 0
    with session_factory() as db:
        while True:
            purged = purge_expired_whiteboard_snapshots(db, now=now)
            total_purged += purged
            if purged < 200:
                break
    if total_purged > 0:
        logger.info(
            "purged expired live whiteboard snapshots",
            extra={"purged_count": total_purged},
        )
