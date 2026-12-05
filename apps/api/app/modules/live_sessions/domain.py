from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Any
from urllib.parse import urlparse

LIVE_WS_PROTOCOL_VERSION = 1
LIVE_SESSION_REDIS_TTL_SECONDS = 6 * 3600

MAX_ACTIVE_SHARES_PER_SESSION = 60
MAX_CODE_SNAPSHOT_BYTES = 128 * 1024
MAX_GRID_SUBSCRIBE_IDS = 12
MAX_ANNOTATIONS_PER_STUDENT = 100
MAX_ANNOTATION_MESSAGE_CHARS = 1000

DEFAULT_SHARE_CADENCE_MS = 500
FOCUSED_SHARE_CADENCE_MS = 150
TAKEOVER_LEASE_TTL_SECONDS = 60
STUDENT_RECONNECT_GRACE_SECONDS = 30.0

WS_OUTBOUND_QUEUE_CAP = 32
WS_SEND_TIMEOUT_SECONDS = 3.0
WS_PING_INTERVAL_SECONDS = 20.0
WS_IDLE_TIMEOUT_SECONDS = 45.0

WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_NOT_FOUND = 4404
WS_CLOSE_SLOW_CONSUMER = 4408

WB_MIN_PAGES = 1
WB_MAX_PAGES = 10
WB_MAX_DELTA_BYTES = 64 * 1024
WB_MAX_PAGE_BYTES = 2 * 1024 * 1024
WB_DEFAULT_PAGE_ID = "page-1"
WB_DEFAULT_PAGE_TITLE = "Page 1"

RATE_LIMIT_CODE_UPDATE_PER_SEC = 10
RATE_LIMIT_WB_DELTA_PER_SEC = 25
RATE_LIMIT_WB_POINTER_PER_SEC = 30

ALLOWED_ANNOTATION_COLORS: frozenset[str] = frozenset(
    {"amber", "red", "blue", "green", "purple", "rose", "sky", "emerald"}
)

