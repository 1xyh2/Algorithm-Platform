from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "authorization",
    "api_key",
    "apikey",
    "source_code",
    "private_key",
    "credential",
)

_INLINE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(://[^:/@\s]+:)([^@\s]+)(@)"), rf"\1{REDACTED}\3"),
    (re.compile(r"(?i)(Bearer\s+)([^\s,;\"']+)"), rf"\1{REDACTED}"),
    (re.compile(r"(?i)((?:Set-)?Cookie\s*[:=]\s*)([^\r\n]+)"), rf"\1{REDACTED}"),
    (
        re.compile(
            r"(?i)(\b(?:password|passwd|secret|token|api_key|apikey|session_id|source_code)\s*[:=]\s*)(['\"]?)([^'\"\s,;}{]+)\2"
        ),
        rf"\1\2{REDACTED}\2",
    ),
)

_STANDARD_LOG_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


class Redactor:
    def __init__(self, secrets: Sequence[str] = ()) -> None:
        self._secrets = tuple(sorted({s for s in secrets if s}, key=len, reverse=True))

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        out = text
        for secret in self._secrets:
            if secret in out:
                out = out.replace(secret, REDACTED)
        for pattern, replacement in _INLINE_PATTERNS:
            out = pattern.sub(replacement, out)
        return out

    def redact_value(self, value: Any, *, key: str | None = None) -> Any:
        if key is not None and is_sensitive_key(key):
            return REDACTED
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, bytes):
            return self.redact_text(value.decode("utf-8", errors="replace"))
        if isinstance(value, Mapping):
            return {
                str(k): self.redact_value(v, key=str(k))
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple, set)):
            return [self.redact_value(item) for item in value]
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return self.redact_text(str(value))


def normalize_level(level: str) -> str:
    lowered = level.strip().lower()
    if lowered in ("warn", "warning"):
        return "warn"
    if lowered in ("error", "critical", "fatal"):
        return "error"
    if lowered == "debug":
        return "debug"
    return "info"


def parse_python_level(level: str) -> int:
    normalized = normalize_level(level)
    mapping = {
        "debug": logging.DEBUG,
        "info": logging.INFO,
        "warn": logging.WARNING,
        "error": logging.ERROR,
    }
    return mapping[normalized]


class JsonLogFormatter(logging.Formatter):
    def __init__(self, service_name: str, redactor: Redactor) -> None:
        super().__init__()
        self._service_name = service_name
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        ts = dt.datetime.fromtimestamp(record.created, tz=dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        payload: dict[str, Any] = {
            "ts": ts,
            "level": normalize_level(record.levelname),
            "service": self._service_name,
            "logger": record.name,
            "msg": self._redactor.redact_text(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_LOG_RECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = self._redactor.redact_value(value, key=key)
        if record.exc_info:
            payload["exception"] = self._redactor.redact_text(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = self._redactor.redact_text(self.formatStack(record.stack_info))
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def build_json_formatter(
    service_name: str = "api",
    secrets: Sequence[str] = (),
) -> JsonLogFormatter:
    return JsonLogFormatter(service_name=service_name, redactor=Redactor(secrets))


def configure_logging(
    service_name: str,
    level: str = "info",
    secrets: Sequence[str] = (),
    stream: TextIO | None = None,
) -> Redactor:
    redactor = Redactor(secrets)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonLogFormatter(service_name=service_name, redactor=redactor))
    py_level = parse_python_level(level)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(py_level)

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "alembic"):
        sub = logging.getLogger(logger_name)
        sub.handlers.clear()
        sub.propagate = True
        sub.setLevel(py_level)

    return redactor


def build_uvicorn_log_config(
    service_name: str,
    level: str,
    secrets: Sequence[str] = (),
) -> dict[str, Any]:
    py_level_name = logging.getLevelName(parse_python_level(level))
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "json": {
                "()": "app.core.logging.build_json_formatter",
                "service_name": service_name,
                "secrets": list(secrets),
            }
        },
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "formatter": "json",
                "stream": "ext://sys.stdout",
            }
        },
        "root": {
            "handlers": ["stdout"],
            "level": py_level_name,
        },
        "loggers": {
            "uvicorn": {"handlers": ["stdout"], "level": py_level_name, "propagate": False},
            "uvicorn.error": {"handlers": ["stdout"], "level": py_level_name, "propagate": False},
            "uvicorn.access": {"handlers": ["stdout"], "level": py_level_name, "propagate": False},
        },
    }
