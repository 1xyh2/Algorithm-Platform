from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy.orm import Session

from app.core.clock import get_clock_now, get_now
from app.core.config import Settings
from app.core.db import get_db
from app.core.redis_clients import create_async_redis_cache
from app.models.contest import Contest
from app.modules.auth.rbac import get_auth_context, resolve_auth_context
from app.modules.auth.types import AuthContext, Role
from app.modules.contests.scoring import (
    mask_progress_dict_for_oi_blind,
    mask_submission_dict_for_oi_blind,
    should_mask_oi_submission,
)
from app.modules.submissions.domain import (
    format_sse_event,
    submission_events_channel,
)
from app.modules.submissions.schemas import (
    SubmissionCreateRequest,
    SubmissionDetailResponse,
    SubmissionListResponse,
    SubmissionSummaryResponse,
)
from app.modules.submissions.service import (
    create_submission,
    get_submission_detail,
    get_visible_submission_or_404,
    is_submission_oi_blind_masked,
    list_problem_submissions,
    submission_to_detail,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["submissions"])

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


def _resolve_sse_auth_and_snapshot(
    request: Request,
    submission_id: int,
) -> tuple[AuthContext, SubmissionDetailResponse]:
    session_factory = request.app.state.session_factory
    now_utc = get_clock_now(app_state=request.app.state)
    with session_factory() as db:
        ctx = resolve_auth_context(
            request,
            db,
            enforce_password_changed=True,
            allow_invalid_acting_org=False,
        )
        submission = get_visible_submission_or_404(db, ctx, submission_id, include_detail=True)
        assert submission.detail is not None
        blind_masked = is_submission_oi_blind_masked(db, ctx, submission, now_utc=now_utc)
        snapshot = submission_to_detail(submission, submission.detail, blind_masked=blind_masked)
    return ctx, snapshot


def _read_submission_snapshot(
    session_factory: Any,
    ctx: AuthContext,
    submission_id: int,
    *,
    app_state: Any | None = None,
) -> SubmissionDetailResponse | None:
    now_utc = get_clock_now(app_state=app_state)
    with session_factory() as db:
        try:
            submission = get_visible_submission_or_404(db, ctx, submission_id, include_detail=True)
        except Exception:
            return None
        if submission.detail is None:
            return None
        blind_masked = is_submission_oi_blind_masked(db, ctx, submission, now_utc=now_utc)
        return submission_to_detail(submission, submission.detail, blind_masked=blind_masked)


def _is_contest_submission_blind_masked(
    session_factory: Any,
    ctx: AuthContext,
    context_type: str,
    context_id: int | None,
    *,
    app_state: Any | None = None,
) -> bool:
    if context_type != "contest" or context_id is None or ctx.actor_user.role != Role.STUDENT:
        return False
    now_utc = get_clock_now(app_state=app_state)
    with session_factory() as db:
        contest = db.get(Contest, int(context_id))
        if contest is None:
            return False
        return should_mask_oi_submission(
            contest,
            actor_role=ctx.actor_user.role,
            now_utc=now_utc,
        )


def _snapshot_to_progress_payload(snapshot: SubmissionDetailResponse) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_type": snapshot.status,
        "submission_id": snapshot.id,
        "judge_job_id": snapshot.judge_job_id,
        "status": snapshot.status,
        "passed_cases": snapshot.passed_cases,
        "judged_cases": None if snapshot.blind_masked else len(snapshot.case_results or []),
        "total_cases": snapshot.total_cases,
    }
    if snapshot.blind_masked:
        payload["blind_masked"] = True
    return payload


