from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.models.classroom import ClassStudent, ClassTeacher
from app.models.live_session import LiveSession, LiveWhiteboardSnapshot
from app.models.org_user import utc_now
from app.models.problem import MediaAsset, Problem
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, Role
from app.modules.contests.service import (
    can_view_problem_via_started_contest,
    get_active_exam_lock_status,
)
from app.modules.orgs.quotas import (
    enforce_and_charge_org_storage,
    is_mysql_session,
    lock_organization,
)
from app.modules.problems.service import can_view_problem

MEDIA_ASSET_TARGET_TYPES: frozenset[str] = frozenset(
    {
        "problem",
        "live_session",
        "live_whiteboard_snapshot",
        "code_template",
        "discussion_thread",
        "discussion_reply",
        "template_comment",
    }
)
PHASE3_ATTACHED_TARGET_TYPES: frozenset[str] = MEDIA_ASSET_TARGET_TYPES - {"problem"}

AssetTargetAuthorizer = Callable[[Session, AuthContext, MediaAsset, dt.datetime], bool]


def _can_actor_view_class(
    db: Session,
    ctx: AuthContext,
    *,
    org_id: int,
    class_id: int,
) -> bool:
    if ctx.is_super_admin or ctx.actor_user.role == Role.ORG_ADMIN:
        return True
    if ctx.actor_user.role == Role.TEACHER:
        assigned = db.execute(
            select(ClassTeacher.class_id).where(
                ClassTeacher.class_id == class_id,
                ClassTeacher.teacher_id == ctx.actor_user.id,
                ClassTeacher.org_id == org_id,
            )
        ).scalar_one_or_none()
        return assigned is not None
    if ctx.actor_user.role == Role.STUDENT:
        enrolled = db.execute(
            select(ClassStudent.class_id).where(
                ClassStudent.class_id == class_id,
                ClassStudent.student_id == ctx.actor_user.id,
                ClassStudent.org_id == org_id,
            )
        ).scalar_one_or_none()
        return enrolled is not None
    return False


def _authorize_live_session_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    _now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    session = db.get(LiveSession, asset.attached_target_id)
    if session is None or session.org_id != asset.org_id:
        return False
    return _can_actor_view_class(db, ctx, org_id=session.org_id, class_id=session.class_id)


def _authorize_whiteboard_snapshot_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    snapshot = db.get(LiveWhiteboardSnapshot, asset.attached_target_id)
    if snapshot is None or snapshot.org_id != asset.org_id:
        return False
    if snapshot.expires_at <= normalize_utc_naive(now_utc):
        resumed_active = db.execute(
            select(LiveSession.id)
            .where(
                LiveSession.org_id == snapshot.org_id,
                LiveSession.class_id == snapshot.class_id,
                LiveSession.resumed_from_snapshot_id == snapshot.id,
                LiveSession.status == "active",
            )
            .limit(1)
        ).scalar_one_or_none()
        if resumed_active is None:
            return False
    return _can_actor_view_class(db, ctx, org_id=snapshot.org_id, class_id=snapshot.class_id)


def is_asset_attached_to_class_live_resource(
    db: Session,
    asset: MediaAsset,
    *,
    org_id: int,
    class_id: int,
) -> bool:
    if (
        asset.status != "attached"
        or asset.org_id != org_id
        or asset.problem_id is not None
        or asset.attached_target_id is None
    ):
        return False
    if asset.attached_target_type == "live_session":
        session = db.get(LiveSession, asset.attached_target_id)
        return session is not None and session.org_id == org_id and session.class_id == class_id
    if asset.attached_target_type == "live_whiteboard_snapshot":
        snapshot = db.get(LiveWhiteboardSnapshot, asset.attached_target_id)
        return snapshot is not None and snapshot.org_id == org_id and snapshot.class_id == class_id
    return False


def should_rebind_asset_to_whiteboard_snapshot(
    db: Session,
    asset: MediaAsset,
    *,
    org_id: int,
    class_id: int,
    new_expires_at: dt.datetime,
) -> bool:
    if (
        asset.status != "attached"
        or asset.org_id != org_id
        or asset.problem_id is not None
        or asset.attached_target_id is None
    ):
        return False
    if asset.attached_target_type == "live_session":
        session = db.get(LiveSession, asset.attached_target_id)
        return session is not None and session.org_id == org_id and session.class_id == class_id
    if asset.attached_target_type == "live_whiteboard_snapshot":
        snapshot = db.get(LiveWhiteboardSnapshot, asset.attached_target_id)
        if snapshot is None:
            return True
        if snapshot.org_id != org_id or snapshot.class_id != class_id:
            return False
        return normalize_utc_naive(snapshot.expires_at) <= normalize_utc_naive(new_expires_at)
    return False


