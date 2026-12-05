from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence

from app.models.community import CODE_TEMPLATE_LANGUAGES, CODE_TEMPLATE_VISIBILITIES
from app.modules.auth.types import Role

ALLOWED_TEMPLATE_LANGUAGES: frozenset[str] = frozenset(CODE_TEMPLATE_LANGUAGES)
ALLOWED_TEMPLATE_VISIBILITIES: frozenset[str] = frozenset(CODE_TEMPLATE_VISIBILITIES)
ALLOWED_TEMPLATE_SORTS: frozenset[str] = frozenset({"updated", "upvotes", "verified"})
ALLOWED_VISIBILITY_FILTERS: frozenset[str] = frozenset({"all", "org_shared", "private"})

MAX_TEMPLATE_TITLE_LENGTH = 160
MAX_TEMPLATE_CODE_BYTES = 128 * 1024
MAX_TEMPLATE_NOTES_BYTES = 64 * 1024
MAX_TEMPLATE_COMMENT_BYTES = 16 * 1024
MIN_TOPIC_TAGS = 1
MAX_TOPIC_TAGS = 3
MAX_FREE_TAGS = 5
MAX_FREE_TAG_LENGTH = 32
MAX_FREE_TAGS_TEXT_LENGTH = 255
MAX_CHANGE_NOTE_LENGTH = 255
MAX_REASON_LENGTH = 500

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RUN_RE = re.compile(r"\s+")


class TemplateValidationError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def normalize_template_title(raw: str) -> str:
    trimmed = raw.strip()
    if not trimmed:
        raise TemplateValidationError("INVALID_TITLE", "Template title must not be empty")
    if len(trimmed) > MAX_TEMPLATE_TITLE_LENGTH:
        raise TemplateValidationError(
            "INVALID_TITLE",
            f"Template title must be at most {MAX_TEMPLATE_TITLE_LENGTH} characters",
        )
    if _CONTROL_CHAR_RE.search(trimmed):
        raise TemplateValidationError("INVALID_TITLE", "Template title contains invalid characters")
    return trimmed


def validate_template_language(raw: str) -> str:
    lang = raw.strip().lower()
    if lang not in ALLOWED_TEMPLATE_LANGUAGES:
        raise TemplateValidationError(
            "INVALID_LANGUAGE",
            f"Unsupported template language {raw!r}; expected one of {sorted(ALLOWED_TEMPLATE_LANGUAGES)}",
        )
    return lang


def validate_template_visibility(raw: str) -> str:
    vis = raw.strip().lower()
    if vis not in ALLOWED_TEMPLATE_VISIBILITIES:
        raise TemplateValidationError(
            "INVALID_VISIBILITY",
            f"Unsupported visibility {raw!r}; expected 'org_shared' or 'private'",
        )
    return vis


def validate_template_code(raw: str) -> str:
    if not raw or not raw.strip():
        raise TemplateValidationError("INVALID_CODE", "Template source code must not be empty")
    size_bytes = len(raw.encode("utf-8"))
    if size_bytes > MAX_TEMPLATE_CODE_BYTES:
        raise TemplateValidationError(
            "CODE_TOO_LARGE",
            f"Template source code exceeds the {MAX_TEMPLATE_CODE_BYTES}-byte (128 KiB) limit",
        )
    return raw


