from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.modules.live_sessions.domain import (
    ALLOWED_ANNOTATION_COLORS,
    LIVE_WS_PROTOCOL_VERSION,
    MAX_ANNOTATION_MESSAGE_CHARS,
    MAX_CODE_SNAPSHOT_BYTES,
    MAX_GRID_SUBSCRIBE_IDS,
    WB_MAX_DELTA_BYTES,
    LiveDomainError,
    StageMode,
    payload_contains_data_image,
    utc_iso_ms,
)

MAX_WS_RAW_TEXT_BYTES = 256 * 1024

ALLOWED_CLIENT_MESSAGE_TYPES: frozenset[str] = frozenset(
    {
        "pong",
        "share.start",
        "share.stop",
        "share.code_update",
        "share.raise_hand",
        "share.invite",
        "share.force_stop",
        "grid.subscribe",
        "focus.set",
        "annotation.upsert",
        "annotation.delete",
        "annotation.clear",
        "takeover.acquire",
        "takeover.heartbeat",
        "takeover.edit",
        "takeover.release",
        "takeover.reclaim",
        "stage.set",
        "stage.custom_run",
        "wb.page_create",
        "wb.page_select",
        "wb.page_delete",
        "wb.elements_delta",
        "wb.pointer",
        "wb.viewport",
    }
)


@dataclass(frozen=True)
class ParsedClientEnvelope:
    version: int
    msg_type: str
    seq: int
    ts: str | None
    payload: dict[str, Any]
    raw_bytes: int


def build_server_frame(
    msg_type: str,
    payload: Mapping[str, Any],
    *,
    seq: int,
    ts: str | None = None,
) -> str:
    frame = {
        "v": LIVE_WS_PROTOCOL_VERSION,
        "type": msg_type,
        "seq": seq,
        "ts": ts or utc_iso_ms(),
        "payload": dict(payload),
    }
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False)


def parse_client_envelope(raw_text: str) -> ParsedClientEnvelope:
    raw_bytes = len(raw_text.encode("utf-8"))
    if raw_bytes > MAX_WS_RAW_TEXT_BYTES:
        raise LiveDomainError(
            "PAYLOAD_TOO_LARGE",
            f"WebSocket frame exceeds maximum size of {MAX_WS_RAW_TEXT_BYTES} bytes",
        )
    try:
        parsed = json.loads(raw_text)
    except ValueError as exc:
        raise LiveDomainError("INVALID_JSON", "WebSocket frame must be valid JSON") from exc

    if not isinstance(parsed, dict):
        raise LiveDomainError("INVALID_ENVELOPE", "WebSocket frame must be a JSON object")

    version = parsed.get("v")
    if version != LIVE_WS_PROTOCOL_VERSION or isinstance(version, bool):
        raise LiveDomainError("UNSUPPORTED_PROTOCOL_VERSION", "Envelope field 'v' must be 1")

    msg_type = parsed.get("type")
    if not isinstance(msg_type, str) or msg_type not in ALLOWED_CLIENT_MESSAGE_TYPES:
        raise LiveDomainError("UNKNOWN_MESSAGE_TYPE", f"Unsupported message type: {msg_type!r}")

    raw_seq = parsed.get("seq", 0)
    if not isinstance(raw_seq, int) or isinstance(raw_seq, bool) or raw_seq < 0:
        raise LiveDomainError("INVALID_ENVELOPE", "Envelope field 'seq' must be a non-negative integer")

    raw_ts = parsed.get("ts")
    ts = raw_ts if isinstance(raw_ts, str) else None

    payload = parsed.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise LiveDomainError("INVALID_PAYLOAD", "Envelope field 'payload' must be a JSON object")

    return ParsedClientEnvelope(
        version=version,
        msg_type=msg_type,
        seq=raw_seq,
        ts=ts,
        payload=payload,
        raw_bytes=raw_bytes,
    )


def require_positive_int(payload: Mapping[str, Any], field: str) -> int:
    val = payload.get(field)
    if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
        raise LiveDomainError("INVALID_PAYLOAD", f"Field '{field}' must be a positive integer")
    return val


def optional_positive_int(payload: Mapping[str, Any], field: str) -> int | None:
    val = payload.get(field)
    if val is None:
        return None
    if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
        raise LiveDomainError("INVALID_PAYLOAD", f"Field '{field}' must be a positive integer or null")
    return val


def validate_code_bytes(code: Any) -> str:
    if not isinstance(code, str):
        raise LiveDomainError("INVALID_PAYLOAD", "Field 'code' must be a string")
    if len(code.encode("utf-8")) > MAX_CODE_SNAPSHOT_BYTES:
        raise LiveDomainError(
            "PAYLOAD_TOO_LARGE",
            f"Code snapshot exceeds maximum size of {MAX_CODE_SNAPSHOT_BYTES} bytes",
        )
    return code


