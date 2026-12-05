from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import WatchError

from app.modules.live_sessions.domain import (
    LIVE_SESSION_REDIS_TTL_SECONDS,
    TAKEOVER_LEASE_TTL_SECONDS,
    WB_MAX_PAGE_BYTES,
    LiveDomainError,
    StageMode,
    default_stage_state,
    default_whiteboard_page_content,
    default_whiteboard_pages_state,
    default_whiteboard_viewport,
    merge_whiteboard_elements,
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

_APPLY_TAKEOVER_EDIT_LUA = """
local takeover_key = KEYS[1]
local code_key = KEYS[2]
local shares_key = KEYS[3]
local conn_id = ARGV[1]
local teacher_id = tonumber(ARGV[2])
local student_field = ARGV[3]
local snapshot_json = ARGV[4]
local now_iso = ARGV[5]
local session_ttl = tonumber(ARGV[6])

local raw_lease = redis.call('GET', takeover_key)
if not raw_lease then
    return {0, 0, '', ''}
end
local lease = cjson.decode(raw_lease)
if not lease or lease['teacher_conn_id'] ~= conn_id or tonumber(lease['teacher_id']) ~= teacher_id then
    return {0, 0, '', ''}
end

local lease_rev = tonumber(lease['revision'] or 0) or 0
local prev_rev = 0
local raw_prev = redis.call('GET', code_key)
if raw_prev then
    local prev = cjson.decode(raw_prev)
    if prev and prev['revision'] then
        prev_rev = tonumber(prev['revision']) or 0
    end
end
local next_rev = math.max(lease_rev, prev_rev) + 1

local snap = cjson.decode(snapshot_json)
snap['revision'] = next_rev
snap['updated_at'] = now_iso
local encoded_snap = cjson.encode(snap)
redis.call('SET', code_key, encoded_snap, 'EX', session_ttl)

lease['revision'] = next_rev
local pttl = redis.call('PTTL', takeover_key)
if pttl and pttl > 0 then
    redis.call('SET', takeover_key, cjson.encode(lease), 'PX', pttl)
else
    redis.call('SET', takeover_key, cjson.encode(lease), 'KEEPTTL')
end

local encoded_share = ''
local raw_share = redis.call('HGET', shares_key, student_field)
if raw_share then
    local share = cjson.decode(raw_share)
    if share then
        share['revision'] = next_rev
        share['updated_at'] = now_iso
        encoded_share = cjson.encode(share)
        redis.call('HSET', shares_key, student_field, encoded_share)
        redis.call('EXPIRE', shares_key, session_ttl)
    end
end

return {1, next_rev, encoded_snap, encoded_share}
"""

_STAGE_FALLBACK_LUA = """
local key = KEYS[1]
local target_sid = tonumber(ARGV[1])
local now_iso = ARGV[2]
local ttl = tonumber(ARGV[3])

local raw = redis.call('GET', key)
if not raw then
    return {0, ''}
end
local stage = cjson.decode(raw)
if not stage then
    return {0, raw}
end
local mode = stage['mode']
local sid = tonumber(stage['student_id'])
if sid ~= target_sid or (mode ~= 'showcase_code' and mode ~= 'split') then
    return {0, raw}
end
local next_mode = 'whiteboard'
if mode == 'showcase_code' then
    next_mode = 'idle'
end
local next_ver = (tonumber(stage['stage_version'] or 0) or 0) + 1
local updated = {
    mode = next_mode,
    student_id = cjson.null,
    anonymous = false,
    anonymous_label = cjson.null,
    custom_run = cjson.null,
    stage_version = next_ver,
    updated_at = now_iso,
    updated_by = cjson.null,
}
local encoded = cjson.encode(updated)
redis.call('SET', key, encoded, 'EX', ttl)
return {1, encoded}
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
                                "page_version": int(raw_content.get("page_version") or 0),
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

    async def update_stage_atomic(
        self,
        public_id: str,
        *,
        mode: StageMode,
        student_id: int | None,
        anonymous: bool,
        anonymous_label: str | None,
        updated_by: int | None,
        updated_at: str,
        max_retries: int = 16,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        key = live_stage_key(public_id)
        for _ in range(max_retries):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(key)
                    prev_stage = _decode_json_dict(await pipe.get(key), default_stage_state())
                    prev_sid = prev_stage.get("student_id")
                    prev_version = int(prev_stage.get("stage_version") or 0)
                    preserved_custom_run: dict[str, Any] | None = None
                    if (
                        prev_sid == student_id
                        and mode in (StageMode.SHOWCASE_CODE, StageMode.SPLIT)
                        and isinstance(prev_stage.get("custom_run"), Mapping)
                    ):
                        preserved_custom_run = dict(prev_stage["custom_run"])
                        if anonymous:
                            preserved_custom_run["student_id"] = None
                            preserved_custom_run["anonymous"] = True
                            preserved_custom_run["student_display_label"] = (
                                anonymous_label or "Student #1"
                            )
                    next_stage = {
                        "mode": mode.value,
                        "student_id": student_id,
                        "anonymous": anonymous,
                        "anonymous_label": anonymous_label,
                        "custom_run": preserved_custom_run,
                        "stage_version": prev_version + 1,
                        "updated_at": updated_at,
                        "updated_by": updated_by,
                    }
                    pipe.multi()
                    pipe.set(key, _encode_json(next_stage), ex=LIVE_SESSION_REDIS_TTL_SECONDS)
                    await pipe.execute()
                    return prev_stage, next_stage
                except WatchError:
                    continue
        raise LiveDomainError("STAGE_CONFLICT_RETRY_EXCEEDED", "Concurrent stage update conflict; retry")

    async def set_stage_custom_run_atomic(
        self,
        public_id: str,
        *,
        base_run_payload: Mapping[str, Any],
        updated_at: str,
        max_retries: int = 16,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        key = live_stage_key(public_id)
        for _ in range(max_retries):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(key)
                    stage = _decode_json_dict(await pipe.get(key), default_stage_state())
                    stage_version = int(stage.get("stage_version") or 0)
                    custom_run_version = int(stage.get("custom_run_version") or 0) + 1
                    is_anon = bool(stage.get("anonymous", False))
                    run_payload = {
                        **dict(base_run_payload),
                        "student_id": None if is_anon else stage.get("student_id"),
                        "anonymous": is_anon,
                        "student_display_label": (
                            str(stage.get("anonymous_label") or "Student #1")
                            if is_anon
                            else None
                        ),
                        "stage_version": stage_version,
                        "custom_run_version": custom_run_version,
                        "updated_at": updated_at,
                    }
                    stage["custom_run"] = run_payload
                    stage["custom_run_version"] = custom_run_version
                    stage["updated_at"] = updated_at
                    pipe.multi()
                    pipe.set(key, _encode_json(stage), ex=LIVE_SESSION_REDIS_TTL_SECONDS)
                    await pipe.execute()
                    return stage, run_payload
                except WatchError:
                    continue
        raise LiveDomainError("STAGE_CONFLICT_RETRY_EXCEEDED", "Concurrent stage update conflict; retry")

    async def fallback_stage_if_student_atomic(
        self,
        public_id: str,
        departed_student_id: int,
        *,
        updated_at: str,
    ) -> tuple[bool, dict[str, Any]]:
        res = await self._redis.eval(
            _STAGE_FALLBACK_LUA,
            1,
            live_stage_key(public_id),
            str(departed_student_id),
            updated_at,
            str(LIVE_SESSION_REDIS_TTL_SECONDS),
        )
        changed = int(res[0]) == 1
        stage = _decode_json_dict(res[1], default_stage_state())
        return changed, stage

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

    async def apply_takeover_edit_atomic(
        self,
        public_id: str,
        student_id: int,
        *,
        teacher_conn_id: str,
        teacher_id: int,
        snapshot_template: Mapping[str, Any],
        updated_at: str,
    ) -> tuple[bool, int, dict[str, Any] | None, dict[str, Any] | None]:
        res = await self._redis.eval(
            _APPLY_TAKEOVER_EDIT_LUA,
            3,
            live_takeover_key(public_id, student_id),
            live_code_key(public_id, student_id),
            live_shares_key(public_id),
            teacher_conn_id,
            str(teacher_id),
            str(student_id),
            _encode_json(dict(snapshot_template)),
            updated_at,
            str(LIVE_SESSION_REDIS_TTL_SECONDS),
        )
        ok = int(res[0]) == 1
        if not ok:
            return False, 0, None, None
        revision = int(res[1])
        snapshot = _decode_json_dict(res[2], {}) if res[2] else None
        share = _decode_json_dict(res[3], {}) if res[3] else None
        return True, revision, snapshot, share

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

    async def merge_wb_page_content_atomic(
        self,
        public_id: str,
        page_id: str,
        incoming_elements: list[dict[str, Any]],
        *,
        incoming_files: Mapping[str, Any] | None = None,
        max_page_bytes: int = WB_MAX_PAGE_BYTES,
        max_retries: int = 16,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any], list[dict[str, Any]], int]:
        pages_key = live_wb_pages_key(public_id)
        page_key = live_wb_page_key(public_id, page_id)
        for _ in range(max_retries):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(pages_key, page_key)
                    pages_state = _decode_json_dict(
                        await pipe.get(pages_key),
                        default_whiteboard_pages_state(),
                    )
                    pages = list(pages_state.get("pages") or [])
                    if not any(p.get("id") == page_id for p in pages):
                        await pipe.unwatch()
                        raise LiveDomainError(
                            "WB_PAGE_NOT_FOUND",
                            f"Whiteboard page '{page_id}' not found",
                        )
                    current = _decode_json_dict(
                        await pipe.get(page_key),
                        default_whiteboard_page_content(),
                    )
                    cur_version = int(current.get("page_version") or 0)
                    merged_elements, merged_files, accepted_delta = merge_whiteboard_elements(
                        current.get("elements") or {},
                        incoming_elements,
                        existing_files=current.get("files") or {},
                        incoming_files=incoming_files,
                        max_page_bytes=max_page_bytes,
                    )
                    if not accepted_delta and not incoming_files:
                        await pipe.unwatch()
                        return merged_elements, merged_files, [], cur_version

                    next_version = cur_version + 1
                    updated_content = {
                        "elements": merged_elements,
                        "files": merged_files,
                        "page_version": next_version,
                    }
                    encoded = _encode_json(updated_content)
                    if len(encoded.encode("utf-8")) > max_page_bytes:
                        await pipe.unwatch()
                        raise LiveDomainError(
                            "WB_PAGE_SIZE_LIMIT_EXCEEDED",
                            f"Whiteboard page exceeds maximum allowed size of {max_page_bytes} bytes",
                        )
                    pipe.multi()
                    pipe.set(page_key, encoded, ex=LIVE_SESSION_REDIS_TTL_SECONDS)
                    await pipe.execute()
                    return merged_elements, merged_files, accepted_delta, next_version
                except WatchError:
                    continue
        raise LiveDomainError(
            "WB_CONFLICT_RETRY_EXCEEDED",
            "Concurrent whiteboard update conflict; please retry",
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
        exclude_conn_id: str | None = None,
    ) -> None:
        envelope: dict[str, Any] = {
            "target_user_id": target_user_id,
            "type": msg_type,
            "payload": dict(payload),
        }
        if exclude_conn_id is not None:
            envelope["exclude_conn_id"] = exclude_conn_id
        await self._redis.publish(live_direct_channel(public_id), _encode_json(envelope))
