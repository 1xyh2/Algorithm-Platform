from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.core.redis_clients import create_async_redis_cache
from app.modules.auth.rbac import get_auth_context, resolve_auth_context
from app.modules.auth.types import AuthContext
from app.modules.custom_runs.domain import (
    TERMINAL_STATUSES,
    CustomRunRecord,
    format_sse_event,
)
from app.modules.custom_runs.schemas import (
    CustomRunCreateRequest,
    CustomRunCreateResponse,
    CustomRunStatusResponse,
)
from app.modules.custom_runs.service import (
    create_custom_run,
    get_custom_run_status,
    load_owned_custom_run_or_404,
)
from app.modules.custom_runs.store import (
    custom_run_events_channel,
    custom_run_key,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/custom-runs", tags=["custom-runs"])

_SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-store",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}

_SSE_SUBSCRIBE_ACK_TIMEOUT_SECONDS = 5.0
_SSE_CLEANUP_UNSUBSCRIBE_TIMEOUT_SECONDS = 2.0
_SSE_CLEANUP_CLOSE_TIMEOUT_SECONDS = 2.0
_PENDING_SSE_CLEANUP_TASKS: set[asyncio.Task[None]] = set()


async def _await_subscribe_confirmation(
    pubsub: Any,
    channel: str,
    *,
    timeout: float = _SSE_SUBSCRIBE_ACK_TIMEOUT_SECONDS,
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for Redis subscribe confirmation on {channel}")
        msg = await pubsub.get_message(
            ignore_subscribe_messages=False,
            timeout=min(0.5, remaining),
        )
        if msg is None or msg.get("type") != "subscribe":
            continue
        msg_channel = msg.get("channel")
        if isinstance(msg_channel, bytes):
            msg_channel = msg_channel.decode("utf-8", errors="replace")
        if msg_channel is None or msg_channel == channel:
            return


async def _close_pubsub(
    pubsub: Any,
    channel: str | None,
    *,
    async_cache: AsyncRedis | None = None,
) -> None:
    if channel is not None:
        try:
            await asyncio.wait_for(
                pubsub.unsubscribe(channel),
                timeout=_SSE_CLEANUP_UNSUBSCRIBE_TIMEOUT_SECONDS,
            )
        except Exception:
            pass
    try:
        await asyncio.wait_for(
            pubsub.aclose(),
            timeout=_SSE_CLEANUP_CLOSE_TIMEOUT_SECONDS,
        )
    except Exception:
        pass
    if async_cache is not None:
        try:
            await asyncio.wait_for(
                async_cache.aclose(),
                timeout=_SSE_CLEANUP_CLOSE_TIMEOUT_SECONDS,
            )
        except Exception:
            pass


def _resolve_sse_auth_and_owner(request: Request, job_id: str) -> tuple[AuthContext, CustomRunRecord]:
    session_factory = request.app.state.session_factory
    redis_cache = request.app.state.redis_clients.cache
    with session_factory() as db:
        ctx = resolve_auth_context(
            request,
            db,
            enforce_password_changed=True,
            allow_invalid_acting_org=False,
        )
    record = load_owned_custom_run_or_404(redis_cache, ctx, job_id)
    return ctx, record


@router.post("", response_model=CustomRunCreateResponse, status_code=status.HTTP_202_ACCEPTED)
def submit_custom_run(
    payload: CustomRunCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CustomRunCreateResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return create_custom_run(
        db,
        ctx,
        payload,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        settings=settings,
    )


@router.get("/{job_id}", response_model=CustomRunStatusResponse)
def read_custom_run(
    job_id: str,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
) -> CustomRunStatusResponse:
    redis_cache = request.app.state.redis_clients.cache
    return get_custom_run_status(ctx, job_id, redis_cache=redis_cache)


@router.get("/{job_id}/events")
async def stream_custom_run_events(
    job_id: str,
    request: Request,
) -> StreamingResponse:
    ctx, initial_record = await anyio.to_thread.run_sync(
        _resolve_sse_auth_and_owner,
        request,
        job_id,
    )
    settings: Settings = request.app.state.settings
    shared_async_cache: AsyncRedis | None = getattr(request.app.state, "async_redis_cache", None)
    owner_user_id = ctx.actor_user.id
    channel = custom_run_events_channel(initial_record.job_id)
    record_key = custom_run_key(initial_record.job_id)
    keepalive_interval = settings.custom_run_sse_keepalive_seconds
    stream_timeout = settings.custom_run_sse_timeout_seconds

    async def event_stream() -> AsyncIterator[str]:
        if initial_record.is_terminal:
            yield format_sse_event("result", initial_record.to_public_dict())
            return

        owns_client = shared_async_cache is None
        async_cache = (
            shared_async_cache
            if shared_async_cache is not None
            else create_async_redis_cache(settings)
        )
        pubsub = async_cache.pubsub(ignore_subscribe_messages=False)
        subscribed = False
        try:
            await pubsub.subscribe(channel)
            subscribed = True
            subscribe_timeout = min(_SSE_SUBSCRIBE_ACK_TIMEOUT_SECONDS, max(0.5, stream_timeout))
            await _await_subscribe_confirmation(pubsub, channel, timeout=subscribe_timeout)

            raw_current = await async_cache.get(record_key)
            current = CustomRunRecord.from_json(raw_current)
            if current is None or current.user_id != owner_user_id:
                return
            if current.is_terminal:
                yield format_sse_event("result", current.to_public_dict())
                return

            yield format_sse_event("status", current.to_public_dict())

            started_at = time.monotonic()
            last_keepalive = started_at

            while True:
                if await request.is_disconnected():
                    return

                elapsed = time.monotonic() - started_at
                remaining = stream_timeout - elapsed
                if remaining <= 0:
                    raw_final = await async_cache.get(record_key)
                    final_rec = CustomRunRecord.from_json(raw_final)
                    if final_rec is not None and final_rec.user_id == owner_user_id and final_rec.is_terminal:
                        yield format_sse_event("result", final_rec.to_public_dict())
                    else:
                        yield format_sse_event(
                            "timeout",
                            {"job_id": initial_record.job_id, "status": current.status},
                        )
                    return

                poll_wait = min(1.0, remaining)
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=poll_wait,
                )
                if message is not None and message.get("type") == "message":
                    raw_data = message.get("data")
                    if isinstance(raw_data, bytes):
                        raw_data = raw_data.decode("utf-8", errors="replace")
                    if isinstance(raw_data, str):
                        try:
                            parsed = json.loads(raw_data)
                        except json.JSONDecodeError:
                            parsed = None
                        if isinstance(parsed, dict):
                            msg_status = parsed.get("status")
                            if isinstance(msg_status, str) and msg_status in TERMINAL_STATUSES:
                                yield format_sse_event("result", parsed)
                                return
                            yield format_sse_event("status", parsed)
                            last_keepalive = time.monotonic()
                            continue

                now = time.monotonic()
                if now - last_keepalive >= keepalive_interval:
                    raw_recheck = await async_cache.get(record_key)
                    recheck = CustomRunRecord.from_json(raw_recheck)
                    if recheck is not None and recheck.user_id == owner_user_id and recheck.is_terminal:
                        yield format_sse_event("result", recheck.to_public_dict())
                        return
                    yield ": keepalive\n\n"
                    last_keepalive = now
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "custom run SSE stream failed",
                extra={"job_id": initial_record.job_id},
            )
            return
        finally:
            cleanup_task = asyncio.create_task(
                _close_pubsub(
                    pubsub,
                    channel if subscribed else None,
                    async_cache=async_cache if owns_client else None,
                )
            )
            _PENDING_SSE_CLEANUP_TASKS.add(cleanup_task)
            cleanup_task.add_done_callback(_PENDING_SSE_CLEANUP_TASKS.discard)
            with anyio.CancelScope(shield=True):
                await asyncio.shield(cleanup_task)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