def validate_grid_subscribe_ids(payload: Mapping[str, Any]) -> list[int]:
    raw_ids = payload.get("student_ids")
    if not isinstance(raw_ids, list):
        raise LiveDomainError("INVALID_PAYLOAD", "Field 'student_ids' must be a list of integers")
    out: list[int] = []
    seen: set[int] = set()
    for item in raw_ids:
        if not isinstance(item, int) or isinstance(item, bool) or item <= 0:
            raise LiveDomainError("INVALID_PAYLOAD", "All student_ids must be positive integers")
        if item not in seen:
            seen.add(item)
            out.append(item)
    if len(out) > MAX_GRID_SUBSCRIBE_IDS:
        raise LiveDomainError(
            "GRID_SUBSCRIBE_LIMIT_EXCEEDED",
            f"grid.subscribe accepts at most {MAX_GRID_SUBSCRIBE_IDS} student_ids",
        )
    return out


def validate_stage_set_payload(payload: Mapping[str, Any]) -> tuple[StageMode, int | None, bool]:
    raw_mode = payload.get("mode")
    if not isinstance(raw_mode, str):
        raise LiveDomainError("INVALID_PAYLOAD", "Field 'mode' must be a string")
    try:
        mode = StageMode(raw_mode)
    except ValueError as exc:
        raise LiveDomainError("INVALID_STAGE_MODE", f"Invalid stage mode: {raw_mode!r}") from exc

    student_id = optional_positive_int(payload, "student_id")
    anonymous = bool(payload.get("anonymous", False))
    if mode in (StageMode.SHOWCASE_CODE, StageMode.SPLIT):
        if student_id is None:
            raise LiveDomainError(
                "INVALID_PAYLOAD",
                f"Stage mode '{mode.value}' requires a valid student_id",
            )
    else:
        student_id = None
        anonymous = False
    return mode, student_id, anonymous


def validate_annotation_payload(payload: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    student_id = require_positive_int(payload, "student_id")
    raw_ann = payload.get("annotation")
    if not isinstance(raw_ann, Mapping):
        raise LiveDomainError("INVALID_PAYLOAD", "Field 'annotation' must be an object")

    line = require_positive_int(raw_ann, "line")
    end_line = optional_positive_int(raw_ann, "end_line") or line
    if end_line < line:
        raise LiveDomainError("INVALID_PAYLOAD", "Annotation end_line must be >= line")

    column = optional_positive_int(raw_ann, "column")
    end_column = optional_positive_int(raw_ann, "end_column")

    raw_message = raw_ann.get("message")
    if not isinstance(raw_message, str) or not raw_message.strip():
        raise LiveDomainError("INVALID_PAYLOAD", "Annotation message must be a non-empty string")
    message = raw_message.strip()
    if len(message) > MAX_ANNOTATION_MESSAGE_CHARS:
        raise LiveDomainError(
            "INVALID_PAYLOAD",
            f"Annotation message exceeds {MAX_ANNOTATION_MESSAGE_CHARS} characters",
        )

    raw_color = str(raw_ann.get("color") or "amber").strip().lower()
    color = raw_color if raw_color in ALLOWED_ANNOTATION_COLORS else "amber"

    raw_id = raw_ann.get("id")
    ann_id: str | None = None
    if raw_id is not None:
        if not isinstance(raw_id, str) or not raw_id.strip() or len(raw_id) > 64:
            raise LiveDomainError("INVALID_PAYLOAD", "Annotation id must be a non-empty string <= 64 chars")
        ann_id = raw_id.strip()

    return student_id, {
        "id": ann_id,
        "line": line,
        "end_line": end_line,
        "column": column,
        "end_column": end_column,
        "message": message,
        "color": color,
    }


def validate_wb_elements_delta_payload(
    payload: Mapping[str, Any],
    *,
    raw_bytes: int,
) -> tuple[str | None, list[dict[str, Any]], dict[str, Any] | None]:
    if raw_bytes > WB_MAX_DELTA_BYTES:
        raise LiveDomainError(
            "PAYLOAD_TOO_LARGE",
            f"wb.elements_delta frame exceeds maximum size of {WB_MAX_DELTA_BYTES} bytes",
        )
    if payload_contains_data_image(payload):
        raise LiveDomainError(
            "WB_BASE64_IMAGE_FORBIDDEN",
            "Embedded Base64 data:image/ payloads are forbidden over WebSocket; upload via /api/v1/assets",
        )

    page_id_raw = payload.get("page_id")
    page_id: str | None = None
    if page_id_raw is not None:
        if not isinstance(page_id_raw, str) or not page_id_raw.strip() or len(page_id_raw) > 64:
            raise LiveDomainError("INVALID_PAYLOAD", "Field 'page_id' must be a valid string")
        page_id = page_id_raw.strip()

    elements = payload.get("elements")
    if not isinstance(elements, list):
        raise LiveDomainError("INVALID_PAYLOAD", "Field 'elements' must be a list")

    raw_files = payload.get("files")
    files: dict[str, Any] | None = None
    if raw_files is not None:
        if not isinstance(raw_files, dict):
            raise LiveDomainError("INVALID_PAYLOAD", "Field 'files' must be an object")
        files = raw_files

    return page_id, elements, files
