from __future__ import annotations

import datetime as dt
import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, cast

from sqlalchemy import inspect, select, update
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, selectinload

from app.models.org_export import OrgExport
from app.models.org_user import Organization, utc_now
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.types import OrgStatus
from app.modules.org_exports.builder import (
    build_org_export_zip_atomic,
    resolve_export_zip_path,
)
from app.modules.org_exports.schemas import (
    OrgExportListResponse,
    OrgExportResponse,
    OrgExportStatus,
)

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


def export_to_response(export: OrgExport) -> OrgExportResponse:
    requester_username: str | None = None
    if "requester" in export.__dict__ and export.requester is not None:
        requester_username = export.requester.username
    return OrgExportResponse(
        id=export.id,
        public_id=export.public_id,
        org_id=export.org_id,
        requested_by=export.requested_by,
        requested_by_username=requester_username,
        status=cast(OrgExportStatus, export.status),
        size_bytes=export.size_bytes,
        sha256=export.sha256,
        error_message=export.error_message,
        expires_at=export.expires_at,
        started_at=export.started_at,
        finished_at=export.finished_at,
        created_at=export.created_at,
    )


def create_org_export(
    db: Session,
    *,
    org_id: int,
    requested_by: int,
    require_active_org: bool,
    audit_event_builder: tuple[str, str, str, bool] | None = None,
    audit_recorder: AuditRecorder | None = None,
) -> tuple[OrgExportResponse, Organization]:
    org = db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    if require_active_org and org.status != OrgStatus.ACTIVE.value:
        raise ApiError(403, "ORG_INACTIVE", "Organization must be active to request an org export")

    public_id = str(uuid.uuid4())
    export = OrgExport(
        public_id=public_id,
        org_id=org.id,
        requested_by=requested_by,
        status="queued",
        created_at=utc_now(),
    )
    db.add(export)

    staged_event: AuditEvent | None = None
    if audit_event_builder is not None:
        actor_username, actor_role, event_type, is_acting = audit_event_builder
        meta: dict[str, object] = {
            "org_slug": org.slug,
            "org_status": org.status,
            "public_id": public_id,
        }
        if is_acting:
            meta["action"] = "create_org_export"
        staged_event = AuditEvent(
            event_type="super_admin.org_write" if is_acting else event_type,
            actor_user_id=requested_by,
            actor_username=actor_username,
            actor_role=actor_role,
            target_org_id=org.id,
            resource_type="org_export",
            resource_id=public_id,
            metadata=meta,
        )
        stage_audit_event(db, staged_event, audit_recorder=audit_recorder)

    db.commit()
    if staged_event is not None and audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, staged_event)

    loaded = db.execute(
        select(OrgExport)
        .where(OrgExport.id == export.id)
        .options(selectinload(OrgExport.requester))
    ).scalar_one()
    return export_to_response(loaded), org


def list_org_exports(
    db: Session,
    *,
    org_id: int,
    limit: int = 50,
) -> OrgExportListResponse:
    org = db.get(Organization, org_id)
    if org is None:
        raise ApiError(404, "NOT_FOUND", "Organization not found")
    rows = (
        db.execute(
            select(OrgExport)
            .where(OrgExport.org_id == org_id)
            .options(selectinload(OrgExport.requester))
            .order_by(OrgExport.created_at.desc(), OrgExport.id.desc())
            .limit(max(1, min(limit, 100)))
        )
        .scalars()
        .all()
    )
    return OrgExportListResponse(items=[export_to_response(r) for r in rows])


def get_org_export_or_404(
    db: Session,
    *,
    org_id: int,
    public_id: str,
) -> OrgExport:
    cleaned = public_id.strip().lower()
    export = db.execute(
        select(OrgExport)
        .where(OrgExport.public_id == cleaned)
        .options(
            selectinload(OrgExport.requester),
            selectinload(OrgExport.organization),
        )
    ).scalar_one_or_none()
    if export is None:
        raise ApiError(404, "NOT_FOUND", "Organization export not found")
    assert_same_org_or_404(export.org_id, org_id)
    return export


