from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import anyio
from fastapi import WebSocket, WebSocketDisconnect
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import ClockFn, normalize_utc_naive
from app.core.config import Settings
from app.models.live_session import LiveSession
from app.models.org_user import utc_now
from app.models.problem import Problem
from app.models.submission import Submission
from app.modules.auth.errors import ApiError
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.contests.service import get_active_exam_lock_status
from app.modules.live_sessions.domain import (
    DEFAULT_SHARE_CADENCE_MS,
    FOCUSED_SHARE_CADENCE_MS,
    MAX_ACTIVE_SHARES_PER_SESSION,
    MAX_ANNOTATIONS_PER_STUDENT,
    RATE_LIMIT_CODE_UPDATE_PER_SEC,
    RATE_LIMIT_WB_DELTA_PER_SEC,
    RATE_LIMIT_WB_POINTER_PER_SEC,
    TAKEOVER_LEASE_TTL_SECONDS,
    WB_MAX_PAGES,
    WB_MIN_PAGES,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_SLOW_CONSUMER,
    WS_OUTBOUND_QUEUE_CAP,
    BoundedOutboundQueue,
    EnqueueOutcome,
    LiveDomainError,
    OutboundFrame,
    RoleInSession,
    SlidingWindowRateLimiter,
    StageMode,
    build_stage_for_teacher,
    classify_outbound_frame,
    compute_code_snapshot_sha256,
    default_whiteboard_page_content,
    extract_whiteboard_asset_uuids,
    sanitize_stage_for_student,
    sanitize_student_outbound_payload,
    utc_iso_ms,
)
from app.modules.live_sessions.redis_store import (
    AsyncLiveSessionStore,
    live_broadcast_channel,
    live_direct_channel,
    live_teachers_channel,
)
from app.modules.live_sessions.ws_protocol import (
    ParsedClientEnvelope,
    build_server_frame,
    optional_positive_int,
    parse_client_envelope,
    require_positive_int,
    validate_annotation_payload,
    validate_code_bytes,
    validate_grid_subscribe_ids,
    validate_stage_set_payload,
    validate_wb_elements_delta_payload,
)
from app.modules.ops.domain import (
    OPS_METRICS_WS_WORKER_CONNS_PREFIX,
    OPS_METRICS_WS_WORKERS_SET_KEY,
)
from app.modules.ops.metrics import record_ws_close_4408_metric_async
from app.modules.orgs.quotas import ORG_LIFECYCLE_EVENTS_CHANNEL
from app.modules.problems.assets_service import (
    attach_assets_to_target,
    is_asset_attached_to_class_live_resource,
)

logger = logging.getLogger(__name__)

_SUBSCRIBE_ACK_TIMEOUT_SECONDS = 5.0
_TEACHER_DB_TOUCH_INTERVAL_SECONDS = 60.0
_WORKER_GAUGE_HEARTBEAT_SECONDS = 20.0
_WORKER_GAUGE_TTL_SECONDS = 60
_EXAM_MODE_ACTION_CHECK_INTERVAL_SECONDS = 1.0
_ROSTER_TYPING_BROADCAST_INTERVAL_SECONDS = 2.0
_STAGE_VERSIONED_TYPES: frozenset[str] = frozenset(
    {
        "stage.updated",
        "stage.code_update",
        "stage.custom_run",
        "stage.annotations_updated",
    }
)


@dataclass
class WsConnection:
    conn_id: str
    public_id: str
    live_session_id: int
    org_id: int
    class_id: int
    user_id: int
    username: str
    display_name: str
    actor_role: Role
    role_in_session: RoleInSession
    websocket: WebSocket
    queue: BoundedOutboundQueue = field(
        default_factory=lambda: BoundedOutboundQueue(WS_OUTBOUND_QUEUE_CAP)
    )
    wakeup_event: asyncio.Event = field(default_factory=asyncio.Event)
    closed_event: asyncio.Event = field(default_factory=asyncio.Event)
    rate_limiter: SlidingWindowRateLimiter = field(default_factory=SlidingWindowRateLimiter)
    grid_subscribed_ids: set[int] = field(default_factory=set)
    focused_student_id: int | None = None
    held_takeovers: set[int] = field(default_factory=set)
    seq: int = 0
    last_received_at: float = field(default_factory=time.monotonic)
    last_db_teacher_touch_at: float = field(default_factory=time.monotonic)
    last_exam_check_at: float = 0.0
    exam_locked: bool = False
    last_stage_version: int = 0
    hydrating: bool = False
    pending_hydration_frames: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    pending_close: tuple[int, str] | None = None
    recorded_4408: bool = False
    reader_task: asyncio.Task[None] | None = None
    writer_task: asyncio.Task[None] | None = None
    heartbeat_task: asyncio.Task[None] | None = None


@dataclass
class _SessionSubscription:
    public_id: str
    pubsub: Any
    task: asyncio.Task[None]


async def _await_subscribe_acks(
    pubsub: Any,
    expected_channels: set[str],
    *,
    timeout: float = _SUBSCRIBE_ACK_TIMEOUT_SECONDS,
) -> None:
    remaining_channels = set(expected_channels)
    deadline = time.monotonic() + timeout
    while remaining_channels:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"Timed out awaiting Redis subscribe ack for {sorted(remaining_channels)}")
        msg = await pubsub.get_message(ignore_subscribe_messages=False, timeout=min(0.5, left))
        if msg is None or msg.get("type") != "subscribe":
            continue
        ch = msg.get("channel")
        if isinstance(ch, bytes):
            ch = ch.decode("utf-8", errors="replace")
        if isinstance(ch, str):
            remaining_channels.discard(ch)


def _touch_live_session_teacher_seen(
    session_factory: sessionmaker[Session],
    live_session_id: int,
    now_utc: dt.datetime,
) -> None:
    now_naive = normalize_utc_naive(now_utc)
    try:
        with session_factory() as db:
            db.execute(
                update(LiveSession)
                .where(LiveSession.id == live_session_id, LiveSession.status == "active")
                .values(last_teacher_seen_at=now_naive)
            )
            db.commit()
    except Exception:
        logger.debug(
            "failed to update live_session last_teacher_seen_at",
            extra={"live_session_id": live_session_id},
        )