def normalize_template_notes(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not raw.strip():
        return None
    if len(raw.encode("utf-8")) > MAX_TEMPLATE_NOTES_BYTES:
        raise TemplateValidationError(
            "NOTES_TOO_LARGE",
            f"Template notes exceed the {MAX_TEMPLATE_NOTES_BYTES}-byte limit",
        )
    return raw


def normalize_comment_content(raw: str) -> str:
    if not raw.strip():
        raise TemplateValidationError("INVALID_COMMENT", "Comment content must not be empty")
    normalized = raw.rstrip("\r\n")
    if len(normalized.encode("utf-8")) > MAX_TEMPLATE_COMMENT_BYTES:
        raise TemplateValidationError(
            "COMMENT_TOO_LARGE",
            f"Comment content exceeds the {MAX_TEMPLATE_COMMENT_BYTES}-byte limit",
        )
    return normalized


def normalize_topic_tag_ids(raw_ids: Sequence[int]) -> list[int]:
    deduped: list[int] = []
    seen: set[int] = set()
    for raw_id in raw_ids:
        if not isinstance(raw_id, int) or raw_id <= 0:
            raise TemplateValidationError("INVALID_TOPIC_TAGS", "Topic tag IDs must be positive integers")
        if raw_id not in seen:
            seen.add(raw_id)
            deduped.append(raw_id)
    if len(deduped) < MIN_TOPIC_TAGS or len(deduped) > MAX_TOPIC_TAGS:
        raise TemplateValidationError(
            "INVALID_TOPIC_TAGS",
            f"Templates must specify between {MIN_TOPIC_TAGS} and {MAX_TOPIC_TAGS} topic tags",
        )
    return deduped


def normalize_free_tags(raw_tags: Sequence[str] | None) -> tuple[list[str], str]:
    if not raw_tags:
        return [], ""
    normalized: list[str] = []
    seen_lower: set[str] = set()
    for raw_tag in raw_tags:
        collapsed = _WHITESPACE_RUN_RE.sub(" ", raw_tag.strip())
        if not collapsed:
            continue
        if _CONTROL_CHAR_RE.search(collapsed):
            raise TemplateValidationError("INVALID_FREE_TAGS", "Free tags contain invalid characters")
        if len(collapsed) > MAX_FREE_TAG_LENGTH:
            raise TemplateValidationError(
                "INVALID_FREE_TAGS",
                f"Each free tag must be at most {MAX_FREE_TAG_LENGTH} characters",
            )
        lowered = collapsed.lower()
        if lowered not in seen_lower:
            seen_lower.add(lowered)
            normalized.append(collapsed)
    if len(normalized) > MAX_FREE_TAGS:
        raise TemplateValidationError(
            "INVALID_FREE_TAGS",
            f"At most {MAX_FREE_TAGS} free tags are allowed",
        )
    free_tags_text = " ".join(normalized)
    if len(free_tags_text) > MAX_FREE_TAGS_TEXT_LENGTH:
        raise TemplateValidationError(
            "INVALID_FREE_TAGS",
            f"Combined free tags must be at most {MAX_FREE_TAGS_TEXT_LENGTH} characters",
        )
    return normalized, free_tags_text


def normalize_optional_change_note(raw: str | None) -> str | None:
    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    if _CONTROL_CHAR_RE.search(trimmed):
        raise TemplateValidationError("INVALID_CHANGE_NOTE", "Change note contains invalid characters")
    if len(trimmed) > MAX_CHANGE_NOTE_LENGTH:
        raise TemplateValidationError(
            "INVALID_CHANGE_NOTE",
            f"Change note must be at most {MAX_CHANGE_NOTE_LENGTH} characters",
        )
    return trimmed


def normalize_required_reason(raw: str | None) -> str:
    trimmed = (raw or "").strip()
    if not trimmed:
        raise TemplateValidationError("REASON_REQUIRED", "A non-empty moderation reason is required")
    if len(trimmed) > MAX_REASON_LENGTH:
        raise TemplateValidationError(
            "INVALID_REASON",
            f"Moderation reason must be at most {MAX_REASON_LENGTH} characters",
        )
    return trimmed


def normalize_optional_reason(raw: str | None) -> str | None:
    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_REASON_LENGTH:
        raise TemplateValidationError(
            "INVALID_REASON",
            f"Moderation reason must be at most {MAX_REASON_LENGTH} characters",
        )
    return trimmed


def is_admin_role(role: Role) -> bool:
    return role in (Role.ORG_ADMIN, Role.SUPER_ADMIN)


def is_teacher_or_above(role: Role) -> bool:
    return role in (Role.TEACHER, Role.ORG_ADMIN, Role.SUPER_ADMIN)


def should_auto_verify(actor_role: Role, visibility: str) -> bool:
    return visibility == "org_shared" and is_teacher_or_above(actor_role)


def can_view_template(
    *,
    actor_user_id: int,
    actor_role: Role,
    effective_org_id: int | None,
    template_org_id: int,
    author_id: int,
    visibility: str,
    deleted_at: dt.datetime | None,
) -> bool:
    if effective_org_id is None or template_org_id != effective_org_id:
        return False
    if deleted_at is not None:
        return is_admin_role(actor_role)
    if visibility == "org_shared":
        return True
    if visibility == "private":
        return author_id == actor_user_id or is_admin_role(actor_role)
    return False


def can_edit_template(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_admin_role(actor_role)


def can_delete_template(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_admin_role(actor_role)


def can_delete_comment(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_teacher_or_above(actor_role)