def prepare_org_export_download(
    db: Session,
    *,
    org_id: int,
    public_id: str,
    exports_dir: str | Path,
) -> tuple[OrgExport, Path, str]:
    export = get_org_export_or_404(db, org_id=org_id, public_id=public_id)
    if export.status in ("queued", "running"):
        raise ApiError(
            409,
            "EXPORT_NOT_READY",
            f"Organization export is currently '{export.status}'",
        )
    if export.status == "failed":
        raise ApiError(
            409,
            "EXPORT_FAILED",
            export.error_message or "Organization export failed",
        )
    now = utc_now()
    if export.status == "expired" or (
        export.expires_at is not None and export.expires_at <= now
    ):
        _expire_export_row(db, export, exports_dir=exports_dir)
        raise ApiError(410, "EXPORT_EXPIRED", "Organization export has expired")

    if not export.file_rel_path:
        _expire_export_row(db, export, exports_dir=exports_dir)
        raise ApiError(410, "EXPORT_EXPIRED", "Organization export archive is no longer available")

    try:
        zip_path = resolve_export_zip_path(exports_dir, export.file_rel_path)
    except ValueError:
        _expire_export_row(db, export, exports_dir=exports_dir)
        raise ApiError(410, "EXPORT_EXPIRED", "Organization export archive is no longer available") from None

    if not zip_path.is_file():
        _expire_export_row(db, export, exports_dir=exports_dir)
        raise ApiError(410, "EXPORT_EXPIRED", "Organization export archive is no longer available")

    slug = export.organization.slug if export.organization is not None else f"org-{org_id}"
    return export, zip_path, slug


def _expire_export_row(
    db: Session,
    export: OrgExport,
    *,
    exports_dir: str | Path,
) -> None:
    clear_path = True
    if export.file_rel_path:
        try:
            target = resolve_export_zip_path(exports_dir, export.file_rel_path)
            target.unlink(missing_ok=True)
        except OSError:
            clear_path = False
            logger.warning(
                "failed to unlink expired org export zip on download; retaining path for GC retry",
                extra={"export_id": export.id},
            )
        except ValueError:
            pass
    export.status = "expired"
    if clear_path:
        export.file_rel_path = None
    db.commit()


def recover_stale_running_org_exports(
    db: Session,
    *,
    startup: bool = False,
    stale_seconds: int = 900,
    local_inflight: set[int] | None = None,
) -> int:
    now = utc_now()
    stmt = update(OrgExport).where(OrgExport.status == "running")
    if local_inflight:
        stmt = stmt.where(OrgExport.id.not_in(tuple(local_inflight)))
    if not startup:
        cutoff = now - dt.timedelta(seconds=stale_seconds)
        stmt = stmt.where(OrgExport.started_at < cutoff)
    res = db.execute(
        stmt.values(
            status="queued",
            started_at=None,
            error_message=None,
        )
    )
    recovered = int(res.rowcount or 0)
    if recovered > 0:
        db.commit()
        logger.warning(
            "re-queued interrupted org_exports jobs",
            extra={"recovered_count": recovered, "startup": startup},
        )
    return recovered


def _execute_claimed_org_export(
    db: Session,
    *,
    export_id: int,
    public_id: str,
    org_id: int,
    exports_dir: str | Path,
    assets_dir: str | Path,
    testcases_dir: str | Path,
    ttl_hours: int = 24,
) -> None:
    try:
        org = db.get(Organization, org_id)
        if org is None:
            raise RuntimeError(f"Organization {org_id} no longer exists")
        built = build_org_export_zip_atomic(
            db,
            org=org,
            public_id=public_id,
            exports_dir=exports_dir,
            assets_dir=assets_dir,
            testcases_dir=testcases_dir,
        )
        finished_at = utc_now()
        expires_at = finished_at + dt.timedelta(hours=ttl_hours)
        db.execute(
            update(OrgExport)
            .where(OrgExport.id == export_id, OrgExport.status == "running")
            .values(
                status="ready",
                file_rel_path=built.file_rel_path,
                size_bytes=built.size_bytes,
                sha256=built.sha256,
                error_message=None,
                finished_at=finished_at,
                expires_at=expires_at,
            )
        )
        db.commit()
        logger.info(
            "org export archive built",
            extra={
                "export_id": export_id,
                "public_id": public_id,
                "org_id": org_id,
                "size_bytes": built.size_bytes,
                "counts": built.counts,
            },
        )
    except Exception as exc:
        db.rollback()
        finished_at = utc_now()
        db.execute(
            update(OrgExport)
            .where(OrgExport.id == export_id, OrgExport.status == "running")
            .values(
                status="failed",
                error_message=str(exc)[:1000],
                finished_at=finished_at,
            )
        )
        db.commit()
        logger.exception(
            "org export archive build failed",
            extra={"export_id": export_id, "public_id": public_id, "org_id": org_id},
        )