def _lookup_latest_student_verdict(
    session_factory: sessionmaker[Session],
    *,
    org_id: int,
    student_id: int,
    problem_code: str | None,
) -> str | None:
    if not problem_code:
        return None
    cleaned = problem_code.strip()
    if not cleaned:
        return None
    try:
        with session_factory() as db:
            from sqlalchemy import select

            row = db.execute(
                select(Submission.verdict)
                .join(Problem, Problem.id == Submission.problem_id)
                .where(
                    Submission.user_id == student_id,
                    Submission.org_id == org_id,
                    Problem.problem_code == cleaned,
                    Submission.verdict.is_not(None),
                )
                .order_by(Submission.created_at.desc(), Submission.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            return str(row) if row else None
    except Exception:
        return None


def _attach_wb_assets_sync(
    session_factory: sessionmaker[Session],
    *,
    public_ids: list[str],
    live_session_id: int,
    org_id: int,
    class_id: int,
    actor_user_id: int,
    actor_role: Role,
    now_utc: dt.datetime,
) -> None:
    with session_factory() as db:
        try:
            attach_assets_to_target(
                db,
                public_ids=public_ids,
                target_type="live_session",
                target_id=live_session_id,
                org_id=org_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                allow_existing_asset=lambda _db, asset: is_asset_attached_to_class_live_resource(
                    _db,
                    asset,
                    org_id=org_id,
                    class_id=class_id,
                ),
                now_utc=now_utc,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise


def _is_student_exam_locked_sync(
    session_factory: sessionmaker[Session],
    *,
    org_id: int,
    user_id: int,
    username: str,
    display_name: str,
    now_utc: dt.datetime,
) -> tuple[bool, int | None]:
    actor = ActorUser(
        id=user_id,
        org_id=org_id,
        org_name=None,
        username=username,
        display_name=display_name,
        role=Role.STUDENT,
        status=UserStatus.ACTIVE,
        must_change_password=False,
        avatar_url=None,
        preferred_language="cpp20",
        bio=None,
    )
    ctx = AuthContext(
        actor_user=actor,
        effective_org_id=org_id,
        is_acting_org=False,
        session_id="ws-exam-check",
    )
    with session_factory() as db:
        lock = get_active_exam_lock_status(db, ctx=ctx, now_utc=now_utc)
        return bool(lock.in_active_exam), lock.contest_id


class SessionHub:
    def __init__(
        self,
        *,
        async_redis_realtime: AsyncRedis,
        async_redis_cache: AsyncRedis,
        sync_redis_cache: Redis | None,
        session_factory: sessionmaker[Session],
        settings: Settings,
        clock: ClockFn | None = None,
    ) -> None:
        self._async_redis_realtime = async_redis_realtime
        self._async_redis_cache = async_redis_cache
        self._sync_redis_cache = sync_redis_cache
        self._store = AsyncLiveSessionStore(async_redis_realtime)
        self._session_factory = session_factory
        self._settings = settings
        self._clock = clock or utc_now
        self._worker_id = f"{os.getpid()}:{uuid.uuid4().hex[:8]}"

        self._connections_by_id: dict[str, WsConnection] = {}
        self._connections_by_session: dict[str, set[str]] = {}
        self._subscriptions: dict[str, _SessionSubscription] = {}
        self._subscription_locks: dict[str, asyncio.Lock] = {}
        self._grace_timers: dict[tuple[str, int], asyncio.Task[None]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._last_stage_version_by_session: dict[str, int] = {}
        self._last_stage_meta_by_session: dict[str, dict[str, Any]] = {}
        self._last_typing_roster_broadcast: dict[tuple[str, int], float] = {}

        self._org_lifecycle_pubsub: Any | None = None
        self._org_lifecycle_task: asyncio.Task[None] | None = None
        self._gauge_task: asyncio.Task[None] | None = None
        self._started = False
        self._closing = False

    @property
    def active_connection_count(self) -> int:
        return len(self._connections_by_id)

    @property
    def active_session_count(self) -> int:
        return len(self._connections_by_session)

    def _now_utc(self) -> dt.datetime:
        return normalize_utc_naive(self._clock())

    def _now_iso(self) -> str:
        return utc_iso_ms(self._now_utc())

    async def start(self) -> None:
        if self._started:
            return
        self._closing = False
        self._started = True

        try:
            pubsub = self._async_redis_cache.pubsub(ignore_subscribe_messages=False)
            await pubsub.subscribe(ORG_LIFECYCLE_EVENTS_CHANNEL)
            await _await_subscribe_acks(pubsub, {ORG_LIFECYCLE_EVENTS_CHANNEL})
            self._org_lifecycle_pubsub = pubsub
            self._org_lifecycle_task = asyncio.create_task(
                self._org_lifecycle_loop(),
                name="live-hub-org-lifecycle",
            )
        except Exception:
            logger.exception("failed to start org lifecycle pubsub listener on live session hub")

        self._gauge_task = asyncio.create_task(
            self._worker_gauge_loop(),
            name="live-hub-worker-gauge",
        )
        await self._publish_worker_connection_gauge()

    async def close(self) -> None:
        self._closing = True
        self._started = False

        for conn in list(self._connections_by_id.values()):
            self._schedule_close(conn, code=1001, reason="SERVER_SHUTDOWN")

        for timer in list(self._grace_timers.values()):
            timer.cancel()
        self._grace_timers.clear()
        self._last_typing_roster_broadcast.clear()

        if self._background_tasks:
            pending = list(self._background_tasks)
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=2.0,
                )
            except asyncio.TimeoutError:
                for task in pending:
                    if not task.done():
                        task.cancel()
            self._background_tasks.clear()

        for pub_id in list(self._subscriptions.keys()):
            await self._teardown_session_subscription(pub_id)

        if self._org_lifecycle_task is not None:
            self._org_lifecycle_task.cancel()
            try:
                await self._org_lifecycle_task
            except (asyncio.CancelledError, Exception):
                pass
            self._org_lifecycle_task = None

        if self._org_lifecycle_pubsub is not None:
            try:
                await asyncio.wait_for(
                    self._org_lifecycle_pubsub.unsubscribe(ORG_LIFECYCLE_EVENTS_CHANNEL),
                    timeout=2.0,
                )
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._org_lifecycle_pubsub.aclose(), timeout=2.0)
            except Exception:
                pass
            self._org_lifecycle_pubsub = None

        if self._gauge_task is not None:
            self._gauge_task.cancel()
            try:
                await self._gauge_task
            except (asyncio.CancelledError, Exception):
                pass
            self._gauge_task = None

        try:
            pipe = self._async_redis_cache.pipeline(transaction=True)
            pipe.delete(f"{OPS_METRICS_WS_WORKER_CONNS_PREFIX}{self._worker_id}")
            pipe.srem(OPS_METRICS_WS_WORKERS_SET_KEY, self._worker_id)
            await pipe.execute()
        except Exception:
            pass

    async def _publish_worker_connection_gauge(self) -> None:
        key = f"{OPS_METRICS_WS_WORKER_CONNS_PREFIX}{self._worker_id}"
        count = len(self._connections_by_id)
        try:
            pipe = self._async_redis_cache.pipeline(transaction=True)
            pipe.set(key, str(count), ex=_WORKER_GAUGE_TTL_SECONDS)
            pipe.sadd(OPS_METRICS_WS_WORKERS_SET_KEY, self._worker_id)
            await pipe.execute()
        except Exception:
            pass

    async def _worker_gauge_loop(self) -> None:
        try:
            while not self._closing:
                await asyncio.sleep(_WORKER_GAUGE_HEARTBEAT_SECONDS)
                await self._publish_worker_connection_gauge()
        except asyncio.CancelledError:
            return

    async def _org_lifecycle_loop(self) -> None:
        pubsub = self._org_lifecycle_pubsub
        if pubsub is None:
            return
        try:
            while not self._closing:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None or msg.get("type") != "message":
                    continue
                raw = msg.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                if not isinstance(raw, str):
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("disconnect_websockets") is True:
                    raw_org_id = event.get("org_id")
                    if isinstance(raw_org_id, int) and not isinstance(raw_org_id, bool):
                        status_str = str(event.get("status") or "inactive").lower()
                        self.drain_organization_sockets(
                            org_id=raw_org_id,
                            reason=f"org_{status_str}",
                        )
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("org lifecycle listener loop crashed")

    def drain_organization_sockets(self, *, org_id: int, reason: str) -> int:
        closed = 0
        for conn in list(self._connections_by_id.values()):
            if conn.org_id == org_id:
                self._enqueue_on_conn(
                    conn,
                    "session.ended",
                    {"public_id": conn.public_id, "end_reason": reason},
                )
                self._schedule_close(
                    conn,
                    code=WS_CLOSE_FORBIDDEN,
                    reason=reason.upper()[:64],
                )
                closed += 1
        return closed

    def close_session_local(
        self,
        public_id: str,
        *,
        end_reason: str,
        close_code: int = 1000,
    ) -> int:
        conn_ids = list(self._connections_by_session.get(public_id, ()))
        for cid in conn_ids:
            conn = self._connections_by_id.get(cid)
            if conn is None:
                continue
            self._enqueue_on_conn(
                conn,
                "session.ended",
                {"public_id": public_id, "end_reason": end_reason},
            )
            self._schedule_close(conn, code=close_code, reason=end_reason.upper()[:64])
        return len(conn_ids)

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _observe_stage_meta(
        self,
        public_id: str,
        payload: Mapping[str, Any],
        *,
        is_full_stage: bool,
    ) -> bool:
        raw_ver = payload.get("stage_version")
        has_ver = isinstance(raw_ver, int) and not isinstance(raw_ver, bool)
        ver = int(raw_ver) if has_ver else 0
        cur_ver = self._last_stage_version_by_session.get(public_id, -1)
        if has_ver and cur_ver >= 0 and ver < cur_ver:
            return False
        if is_full_stage:
            if has_ver and ver >= cur_ver:
                self._last_stage_version_by_session[public_id] = ver
            if not has_ver or ver >= cur_ver:
                is_anon = bool(payload.get("anonymous", False))
                self._last_stage_meta_by_session[public_id] = {
                    "stage_version": ver,
                    "mode": payload.get("mode"),
                    "anonymous": is_anon,
                    "anonymous_label": (
                        payload.get("anonymous_label") or payload.get("student_display_label")
                        if is_anon
                        else None
                    ),
                }
        return True

    def _enqueue_on_conn(
        self,
        conn: WsConnection,
        msg_type: str,
        payload: Mapping[str, Any],
    ) -> EnqueueOutcome:
        if conn.closed_event.is_set() or conn.pending_close is not None:
            return EnqueueOutcome.ENQUEUED
        if conn.hydrating and msg_type not in ("session.state_sync", "session.ended"):
            conn.pending_hydration_frames.append((msg_type, dict(payload)))
            return EnqueueOutcome.ENQUEUED
        if msg_type == "session.state_sync":
            stage_obj = payload.get("stage")
            raw_ver = stage_obj.get("stage_version") if isinstance(stage_obj, Mapping) else None
            if isinstance(raw_ver, int) and not isinstance(raw_ver, bool):
                if raw_ver < conn.last_stage_version:
                    return EnqueueOutcome.ENQUEUED
                if raw_ver > conn.last_stage_version:
                    conn.last_stage_version = raw_ver
        elif msg_type in _STAGE_VERSIONED_TYPES:
            raw_ver = payload.get("stage_version")
            if isinstance(raw_ver, int) and not isinstance(raw_ver, bool):
                if raw_ver < conn.last_stage_version:
                    return EnqueueOutcome.ENQUEUED
                if msg_type == "stage.updated" and raw_ver > conn.last_stage_version:
                    conn.last_stage_version = raw_ver
        outbound_payload: dict[str, Any]
        if conn.role_in_session == RoleInSession.STUDENT:
            stage_meta = self._last_stage_meta_by_session.get(conn.public_id) or {}
            if msg_type in ("session.state_sync", "stage.updated"):
                outbound_payload = sanitize_student_outbound_payload(msg_type, payload)
            else:
                stage_anon = bool(stage_meta.get("anonymous", False))
                anon_label = stage_meta.get("anonymous_label") if stage_anon else None
                outbound_payload = sanitize_student_outbound_payload(
                    msg_type,
                    payload,
                    stage_anonymous=stage_anon,
                    anonymous_label=anon_label,
                )
        else:
            outbound_payload = dict(payload)

        priority, supersede_key = classify_outbound_frame(msg_type, outbound_payload)
        outcome = conn.queue.enqueue(
            OutboundFrame(
                msg_type=msg_type,
                payload=outbound_payload,
                priority=priority,
                supersede_key=supersede_key,
            )
        )
        if outcome == EnqueueOutcome.OVERFLOW:
            self._trigger_slow_consumer_close(conn, reason="queue_overflow")
            return outcome
        conn.wakeup_event.set()
        return outcome

    def _trigger_slow_consumer_close(self, conn: WsConnection, *, reason: str) -> None:
        if conn.recorded_4408:
            return
        conn.recorded_4408 = True
        self._spawn_bg_task(record_ws_close_4408_metric_async(self._async_redis_cache))
        logger.warning(
            "closing slow live-session websocket with 4408",
            extra={
                "public_id": conn.public_id,
                "org_id": conn.org_id,
                "user_id": conn.user_id,
                "role_in_session": conn.role_in_session.value,
                "reason": reason,
                "queue_depth": len(conn.queue),
                "shed_count": conn.queue.shed_count,
            },
        )
        conn.queue.clear()
        self._schedule_close(conn, code=WS_CLOSE_SLOW_CONSUMER, reason="SLOW_CONSUMER")

    def _schedule_close(self, conn: WsConnection, *, code: int, reason: str) -> None:
        if conn.pending_close is None:
            conn.pending_close = (code, reason)
        conn.wakeup_event.set()

    async def _ensure_session_subscription(self, public_id: str) -> None:
        lock = self._subscription_locks.setdefault(public_id, asyncio.Lock())
        async with lock:
            if public_id in self._subscriptions:
                return
            channels = [
                live_broadcast_channel(public_id),
                live_teachers_channel(public_id),
                live_direct_channel(public_id),
            ]
            pubsub = self._async_redis_realtime.pubsub(ignore_subscribe_messages=False)
            await pubsub.subscribe(*channels)
            await _await_subscribe_acks(pubsub, set(channels))
            task = asyncio.create_task(
                self._session_pubsub_loop(public_id, pubsub),
                name=f"live-hub-sub-{public_id[:8]}",
            )
            self._subscriptions[public_id] = _SessionSubscription(
                public_id=public_id,
                pubsub=pubsub,
                task=task,
            )

    async def _teardown_session_subscription(self, public_id: str) -> None:
        lock = self._subscription_locks.get(public_id)
        if lock is None:
            return
        async with lock:
            if self._connections_by_session.get(public_id):
                return
            sub = self._subscriptions.pop(public_id, None)
            self._subscription_locks.pop(public_id, None)
            self._last_stage_version_by_session.pop(public_id, None)
            self._last_stage_meta_by_session.pop(public_id, None)
            for key in [k for k in self._last_typing_roster_broadcast if k[0] == public_id]:
                self._last_typing_roster_broadcast.pop(key, None)
        if sub is None:
            return
        sub.task.cancel()
        try:
            await sub.task
        except (asyncio.CancelledError, Exception):
            pass
        try:
            await asyncio.wait_for(sub.pubsub.unsubscribe(), timeout=2.0)
        except Exception:
            pass
        try:
            await asyncio.wait_for(sub.pubsub.aclose(), timeout=2.0)
        except Exception:
            pass

    async def _session_pubsub_loop(self, public_id: str, pubsub: Any) -> None:
        b_chan = live_broadcast_channel(public_id)
        t_chan = live_teachers_channel(public_id)
        d_chan = live_direct_channel(public_id)
        try:
            while not self._closing:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None or msg.get("type") != "message":
                    continue
                ch = msg.get("channel")
                if isinstance(ch, bytes):
                    ch = ch.decode("utf-8", errors="replace")
                raw = msg.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                if not isinstance(raw, str):
                    continue
                try:
                    envelope = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(envelope, dict):
                    continue
                msg_type = str(envelope.get("type") or "")
                payload = envelope.get("payload")
                if not msg_type or not isinstance(payload, dict):
                    continue

                if ch == b_chan:
                    self._fanout_broadcast(
                        public_id,
                        msg_type,
                        payload,
                        close_code=envelope.get("close_code"),
                    )
                elif ch == t_chan:
                    self._fanout_teachers(public_id, msg_type, payload)
                elif ch == d_chan:
                    target_uid = envelope.get("target_user_id")
                    exclude_cid = envelope.get("exclude_conn_id")
                    if isinstance(target_uid, int) and not isinstance(target_uid, bool):
                        self._fanout_direct(
                            public_id,
                            target_uid,
                            msg_type,
                            payload,
                            exclude_conn_id=exclude_cid if isinstance(exclude_cid, str) else None,
                        )
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("live session pubsub loop failed", extra={"public_id": public_id})

    def _fanout_broadcast(
        self,
        public_id: str,
        msg_type: str,
        payload: dict[str, Any],
        *,
        close_code: int | None = None,
    ) -> None:
        if msg_type in _STAGE_VERSIONED_TYPES:
            if not self._observe_stage_meta(
                public_id,
                payload,
                is_full_stage=(msg_type == "stage.updated"),
            ):
                return
        conn_ids = list(self._connections_by_session.get(public_id, ()))
        for cid in conn_ids:
            conn = self._connections_by_id.get(cid)
            if conn is None:
                continue
            if msg_type == "session.ended":
                self._enqueue_on_conn(conn, msg_type, payload)
                resolved_code = int(close_code) if isinstance(close_code, int) else 1000
                reason = str(payload.get("end_reason") or "SESSION_ENDED").upper()[:64]
                self._schedule_close(conn, code=resolved_code, reason=reason)
                continue
            if msg_type in ("stage.updated", "stage.code_update", "stage.annotations_updated"):
                if conn.role_in_session != RoleInSession.STUDENT:
                    continue
            self._enqueue_on_conn(conn, msg_type, payload)

    def _fanout_teachers(
        self,
        public_id: str,
        msg_type: str,
        payload: dict[str, Any],
    ) -> None:
        if msg_type in _STAGE_VERSIONED_TYPES:
            if not self._observe_stage_meta(
                public_id,
                payload,
                is_full_stage=(msg_type == "stage.updated"),
            ):
                return
        conn_ids = list(self._connections_by_session.get(public_id, ()))
        for cid in conn_ids:
            conn = self._connections_by_id.get(cid)
            if conn is None or conn.role_in_session != RoleInSession.TEACHER:
                continue
            if msg_type in ("takeover.reclaimed", "takeover.released"):
                sid = payload.get("student_id")
                if isinstance(sid, int):
                    conn.held_takeovers.discard(sid)
            if msg_type == "code.grid_patch":
                sid = payload.get("student_id")
                if not isinstance(sid, int):
                    continue
                if sid not in conn.grid_subscribed_ids and conn.focused_student_id != sid:
                    continue
            self._enqueue_on_conn(conn, msg_type, payload)

    def _fanout_direct(
        self,
        public_id: str,
        target_user_id: int,
        msg_type: str,
        payload: dict[str, Any],
        *,
        exclude_conn_id: str | None = None,
    ) -> None:
        conn_ids = list(self._connections_by_session.get(public_id, ()))
        for cid in conn_ids:
            if exclude_conn_id is not None and cid == exclude_conn_id:
                continue
            conn = self._connections_by_id.get(cid)
            if conn is None or conn.user_id != target_user_id:
                continue
            self._enqueue_on_conn(conn, msg_type, payload)

    async def _writer_loop(self, conn: WsConnection) -> None:
        send_timeout = self._settings.live_session_ws_send_timeout_seconds
        try:
            while not conn.closed_event.is_set():
                if conn.pending_close is not None:
                    code, reason = conn.pending_close
                    while True:
                        queued = conn.queue.pop_left()
                        if queued is None:
                            break
                        conn.seq += 1
                        raw = build_server_frame(queued.msg_type, queued.payload, seq=conn.seq)
                        try:
                            await asyncio.wait_for(conn.websocket.send_text(raw), timeout=1.0)
                        except Exception:
                            break
                    try:
                        await asyncio.wait_for(
                            conn.websocket.close(code=code, reason=reason),
                            timeout=1.0,
                        )
                    except Exception:
                        pass
                    conn.closed_event.set()
                    if conn.reader_task is not None and not conn.reader_task.done():
                        conn.reader_task.cancel()
                    return

                frame = conn.queue.pop_left()
                if frame is None:
                    conn.wakeup_event.clear()
                    if conn.pending_close is not None or len(conn.queue) > 0:
                        continue
                    await conn.wakeup_event.wait()
                    continue

                conn.seq += 1
                raw = build_server_frame(frame.msg_type, frame.payload, seq=conn.seq)
                try:
                    await asyncio.wait_for(conn.websocket.send_text(raw), timeout=send_timeout)
                except asyncio.TimeoutError:
                    self._trigger_slow_consumer_close(conn, reason="send_timeout")
                except Exception:
                    conn.closed_event.set()
                    if conn.reader_task is not None and not conn.reader_task.done():
                        conn.reader_task.cancel()
                    return
        except asyncio.CancelledError:
            return

    async def _enforce_student_exam_mode(
        self,
        conn: WsConnection,
        *,
        force: bool = False,
    ) -> bool:
        if (
            conn.role_in_session != RoleInSession.STUDENT
            or conn.actor_role != Role.STUDENT
            or conn.closed_event.is_set()
        ):
            return False
        if conn.exam_locked:
            return True
        now_mono = time.monotonic()
        if (
            not force
            and conn.last_exam_check_at > 0.0
            and (now_mono - conn.last_exam_check_at) < _EXAM_MODE_ACTION_CHECK_INTERVAL_SECONDS
        ):
            return False
        conn.last_exam_check_at = now_mono
        try:
            in_exam, _contest_id = await anyio.to_thread.run_sync(
                lambda: _is_student_exam_locked_sync(
                    self._session_factory,
                    org_id=conn.org_id,
                    user_id=conn.user_id,
                    username=conn.username,
                    display_name=conn.display_name,
                    now_utc=self._now_utc(),
                )
            )
        except Exception:
            logger.debug(
                "failed mid-session exam mode check",
                extra={"public_id": conn.public_id, "user_id": conn.user_id},
            )
            return False
        if not in_exam:
            return False

        conn.exam_locked = True
        self._cancel_student_grace_timer(conn.public_id, conn.user_id)
        try:
            if await self._store.get_share(conn.public_id, conn.user_id) is not None:
                await self._remove_student_share_and_fallback(
                    conn.public_id,
                    conn.user_id,
                    reason="exam_mode_active",
                )
        except Exception:
            logger.warning(
                "failed to clean student share on mid-session exam lock",
                extra={"public_id": conn.public_id, "user_id": conn.user_id},
            )
        self._schedule_close(conn, code=WS_CLOSE_FORBIDDEN, reason="EXAM_MODE_ACTIVE")
        return True

    async def _heartbeat_loop(self, conn: WsConnection) -> None:
        ping_interval = self._settings.live_session_ws_ping_interval_seconds
        idle_timeout = self._settings.live_session_ws_idle_timeout_seconds
        sleep_step = min(ping_interval, max(0.5, idle_timeout / 2.0))
        try:
            while not conn.closed_event.is_set():
                await asyncio.sleep(sleep_step)
                if conn.closed_event.is_set() or conn.pending_close is not None:
                    return
                now_mono = time.monotonic()
                if now_mono - conn.last_received_at >= idle_timeout:
                    self._schedule_close(conn, code=1001, reason="IDLE_TIMEOUT")
                    return
                if conn.role_in_session == RoleInSession.STUDENT:
                    if await self._enforce_student_exam_mode(conn, force=True):
                        return
                self._enqueue_on_conn(conn, "ping", {})
                if conn.role_in_session == RoleInSession.TEACHER:
                    try:
                        await self._store.refresh_teacher_heartbeat(conn.public_id, conn.conn_id)
                    except Exception:
                        pass
                    if now_mono - conn.last_db_teacher_touch_at >= _TEACHER_DB_TOUCH_INTERVAL_SECONDS:
                        conn.last_db_teacher_touch_at = now_mono
                        await anyio.to_thread.run_sync(
                            _touch_live_session_teacher_seen,
                            self._session_factory,
                            conn.live_session_id,
                            self._now_utc(),
                        )
        except asyncio.CancelledError:
            return

    async def _build_state_sync_payload(
        self,
        conn: WsConnection,
        *,
        session_meta: dict[str, Any],
    ) -> dict[str, Any]:
        pub = conn.public_id
        stage = await self._store.get_stage(pub)
        self._observe_stage_meta(pub, stage, is_full_stage=True)
        conn.last_stage_version = max(
            conn.last_stage_version,
            int(stage.get("stage_version") or 0),
        )
        shares = await self._store.get_shares(pub)
        wb_pages = await self._store.get_wb_pages(pub)
        active_page_id = str(wb_pages.get("active_page_id") or "page-1")
        active_page_content = await self._store.get_wb_page_content(pub, active_page_id)
        viewport = await self._store.get_wb_viewport(pub)

        stage_sid = stage.get("student_id")
        stage_code: dict[str, Any] | None = None
        stage_anns: list[dict[str, Any]] = []
        stage_share = shares.get(int(stage_sid)) if isinstance(stage_sid, int) else None
        if (
            stage.get("mode") in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value)
            and isinstance(stage_sid, int)
        ):
            stage_code = await self._store.get_code_snapshot(pub, stage_sid)
            stage_anns = await self._store.get_annotations(pub, stage_sid)

        whiteboard_payload = {
            "active_page_id": active_page_id,
            "pages": list(wb_pages.get("pages") or []),
            "elements": list((active_page_content.get("elements") or {}).values()),
            "files": dict(active_page_content.get("files") or {}),
            "page_version": int(active_page_content.get("page_version") or 0),
            "viewport": viewport,
        }

        if conn.role_in_session == RoleInSession.STUDENT:
            stage_payload = sanitize_stage_for_student(
                stage,
                code_snapshot=stage_code,
                annotations=stage_anns,
                student_display_name=(
                    str(stage_share.get("display_name"))
                    if isinstance(stage_share, Mapping) and stage_share.get("display_name")
                    else None
                ),
            )
            my_share = shares.get(conn.user_id)
            my_takeover = await self._store.get_takeover(pub, conn.user_id)
            my_annotations = await self._store.get_annotations(pub, conn.user_id)
            focused_or_staged = await self._store.is_student_focused_or_showcased(pub, conn.user_id)
            return {
                "session": session_meta,
                "role_in_session": conn.role_in_session.value,
                "stage": stage_payload,
                "whiteboard": whiteboard_payload,
                "self_state": {
                    "sharing": my_share is not None,
                    "share_status": my_share.get("status") if my_share else None,
                    "hand_raised": bool(my_share.get("hand_raised")) if my_share else False,
                    "cadence_ms": (
                        FOCUSED_SHARE_CADENCE_MS if focused_or_staged else DEFAULT_SHARE_CADENCE_MS
                    ),
                    "under_takeover": my_takeover is not None,
                    "takeover": (
                        {
                            "teacher_id": my_takeover.get("teacher_id"),
                            "teacher_name": my_takeover.get("teacher_name"),
                            "revision": my_takeover.get("revision"),
                            "expires_at": my_takeover.get("expires_at"),
                        }
                        if my_takeover is not None
                        else None
                    ),
                    "annotations": my_annotations,
                },
            }

        stage_payload = build_stage_for_teacher(
            stage,
            code_snapshot=stage_code,
            annotations=stage_anns,
            student_username=(
                str(stage_share.get("username"))
                if isinstance(stage_share, Mapping) and stage_share.get("username")
                else None
            ),
            student_display_name=(
                str(stage_share.get("display_name"))
                if isinstance(stage_share, Mapping) and stage_share.get("display_name")
                else None
            ),
        )
        roster_shares: list[dict[str, Any]] = []
        for sid, share_meta in sorted(shares.items()):
            takeover = await self._store.get_takeover(pub, sid)
            entry = dict(share_meta)
            entry["takeover"] = takeover
            roster_shares.append(entry)

        return {
            "session": session_meta,
            "role_in_session": conn.role_in_session.value,
            "stage": stage_payload,
            "whiteboard": whiteboard_payload,
            "self_state": {
                "conn_id": conn.conn_id,
                "focused_student_id": conn.focused_student_id,
                "grid_subscribed_ids": sorted(conn.grid_subscribed_ids),
            },
            "roster_shares": roster_shares,
        }

    def _finish_hydration(
        self,
        conn: WsConnection,
        state_sync: Mapping[str, Any],
    ) -> None:
        conn.hydrating = False
        self._enqueue_on_conn(conn, "session.state_sync", state_sync)
        buffered = conn.pending_hydration_frames
        conn.pending_hydration_frames = []
        for buffered_type, buffered_payload in buffered:
            if buffered_type == "stage.updated":
                raw_ver = buffered_payload.get("stage_version")
                if (
                    isinstance(raw_ver, int)
                    and not isinstance(raw_ver, bool)
                    and raw_ver <= conn.last_stage_version
                ):
                    continue
            self._enqueue_on_conn(conn, buffered_type, buffered_payload)

    async def handle_connection(
        self,
        conn: WsConnection,
        *,
        session_meta: dict[str, Any],
    ) -> None:
        pub = conn.public_id
        self._connections_by_id[conn.conn_id] = conn

        try:
            await self._ensure_session_subscription(pub)

            if conn.role_in_session == RoleInSession.TEACHER:
                await self._store.register_teacher_online(pub, conn.conn_id)
                await anyio.to_thread.run_sync(
                    _touch_live_session_teacher_seen,
                    self._session_factory,
                    conn.live_session_id,
                    self._now_utc(),
                )
            else:
                await self._store.register_student_conn(pub, conn.user_id, conn.conn_id)
                self._cancel_student_grace_timer(pub, conn.user_id)
                existing_share = await self._store.get_share(pub, conn.user_id)
                if existing_share is not None and existing_share.get("status") == "reconnecting":
                    existing_share["status"] = "active"
                    existing_share["disconnected_at"] = None
                    existing_share["updated_at"] = self._now_iso()
                    await self._store.set_share(pub, conn.user_id, existing_share)
                    await self._store.publish_teachers(pub, "share.roster_updated", existing_share)

            conn.hydrating = True
            self._connections_by_session.setdefault(pub, set()).add(conn.conn_id)
            state_sync = await self._build_state_sync_payload(conn, session_meta=session_meta)
            self._finish_hydration(conn, state_sync)
            await self._publish_worker_connection_gauge()

            conn.writer_task = asyncio.create_task(
                self._writer_loop(conn),
                name=f"live-ws-writer-{conn.conn_id[:8]}",
            )
            conn.heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(conn),
                name=f"live-ws-hb-{conn.conn_id[:8]}",
            )
            conn.reader_task = asyncio.current_task()

            while not conn.closed_event.is_set():
                try:
                    raw_text = await conn.websocket.receive_text()
                except WebSocketDisconnect:
                    break
                except asyncio.CancelledError:
                    break
                except Exception:
                    break

                conn.last_received_at = time.monotonic()
                await self._dispatch_client_text(conn, raw_text)
        finally:
            await self._cleanup_connection(conn)

    async def _cleanup_connection(self, conn: WsConnection) -> None:
        conn.closed_event.set()
        conn.wakeup_event.set()
        if conn.heartbeat_task is not None and not conn.heartbeat_task.done():
            conn.heartbeat_task.cancel()
        if conn.writer_task is not None and not conn.writer_task.done():
            conn.writer_task.cancel()
        for task in (conn.heartbeat_task, conn.writer_task):
            if task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

        pub = conn.public_id
        self._connections_by_id.pop(conn.conn_id, None)
        session_set = self._connections_by_session.get(pub)
        if session_set is not None:
            session_set.discard(conn.conn_id)
            if not session_set:
                self._connections_by_session.pop(pub, None)

        await self._publish_worker_connection_gauge()

        try:
            if conn.role_in_session == RoleInSession.TEACHER:
                await self._on_teacher_disconnect(conn)
            else:
                await self._on_student_disconnect(conn)
        except Exception:
            logger.exception(
                "error cleaning up disconnected live-session websocket",
                extra={"public_id": pub, "user_id": conn.user_id},
            )

        if pub not in self._connections_by_session:
            await self._teardown_session_subscription(pub)

    async def _on_teacher_disconnect(self, conn: WsConnection) -> None:
        pub = conn.public_id
        prev_focus = conn.focused_student_id
        held_sids = list(conn.held_takeovers)
        conn.held_takeovers.clear()
        conn.focused_student_id = None

        await self._store.unregister_teacher_online(pub, conn.conn_id)
        await anyio.to_thread.run_sync(
            _touch_live_session_teacher_seen,
            self._session_factory,
            conn.live_session_id,
            self._now_utc(),
        )
        if prev_focus is not None:
            await self._sync_student_cadence(pub, prev_focus)

        for sid in held_sids:
            released, prev_record = await self._store.release_takeover_if_owner(
                pub,
                sid,
                teacher_conn_id=conn.conn_id,
            )
            if released:
                payload = {
                    "student_id": sid,
                    "teacher_id": conn.user_id,
                    "teacher_name": conn.display_name,
                    "reason": "teacher_disconnected",
                    "read_only": False,
                    "revision": int((prev_record or {}).get("revision") or 0),
                }
                await self._store.publish_direct(
                    pub,
                    target_user_id=sid,
                    msg_type="takeover.released",
                    payload=payload,
                )
                await self._store.publish_teachers(pub, "takeover.released", payload)

    async def _on_student_disconnect(self, conn: WsConnection) -> None:
        pub = conn.public_id
        sid = conn.user_id
        remaining = await self._store.unregister_student_conn(pub, sid, conn.conn_id)
        if remaining > 0 or conn.exam_locked:
            return
        share = await self._store.get_share(pub, sid)
        if share is None:
            return
        disconnected_at = self._now_iso()
        share["status"] = "reconnecting"
        share["disconnected_at"] = disconnected_at
        share["updated_at"] = disconnected_at
        await self._store.set_share(pub, sid, share)
        await self._store.publish_teachers(pub, "share.roster_updated", share)

        self._cancel_student_grace_timer(pub, sid)
        grace_seconds = self._settings.live_session_student_grace_seconds
        timer_task = asyncio.create_task(
            self._expire_student_share_after_grace(
                pub,
                sid,
                expected_disconnected_at=disconnected_at,
                grace_seconds=grace_seconds,
            ),
            name=f"live-grace-{pub[:8]}-{sid}",
        )
        self._grace_timers[(pub, sid)] = timer_task

    def _cancel_student_grace_timer(self, public_id: str, student_id: int) -> None:
        existing = self._grace_timers.pop((public_id, student_id), None)
        if existing is not None and not existing.done():
            existing.cancel()

    async def _expire_student_share_after_grace(
        self,
        public_id: str,
        student_id: int,
        *,
        expected_disconnected_at: str,
        grace_seconds: float,
    ) -> None:
        try:
            await asyncio.sleep(grace_seconds)
            if self._closing:
                return
            if await self._store.count_student_conns(public_id, student_id) > 0:
                return
            current_share = await self._store.get_share(public_id, student_id)
            if (
                current_share is None
                or current_share.get("status") != "reconnecting"
                or current_share.get("disconnected_at") != expected_disconnected_at
            ):
                return
            await self._remove_student_share_and_fallback(
                public_id,
                student_id,
                reason="disconnect_grace_expired",
            )
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception(
                "student reconnect grace expiry failed",
                extra={"public_id": public_id, "student_id": student_id},
            )
        finally:
            self._grace_timers.pop((public_id, student_id), None)

    async def _remove_student_share_and_fallback(
        self,
        public_id: str,
        student_id: int,
        *,
        reason: str,
    ) -> None:
        existing_takeover = await self._store.get_takeover(public_id, student_id)
        self._last_typing_roster_broadcast.pop((public_id, student_id), None)
        await self._store.delete_share_bundle(public_id, student_id)
        await self._store.publish_teachers(
            public_id,
            "share.roster_removed",
            {"student_id": student_id, "reason": reason},
        )
        if existing_takeover is not None:
            await self._store.publish_teachers(
                public_id,
                "takeover.released",
                {
                    "student_id": student_id,
                    "teacher_id": existing_takeover.get("teacher_id"),
                    "teacher_name": existing_takeover.get("teacher_name"),
                    "reason": reason,
                    "read_only": False,
                },
            )

        changed, next_stage = await self._store.fallback_stage_if_student_atomic(
            public_id,
            student_id,
            updated_at=self._now_iso(),
        )
        if changed:
            await self._publish_stage_updated(public_id, next_stage)

    async def _publish_stage_updated(
        self,
        public_id: str,
        stage: dict[str, Any],
    ) -> None:
        stage_version = int(stage.get("stage_version") or 0)
        stage_sid = stage.get("student_id")
        code_snapshot: dict[str, Any] | None = None
        annotations: list[dict[str, Any]] = []
        share_meta: dict[str, Any] | None = None
        if (
            stage.get("mode") in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value)
            and isinstance(stage_sid, int)
        ):
            share_meta = await self._store.get_share(public_id, stage_sid)
            code_snapshot = await self._store.get_code_snapshot(public_id, stage_sid)
            annotations = await self._store.get_annotations(public_id, stage_sid)

        latest_stage = await self._store.get_stage(public_id)
        if int(latest_stage.get("stage_version") or 0) > stage_version:
            return

        student_payload = sanitize_stage_for_student(
            stage,
            code_snapshot=code_snapshot,
            annotations=annotations,
            student_display_name=(
                str(share_meta.get("display_name"))
                if isinstance(share_meta, Mapping) and share_meta.get("display_name")
                else None
            ),
        )
        teacher_payload = build_stage_for_teacher(
            stage,
            code_snapshot=code_snapshot,
            annotations=annotations,
            student_username=(
                str(share_meta.get("username"))
                if isinstance(share_meta, Mapping) and share_meta.get("username")
                else None
            ),
            student_display_name=(
                str(share_meta.get("display_name"))
                if isinstance(share_meta, Mapping) and share_meta.get("display_name")
                else None
            ),
        )
        await self._store.publish_broadcast(public_id, "stage.updated", student_payload)
        await self._store.publish_teachers(public_id, "stage.updated", teacher_payload)

    async def _sync_student_cadence(self, public_id: str, student_id: int) -> None:
        is_high = await self._store.is_student_focused_or_showcased(public_id, student_id)
        cadence_ms = FOCUSED_SHARE_CADENCE_MS if is_high else DEFAULT_SHARE_CADENCE_MS
        await self._store.publish_direct(
            public_id,
            target_user_id=student_id,
            msg_type="share.set_cadence",
            payload={"cadence_ms": cadence_ms},
        )

    def _send_error(
        self,
        conn: WsConnection,
        code: str,
        message: str,
        *,
        ref_type: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"code": code, "message": message}
        if ref_type is not None:
            payload["ref_type"] = ref_type
        if extra:
            payload.update(extra)
        self._enqueue_on_conn(conn, "error", payload)

    async def _dispatch_client_text(self, conn: WsConnection, raw_text: str) -> None:
        try:
            env = parse_client_envelope(raw_text)
        except LiveDomainError as exc:
            self._send_error(conn, exc.code, exc.message)
            return

        handlers: dict[str, Callable[[WsConnection, ParsedClientEnvelope], Any]] = {
            "pong": self._handle_pong,
            "share.start": self._handle_share_start,
            "share.stop": self._handle_share_stop,
            "share.code_update": self._handle_share_code_update,
            "share.raise_hand": self._handle_share_raise_hand,
            "share.invite": self._handle_share_invite,
            "share.force_stop": self._handle_share_force_stop,
            "grid.subscribe": self._handle_grid_subscribe,
            "focus.set": self._handle_focus_set,
            "annotation.upsert": self._handle_annotation_upsert,
            "annotation.delete": self._handle_annotation_delete,
            "annotation.clear": self._handle_annotation_clear,
            "takeover.acquire": self._handle_takeover_acquire,
            "takeover.heartbeat": self._handle_takeover_heartbeat,
            "takeover.edit": self._handle_takeover_edit,
            "takeover.release": self._handle_takeover_release,
            "takeover.reclaim": self._handle_takeover_reclaim,
            "stage.set": self._handle_stage_set,
            "stage.custom_run": self._handle_stage_custom_run,
            "wb.page_create": self._handle_wb_page_create,
            "wb.page_select": self._handle_wb_page_select,
            "wb.page_delete": self._handle_wb_page_delete,
            "wb.elements_delta": self._handle_wb_elements_delta,
            "wb.pointer": self._handle_wb_pointer,
            "wb.viewport": self._handle_wb_viewport,
        }
        handler = handlers.get(env.msg_type)
        if handler is None:
            self._send_error(conn, "UNKNOWN_MESSAGE_TYPE", f"Unsupported message type: {env.msg_type}")
            return
        if conn.role_in_session == RoleInSession.STUDENT and env.msg_type != "pong":
            force_exam_check = env.msg_type in ("share.start", "share.raise_hand", "takeover.reclaim")
            if await self._enforce_student_exam_mode(conn, force=force_exam_check):
                return
        try:
            await handler(conn, env)
        except LiveDomainError as exc:
            self._send_error(conn, exc.code, exc.message, ref_type=env.msg_type)
        except ApiError as exc:
            self._send_error(conn, exc.code, exc.detail, ref_type=env.msg_type)

    def _require_role(self, conn: WsConnection, required: RoleInSession) -> None:
        if conn.role_in_session != required:
            raise LiveDomainError("FORBIDDEN", f"Action requires {required.value} role in session")

    async def _handle_pong(self, _conn: WsConnection, _env: ParsedClientEnvelope) -> None:
        return

    async def _handle_share_start(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.STUDENT)
        pub = conn.public_id
        sid = conn.user_id

        shares = await self._store.get_shares(pub)
        if sid not in shares and len(shares) >= MAX_ACTIVE_SHARES_PER_SESSION:
            raise LiveDomainError(
                "SHARE_CAP_REACHED",
                f"Maximum of {MAX_ACTIVE_SHARES_PER_SESSION} active sharing students reached",
            )

        language = str(env.payload.get("language") or "cpp20").strip()[:32] or "cpp20"
        raw_file_name = env.payload.get("file_name")
        file_name = str(raw_file_name).strip()[:128] if isinstance(raw_file_name, str) and raw_file_name.strip() else None
        raw_problem_code = env.payload.get("problem_code")
        problem_code = (
            str(raw_problem_code).strip()[:32]
            if isinstance(raw_problem_code, str) and raw_problem_code.strip()
            else None
        )
        raw_code = env.payload.get("code", "")
        code = validate_code_bytes(raw_code)
        cursor = env.payload.get("cursor") if isinstance(env.payload.get("cursor"), dict) else None

        existing_share = shares.get(sid)
        existing_snapshot = await self._store.get_code_snapshot(pub, sid)
        revision = int((existing_snapshot or {}).get("revision") or 0) + 1
        now_iso = self._now_iso()
        latest_verdict = await anyio.to_thread.run_sync(
            lambda: _lookup_latest_student_verdict(
                self._session_factory,
                org_id=conn.org_id,
                student_id=sid,
                problem_code=problem_code,
            )
        )

        self._cancel_student_grace_timer(pub, sid)
        share_meta = {
            "student_id": sid,
            "username": conn.username,
            "display_name": conn.display_name,
            "status": "active",
            "hand_raised": bool(existing_share.get("hand_raised", False)) if existing_share else False,
            "hand_raised_at": existing_share.get("hand_raised_at") if existing_share else None,
            "language": language,
            "file_name": file_name,
            "problem_code": problem_code,
            "latest_verdict": latest_verdict,
            "revision": revision,
            "started_at": existing_share.get("started_at", now_iso) if existing_share else now_iso,
            "updated_at": now_iso,
            "last_code_at": existing_share.get("last_code_at") if existing_share else None,
            "disconnected_at": None,
        }
        snapshot = {
            "student_id": sid,
            "code": code,
            "language": language,
            "file_name": file_name,
            "problem_code": problem_code,
            "cursor": cursor,
            "sha256": compute_code_snapshot_sha256(
                code=code,
                language=language,
                file_name=file_name,
                problem_code=problem_code,
                cursor=cursor,
            ),
            "revision": revision,
            "updated_at": now_iso,
        }
        await self._store.set_share(pub, sid, share_meta)
        await self._store.set_code_snapshot(pub, sid, snapshot)

        await self._store.publish_teachers(pub, "share.roster_updated", share_meta)
        await self._store.publish_teachers(pub, "code.grid_patch", snapshot)
        await self._sync_student_cadence(pub, sid)
        self._enqueue_on_conn(
            conn,
            "share.started",
            {"student_id": sid, "revision": revision, "language": language},
        )

    async def _handle_share_stop(self, conn: WsConnection, _env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.STUDENT)
        self._cancel_student_grace_timer(conn.public_id, conn.user_id)
        await self._remove_student_share_and_fallback(
            conn.public_id,
            conn.user_id,
            reason="student_stopped",
        )
        self._enqueue_on_conn(conn, "share.stopped", {"student_id": conn.user_id})

    async def _handle_share_code_update(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.STUDENT)
        if not conn.rate_limiter.allow(
            "share.code_update",
            limit=RATE_LIMIT_CODE_UPDATE_PER_SEC,
            window_seconds=1.0,
            now_monotonic=time.monotonic(),
        ):
            raise LiveDomainError("RATE_LIMITED", "share.code_update rate limit exceeded (10 msg/s)")

        pub = conn.public_id
        sid = conn.user_id
        share = await self._store.get_share(pub, sid)
        if share is None:
            raise LiveDomainError("NOT_SHARING", "Start sharing before sending code updates")

        takeover = await self._store.get_takeover(pub, sid)
        if takeover is not None:
            raise LiveDomainError(
                "TAKEOVER_ACTIVE",
                "Teacher currently holds floor control; send takeover.reclaim first",
            )

        code = validate_code_bytes(env.payload.get("code"))
        language = str(env.payload.get("language") or share.get("language") or "cpp20").strip()[:32]
        raw_file_name = env.payload.get("file_name", share.get("file_name"))
        file_name = (
            str(raw_file_name).strip()[:128]
            if isinstance(raw_file_name, str) and raw_file_name.strip()
            else None
        )
        raw_problem_code = env.payload.get("problem_code", share.get("problem_code"))
        problem_code = (
            str(raw_problem_code).strip()[:32]
            if isinstance(raw_problem_code, str) and raw_problem_code.strip()
            else None
        )
        cursor = env.payload.get("cursor") if isinstance(env.payload.get("cursor"), dict) else None

        digest = compute_code_snapshot_sha256(
            code=code,
            language=language,
            file_name=file_name,
            problem_code=problem_code,
            cursor=cursor,
        )
        prev_snapshot = await self._store.get_code_snapshot(pub, sid)
        if prev_snapshot is not None and prev_snapshot.get("sha256") == digest:
            return

        revision = int((prev_snapshot or {}).get("revision") or 0) + 1
        now_dt = self._now_utc()
        now_iso = utc_iso_ms(now_dt)
        now_ts = now_dt.replace(tzinfo=dt.timezone.utc).timestamp()
        code_changed = prev_snapshot is None or prev_snapshot.get("code") != code
        snapshot = {
            "student_id": sid,
            "code": code,
            "language": language,
            "file_name": file_name,
            "problem_code": problem_code,
            "cursor": cursor,
            "sha256": digest,
            "revision": revision,
            "updated_at": now_iso,
        }
        share["language"] = language
        share["file_name"] = file_name
        share["problem_code"] = problem_code
        share["revision"] = revision
        share["status"] = "active"
        share["updated_at"] = now_iso
        if code_changed:
            share["last_code_at"] = now_iso

        await self._store.set_code_snapshot(pub, sid, snapshot)
        await self._store.set_share(pub, sid, share)
        await self._store.publish_teachers(pub, "code.grid_patch", snapshot)
        if code_changed:
            roster_key = (pub, sid)
            last_broadcast = self._last_typing_roster_broadcast.get(roster_key)
            if (
                last_broadcast is None
                or now_ts < last_broadcast
                or (now_ts - last_broadcast) >= _ROSTER_TYPING_BROADCAST_INTERVAL_SECONDS
            ):
                self._last_typing_roster_broadcast[roster_key] = now_ts
                await self._store.publish_teachers(pub, "share.roster_updated", share)

        stage = await self._store.get_stage(pub)
        if (
            stage.get("mode") in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value)
            and stage.get("student_id") == sid
        ):
            is_anon = bool(stage.get("anonymous", False))
            stage_patch = sanitize_student_outbound_payload(
                "stage.code_update",
                {
                    "student_id": None if is_anon else sid,
                    "anonymous": is_anon,
                    "student_display_label": (
                        str(stage.get("anonymous_label") or "Student #1")
                        if is_anon
                        else conn.display_name
                    ),
                    "code": code,
                    "language": language,
                    "file_name": None if is_anon else file_name,
                    "problem_code": problem_code,
                    "cursor": cursor,
                    "revision": revision,
                    "stage_version": int(stage.get("stage_version") or 0),
                    "updated_at": now_iso,
                },
                stage_anonymous=is_anon,
                anonymous_label=stage.get("anonymous_label") if is_anon else None,
            )
            await self._store.publish_broadcast(pub, "stage.code_update", stage_patch)

    async def _handle_share_raise_hand(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.STUDENT)
        pub = conn.public_id
        sid = conn.user_id
        raised = bool(env.payload.get("raised", True))
        now_iso = self._now_iso()
        share = await self._store.get_share(pub, sid)
        if share is not None:
            share["hand_raised"] = raised
            share["hand_raised_at"] = now_iso if raised else None
            share["updated_at"] = now_iso
            await self._store.set_share(pub, sid, share)
            await self._store.publish_teachers(pub, "share.roster_updated", share)
        await self._store.publish_teachers(
            pub,
            "share.hand_raised",
            {
                "student_id": sid,
                "username": conn.username,
                "display_name": conn.display_name,
                "raised": raised,
                "updated_at": now_iso,
            },
        )

    async def _handle_share_invite(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        raw_msg = env.payload.get("message")
        message = str(raw_msg).strip()[:200] if isinstance(raw_msg, str) and raw_msg.strip() else None
        await self._store.publish_direct(
            conn.public_id,
            target_user_id=student_id,
            msg_type="share.invite",
            payload={
                "teacher_id": conn.user_id,
                "teacher_name": conn.display_name,
                "message": message,
            },
        )

    async def _handle_share_force_stop(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        raw_reason = env.payload.get("reason")
        reason = (
            str(raw_reason).strip()[:160]
            if isinstance(raw_reason, str) and raw_reason.strip()
            else "teacher_force_stopped"
        )
        self._cancel_student_grace_timer(conn.public_id, student_id)
        await self._remove_student_share_and_fallback(
            conn.public_id,
            student_id,
            reason=reason,
        )
        await self._store.publish_direct(
            conn.public_id,
            target_user_id=student_id,
            msg_type="share.force_stopped",
            payload={
                "student_id": student_id,
                "teacher_id": conn.user_id,
                "teacher_name": conn.display_name,
                "reason": reason,
            },
        )

    async def _handle_grid_subscribe(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_ids = validate_grid_subscribe_ids(env.payload)
        conn.grid_subscribed_ids = set(student_ids)
        snapshots: list[dict[str, Any]] = []
        for sid in student_ids:
            snap = await self._store.get_code_snapshot(conn.public_id, sid)
            if snap is not None:
                snapshots.append(snap)
        self._enqueue_on_conn(
            conn,
            "grid.subscribed",
            {"student_ids": student_ids, "snapshots": snapshots},
        )

    async def _handle_focus_set(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        pub = conn.public_id
        student_id = optional_positive_int(env.payload, "student_id")
        prev_focus = conn.focused_student_id
        conn.focused_student_id = student_id
        await self._store.set_teacher_focus(pub, conn.conn_id, student_id)

        if prev_focus is not None and prev_focus != student_id:
            await self._sync_student_cadence(pub, prev_focus)
        if student_id is not None:
            await self._sync_student_cadence(pub, student_id)
            snap = await self._store.get_code_snapshot(pub, student_id)
            anns = await self._store.get_annotations(pub, student_id)
            takeover = await self._store.get_takeover(pub, student_id)
            self._enqueue_on_conn(
                conn,
                "focus.state",
                {
                    "student_id": student_id,
                    "code_snapshot": snap,
                    "annotations": anns,
                    "takeover": takeover,
                },
            )
        else:
            self._enqueue_on_conn(
                conn,
                "focus.state",
                {"student_id": None, "code_snapshot": None, "annotations": [], "takeover": None},
            )

    async def _broadcast_annotations_update(
        self,
        public_id: str,
        student_id: int,
        annotations: list[dict[str, Any]],
        *,
        event_type: str,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "student_id": student_id,
            "annotations": annotations,
        }
        if extra:
            payload.update(extra)
        await self._store.publish_direct(
            public_id,
            target_user_id=student_id,
            msg_type=event_type,
            payload=payload,
        )
        await self._store.publish_teachers(public_id, event_type, payload)

        stage = await self._store.get_stage(public_id)
        if (
            stage.get("mode") in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value)
            and stage.get("student_id") == student_id
        ):
            is_anon = bool(stage.get("anonymous", False))
            stage_ann_payload = sanitize_student_outbound_payload(
                "stage.annotations_updated",
                {
                    "student_id": None if is_anon else student_id,
                    "anonymous": is_anon,
                    "student_display_label": (
                        str(stage.get("anonymous_label") or "Student #1")
                        if is_anon
                        else None
                    ),
                    "annotations": annotations,
                    "stage_version": int(stage.get("stage_version") or 0),
                },
                stage_anonymous=is_anon,
                anonymous_label=stage.get("anonymous_label") if is_anon else None,
            )
            await self._store.publish_broadcast(
                public_id,
                "stage.annotations_updated",
                stage_ann_payload,
            )

    async def _handle_annotation_upsert(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id, ann_data = validate_annotation_payload(env.payload)
        pub = conn.public_id
        if await self._store.get_share(pub, student_id) is None:
            raise LiveDomainError("STUDENT_NOT_SHARING", "Target student is not sharing code")

        annotations = await self._store.get_annotations(pub, student_id)
        ann_id = ann_data["id"] or f"ann-{uuid.uuid4().hex[:12]}"
        record = {
            "id": ann_id,
            "line": ann_data["line"],
            "end_line": ann_data["end_line"],
            "column": ann_data["column"],
            "end_column": ann_data["end_column"],
            "message": ann_data["message"],
            "color": ann_data["color"],
            "author_id": conn.user_id,
            "author_name": conn.display_name,
            "updated_at": self._now_iso(),
        }
        replaced = False
        for idx, item in enumerate(annotations):
            if item.get("id") == ann_id:
                annotations[idx] = record
                replaced = True
                break
        if not replaced:
            if len(annotations) >= MAX_ANNOTATIONS_PER_STUDENT:
                raise LiveDomainError(
                    "ANNOTATION_LIMIT_EXCEEDED",
                    f"Maximum of {MAX_ANNOTATIONS_PER_STUDENT} annotations per student reached",
                )
            annotations.append(record)

        await self._store.set_annotations(pub, student_id, annotations)
        await self._broadcast_annotations_update(
            pub,
            student_id,
            annotations,
            event_type="annotation.upserted",
            extra={"annotation": record},
        )

    async def _handle_annotation_delete(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        raw_ann_id = env.payload.get("annotation_id")
        if not isinstance(raw_ann_id, str) or not raw_ann_id.strip():
            raise LiveDomainError("INVALID_PAYLOAD", "Field 'annotation_id' must be a non-empty string")
        ann_id = raw_ann_id.strip()

        pub = conn.public_id
        annotations = await self._store.get_annotations(pub, student_id)
        updated = [item for item in annotations if item.get("id") != ann_id]
        await self._store.set_annotations(pub, student_id, updated)
        await self._broadcast_annotations_update(
            pub,
            student_id,
            updated,
            event_type="annotation.deleted",
            extra={"annotation_id": ann_id},
        )

    async def _handle_annotation_clear(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        pub = conn.public_id
        await self._store.set_annotations(pub, student_id, [])
        await self._broadcast_annotations_update(
            pub,
            student_id,
            [],
            event_type="annotation.cleared",
        )

    async def _handle_takeover_acquire(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        pub = conn.public_id
        if await self._store.get_share(pub, student_id) is None:
            raise LiveDomainError("STUDENT_NOT_SHARING", "Target student is not sharing code")

        snapshot = await self._store.get_code_snapshot(pub, student_id)
        base_rev = int((snapshot or {}).get("revision") or 0)
        now_dt = self._now_utc()
        expires_at = utc_iso_ms(now_dt + dt.timedelta(seconds=TAKEOVER_LEASE_TTL_SECONDS))
        lease_payload = {
            "student_id": student_id,
            "teacher_id": conn.user_id,
            "teacher_conn_id": conn.conn_id,
            "teacher_name": conn.display_name,
            "revision": base_rev,
            "acquired_at": utc_iso_ms(now_dt),
            "expires_at": expires_at,
        }
        acquired, holder = await self._store.acquire_takeover(
            pub,
            student_id,
            teacher_conn_id=conn.conn_id,
            lease_payload=lease_payload,
            ttl_seconds=TAKEOVER_LEASE_TTL_SECONDS,
        )
        if not acquired:
            self._send_error(
                conn,
                "TAKEOVER_CONFLICT",
                "Another teacher currently holds floor control for this student",
                ref_type="takeover.acquire",
                extra={"holder": holder},
            )
            return

        conn.held_takeovers.add(student_id)
        notify_payload = {
            **holder,
            "read_only": True,
        }
        await self._store.publish_direct(
            pub,
            target_user_id=student_id,
            msg_type="takeover.acquired",
            payload=notify_payload,
        )
        await self._store.publish_teachers(pub, "takeover.acquired", notify_payload)

    async def _handle_takeover_heartbeat(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        expires_at = utc_iso_ms(
            self._now_utc() + dt.timedelta(seconds=TAKEOVER_LEASE_TTL_SECONDS)
        )
        ok, record = await self._store.heartbeat_takeover(
            conn.public_id,
            student_id,
            teacher_conn_id=conn.conn_id,
            expires_at=expires_at,
            ttl_seconds=TAKEOVER_LEASE_TTL_SECONDS,
        )
        if not ok:
            conn.held_takeovers.discard(student_id)
            raise LiveDomainError(
                "TAKEOVER_NOT_HELD",
                "Takeover lease is not held by this connection",
            )
        self._enqueue_on_conn(
            conn,
            "takeover.heartbeat_ack",
            {
                "student_id": student_id,
                "expires_at": (record or {}).get("expires_at", expires_at),
                "ttl_seconds": TAKEOVER_LEASE_TTL_SECONDS,
            },
        )

    async def _handle_takeover_edit(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        code = validate_code_bytes(env.payload.get("code"))
        pub = conn.public_id

        share = await self._store.get_share(pub, student_id)
        prev_snapshot = await self._store.get_code_snapshot(pub, student_id)
        language = str(
            env.payload.get("language")
            or (prev_snapshot or {}).get("language")
            or (share or {}).get("language")
            or "cpp20"
        ).strip()[:32]
        file_name = (prev_snapshot or {}).get("file_name")
        problem_code = (prev_snapshot or {}).get("problem_code")
        cursor = env.payload.get("cursor") if isinstance(env.payload.get("cursor"), dict) else None
        now_iso = self._now_iso()
        snapshot_template = {
            "student_id": student_id,
            "code": code,
            "language": language,
            "file_name": file_name,
            "problem_code": problem_code,
            "cursor": cursor,
            "sha256": compute_code_snapshot_sha256(
                code=code,
                language=language,
                file_name=file_name,
                problem_code=problem_code,
                cursor=cursor,
            ),
            "revision": 0,
            "updated_at": now_iso,
        }
        ok, next_rev, written_snapshot, written_share = await self._store.apply_takeover_edit_atomic(
            pub,
            student_id,
            teacher_conn_id=conn.conn_id,
            teacher_id=conn.user_id,
            snapshot_template=snapshot_template,
            updated_at=now_iso,
        )
        if not ok or written_snapshot is None:
            conn.held_takeovers.discard(student_id)
            raise LiveDomainError(
                "TAKEOVER_NOT_HELD",
                "Takeover lease is not held by this connection",
            )

        effective_share = written_share or share
        edit_payload = {
            "student_id": student_id,
            "teacher_id": conn.user_id,
            "teacher_name": conn.display_name,
            "code": code,
            "language": language,
            "cursor": cursor,
            "revision": next_rev,
            "updated_at": now_iso,
        }
        await self._store.publish_direct(
            pub,
            target_user_id=student_id,
            msg_type="takeover.edit",
            payload=edit_payload,
        )
        await self._store.publish_teachers(pub, "code.grid_patch", written_snapshot)

        stage = await self._store.get_stage(pub)
        if (
            stage.get("mode") in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value)
            and stage.get("student_id") == student_id
        ):
            is_anon = bool(stage.get("anonymous", False))
            stage_code_payload = sanitize_student_outbound_payload(
                "stage.code_update",
                {
                    "student_id": None if is_anon else student_id,
                    "anonymous": is_anon,
                    "student_display_label": (
                        str(stage.get("anonymous_label") or "Student #1")
                        if is_anon
                        else str((effective_share or {}).get("display_name") or f"Student #{student_id}")
                    ),
                    "code": code,
                    "language": language,
                    "file_name": None if is_anon else file_name,
                    "problem_code": problem_code,
                    "cursor": cursor,
                    "revision": next_rev,
                    "stage_version": int(stage.get("stage_version") or 0),
                    "updated_at": now_iso,
                },
                stage_anonymous=is_anon,
                anonymous_label=stage.get("anonymous_label") if is_anon else None,
            )
            await self._store.publish_broadcast(
                pub,
                "stage.code_update",
                stage_code_payload,
            )

    async def _handle_takeover_release(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        student_id = require_positive_int(env.payload, "student_id")
        pub = conn.public_id
        released, prev_record = await self._store.release_takeover_if_owner(
            pub,
            student_id,
            teacher_conn_id=conn.conn_id,
        )
        conn.held_takeovers.discard(student_id)
        if not released:
            raise LiveDomainError(
                "TAKEOVER_NOT_HELD",
                "Takeover lease is not held by this connection",
            )
        payload = {
            "student_id": student_id,
            "teacher_id": conn.user_id,
            "teacher_name": conn.display_name,
            "reason": "teacher_released",
            "read_only": False,
            "revision": int((prev_record or {}).get("revision") or 0),
        }
        await self._store.publish_direct(
            pub,
            target_user_id=student_id,
            msg_type="takeover.released",
            payload=payload,
        )
        await self._store.publish_teachers(pub, "takeover.released", payload)

    async def _handle_takeover_reclaim(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.STUDENT)
        pub = conn.public_id
        sid = conn.user_id
        prev_lease = await self._store.force_delete_takeover(pub, sid)

        for local_conn in self._connections_by_id.values():
            if local_conn.public_id == pub and sid in local_conn.held_takeovers:
                local_conn.held_takeovers.discard(sid)

        stop_sharing = bool(env.payload.get("stop_sharing", False))
        reclaim_payload = {
            "student_id": sid,
            "previous_teacher_id": (prev_lease or {}).get("teacher_id"),
            "previous_teacher_name": (prev_lease or {}).get("teacher_name"),
            "read_only": False,
            "stop_sharing": stop_sharing,
            "reclaimed_at": self._now_iso(),
        }
        self._enqueue_on_conn(conn, "takeover.reclaimed", reclaim_payload)
        await self._store.publish_direct(
            pub,
            target_user_id=sid,
            msg_type="takeover.reclaimed",
            payload=reclaim_payload,
            exclude_conn_id=conn.conn_id,
        )
        await self._store.publish_teachers(pub, "takeover.reclaimed", reclaim_payload)

        if stop_sharing:
            self._cancel_student_grace_timer(pub, sid)
            await self._remove_student_share_and_fallback(
                pub,
                sid,
                reason="student_reclaimed_and_stopped",
            )
            stop_payload = {
                "student_id": sid,
                "reason": "student_reclaimed_and_stopped",
            }
            self._enqueue_on_conn(conn, "share.stopped", stop_payload)
            await self._store.publish_direct(
                pub,
                target_user_id=sid,
                msg_type="share.stopped",
                payload=stop_payload,
                exclude_conn_id=conn.conn_id,
            )

    async def _handle_stage_set(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        mode, student_id, anonymous = validate_stage_set_payload(env.payload)
        pub = conn.public_id

        anonymous_label: str | None = None
        if mode in (StageMode.SHOWCASE_CODE, StageMode.SPLIT):
            assert student_id is not None
            share = await self._store.get_share(pub, student_id)
            if share is None:
                raise LiveDomainError("STUDENT_NOT_SHARING", "Target student is not sharing code")
            if anonymous:
                anonymous_label = await self._store.get_or_assign_anonymous_label(pub, student_id)

        prev_stage, next_stage = await self._store.update_stage_atomic(
            pub,
            mode=mode,
            student_id=student_id,
            anonymous=anonymous,
            anonymous_label=anonymous_label,
            updated_by=conn.user_id,
            updated_at=self._now_iso(),
        )
        prev_sid = prev_stage.get("student_id")
        await self._publish_stage_updated(pub, next_stage)

        if isinstance(prev_sid, int) and prev_sid != student_id:
            await self._sync_student_cadence(pub, prev_sid)
        if student_id is not None:
            await self._sync_student_cadence(pub, student_id)

    async def _handle_stage_custom_run(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        pub = conn.public_id
        base_run_payload = {
            "job_id": str(env.payload.get("job_id") or "")[:64],
            "status": str(env.payload.get("status") or "completed")[:32],
            "language": str(env.payload.get("language") or "")[:32],
            "stdout": str(env.payload.get("stdout") or "")[:16384],
            "stderr": str(env.payload.get("stderr") or "")[:16384],
            "compile_output": str(env.payload.get("compile_output") or "")[:16384],
            "time_ms": env.payload.get("time_ms"),
            "memory_kb": env.payload.get("memory_kb"),
            "exit_code": env.payload.get("exit_code"),
        }
        stage, run_payload = await self._store.set_stage_custom_run_atomic(
            pub,
            base_run_payload=base_run_payload,
            updated_at=self._now_iso(),
        )
        sanitized_run = sanitize_student_outbound_payload(
            "stage.custom_run",
            run_payload,
            stage_anonymous=bool(stage.get("anonymous", False)),
            anonymous_label=stage.get("anonymous_label") if stage.get("anonymous") else None,
        )
        await self._store.publish_broadcast(pub, "stage.custom_run", sanitized_run)

    async def _handle_wb_page_create(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        pub = conn.public_id
        pages_state = await self._store.get_wb_pages(pub)
        pages = list(pages_state.get("pages") or [])
        if len(pages) >= WB_MAX_PAGES:
            raise LiveDomainError(
                "WB_MAX_PAGES_REACHED",
                f"Whiteboard supports at most {WB_MAX_PAGES} pages",
            )

        raw_title = env.payload.get("title")
        title = (
            str(raw_title).strip()[:64]
            if isinstance(raw_title, str) and raw_title.strip()
            else f"Page {len(pages) + 1}"
        )
        new_id = f"page-{uuid.uuid4().hex[:8]}"
        new_page = {"id": new_id, "title": title, "order": len(pages)}
        pages.append(new_page)
        select_created = bool(env.payload.get("select", True))
        active_page_id = new_id if select_created else str(pages_state.get("active_page_id") or new_id)

        updated_state = {"active_page_id": active_page_id, "pages": pages}
        await self._store.set_wb_page_content(pub, new_id, default_whiteboard_page_content())
        await self._store.set_wb_pages(pub, updated_state)
        await self._store.publish_broadcast(
            pub,
            "wb.page_created",
            {
                "page": new_page,
                "active_page_id": active_page_id,
                "pages": pages,
            },
        )

    async def _handle_wb_page_select(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        raw_pid = env.payload.get("page_id")
        if not isinstance(raw_pid, str) or not raw_pid.strip():
            raise LiveDomainError("INVALID_PAYLOAD", "Field 'page_id' must be a non-empty string")
        page_id = raw_pid.strip()

        pub = conn.public_id
        pages_state = await self._store.get_wb_pages(pub)
        pages = list(pages_state.get("pages") or [])
        if not any(p.get("id") == page_id for p in pages):
            raise LiveDomainError("WB_PAGE_NOT_FOUND", f"Whiteboard page '{page_id}' not found")

        pages_state["active_page_id"] = page_id
        await self._store.set_wb_pages(pub, pages_state)
        content = await self._store.get_wb_page_content(pub, page_id)
        await self._store.publish_broadcast(
            pub,
            "wb.page_selected",
            {
                "page_id": page_id,
                "active_page_id": page_id,
                "pages": pages,
                "elements": list((content.get("elements") or {}).values()),
                "files": dict(content.get("files") or {}),
                "page_version": int(content.get("page_version") or 0),
            },
        )

    async def _handle_wb_page_delete(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        raw_pid = env.payload.get("page_id")
        if not isinstance(raw_pid, str) or not raw_pid.strip():
            raise LiveDomainError("INVALID_PAYLOAD", "Field 'page_id' must be a non-empty string")
        page_id = raw_pid.strip()

        pub = conn.public_id
        pages_state = await self._store.get_wb_pages(pub)
        pages = list(pages_state.get("pages") or [])
        if len(pages) <= WB_MIN_PAGES:
            raise LiveDomainError(
                "WB_MIN_PAGES_REQUIRED",
                f"Whiteboard must keep at least {WB_MIN_PAGES} page",
            )
        remaining = [p for p in pages if p.get("id") != page_id]
        if len(remaining) == len(pages):
            raise LiveDomainError("WB_PAGE_NOT_FOUND", f"Whiteboard page '{page_id}' not found")

        for idx, page in enumerate(remaining):
            page["order"] = idx
        active_page_id = str(pages_state.get("active_page_id") or "")
        if active_page_id == page_id or not any(p.get("id") == active_page_id for p in remaining):
            active_page_id = str(remaining[0]["id"])

        await self._store.delete_wb_page_content(pub, page_id)
        await self._store.set_wb_pages(pub, {"active_page_id": active_page_id, "pages": remaining})
        active_content = await self._store.get_wb_page_content(pub, active_page_id)
        await self._store.publish_broadcast(
            pub,
            "wb.page_deleted",
            {
                "deleted_page_id": page_id,
                "active_page_id": active_page_id,
                "pages": remaining,
                "elements": list((active_content.get("elements") or {}).values()),
                "files": dict(active_content.get("files") or {}),
                "page_version": int(active_content.get("page_version") or 0),
            },
        )

    async def _handle_wb_elements_delta(
        self,
        conn: WsConnection,
        env: ParsedClientEnvelope,
    ) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        if not conn.rate_limiter.allow(
            "wb.elements_delta",
            limit=RATE_LIMIT_WB_DELTA_PER_SEC,
            window_seconds=1.0,
            now_monotonic=time.monotonic(),
        ):
            raise LiveDomainError("RATE_LIMITED", "wb.elements_delta rate limit exceeded (25 msg/s)")

        page_id, incoming_elements, incoming_files = validate_wb_elements_delta_payload(
            env.payload,
            raw_bytes=env.raw_bytes,
        )
        pub = conn.public_id
        pages_state = await self._store.get_wb_pages(pub)
        pages = list(pages_state.get("pages") or [])
        target_page_id = page_id or str(pages_state.get("active_page_id") or "page-1")
        if not any(p.get("id") == target_page_id for p in pages):
            raise LiveDomainError("WB_PAGE_NOT_FOUND", f"Whiteboard page '{target_page_id}' not found")

        referenced_uuids = extract_whiteboard_asset_uuids(incoming_elements, incoming_files)
        if referenced_uuids:
            await anyio.to_thread.run_sync(
                lambda: _attach_wb_assets_sync(
                    self._session_factory,
                    public_ids=referenced_uuids,
                    live_session_id=conn.live_session_id,
                    org_id=conn.org_id,
                    class_id=conn.class_id,
                    actor_user_id=conn.user_id,
                    actor_role=conn.actor_role,
                    now_utc=self._now_utc(),
                )
            )

        _merged_elements, _merged_files, accepted_delta, page_version = (
            await self._store.merge_wb_page_content_atomic(
                pub,
                target_page_id,
                incoming_elements,
                incoming_files=incoming_files,
            )
        )
        if accepted_delta or incoming_files:
            await self._store.publish_broadcast(
                pub,
                "wb.elements_delta",
                {
                    "page_id": target_page_id,
                    "page_version": page_version,
                    "elements": accepted_delta,
                    "files": dict(incoming_files or {}),
                    "actor_user_id": conn.user_id,
                },
            )

    async def _handle_wb_pointer(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        if not conn.rate_limiter.allow(
            "wb.pointer",
            limit=RATE_LIMIT_WB_POINTER_PER_SEC,
            window_seconds=1.0,
            now_monotonic=time.monotonic(),
        ):
            return
        try:
            x = float(env.payload.get("x", 0.0))
            y = float(env.payload.get("y", 0.0))
        except (TypeError, ValueError) as exc:
            raise LiveDomainError("INVALID_PAYLOAD", "Pointer coordinates must be numeric") from exc

        await self._store.publish_broadcast(
            conn.public_id,
            "wb.pointer",
            {
                "page_id": str(env.payload.get("page_id") or "")[:64] or None,
                "x": x,
                "y": y,
                "button": str(env.payload.get("button") or "up")[:16],
                "visible": bool(env.payload.get("visible", True)),
                "teacher_id": conn.user_id,
                "teacher_name": conn.display_name,
            },
        )

    async def _handle_wb_viewport(self, conn: WsConnection, env: ParsedClientEnvelope) -> None:
        self._require_role(conn, RoleInSession.TEACHER)
        try:
            scroll_x = float(env.payload.get("scrollX", 0.0))
            scroll_y = float(env.payload.get("scrollY", 0.0))
            zoom = float(env.payload.get("zoom", 1.0))
        except (TypeError, ValueError) as exc:
            raise LiveDomainError("INVALID_PAYLOAD", "Viewport values must be numeric") from exc
        if zoom <= 0.0 or zoom > 100.0:
            raise LiveDomainError("INVALID_PAYLOAD", "Viewport zoom must be between 0 and 100")

        pub = conn.public_id
        pages_state = await self._store.get_wb_pages(pub)
        page_id = str(env.payload.get("page_id") or pages_state.get("active_page_id") or "page-1")[:64]
        viewport = {
            "page_id": page_id,
            "scrollX": scroll_x,
            "scrollY": scroll_y,
            "zoom": zoom,
            "updated_at": self._now_iso(),
            "teacher_id": conn.user_id,
        }
        await self._store.set_wb_viewport(pub, viewport)
        await self._store.publish_broadcast(pub, "wb.viewport", viewport)