_DATA_IMAGE_RE = re.compile(r"data:image/", re.IGNORECASE)
_ASSET_URL_UUID_RE = re.compile(
    r"/api/v1/assets/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
_BARE_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


class StageMode(StrEnum):
    IDLE = "idle"
    WHITEBOARD = "whiteboard"
    SHOWCASE_CODE = "showcase_code"
    SPLIT = "split"


class RoleInSession(StrEnum):
    TEACHER = "teacher"
    STUDENT = "student"


class FramePriority(IntEnum):
    VOLATILE_POINTER = 1
    SUPERSEDABLE_VIEWPORT = 2
    SUPERSEDABLE_GRID = 3
    CRITICAL = 4


class EnqueueOutcome(StrEnum):
    ENQUEUED = "enqueued"
    SHED_VOLATILE = "shed_volatile"
    SHED_SUPERSEDED = "shed_superseded"
    OVERFLOW = "overflow"


class LiveDomainError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def utc_iso_ms(value: dt.datetime | None = None) -> str:
    now = value or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    else:
        now = now.astimezone(dt.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _normalize_host_port(host: str, scheme: str) -> tuple[str, int] | None:
    cleaned = host.strip().lower()
    if not cleaned:
        return None
    parsed = urlparse(f"{scheme}://{cleaned}")
    if not parsed.hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return parsed.hostname.lower(), port


def is_valid_ws_origin(
    origin: str | None,
    host: str | None,
    *,
    scheme: str = "http",
) -> bool:
    if not origin or not host:
        return False
    cleaned_origin = origin.strip()
    if not cleaned_origin or cleaned_origin.lower() == "null":
        return False

    expected_scheme = "https" if scheme.strip().lower() in ("https", "wss") else "http"
    parsed_origin = urlparse(cleaned_origin)
    if parsed_origin.scheme not in ("http", "https") or not parsed_origin.hostname:
        return False
    if parsed_origin.path not in ("", "/") or parsed_origin.query or parsed_origin.fragment:
        return False
    if parsed_origin.scheme.lower() != expected_scheme:
        return False

    try:
        origin_port = parsed_origin.port or (443 if parsed_origin.scheme == "https" else 80)
    except ValueError:
        return False

    expected = _normalize_host_port(host, expected_scheme)
    if expected is None:
        return False
    expected_hostname, expected_port = expected
    return parsed_origin.hostname.lower() == expected_hostname and origin_port == expected_port


def default_stage_state() -> dict[str, Any]:
    return {
        "mode": StageMode.IDLE.value,
        "student_id": None,
        "anonymous": False,
        "anonymous_label": None,
        "custom_run": None,
        "updated_at": utc_iso_ms(),
        "updated_by": None,
    }


def default_whiteboard_pages_state() -> dict[str, Any]:
    return {
        "active_page_id": WB_DEFAULT_PAGE_ID,
        "pages": [
            {
                "id": WB_DEFAULT_PAGE_ID,
                "title": WB_DEFAULT_PAGE_TITLE,
                "order": 0,
            }
        ],
    }


def default_whiteboard_page_content() -> dict[str, Any]:
    return {"elements": {}, "files": {}}


def default_whiteboard_viewport() -> dict[str, Any]:
    return {
        "page_id": WB_DEFAULT_PAGE_ID,
        "scrollX": 0.0,
        "scrollY": 0.0,
        "zoom": 1.0,
        "updated_at": utc_iso_ms(),
    }


def compute_stage_fallback(
    stage: Mapping[str, Any],
    departed_student_id: int,
) -> tuple[bool, dict[str, Any]]:
    mode = str(stage.get("mode") or StageMode.IDLE.value)
    stage_sid = stage.get("student_id")
    if stage_sid != departed_student_id or mode not in (
        StageMode.SHOWCASE_CODE.value,
        StageMode.SPLIT.value,
    ):
        return False, dict(stage)

    next_mode = (
        StageMode.IDLE.value
        if mode == StageMode.SHOWCASE_CODE.value
        else StageMode.WHITEBOARD.value
    )
    updated = {
        "mode": next_mode,
        "student_id": None,
        "anonymous": False,
        "anonymous_label": None,
        "custom_run": None,
        "updated_at": utc_iso_ms(),
        "updated_by": None,
    }
    return True, updated


def sanitize_stage_for_student(
    stage: Mapping[str, Any],
    *,
    code_snapshot: Mapping[str, Any] | None = None,
    annotations: list[dict[str, Any]] | None = None,
    student_display_name: str | None = None,
) -> dict[str, Any]:
    mode = str(stage.get("mode") or StageMode.IDLE.value)
    anonymous = bool(stage.get("anonymous", False))
    raw_sid = stage.get("student_id")
    has_code = mode in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value) and raw_sid is not None

    if not has_code:
        return {
            "mode": mode,
            "student_id": None,
            "anonymous": False,
            "student_display_label": None,
            "code_snapshot": None,
            "annotations": [],
            "custom_run": None,
            "updated_at": stage.get("updated_at"),
        }

    if anonymous:
        display_label = str(stage.get("anonymous_label") or "Student #1")
        exposed_student_id: int | None = None
    else:
        display_label = student_display_name or f"Student #{raw_sid}"
        exposed_student_id = int(raw_sid)

    sanitized_snapshot: dict[str, Any] | None = None
    if code_snapshot is not None:
        sanitized_snapshot = {
            "code": str(code_snapshot.get("code") or ""),
            "language": str(code_snapshot.get("language") or ""),
            "file_name": code_snapshot.get("file_name"),
            "problem_code": code_snapshot.get("problem_code"),
            "cursor": code_snapshot.get("cursor"),
            "revision": int(code_snapshot.get("revision") or 0),
            "updated_at": code_snapshot.get("updated_at"),
        }

    raw_custom_run = stage.get("custom_run")
    sanitized_custom_run: dict[str, Any] | None = None
    if isinstance(raw_custom_run, Mapping):
        sanitized_custom_run = {
            k: v
            for k, v in raw_custom_run.items()
            if k not in ("student_username", "student_display_name")
        }
        if anonymous:
            sanitized_custom_run["student_id"] = None
            sanitized_custom_run["student_display_label"] = display_label

    return {
        "mode": mode,
        "student_id": exposed_student_id,
        "anonymous": anonymous,
        "student_display_label": display_label,
        "code_snapshot": sanitized_snapshot,
        "annotations": list(annotations or []),
        "custom_run": sanitized_custom_run,
        "updated_at": stage.get("updated_at"),
    }


def build_stage_for_teacher(
    stage: Mapping[str, Any],
    *,
    code_snapshot: Mapping[str, Any] | None = None,
    annotations: list[dict[str, Any]] | None = None,
    student_username: str | None = None,
    student_display_name: str | None = None,
) -> dict[str, Any]:
    mode = str(stage.get("mode") or StageMode.IDLE.value)
    anonymous = bool(stage.get("anonymous", False))
    raw_sid = stage.get("student_id")
    has_code = mode in (StageMode.SHOWCASE_CODE.value, StageMode.SPLIT.value) and raw_sid is not None
    if not has_code:
        return {
            "mode": mode,
            "student_id": None,
            "student_username": None,
            "student_display_name": None,
            "anonymous": False,
            "student_display_label": None,
            "code_snapshot": None,
            "annotations": [],
            "custom_run": None,
            "updated_at": stage.get("updated_at"),
        }
    display_label = (
        str(stage.get("anonymous_label") or "Student #1")
        if anonymous
        else (student_display_name or student_username or f"Student #{raw_sid}")
    )
    return {
        "mode": mode,
        "student_id": int(raw_sid),
        "student_username": student_username,
        "student_display_name": student_display_name,
        "anonymous": anonymous,
        "student_display_label": display_label,
        "code_snapshot": dict(code_snapshot) if code_snapshot is not None else None,
        "annotations": list(annotations or []),
        "custom_run": dict(stage["custom_run"]) if isinstance(stage.get("custom_run"), Mapping) else None,
        "updated_at": stage.get("updated_at"),
    }


def compute_code_snapshot_sha256(
    *,
    code: str,
    language: str,
    file_name: str | None = None,
    problem_code: str | None = None,
    cursor: Mapping[str, Any] | None = None,
) -> str:
    canonical = json.dumps(
        {
            "code": code,
            "language": language,
            "file_name": file_name,
            "problem_code": problem_code,
            "cursor": cursor,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def payload_contains_data_image(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_DATA_IMAGE_RE.search(value))
    if isinstance(value, Mapping):
        for k, v in value.items():
            if payload_contains_data_image(k) or payload_contains_data_image(v):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(payload_contains_data_image(item) for item in value)
    return False


def extract_whiteboard_asset_uuids(
    elements: list[dict[str, Any]],
    files: Mapping[str, Any] | None = None,
) -> list[str]:
    found: list[str] = []

    def _scan(node: Any) -> None:
        if isinstance(node, str):
            for match in _ASSET_URL_UUID_RE.findall(node):
                found.append(match.lower())
            return
        if isinstance(node, Mapping):
            for key, val in node.items():
                if key in ("asset_public_id", "assetPublicId") and isinstance(val, str):
                    cleaned = val.strip().lower()
                    if _BARE_UUID_RE.match(cleaned):
                        found.append(cleaned)
                        continue
                _scan(val)
            return
        if isinstance(node, list):
            for item in node:
                _scan(item)

    _scan(elements)
    if files:
        _scan(files)
    return list(dict.fromkeys(found))


def merge_whiteboard_elements(
    existing_elements: Mapping[str, dict[str, Any]],
    incoming_elements: list[dict[str, Any]],
    *,
    existing_files: Mapping[str, Any] | None = None,
    incoming_files: Mapping[str, Any] | None = None,
    max_page_bytes: int = WB_MAX_PAGE_BYTES,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    if payload_contains_data_image(incoming_elements) or payload_contains_data_image(incoming_files):
        raise LiveDomainError(
            "WB_BASE64_IMAGE_FORBIDDEN",
            "Embedded Base64 data:image/ payloads are forbidden over WebSocket; upload via /api/v1/assets",
        )

    merged_elements: dict[str, dict[str, Any]] = dict(existing_elements)
    accepted_delta: list[dict[str, Any]] = []

    for elem in incoming_elements:
        if not isinstance(elem, dict):
            raise LiveDomainError("INVALID_WB_ELEMENT", "Whiteboard element must be an object")
        elem_id = elem.get("id")
        if not isinstance(elem_id, str) or not elem_id.strip() or len(elem_id) > 128:
            raise LiveDomainError("INVALID_WB_ELEMENT", "Whiteboard element must have a valid string id")
        raw_version = elem.get("version")
        if not isinstance(raw_version, int) or isinstance(raw_version, bool) or raw_version < 0:
            raise LiveDomainError("INVALID_WB_ELEMENT", "Whiteboard element must have an integer version >= 0")
        raw_nonce = elem.get("versionNonce", 0)
        if not isinstance(raw_nonce, int) or isinstance(raw_nonce, bool):
            raise LiveDomainError("INVALID_WB_ELEMENT", "Whiteboard element versionNonce must be an integer")

        current = merged_elements.get(elem_id)
        if current is None:
            merged_elements[elem_id] = elem
            accepted_delta.append(elem)
            continue

        cur_version = int(current.get("version", -1))
        cur_nonce = int(current.get("versionNonce", -1))
        if raw_version > cur_version or (raw_version == cur_version and raw_nonce >= cur_nonce):
            merged_elements[elem_id] = elem
            accepted_delta.append(elem)

    merged_files: dict[str, Any] = dict(existing_files or {})
    if incoming_files:
        for file_id, meta in incoming_files.items():
            if not isinstance(file_id, str) or not file_id.strip() or len(file_id) > 128:
                raise LiveDomainError("INVALID_WB_FILE", "Invalid whiteboard fileId")
            if not isinstance(meta, Mapping):
                raise LiveDomainError("INVALID_WB_FILE", "Whiteboard file entry must be an object")
            merged_files[file_id] = dict(meta)

    serialized = json.dumps(
        {"elements": merged_elements, "files": merged_files},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    if len(serialized) > max_page_bytes:
        raise LiveDomainError(
            "WB_PAGE_SIZE_LIMIT_EXCEEDED",
            f"Whiteboard page exceeds maximum allowed size of {max_page_bytes} bytes",
        )

    return merged_elements, merged_files, accepted_delta


def whiteboard_scene_has_elements(pages_content: Mapping[str, Mapping[str, Any]]) -> bool:
    for content in pages_content.values():
        elements = content.get("elements")
        if isinstance(elements, Mapping):
            for elem in elements.values():
                if isinstance(elem, Mapping) and not bool(elem.get("isDeleted", False)):
                    return True
        elif isinstance(elements, list):
            for elem in elements:
                if isinstance(elem, Mapping) and not bool(elem.get("isDeleted", False)):
                    return True
    return False


def classify_outbound_frame(
    msg_type: str,
    payload: Mapping[str, Any] | None = None,
) -> tuple[FramePriority, str | None]:
    if msg_type == "wb.pointer":
        return FramePriority.VOLATILE_POINTER, None
    if msg_type == "wb.viewport":
        return FramePriority.SUPERSEDABLE_VIEWPORT, "wb.viewport"
    if msg_type == "code.grid_patch":
        sid = payload.get("student_id") if isinstance(payload, Mapping) else None
        key = f"code.grid_patch:{sid}" if sid is not None else "code.grid_patch"
        return FramePriority.SUPERSEDABLE_GRID, key
    return FramePriority.CRITICAL, None


@dataclass(frozen=True)
class OutboundFrame:
    msg_type: str
    payload: dict[str, Any]
    priority: FramePriority
    supersede_key: str | None = None


class BoundedOutboundQueue:
    def __init__(self, maxsize: int = WS_OUTBOUND_QUEUE_CAP) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._maxsize = maxsize
        self._items: deque[OutboundFrame] = deque()
        self.shed_count = 0

    @property
    def maxsize(self) -> int:
        return self._maxsize

    def __len__(self) -> int:
        return len(self._items)

    def _evict_first_matching(self, predicate: Any) -> bool:
        for idx, existing in enumerate(self._items):
            if predicate(existing):
                del self._items[idx]
                self.shed_count += 1
                return True
        return False

    def enqueue(self, frame: OutboundFrame) -> EnqueueOutcome:
        if len(self._items) < self._maxsize:
            self._items.append(frame)
            return EnqueueOutcome.ENQUEUED

        if self._evict_first_matching(lambda item: item.priority == FramePriority.VOLATILE_POINTER):
            self._items.append(frame)
            return EnqueueOutcome.SHED_VOLATILE

        if frame.priority == FramePriority.VOLATILE_POINTER:
            self.shed_count += 1
            return EnqueueOutcome.SHED_VOLATILE

        if frame.supersede_key is not None and self._evict_first_matching(
            lambda item: item.supersede_key == frame.supersede_key
        ):
            self._items.append(frame)
            return EnqueueOutcome.SHED_SUPERSEDED

        if frame.priority == FramePriority.CRITICAL and self._evict_first_matching(
            lambda item: item.priority == FramePriority.SUPERSEDABLE_VIEWPORT
        ):
            self._items.append(frame)
            return EnqueueOutcome.SHED_VOLATILE

        return EnqueueOutcome.OVERFLOW

    def pop_left(self) -> OutboundFrame | None:
        if not self._items:
            return None
        return self._items.popleft()

    def clear(self) -> None:
        self._items.clear()


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = {}

    def allow(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 1.0,
        now_monotonic: float,
    ) -> bool:
        bucket = self._buckets.setdefault(key, deque())
        cutoff = now_monotonic - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now_monotonic)
        return True
