from __future__ import annotations

import datetime as dt
import time
import uuid

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import Settings
from app.core.db import get_db
from app.models.problem import MediaAsset, Problem
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    require_min_role,
)
from app.modules.auth.types import AuthContext, Role
from app.modules.contests.service import can_view_problem_via_started_contest
from app.modules.orgs.quotas import enforce_and_charge_org_storage
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.media_validation import (
    ALLOWED_IMAGE_MIME_TYPES,
    detect_allowed_image_magic,
)
from app.modules.problems.schemas import MediaAssetUploadResponse
from app.modules.problems.service import can_view_problem

router = APIRouter(prefix="/api/v1/assets", tags=["media-assets"])

_READ_CHUNK_BYTES = 64 * 1024

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local dry_run = tonumber(ARGV[5])

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if oldest[2] then
    retry_ms = math.max(1000, (tonumber(oldest[2]) + window_ms) - now_ms)
  end
  return {0, count, math.ceil(retry_ms / 1000)}
end

if dry_run == 0 then
  redis.call('ZADD', key, now_ms, member)
  redis.call('PEXPIRE', key, window_ms + 60000)
  count = count + 1
end

return {1, count, 0}
"""


def _check_upload_rate_limit(
    redis_cache: Redis,
    *,
    user_id: int,
    limit: int,
    window_seconds: int,
    dry_run: bool,
) -> tuple[bool, int]:
    key = f"ratelimit:asset_upload:{user_id}"
    now_ms = int(time.time() * 1000)
    window_ms = int(window_seconds * 1000)
    member = f"{now_ms}:{uuid.uuid4().hex}"
    raw = redis_cache.eval(
        _SLIDING_WINDOW_LUA,
        1,
        key,
        str(now_ms),
        str(window_ms),
        str(limit),
        member,
        "1" if dry_run else "0",
    )
    allowed = int(raw[0]) == 1
    retry_after = max(1, int(raw[2])) if not allowed else 0
    return allowed, retry_after


def _get_asset_storage(request: Request) -> AssetStorage:
    storage: AssetStorage | None = getattr(request.app.state, "asset_storage", None)
    if storage is None:
        settings: Settings = request.app.state.settings
        storage = AssetStorage(settings.assets_dir)
        request.app.state.asset_storage = storage
    return storage


async def _read_bounded_upload(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(
                413,
                "ASSET_TOO_LARGE",
                f"Uploaded image exceeds the maximum allowed size of {max_bytes} bytes",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("", response_model=MediaAssetUploadResponse, status_code=201)
async def upload_media_asset(
    request: Request,
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(require_min_role(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> MediaAssetUploadResponse:
    settings: Settings = request.app.state.settings
    redis_cache: Redis = request.app.state.redis_clients.cache
    storage = _get_asset_storage(request)

    allowed, retry_after = _check_upload_rate_limit(
        redis_cache,
        user_id=ctx.actor_user.id,
        limit=settings.asset_upload_rate_limit,
        window_seconds=settings.asset_upload_rate_window_seconds,
        dry_run=True,
    )
    if not allowed:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Asset upload rate limit exceeded; try again later",
            headers={"Retry-After": str(retry_after)},
        )

    payload = await _read_bounded_upload(file, settings.asset_max_bytes)
    if not payload:
        raise ApiError(400, "EMPTY_ASSET", "Uploaded file is empty")

    try:
        detected = detect_allowed_image_magic(payload, max_bytes=settings.asset_max_bytes)
    except ValueError as exc:
        raise ApiError(400, "INVALID_IMAGE_FORMAT", str(exc)) from exc

    if ctx.effective_org_id is not None:
        enforce_and_charge_org_storage(
            db,
            org_id=ctx.effective_org_id,
            delta_bytes=detected.size_bytes,
            charge=False,
        )

    allowed, retry_after = _check_upload_rate_limit(
        redis_cache,
        user_id=ctx.actor_user.id,
        limit=settings.asset_upload_rate_limit,
        window_seconds=settings.asset_upload_rate_window_seconds,
        dry_run=False,
    )
    if not allowed:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Asset upload rate limit exceeded; try again later",
            headers={"Retry-After": str(retry_after)},
        )

    public_id = str(uuid.uuid4())
    rel_path = storage.build_rel_path(public_id, detected.extension)
    storage.write_bytes(rel_path, payload)

    asset = MediaAsset(
        public_id=public_id,
        org_id=ctx.effective_org_id,
        uploaded_by=ctx.actor_user.id,
        problem_id=None,
        mime_type=detected.mime_type,
        size_bytes=detected.size_bytes,
        sha256=detected.sha256,
        storage_rel_path=rel_path,
        status="pending",
    )
    staged_event: AuditEvent | None = None
    if ctx.is_acting_org and ctx.effective_org_id is not None:
        staged_event = AuditEvent(
            event_type="super_admin.org_write",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=ctx.effective_org_id,
            resource_type="media_asset",
            resource_id=public_id,
            metadata={"action": "upload_media_asset", "size_bytes": detected.size_bytes},
        )
    try:
        db.add(asset)
        if staged_event is not None:
            stage_audit_event(db, staged_event, audit_recorder=audit_recorder)
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(rel_path)
        raise

    if staged_event is not None:
        emit_post_commit_audit(audit_recorder, staged_event)

    return MediaAssetUploadResponse(
        public_id=public_id,
        url=f"/api/v1/assets/{public_id}",
        mime_type=detected.mime_type,
        size_bytes=detected.size_bytes,
        status="pending",
    )


@router.get("/{public_id}")
def get_media_asset(
    public_id: str,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> Response:
    normalized_id = public_id.strip().lower()
    asset = db.execute(
        select(MediaAsset).where(
            MediaAsset.public_id == normalized_id,
            MediaAsset.status != "deleted",
        )
    ).scalar_one_or_none()
    if asset is None:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    if asset.status == "pending":
        if not ctx.is_super_admin:
            if not ctx.has_role_at_least(Role.TEACHER) or asset.org_id != ctx.effective_org_id:
                raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        elif ctx.is_acting_org and asset.org_id != ctx.effective_org_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
    elif asset.status == "attached":
        if asset.problem_id is None:
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
        problem = db.get(Problem, asset.problem_id)
        if problem is None or (
            not can_view_problem(ctx, problem)
            and not can_view_problem_via_started_contest(
                db, ctx, problem.id, now_utc=now_utc
            )
        ):
            raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")
    else:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    if asset.mime_type not in ALLOWED_IMAGE_MIME_TYPES:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    storage = _get_asset_storage(request)
    try:
        payload = storage.read_bytes(asset.storage_rel_path)
    except ValueError as exc:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found") from exc
    if payload is None:
        raise ApiError(404, "ASSET_NOT_FOUND", "Asset not found")

    return Response(
        content=payload,
        media_type=asset.mime_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Pragma": "no-cache",
            "Vary": "Cookie",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