def process_next_queued_org_export(
    db: Session,
    *,
    exports_dir: str | Path,
    assets_dir: str | Path,
    testcases_dir: str | Path,
    ttl_hours: int = 24,
) -> bool:
    candidate = db.execute(
        select(OrgExport.id, OrgExport.public_id, OrgExport.org_id)
        .where(OrgExport.status == "queued")
        .order_by(OrgExport.created_at.asc(), OrgExport.id.asc())
        .limit(1)
    ).one_or_none()
    if candidate is None:
        return False

    export_id, public_id, org_id = int(candidate[0]), str(candidate[1]), int(candidate[2])
    started_at = utc_now()
    claim = db.execute(
        update(OrgExport)
        .where(OrgExport.id == export_id, OrgExport.status == "queued")
        .values(status="running", started_at=started_at, error_message=None)
    )
    db.commit()
    if claim.rowcount != 1:
        return False

    _execute_claimed_org_export(
        db,
        export_id=export_id,
        public_id=public_id,
        org_id=org_id,
        exports_dir=exports_dir,
        assets_dir=assets_dir,
        testcases_dir=testcases_dir,
        ttl_hours=ttl_hours,
    )
    return True


class OrgExportWorkerPool:
    def __init__(
        self,
        *,
        max_workers: int = 1,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._max_workers = max(1, int(max_workers))
        self._stop_event = stop_event or threading.Event()
        self._startup_recovered = False
        self._lock = threading.Lock()
        self._inflight_ids: set[int] = set()
        self._futures: set[Future[None]] = set()
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="org-export",
        )

    def _on_done(self, export_id: int, future: Future[None]) -> None:
        with self._lock:
            self._inflight_ids.discard(export_id)
            self._futures.discard(future)
        exc = future.exception()
        if exc is not None:
            logger.error(
                "unhandled exception in org_export worker thread",
                extra={"export_id": export_id, "error": str(exc)},
            )

    def poll_and_dispatch_once(self, ctx: WorkerContext) -> int:
        if self._stop_event.is_set():
            return 0

        with self._lock:
            local_inflight = set(self._inflight_ids)
            is_startup = not self._startup_recovered

        if len(local_inflight) >= self._max_workers and not is_startup:
            return 0

        claimed: list[tuple[int, str, int]] = []
        try:
            with ctx.session_factory() as db:
                recover_stale_running_org_exports(
                    db,
                    startup=is_startup,
                    local_inflight=local_inflight,
                )
                if is_startup:
                    with self._lock:
                        self._startup_recovered = True

                available = self._max_workers - len(local_inflight)
                if available <= 0:
                    return 0

                rows = db.execute(
                    select(OrgExport.id, OrgExport.public_id, OrgExport.org_id)
                    .where(OrgExport.status == "queued")
                    .order_by(OrgExport.created_at.asc(), OrgExport.id.asc())
                    .limit(available * 2)
                ).all()
                for row_id, row_pub, row_org in rows:
                    if len(claimed) >= available:
                        break
                    eid = int(row_id)
                    started_at = utc_now()
                    claim = db.execute(
                        update(OrgExport)
                        .where(OrgExport.id == eid, OrgExport.status == "queued")
                        .values(status="running", started_at=started_at, error_message=None)
                    )
                    db.commit()
                    if claim.rowcount == 1:
                        claimed.append((eid, str(row_pub), int(row_org)))
        except (ProgrammingError, OperationalError) as exc:
            if "1146" in str(exc) or "no such table" in str(exc).lower():
                logger.debug("org_exports table not yet migrated; skipping poll")
                return 0
            raise

        def _run_job(export_id: int, public_id: str, org_id: int) -> None:
            with ctx.session_factory() as job_db:
                _execute_claimed_org_export(
                    job_db,
                    export_id=export_id,
                    public_id=public_id,
                    org_id=org_id,
                    exports_dir=ctx.settings.exports_dir,
                    assets_dir=ctx.settings.assets_dir,
                    testcases_dir=ctx.settings.testcases_dir,
                    ttl_hours=ctx.settings.org_export_ttl_hours,
                )

        dispatched = 0
        for export_id, public_id, org_id in claimed:
            with self._lock:
                if self._stop_event.is_set():
                    break
                future = self._pool.submit(_run_job, export_id, public_id, org_id)
                self._inflight_ids.add(export_id)
                self._futures.add(future)
                dispatched += 1
            future.add_done_callback(lambda fut, eid=export_id: self._on_done(eid, fut))

        return dispatched

    def shutdown(self, *, wait: bool = True) -> None:
        self._stop_event.set()
        self._pool.shutdown(wait=wait, cancel_futures=False)


