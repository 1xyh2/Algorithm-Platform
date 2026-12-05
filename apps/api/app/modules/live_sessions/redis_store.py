from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from app.modules.live_sessions.domain import (
    LIVE_SESSION_REDIS_TTL_SECONDS,
    TAKEOVER_LEASE_TTL_SECONDS,
    default_stage_state,
    default_whiteboard_page_content,
    default_whiteboard_pages_state,
    default_whiteboard_viewport,
)

logger = logging.getLogger(__name__)

_ACQUIRE_TAKEOVER_LUA = """
local key = KEYS[1]
local conn_id = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])

local ok = redis.call('SET', key, payload, 'NX', 'EX', ttl)
if ok then
    return {1, payload}
end

local existing = redis.call('GET', key)
if not existing then
    ok = redis.call('SET', key, payload, 'NX', 'EX', ttl)
    if ok then
        return {1, payload}
    end
    existing = redis.call('GET', key)
end

local decoded = cjson.decode(existing)
if decoded and decoded['teacher_conn_id'] == conn_id then
    redis.call('SET', key, payload, 'XX', 'EX', ttl)
    return {1, payload}
end
return {0, existing}
"""

_HEARTBEAT_TAKEOVER_LUA = """
local key = KEYS[1]
local conn_id = ARGV[1]
local expires_at = ARGV[2]
local ttl = tonumber(ARGV[3])

local existing = redis.call('GET', key)
if not existing then
    return {0, ''}
end
local decoded = cjson.decode(existing)
if not decoded or decoded['teacher_conn_id'] ~= conn_id then
    return {0, existing}
end
decoded['expires_at'] = expires_at
local updated = cjson.encode(decoded)
redis.call('SET', key, updated, 'XX', 'EX', ttl)
return {1, updated}
"""

_RELEASE_TAKEOVER_LUA = """
local key = KEYS[1]
local conn_id = ARGV[1]

local existing = redis.call('GET', key)
if not existing then
    return {0, ''}
end
local decoded = cjson.decode(existing)
if not decoded or decoded['teacher_conn_id'] ~= conn_id then
    return {0, existing}
end
redis.call('DEL', key)
return {1, existing}
"""


def live_broadcast_channel(public_id: str) -> str:
    return f"live:{public_id}:broadcast"


def live_teachers_channel(public_id: str) -> str:
    return f"live:{public_id}:teachers"


def live_direct_channel(public_id: str) -> str:
    return f"live:{public_id}:direct"


def live_stage_key(public_id: str) -> str:
    return f"live:{public_id}:stage"


def live_anon_map_key(public_id: str) -> str:
    return f"live:{public_id}:anon_map"


def live_anon_seq_key(public_id: str) -> str:
    return f"live:{public_id}:anon_seq"


def live_shares_key(public_id: str) -> str:
    return f"live:{public_id}:shares"


def live_code_key(public_id: str, student_id: int) -> str:
    return f"live:{public_id}:code:{student_id}"


def live_annotations_key(public_id: str, student_id: int) -> str:
    return f"live:{public_id}:ann:{student_id}"


def live_takeover_key(public_id: str, student_id: int) -> str:
    return f"live:{public_id}:takeover:{student_id}"


def live_focus_refs_key(public_id: str) -> str:
    return f"live:{public_id}:focus_refs"


def live_wb_pages_key(public_id: str) -> str:
    return f"live:{public_id}:wb:pages"


def live_wb_page_key(public_id: str, page_id: str) -> str:
    return f"live:{public_id}:wb:page:{page_id}"


def live_wb_viewport_key(public_id: str) -> str:
    return f"live:{public_id}:wb:viewport"


def live_teachers_online_key(public_id: str) -> str:
    return f"live:{public_id}:teachers_online"


def live_teacher_hb_key(public_id: str, conn_id: str) -> str:
    return f"live:{public_id}:teacher_hb:{conn_id}"


def live_student_conns_key(public_id: str, student_id: int) -> str:
    return f"live:{public_id}:student_conns:{student_id}"