@router.post(
    "/api/v1/problems/{problem_id_or_code}/submissions",
    response_model=SubmissionSummaryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_problem_solution(
    problem_id_or_code: str,
    payload: SubmissionCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> SubmissionSummaryResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return create_submission(
        db,
        ctx,
        problem_id_or_code,
        payload,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        settings=settings,
        now_utc=now_utc,
    )


@router.get(
    "/api/v1/problems/{problem_id_or_code}/submissions",
    response_model=SubmissionListResponse,
)
def get_problem_submissions(
    problem_id_or_code: str,
    scope: Literal["mine", "org"] = Query(default="mine"),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> SubmissionListResponse:
    return list_problem_submissions(
        db,
        ctx,
        problem_id_or_code,
        scope=scope,
        page=page,
        page_size=page_size,
        now_utc=now_utc,
    )


@router.get(
    "/api/v1/submissions/{submission_id}",
    response_model=SubmissionDetailResponse,
)
def read_submission(
    submission_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> SubmissionDetailResponse:
    return get_submission_detail(db, ctx, submission_id, now_utc=now_utc)


@router.get("/api/v1/submissions/{submission_id}/events")
async def stream_submission_events(
    submission_id: int,
    request: Request,
) -> StreamingResponse:
    ctx, initial_snapshot = await anyio.to_thread.run_sync(
        _resolve_sse_auth_and_snapshot,
        request,
        submission_id,
    )
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    shared_async_cache: AsyncRedis | None = getattr(request.app.state, "async_redis_cache", None)
    channel = submission_events_channel(initial_snapshot.id)
    keepalive_interval = settings.submission_sse_keepalive_seconds
    stream_timeout = settings.submission_sse_timeout_seconds

    async def event_stream() -> AsyncIterator[str]:
        if initial_snapshot.is_terminal:
            yield format_sse_event("result", initial_snapshot.model_dump(mode="json"))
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

            current = await anyio.to_thread.run_sync(
                lambda: _read_submission_snapshot(
                    session_factory,
                    ctx,
                    initial_snapshot.id,
                    app_state=request.app.state,
                )
            )
            if current is None:
                return
            if current.is_terminal:
                yield format_sse_event("result", current.model_dump(mode="json"))
                return

            yield format_sse_event("progress", _snapshot_to_progress_payload(current))

            started_at = time.monotonic()
            last_keepalive = started_at
            last_status = current.status

            while True:
                if await request.is_disconnected():
                    return

                elapsed = time.monotonic() - started_at
                remaining = stream_timeout - elapsed
                if remaining <= 0:
                    final_snapshot = await anyio.to_thread.run_sync(
                        lambda: _read_submission_snapshot(
                            session_factory,
                            ctx,
                            initial_snapshot.id,
                            app_state=request.app.state,
                        )
                    )
                    if final_snapshot is not None and final_snapshot.is_terminal:
                        yield format_sse_event("result", final_snapshot.model_dump(mode="json"))
                    else:
                        yield format_sse_event(
                            "timeout",
                            {"submission_id": initial_snapshot.id, "status": last_status},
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
                            ev_name = parsed.get("event")
                            ev_data = parsed.get("data")
                            if isinstance(ev_data, dict):
                                blind_masked = await anyio.to_thread.run_sync(
                                    lambda: _is_contest_submission_blind_masked(
                                        session_factory,
                                        ctx,
                                        initial_snapshot.context_type,
                                        initial_snapshot.context_id,
                                        app_state=request.app.state,
                                    )
                                )
                                if ev_name == "result" or ev_data.get("is_terminal") is True:
                                    out_data = (
                                        mask_submission_dict_for_oi_blind(ev_data)
                                        if blind_masked
                                        else ev_data
                                    )
                                    yield format_sse_event("result", out_data)
                                    return
                                if isinstance(ev_data.get("status"), str):
                                    last_status = ev_data["status"]
                                out_progress = (
                                    mask_progress_dict_for_oi_blind(ev_data)
                                    if blind_masked
                                    else ev_data
                                )
                                yield format_sse_event("progress", out_progress)
                                last_keepalive = time.monotonic()
                                continue

                now = time.monotonic()
                if now - last_keepalive >= keepalive_interval:
                    recheck = await anyio.to_thread.run_sync(
                        lambda: _read_submission_snapshot(
                            session_factory,
                            ctx,
                            initial_snapshot.id,
                            app_state=request.app.state,
                        )
                    )
                    if recheck is not None and recheck.is_terminal:
                        yield format_sse_event("result", recheck.model_dump(mode="json"))
                        return
                    if recheck is not None:
                        last_status = recheck.status
                    yield ": keepalive\n\n"
                    last_keepalive = now
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "submission SSE stream failed",
                extra={"submission_id": initial_snapshot.id},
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