def purge_expired_org_exports(
    db: Session,
    exports_dir: str | Path,
    *,
    now: dt.datetime | None = None,
    batch_size: int = 200,
) -> int:
    ref_now = (now or utc_now()).replace(tzinfo=None)
    purged = 0

    candidates = db.execute(
        select(OrgExport.id, OrgExport.file_rel_path)
        .where(
            OrgExport.status == "ready",
            OrgExport.expires_at.is_not(None),
            OrgExport.expires_at <= ref_now,
        )
        .order_by(OrgExport.expires_at.asc(), OrgExport.id.asc())
        .limit(batch_size)
    ).all()

    for export_id, file_rel_path in candidates:
        claim = db.execute(
            update(OrgExport)
            .where(
                OrgExport.id == export_id,
                OrgExport.status == "ready",
                OrgExport.expires_at <= ref_now,
            )
            .values(status="expired")
        )
        db.commit()
        if claim.rowcount != 1:
            continue
        if file_rel_path:
            try:
                resolve_export_zip_path(exports_dir, file_rel_path).unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "failed to unlink expired org export zip; will retry on next sweep",
                    extra={"export_id": export_id},
                )
                continue
            except ValueError:
                pass
        db.execute(
            update(OrgExport)
            .where(OrgExport.id == export_id, OrgExport.status == "expired")
            .values(file_rel_path=None)
        )
        db.commit()
        purged += 1

    retry_rows = db.execute(
        select(OrgExport.id, OrgExport.file_rel_path)
        .where(
            OrgExport.status == "expired",
            OrgExport.file_rel_path.is_not(None),
        )
        .order_by(OrgExport.id.asc())
        .limit(batch_size)
    ).all()
    for export_id, file_rel_path in retry_rows:
        if file_rel_path:
            try:
                resolve_export_zip_path(exports_dir, file_rel_path).unlink(missing_ok=True)
            except OSError:
                continue
            except ValueError:
                pass
        db.execute(
            update(OrgExport)
            .where(OrgExport.id == export_id, OrgExport.status == "expired")
            .values(file_rel_path=None)
        )
        db.commit()
        purged += 1

    exports_root = Path(exports_dir)
    if exports_root.is_dir():
        stale_cutoff_epoch = time.time() - 3600
        for tmp_file in exports_root.glob(".tmp-*.zip"):
            try:
                if tmp_file.stat().st_mtime < stale_cutoff_epoch:
                    tmp_file.unlink(missing_ok=True)
            except OSError:
                continue

    return purged


def run_org_exports_gc_once(ctx: WorkerContext) -> None:
    if not inspect(ctx.db_engine).has_table("org_exports"):
        return
    total_purged = 0
    with ctx.session_factory() as db:
        while True:
            count = purge_expired_org_exports(db, ctx.settings.exports_dir)
            total_purged += count
            if count < 200:
                break
    if total_purged > 0:
        logger.info(
            "purged expired org export archives",
            extra={"purged_count": total_purged},
        )