def _decode_json_dict(raw: Any, fallback: dict[str, Any]) -> dict[str, Any]:
    if not raw:
        return dict(fallback)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, TypeError):
        pass
    return dict(fallback)


def _decode_json_list(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except (ValueError, TypeError):
        pass
    return []


def _encode_json(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


class SyncLiveSessionStore:
    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    def seed_session_state(
        self,
        public_id: str,
        *,
        resumed_scene: Mapping[str, Any] | None = None,
    ) -> None:
        stage = default_stage_state()
        viewport = default_whiteboard_viewport()
        if resumed_scene is not None:
            pages_meta = list(resumed_scene.get("pages") or [])
            active_page_id = str(resumed_scene.get("active_page_id") or "")
            raw_pages_data = resumed_scene.get("pages_data")
            pages_data_map = raw_pages_data if isinstance(raw_pages_data, Mapping) else {}
            if not pages_meta:
                pages_state = default_whiteboard_pages_state()
                pages_content = {pages_state["active_page_id"]: default_whiteboard_page_content()}
            else:
                normalized_pages = [
                    {
                        "id": str(p["id"]),
                        "title": str(p.get("title") or f"Page {idx + 1}"),
                        "order": idx,
                    }
                    for idx, p in enumerate(pages_meta)
                    if isinstance(p, Mapping) and p.get("id")
                ]
                if not normalized_pages:
                    pages_state = default_whiteboard_pages_state()
                    pages_content = {
                        pages_state["active_page_id"]: default_whiteboard_page_content()
                    }
                else:
                    page_ids = {p["id"] for p in normalized_pages}
                    if active_page_id not in page_ids:
                        active_page_id = normalized_pages[0]["id"]
                    pages_state = {
                        "active_page_id": active_page_id,
                        "pages": normalized_pages,
                    }
                    pages_content = {}
                    for page in normalized_pages:
                        pid = page["id"]
                        raw_content = pages_data_map.get(pid)
                        if isinstance(raw_content, Mapping):
                            elements = raw_content.get("elements")
                            files = raw_content.get("files")
                            pages_content[pid] = {
                                "elements": dict(elements) if isinstance(elements, Mapping) else {},
                                "files": dict(files) if isinstance(files, Mapping) else {},
                            }
                        else:
                            pages_content[pid] = default_whiteboard_page_content()
            raw_vp = resumed_scene.get("viewport")
            if isinstance(raw_vp, Mapping):
                viewport = {
                    "page_id": str(raw_vp.get("page_id") or pages_state["active_page_id"]),
                    "scrollX": float(raw_vp.get("scrollX", 0.0)),
                    "scrollY": float(raw_vp.get("scrollY", 0.0)),
                    "zoom": float(raw_vp.get("zoom", 1.0)),
                    "updated_at": viewport["updated_at"],
                }
            else:
                viewport["page_id"] = pages_state["active_page_id"]
        else:
            pages_state = default_whiteboard_pages_state()
            pages_content = {pages_state["active_page_id"]: default_whiteboard_page_content()}

        ttl = LIVE_SESSION_REDIS_TTL_SECONDS
        pipe = self._redis.pipeline(transaction=True)
        pipe.set(live_stage_key(public_id), _encode_json(stage), ex=ttl)
        pipe.set(live_wb_pages_key(public_id), _encode_json(pages_state), ex=ttl)
        pipe.set(live_wb_viewport_key(public_id), _encode_json(viewport), ex=ttl)
        for pid, content in pages_content.items():
            pipe.set(live_wb_page_key(public_id, pid), _encode_json(content), ex=ttl)
        pipe.execute()

    def read_stage(self, public_id: str) -> dict[str, Any]:
        return _decode_json_dict(self._redis.get(live_stage_key(public_id)), default_stage_state())

    def read_shares(self, public_id: str) -> dict[int, dict[str, Any]]:
        raw = self._redis.hgetall(live_shares_key(public_id))
        result: dict[int, dict[str, Any]] = {}
        if isinstance(raw, Mapping):
            for sid_raw, val in raw.items():
                try:
                    sid = int(sid_raw)
                except (TypeError, ValueError):
                    continue
                result[sid] = _decode_json_dict(val, {})
        return result

    def read_student_code(self, public_id: str, student_id: int) -> dict[str, Any] | None:
        raw = self._redis.get(live_code_key(public_id, student_id))
        if not raw:
            return None
        parsed = _decode_json_dict(raw, {})
        return parsed if parsed else None

    def read_wb_scene(self, public_id: str) -> dict[str, Any]:
        pages_state = _decode_json_dict(
            self._redis.get(live_wb_pages_key(public_id)),
            default_whiteboard_pages_state(),
        )
        viewport = _decode_json_dict(
            self._redis.get(live_wb_viewport_key(public_id)),
            default_whiteboard_viewport(),
        )
        pages = list(pages_state.get("pages") or [])
        if not pages:
            pages_state = default_whiteboard_pages_state()
            pages = list(pages_state["pages"])
        active_page_id = str(pages_state.get("active_page_id") or pages[0]["id"])
        pages_data: dict[str, dict[str, Any]] = {}
        for page in pages:
            pid = str(page["id"])
            pages_data[pid] = _decode_json_dict(
                self._redis.get(live_wb_page_key(public_id, pid)),
                default_whiteboard_page_content(),
            )
        return {
            "active_page_id": active_page_id,
            "pages": pages,
            "pages_data": pages_data,
            "viewport": viewport,
        }

    def count_online_teachers(self, public_id: str) -> int:
        key = live_teachers_online_key(public_id)
        members = self._redis.smembers(key)
        if not members:
            return 0
        alive = 0
        stale: list[str] = []
        for raw_cid in members:
            cid = raw_cid.decode("utf-8", errors="ignore") if isinstance(raw_cid, bytes) else str(raw_cid)
            if self._redis.exists(live_teacher_hb_key(public_id, cid)):
                alive += 1
            else:
                stale.append(cid)
        if stale:
            try:
                self._redis.srem(key, *stale)
            except Exception:
                pass
        return alive

    def publish_broadcast(
        self,
        public_id: str,
        msg_type: str,
        payload: Mapping[str, Any],
        *,
        close_code: int | None = None,
    ) -> None:
        envelope: dict[str, Any] = {
            "type": msg_type,
            "payload": dict(payload),
        }
        if close_code is not None:
            envelope["close_code"] = close_code
        self._redis.publish(live_broadcast_channel(public_id), _encode_json(envelope))

    def publish_teachers(
        self,
        public_id: str,
        msg_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        envelope = {"type": msg_type, "payload": dict(payload)}
        self._redis.publish(live_teachers_channel(public_id), _encode_json(envelope))

    def delete_session_keys(self, public_id: str) -> int:
        keys: set[str] = {
            live_stage_key(public_id),
            live_anon_map_key(public_id),
            live_anon_seq_key(public_id),
            live_shares_key(public_id),
            live_focus_refs_key(public_id),
            live_wb_pages_key(public_id),
            live_wb_viewport_key(public_id),
            live_teachers_online_key(public_id),
        }
        try:
            for sid in self.read_shares(public_id).keys():
                keys.add(live_code_key(public_id, sid))
                keys.add(live_annotations_key(public_id, sid))
                keys.add(live_takeover_key(public_id, sid))
                keys.add(live_student_conns_key(public_id, sid))
            pages_state = _decode_json_dict(
                self._redis.get(live_wb_pages_key(public_id)),
                default_whiteboard_pages_state(),
            )
            for page in pages_state.get("pages") or []:
                if isinstance(page, Mapping) and page.get("id"):
                    keys.add(live_wb_page_key(public_id, str(page["id"])))
        except Exception:
            pass

        scan_iter = getattr(self._redis, "scan_iter", None)
        if callable(scan_iter):
            try:
                for matched in scan_iter(match=f"live:{public_id}:*", count=200):
                    key_str = (
                        matched.decode("utf-8", errors="ignore")
                        if isinstance(matched, bytes)
                        else str(matched)
                    )
                    keys.add(key_str)
            except Exception:
                pass

        if not keys:
            return 0
        return int(self._redis.delete(*sorted(keys)) or 0)


class AsyncLiveSessionStore:
    def __init__(self, redis_client: AsyncRedis) -> None:
        self._redis = redis_client

    async def get_stage(self, public_id: str) -> dict[str, Any]:
        return _decode_json_dict(await self._redis.get(live_stage_key(public_id)), default_stage_state())

    async def set_stage(self, public_id: str, stage: Mapping[str, Any]) -> None:
        await self._redis.set(
            live_stage_key(public_id),
            _encode_json(dict(stage)),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def get_or_assign_anonymous_label(self, public_id: str, student_id: int) -> str:
        map_key = live_anon_map_key(public_id)
        seq_key = live_anon_seq_key(public_id)
        existing = await self._redis.hget(map_key, str(student_id))
        if existing:
            return f"Student #{existing}"
        next_num = int(await self._redis.incr(seq_key))
        await self._redis.expire(seq_key, LIVE_SESSION_REDIS_TTL_SECONDS)
        set_ok = await self._redis.hsetnx(map_key, str(student_id), str(next_num))
        await self._redis.expire(map_key, LIVE_SESSION_REDIS_TTL_SECONDS)
        if not set_ok:
            existing = await self._redis.hget(map_key, str(student_id))
            if existing:
                return f"Student #{existing}"
        return f"Student #{next_num}"

    async def get_shares(self, public_id: str) -> dict[int, dict[str, Any]]:
        raw = await self._redis.hgetall(live_shares_key(public_id))
        out: dict[int, dict[str, Any]] = {}
        if isinstance(raw, Mapping):
            for sid_raw, val in raw.items():
                try:
                    sid = int(sid_raw)
                except (TypeError, ValueError):
                    continue
                out[sid] = _decode_json_dict(val, {})
        return out

    async def get_share(self, public_id: str, student_id: int) -> dict[str, Any] | None:
        raw = await self._redis.hget(live_shares_key(public_id), str(student_id))
        if not raw:
            return None
        parsed = _decode_json_dict(raw, {})
        return parsed if parsed else None

    async def set_share(self, public_id: str, student_id: int, share_meta: Mapping[str, Any]) -> None:
        key = live_shares_key(public_id)
        pipe = self._redis.pipeline(transaction=True)
        pipe.hset(key, str(student_id), _encode_json(dict(share_meta)))
        pipe.expire(key, LIVE_SESSION_REDIS_TTL_SECONDS)
        await pipe.execute()

    async def delete_share_bundle(self, public_id: str, student_id: int) -> None:
        pipe = self._redis.pipeline(transaction=True)
        pipe.hdel(live_shares_key(public_id), str(student_id))
        pipe.delete(
            live_code_key(public_id, student_id),
            live_annotations_key(public_id, student_id),
            live_takeover_key(public_id, student_id),
        )
        await pipe.execute()

    async def get_code_snapshot(self, public_id: str, student_id: int) -> dict[str, Any] | None:
        raw = await self._redis.get(live_code_key(public_id, student_id))
        if not raw:
            return None
        parsed = _decode_json_dict(raw, {})
        return parsed if parsed else None

    async def set_code_snapshot(
        self,
        public_id: str,
        student_id: int,
        snapshot: Mapping[str, Any],
    ) -> None:
        await self._redis.set(
            live_code_key(public_id, student_id),
            _encode_json(dict(snapshot)),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def get_annotations(self, public_id: str, student_id: int) -> list[dict[str, Any]]:
        return _decode_json_list(await self._redis.get(live_annotations_key(public_id, student_id)))

    async def set_annotations(
        self,
        public_id: str,
        student_id: int,
        annotations: list[dict[str, Any]],
    ) -> None:
        await self._redis.set(
            live_annotations_key(public_id, student_id),
            _encode_json(annotations),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def get_takeover(self, public_id: str, student_id: int) -> dict[str, Any] | None:
        raw = await self._redis.get(live_takeover_key(public_id, student_id))
        if not raw:
            return None
        parsed = _decode_json_dict(raw, {})
        return parsed if parsed else None

    async def acquire_takeover(
        self,
        public_id: str,
        student_id: int,
        *,
        teacher_conn_id: str,
        lease_payload: Mapping[str, Any],
        ttl_seconds: int = TAKEOVER_LEASE_TTL_SECONDS,
    ) -> tuple[bool, dict[str, Any]]:
        res = await self._redis.eval(
            _ACQUIRE_TAKEOVER_LUA,
            1,
            live_takeover_key(public_id, student_id),
            teacher_conn_id,
            _encode_json(dict(lease_payload)),
            str(ttl_seconds),
        )
        acquired = int(res[0]) == 1
        record = _decode_json_dict(res[1], {})
        return acquired, record

    async def heartbeat_takeover(
        self,
        public_id: str,
        student_id: int,
        *,
        teacher_conn_id: str,
        expires_at: str,
        ttl_seconds: int = TAKEOVER_LEASE_TTL_SECONDS,
    ) -> tuple[bool, dict[str, Any] | None]:
        res = await self._redis.eval(
            _HEARTBEAT_TAKEOVER_LUA,
            1,
            live_takeover_key(public_id, student_id),
            teacher_conn_id,
            expires_at,
            str(ttl_seconds),
        )
        ok = int(res[0]) == 1
        record = _decode_json_dict(res[1], {}) if res[1] else None
        return ok, record

    async def release_takeover_if_owner(
        self,
        public_id: str,
        student_id: int,
        *,
        teacher_conn_id: str,
    ) -> tuple[bool, dict[str, Any] | None]:
        res = await self._redis.eval(
            _RELEASE_TAKEOVER_LUA,
            1,
            live_takeover_key(public_id, student_id),
            teacher_conn_id,
        )
        released = int(res[0]) == 1
        record = _decode_json_dict(res[1], {}) if res[1] else None
        return released, record

    async def force_delete_takeover(
        self,
        public_id: str,
        student_id: int,
    ) -> dict[str, Any] | None:
        key = live_takeover_key(public_id, student_id)
        existing = await self.get_takeover(public_id, student_id)
        await self._redis.delete(key)
        return existing

    async def set_teacher_focus(
        self,
        public_id: str,
        conn_id: str,
        student_id: int | None,
    ) -> None:
        key = live_focus_refs_key(public_id)
        if student_id is None:
            await self._redis.hdel(key, conn_id)
        else:
            pipe = self._redis.pipeline(transaction=True)
            pipe.hset(key, conn_id, str(student_id))
            pipe.expire(key, LIVE_SESSION_REDIS_TTL_SECONDS)
            await pipe.execute()

    async def is_student_focused_or_showcased(self, public_id: str, student_id: int) -> bool:
        stage = await self.get_stage(public_id)
        if (
            stage.get("mode") in ("showcase_code", "split")
            and stage.get("student_id") == student_id
        ):
            return True
        focus_map = await self._redis.hgetall(live_focus_refs_key(public_id))
        if isinstance(focus_map, Mapping):
            target = str(student_id)
            for focused_sid in focus_map.values():
                if str(focused_sid) == target:
                    return True
        return False

    async def get_wb_pages(self, public_id: str) -> dict[str, Any]:
        return _decode_json_dict(
            await self._redis.get(live_wb_pages_key(public_id)),
            default_whiteboard_pages_state(),
        )

    async def set_wb_pages(self, public_id: str, pages_state: Mapping[str, Any]) -> None:
        await self._redis.set(
            live_wb_pages_key(public_id),
            _encode_json(dict(pages_state)),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def get_wb_page_content(self, public_id: str, page_id: str) -> dict[str, Any]:
        return _decode_json_dict(
            await self._redis.get(live_wb_page_key(public_id, page_id)),
            default_whiteboard_page_content(),
        )

    async def set_wb_page_content(
        self,
        public_id: str,
        page_id: str,
        content: Mapping[str, Any],
    ) -> None:
        await self._redis.set(
            live_wb_page_key(public_id, page_id),
            _encode_json(dict(content)),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def delete_wb_page_content(self, public_id: str, page_id: str) -> None:
        await self._redis.delete(live_wb_page_key(public_id, page_id))

    async def get_wb_viewport(self, public_id: str) -> dict[str, Any]:
        return _decode_json_dict(
            await self._redis.get(live_wb_viewport_key(public_id)),
            default_whiteboard_viewport(),
        )

    async def set_wb_viewport(self, public_id: str, viewport: Mapping[str, Any]) -> None:
        await self._redis.set(
            live_wb_viewport_key(public_id),
            _encode_json(dict(viewport)),
            ex=LIVE_SESSION_REDIS_TTL_SECONDS,
        )

    async def register_teacher_online(
        self,
        public_id: str,
        conn_id: str,
        *,
        hb_ttl_seconds: int = 60,
    ) -> None:
        pipe = self._redis.pipeline(transaction=True)
        pipe.sadd(live_teachers_online_key(public_id), conn_id)
        pipe.expire(live_teachers_online_key(public_id), LIVE_SESSION_REDIS_TTL_SECONDS)
        pipe.set(live_teacher_hb_key(public_id, conn_id), "1", ex=hb_ttl_seconds)
        await pipe.execute()

    async def refresh_teacher_heartbeat(
        self,
        public_id: str,
        conn_id: str,
        *,
        hb_ttl_seconds: int = 60,
    ) -> None:
        await self._redis.set(live_teacher_hb_key(public_id, conn_id), "1", ex=hb_ttl_seconds)

    async def unregister_teacher_online(self, public_id: str, conn_id: str) -> None:
        pipe = self._redis.pipeline(transaction=True)
        pipe.srem(live_teachers_online_key(public_id), conn_id)
        pipe.delete(live_teacher_hb_key(public_id, conn_id))
        pipe.hdel(live_focus_refs_key(public_id), conn_id)
        await pipe.execute()

    async def register_student_conn(self, public_id: str, student_id: int, conn_id: str) -> int:
        key = live_student_conns_key(public_id, student_id)
        pipe = self._redis.pipeline(transaction=True)
        pipe.sadd(key, conn_id)
        pipe.expire(key, LIVE_SESSION_REDIS_TTL_SECONDS)
        pipe.scard(key)
        res = await pipe.execute()
        return int(res[2] or 0)

    async def unregister_student_conn(self, public_id: str, student_id: int, conn_id: str) -> int:
        key = live_student_conns_key(public_id, student_id)
        pipe = self._redis.pipeline(transaction=True)
        pipe.srem(key, conn_id)
        pipe.scard(key)
        res = await pipe.execute()
        remaining = int(res[1] or 0)
        if remaining == 0:
            await self._redis.delete(key)
        return remaining

    async def count_student_conns(self, public_id: str, student_id: int) -> int:
        return int(await self._redis.scard(live_student_conns_key(public_id, student_id)) or 0)

    async def publish_broadcast(
        self,
        public_id: str,
        msg_type: str,
        payload: Mapping[str, Any],
        *,
        close_code: int | None = None,
    ) -> None:
        envelope: dict[str, Any] = {"type": msg_type, "payload": dict(payload)}
        if close_code is not None:
            envelope["close_code"] = close_code
        await self._redis.publish(live_broadcast_channel(public_id), _encode_json(envelope))

    async def publish_teachers(
        self,
        public_id: str,
        msg_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        envelope = {"type": msg_type, "payload": dict(payload)}
        await self._redis.publish(live_teachers_channel(public_id), _encode_json(envelope))

    async def publish_direct(
        self,
        public_id: str,
        *,
        target_user_id: int,
        msg_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        envelope = {
            "target_user_id": target_user_id,
            "type": msg_type,
            "payload": dict(payload),
        }
        await self._redis.publish(live_direct_channel(public_id), _encode_json(envelope))
