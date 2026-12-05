from __future__ import annotations

import re

from app.models.community import DISCUSSION_CATEGORIES, DISCUSSION_SCOPE_TYPES
from app.modules.auth.types import Role

ALLOWED_DISCUSSION_SCOPE_TYPES: frozenset[str] = frozenset(DISCUSSION_SCOPE_TYPES)
ALLOWED_DISCUSSION_SCOPE_FILTERS: frozenset[str] = frozenset({"all", *DISCUSSION_SCOPE_TYPES})
ALLOWED_DISCUSSION_CATEGORIES: frozenset[str] = frozenset(DISCUSSION_CATEGORIES)
ALLOWED_DISCUSSION_SORTS: frozenset[str] = frozenset({"activity", "newest", "upvotes"})

MAX_THREAD_TITLE_LENGTH = 200
MAX_THREAD_CONTENT_BYTES = 64 * 1024
MAX_REPLY_CONTENT_BYTES = 16 * 1024
MAX_REASON_LENGTH = 500
DELETED_REPLY_TOMBSTONE = "[Deleted]"

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


class DiscussionValidationError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def normalize_thread_title(raw: str) -> str:
    trimmed = raw.strip()
    if not trimmed:
        raise DiscussionValidationError("INVALID_TITLE", "Discussion title must not be empty")
    if len(trimmed) > MAX_THREAD_TITLE_LENGTH:
        raise DiscussionValidationError(
            "INVALID_TITLE",
            f"Discussion title must be at most {MAX_THREAD_TITLE_LENGTH} characters",
        )
    if _CONTROL_CHAR_RE.search(trimmed):
        raise DiscussionValidationError(
            "INVALID_TITLE",
            "Discussion title contains invalid characters",
        )
    return trimmed


def normalize_thread_content(raw: str) -> str:
    if not raw or not raw.strip():
        raise DiscussionValidationError("INVALID_CONTENT", "Discussion content must not be empty")
    normalized = raw.rstrip("\r\n")
    if len(normalized.encode("utf-8")) > MAX_THREAD_CONTENT_BYTES:
        raise DiscussionValidationError(
            "CONTENT_TOO_LARGE",
            f"Discussion content exceeds the {MAX_THREAD_CONTENT_BYTES}-byte limit",
        )
    return normalized


def normalize_reply_content(raw: str) -> str:
    if not raw or not raw.strip():
        raise DiscussionValidationError("INVALID_REPLY", "Reply content must not be empty")
    normalized = raw.rstrip("\r\n")
    if len(normalized.encode("utf-8")) > MAX_REPLY_CONTENT_BYTES:
        raise DiscussionValidationError(
            "REPLY_TOO_LARGE",
            f"Reply content exceeds the {MAX_REPLY_CONTENT_BYTES}-byte limit",
        )
    return normalized


def validate_scope_type(raw: str) -> str:
    scope = raw.strip().lower()
    if scope not in ALLOWED_DISCUSSION_SCOPE_TYPES:
        raise DiscussionValidationError(
            "INVALID_SCOPE",
            f"Unsupported scope_type {raw!r}; expected 'problem' or 'org_forum'",
        )
    return scope


def validate_scope_filter(raw: str) -> str:
    scope = raw.strip().lower()
    if scope not in ALLOWED_DISCUSSION_SCOPE_FILTERS:
        raise DiscussionValidationError(
            "INVALID_SCOPE",
            "scope_type must be 'all', 'problem', or 'org_forum'",
        )
    return scope


def validate_category(raw: str) -> str:
    category = raw.strip().lower()
    if category not in ALLOWED_DISCUSSION_CATEGORIES:
        raise DiscussionValidationError(
            "INVALID_CATEGORY",
            f"Unsupported category {raw!r}; expected one of {sorted(ALLOWED_DISCUSSION_CATEGORIES)}",
        )
    return category


def validate_sort(raw: str) -> str:
    sort_key = raw.strip().lower()
    if sort_key not in ALLOWED_DISCUSSION_SORTS:
        raise DiscussionValidationError(
            "INVALID_SORT",
            "sort must be 'activity', 'newest', or 'upvotes'",
        )
    return sort_key


def validate_scope_target_consistency(
    *,
    scope_type: str,
    problem_id: int | None,
    problem_code: str | None,
    class_id: int | None,
) -> None:
    has_problem = problem_id is not None or bool(problem_code and problem_code.strip())
    if scope_type == "problem":
        if not has_problem:
            raise DiscussionValidationError(
                "PROBLEM_REQUIRED",
                "Problem discussions must specify problem_id or problem_code",
            )
        if class_id is not None:
            raise DiscussionValidationError(
                "INVALID_SCOPE",
                "Problem discussions cannot be scoped to a class",
            )
    elif scope_type == "org_forum":
        if has_problem:
            raise DiscussionValidationError(
                "INVALID_SCOPE",
                "Org forum threads cannot reference a problem",
            )


def normalize_optional_reason(raw: str | None) -> str | None:
    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_REASON_LENGTH:
        raise DiscussionValidationError(
            "INVALID_REASON",
            f"Moderation reason must be at most {MAX_REASON_LENGTH} characters",
        )
    return trimmed


def is_admin_role(role: Role) -> bool:
    return role in (Role.ORG_ADMIN, Role.SUPER_ADMIN)


def is_teacher_or_above(role: Role) -> bool:
    return role in (Role.TEACHER, Role.ORG_ADMIN, Role.SUPER_ADMIN)


def can_use_category(actor_role: Role, category: str) -> bool:
    if category == "announcement":
        return is_teacher_or_above(actor_role)
    return True


def can_edit_thread(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_admin_role(actor_role)


def can_delete_thread(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_teacher_or_above(actor_role)


def can_edit_reply(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_admin_role(actor_role)


def can_delete_reply(*, actor_user_id: int, actor_role: Role, author_id: int) -> bool:
    return author_id == actor_user_id or is_teacher_or_above(actor_role)


def can_accept_reply(*, actor_user_id: int, actor_role: Role, thread_author_id: int) -> bool:
    return thread_author_id == actor_user_id or is_teacher_or_above(actor_role)
