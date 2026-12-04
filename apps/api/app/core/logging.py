from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, TextIO

try:
    from sqlalchemy.exc import StatementError as _SQLAlchemyStatementError
except ImportError:  # pragma: no cover
    _SQLAlchemyStatementError = ()  # type: ignore[assignment]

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
    "webhook",
)

_INLINE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(://[^:/@\s]+:)([^@\s]+)(@)"), rf"\1{REDACTED}\3"),
    (re.compile(r"(?i)(Bearer\s+)([^\s,;\"']+)"), rf"\1{REDACTED}"),
    (re.compile(r"\balg_imp_[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"(?i)((?:Set-)?Cookie\s*[:=]\s*)([^\r\n]+)"), rf"\1{REDACTED}"),
    (
        re.compile(
            r"(?ms)^(\[parameters:\s*).*?\](?=\r?\n(?:\(Background on this error at:|Traceback |During handling |The above exception )|\r?$)"
        ),
        rf"\1{REDACTED}]",
    ),
    (
        re.compile(r"(\[parameters:\s*)[^\r\n]*\]"),
        rf"\1{REDACTED}]",
    ),
    (
        re.compile(r"(?m)^(\[parameters:\s*)(?!\[REDACTED\]\])[^\r\n]+$"),
        rf"\1{REDACTED}]",
    ),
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


@contextmanager
def _hide_sqlalchemy_parameters(*roots: Any) -> Iterator[None]:
    patched: list[tuple[Any, bool]] = []
    visited: set[int] = set()
    stack: list[Any] = list(roots)

    while stack:
        obj = stack.pop()
        if obj is None:
            continue
        obj_id = id(obj)
        if obj_id in visited:
            continue
        visited.add(obj_id)

        if isinstance(obj, BaseException):
            if isinstance(obj, _SQLAlchemyStatementError) or (
                hasattr(obj, "hide_parameters") and hasattr(obj, "params")
            ):
                orig_flag = bool(getattr(obj, "hide_parameters", False))
                if not orig_flag:
                    try:
                        obj.hide_parameters = True
                        patched.append((obj, orig_flag))
                    except Exception:
                        pass
            for attr in ("__cause__", "__context__", "orig"):
                nested = getattr(obj, attr, None)
                if nested is not None:
                    stack.append(nested)
            sub_excs = getattr(obj, "exceptions", None)
            if isinstance(sub_excs, (tuple, list)):
                stack.extend(sub_excs)
            for arg in getattr(obj, "args", ()):
                if isinstance(arg, BaseException):
                    stack.append(arg)
        elif isinstance(obj, Mapping):
            stack.extend(obj.values())
        elif isinstance(obj, (list, tuple, set)):
            stack.extend(obj)

    try:
        yield
    finally:
        for exc_obj, orig_flag in patched:
            try:
                exc_obj.hide_parameters = orig_flag
            except Exception:
                pass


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
        with _hide_sqlalchemy_parameters(value):
            rendered = str(value)
        return self.redact_text(rendered)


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
        exc_root = record.exc_info[1] if record.exc_info else None
        extra_values = [
            value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_LOG_RECORD_ATTRS and not key.startswith("_")
        ]
        with _hide_sqlalchemy_parameters(exc_root, record.msg, record.args, extra_values):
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
                payload["exception"] = self._redactor.redact_text(
                    self.formatException(record.exc_info)
                )
            elif record.exc_text:
                payload["exception"] = self._redactor.redact_text(record.exc_text)
            if record.stack_info:
                payload["stack"] = self._redactor.redact_text(
                    self.formatStack(record.stack_info)
                )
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

    for noisy_logger in ("httpx", "httpcore"):
        sub = logging.getLogger(noisy_logger)
        sub.handlers.clear()
        sub.propagate = True
        sub.setLevel(max(py_level, logging.WARNING))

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
            "httpx": {"handlers": ["stdout"], "level": "WARNING", "propagate": False},
            "httpcore": {"handlers": ["stdout"], "level": "WARNING", "propagate": False},
        },
    }
