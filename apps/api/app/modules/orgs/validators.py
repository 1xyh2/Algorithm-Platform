from __future__ import annotations

import re
import secrets
from zoneinfo import available_timezones

from app.modules.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    validate_password_policy,
)

DEFAULT_ORG_TIMEZONE = "Asia/Shanghai"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_PW_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_PW_LOWER = "abcdefghijkmnopqrstuvwxyz"
_PW_DIGITS = "23456789"
_PW_SYMBOLS = "!#$%&*?"
_PW_LETTERS = _PW_UPPER + _PW_LOWER
_PW_ALL = _PW_UPPER + _PW_LOWER + _PW_DIGITS + _PW_SYMBOLS
_ALLOWED_PREFERRED_LANGUAGES = frozenset({"cpp17", "cpp20", "python3", "java21", "go"})


def validate_timezone(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("Timezone must not be blank")
    known = available_timezones()
    if not known:
        raise RuntimeError("IANA timezone database is unavailable")
    if value not in known:
        raise ValueError(f"Unknown IANA timezone: {value}")
    return value


def validate_org_name(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("Organization name must not be blank")
    if len(value) > 128:
        raise ValueError("Organization name must be at most 128 characters")
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError("Organization name must not contain control characters")
    return value


def validate_org_slug(raw: str) -> str:
    value = raw.strip().lower()
    if not value:
        raise ValueError("Organization slug must not be blank")
    if not _SLUG_RE.match(value):
        raise ValueError(
            "Organization slug must be 2-64 lowercase letters, digits, or hyphens, starting and ending with a letter or digit"
        )
    return value


def validate_username(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("Username must not be blank")
    if not _USERNAME_RE.match(value):
        raise ValueError(
            "Username must be 2-64 characters starting with a letter or digit and containing only letters, digits, '.', '_', or '-'"
        )
    return value


def validate_display_name(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("Display name must not be blank")
    if len(value) > 128:
        raise ValueError("Display name must be at most 128 characters")
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError("Display name must not contain control characters")
    return value


def validate_class_name(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("Class name must not be blank")
    if len(value) > 128:
        raise ValueError("Class name must be at most 128 characters")
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError("Class name must not contain control characters")
    return value


def validate_preferred_language(raw: str) -> str:
    value = raw.strip().lower()
    if value not in _ALLOWED_PREFERRED_LANGUAGES:
        raise ValueError(
            f"Preferred language must be one of: {', '.join(sorted(_ALLOWED_PREFERRED_LANGUAGES))}"
        )
    return value


def generate_temporary_password(length: int = 14) -> str:
    if length < MIN_PASSWORD_LENGTH or length > MAX_PASSWORD_LENGTH:
        raise ValueError(
            f"Temporary password length must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH}"
        )
    first_char = secrets.choice(_PW_LETTERS)
    rest = [
        secrets.choice(_PW_UPPER),
        secrets.choice(_PW_LOWER),
        secrets.choice(_PW_DIGITS),
        secrets.choice(_PW_SYMBOLS),
    ]
    while len(rest) < length - 1:
        rest.append(secrets.choice(_PW_ALL))
    secrets.SystemRandom().shuffle(rest)
    password = first_char + "".join(rest)
    validate_password_policy(password)
    return password