def _deny_unregistered_target(
    _db: Session,
    _ctx: AuthContext,
    _asset: MediaAsset,
    _now_utc: dt.datetime,
) -> bool:
    return False


ASSET_TARGET_AUTHORIZERS: dict[str, AssetTargetAuthorizer] = {
    "live_session": _authorize_live_session_asset,
    "live_whiteboard_snapshot": _authorize_whiteboard_snapshot_asset,
    "code_template": _deny_unregistered_target,
    "discussion_thread": _deny_unregistered_target,
    "discussion_reply": _deny_unregistered_target,
    "template_comment": _deny_unregistered_target,
}


def register_asset_target_authorizer(
    target_type: str,
    authorizer: AssetTargetAuthorizer,
) -> None:
    if target_type not in PHASE3_ATTACHED_TARGET_TYPES:
        raise ValueError(f"Unsupported Phase 3 media asset target_type: {target_type!r}")
    ASSET_TARGET_AUTHORIZERS[target_type] = authorizer


def _assert_same_org_asset_or_404(ctx: AuthContext, asset: MediaAsset) -> None:
    if not ctx.is_super_admin:
        if asset.org_id is None or asset.org_id != ctx.effective_org_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        return
    if ctx.is_acting_org and asset.org_id != ctx.effective_org_id:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")


def _enforce_not_in_exam_mode_for_asset(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime,
    action: str,
) -> None:
    if ctx.actor_user.role != Role.STUDENT:
        return
    lock_status = get_active_exam_lock_status(db, ctx=ctx, now_utc=now_utc)
    if lock_status.in_active_exam:
        raise ApiError(
            403,
            "EXAM_MODE_ACTIVE",
            f"Media asset {action} is disabled during an active Exam Mode contest",
            extra={"contest_id": lock_status.contest_id},
        )


def enforce_asset_upload_allowed(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime,
) -> None:
    _enforce_not_in_exam_mode_for_asset(db, ctx, now_utc=now_utc, action="upload")


def authorize_media_asset_read(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    *,
    now_utc: dt.datetime,
) -> None:
    if asset.status == "pending":
        if not ctx.is_super_admin:
            if asset.org_id != ctx.effective_org_id:
                raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
            if ctx.actor_user.role == Role.STUDENT:
                _enforce_not_in_exam_mode_for_asset(db, ctx, now_utc=now_utc, action="access")
                if asset.uploaded_by != ctx.actor_user.id:
                    raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        elif ctx.is_acting_org and asset.org_id != ctx.effective_org_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        return

    if asset.status != "attached":
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    if asset.problem_id is not None or asset.attached_target_type == "problem":
        problem_id = asset.problem_id if asset.problem_id is not None else asset.attached_target_id
        if problem_id is None:
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        problem = db.get(Problem, problem_id)
        if problem is None or (
            not can_view_problem(ctx, problem)
            and not can_view_problem_via_started_contest(
                db,
                ctx,
                problem.id,
                now_utc=now_utc,
            )
        ):
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        return

    if asset.attached_target_type not in PHASE3_ATTACHED_TARGET_TYPES:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    _assert_same_org_asset_or_404(ctx, asset)
    _enforce_not_in_exam_mode_for_asset(db, ctx, now_utc=now_utc, action="access")

    authorizer = ASSET_TARGET_AUTHORIZERS.get(asset.attached_target_type)
    if authorizer is None or not authorizer(db, ctx, asset, now_utc):
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")


def attach_assets_to_target(
    db: Session,
    *,
    public_ids: Sequence[str],
    target_type: str,
    target_id: int,
    org_id: int,
    actor_user_id: int,
    actor_role: Role,
    allow_already_attached_to_targets: Iterable[tuple[str, int]] = (),
    allow_existing_asset: Callable[[Session, MediaAsset], bool] | None = None,
    rebind_existing_asset: Callable[[Session, MediaAsset], bool] | None = None,
    now_utc: dt.datetime | None = None,
) -> list[MediaAsset]:
    if target_type not in PHASE3_ATTACHED_TARGET_TYPES:
        raise ValueError(f"Unsupported Phase 3 media asset target_type: {target_type!r}")

    normalized_ids = list(
        dict.fromkeys(pid.strip().lower() for pid in public_ids if isinstance(pid, str) and pid.strip())
    )
    if not normalized_ids:
        return []

    if is_mysql_session(db):
        lock_organization(db, org_id, read_only=False)

    allowed_existing_targets = set(allow_already_attached_to_targets)
    query = (
        select(MediaAsset)
        .where(
            MediaAsset.public_id.in_(normalized_ids),
            MediaAsset.status != "deleted",
        )
        .order_by(MediaAsset.id.asc())
    )
    if is_mysql_session(db):
        query = query.with_for_update()

    assets = db.execute(query).scalars().all()
    by_public_id = {asset.public_id.lower(): asset for asset in assets}
    if len(by_public_id) != len(normalized_ids):
        raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

    pending_to_attach: list[MediaAsset] = []
    existing_to_rebind: list[MediaAsset] = []
    resolved_assets: list[MediaAsset] = []
    org_storage_deltas: dict[int, int] = defaultdict(int)
    now = normalize_utc_naive(now_utc) if now_utc is not None else utc_now()

    for public_id in normalized_ids:
        asset = by_public_id[public_id]
        if asset.org_id != org_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        if asset.status == "attached":
            if asset.problem_id is not None or asset.attached_target_type == "problem":
                raise ApiError(
                    409,
                    "ASSET_ALREADY_ATTACHED",
                    "Media asset is already attached to another resource",
                )
            if asset.attached_target_type == target_type and asset.attached_target_id == target_id:
                resolved_assets.append(asset)
                continue
            if (
                asset.attached_target_type is not None
                and asset.attached_target_id is not None
                and (asset.attached_target_type, int(asset.attached_target_id))
                in allowed_existing_targets
            ):
                if rebind_existing_asset is not None and rebind_existing_asset(db, asset):
                    existing_to_rebind.append(asset)
                resolved_assets.append(asset)
                continue
            if allow_existing_asset is not None and allow_existing_asset(db, asset):
                if rebind_existing_asset is not None and rebind_existing_asset(db, asset):
                    existing_to_rebind.append(asset)
                resolved_assets.append(asset)
                continue
            raise ApiError(
                409,
                "ASSET_ALREADY_ATTACHED",
                "Media asset is already attached to another resource",
            )

        if (
            asset.status != "pending"
            or asset.problem_id is not None
            or asset.attached_target_type is not None
        ):
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        if actor_role in (Role.STUDENT, Role.TEACHER) and asset.uploaded_by != actor_user_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        pending_to_attach.append(asset)
        resolved_assets.append(asset)

    if existing_to_rebind:
        rebind_ids = [asset.id for asset in existing_to_rebind]
        db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id.in_(rebind_ids),
                MediaAsset.status == "attached",
                MediaAsset.problem_id.is_(None),
            )
            .values(
                attached_target_type=target_type,
                attached_target_id=target_id,
                attached_at=now,
            )
        )
        for asset in existing_to_rebind:
            asset.attached_target_type = target_type
            asset.attached_target_id = target_id
            asset.attached_at = now

    if pending_to_attach:
        pending_ids = [asset.id for asset in pending_to_attach]
        claim = db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id.in_(pending_ids),
                MediaAsset.status == "pending",
                MediaAsset.problem_id.is_(None),
                MediaAsset.attached_target_type.is_(None),
            )
            .values(
                status="attached",
                attached_target_type=target_type,
                attached_target_id=target_id,
                attached_at=now,
            )
        )
        if claim.rowcount != len(pending_ids):
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        for asset in pending_to_attach:
            asset.status = "attached"
            asset.attached_target_type = target_type
            asset.attached_target_id = target_id
            asset.attached_at = now
            if asset.org_id is not None:
                org_storage_deltas[asset.org_id] += int(asset.size_bytes)

    for target_org_id, delta_bytes in org_storage_deltas.items():
        if delta_bytes > 0:
            enforce_and_charge_org_storage(
                db,
                org_id=target_org_id,
                delta_bytes=delta_bytes,
                charge=True,
            )

    return resolved_assets
