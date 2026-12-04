from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from app.core.logging import Redactor
from app.modules.ops.domain import AlertEventType, WebhookFormat

logger = logging.getLogger(__name__)

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BLOCKED_HOSTS = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "fd00:ec2::254",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class WebhookValidationError(ValueError):
    pass


@dataclass(frozen=True)
class WebhookNotification:
    event_type: AlertEventType
    severity: Literal["critical", "warn", "info"]
    rule: str
    title: str
    summary: str
    timestamp: str
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WebhookDeliveryResult:
    ok: bool
    format: WebhookFormat
    status_code: int | None
    attempts: int
    sent_at: str
    error: str | None = None


def validate_webhook_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned:
        raise WebhookValidationError("Alert webhook URL is empty")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise WebhookValidationError("Alert webhook URL must not contain whitespace or control characters")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise WebhookValidationError(
            f"Unsupported webhook URL scheme {parsed.scheme!r}; only http and https are allowed"
        )
    if parsed.username is not None or parsed.password is not None:
        raise WebhookValidationError("Alert webhook URL must not contain embedded user credentials")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise WebhookValidationError("Alert webhook URL must include a valid hostname")

    try:
        port = parsed.port
    except ValueError as exc:
        raise WebhookValidationError("Alert webhook URL has an invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise WebhookValidationError("Alert webhook URL port is out of range")

    if hostname in _BLOCKED_HOSTS:
        raise WebhookValidationError("Alert webhook URL host is blocked")

    try:
        ip_obj = ipaddress.ip_address(hostname)
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise WebhookValidationError("Alert webhook URL IP address is blocked")
    except ValueError:
        pass

    return cleaned


def _format_json(notification: WebhookNotification) -> dict[str, Any]:
    return {
        "source": "algorithm-platform",
        "event_type": notification.event_type,
        "severity": notification.severity,
        "rule": notification.rule,
        "title": notification.title,
        "summary": notification.summary,
        "timestamp": notification.timestamp,
        "details": dict(notification.details),
    }


def _severity_tag(notification: WebhookNotification) -> str:
    if notification.event_type == "resolved":
        return "RESOLVED"
    if notification.event_type == "test":
        return "TEST"
    return notification.severity.upper()


def _format_slack(notification: WebhookNotification) -> dict[str, Any]:
    tag = _severity_tag(notification)
    headline = f"[{tag}] {notification.title}"
    return {
        "text": f"{headline}: {notification.summary}",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": headline[:150]},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Rule:* `{notification.rule}`\n"
                        f"*Event:* `{notification.event_type}`\n"
                        f"*Summary:* {notification.summary}\n"
                        f"*Time:* {notification.timestamp}"
                    ),
                },
            },
        ],
    }


def _format_feishu(notification: WebhookNotification) -> dict[str, Any]:
    tag = _severity_tag(notification)
    return {
        "msg_type": "text",
        "content": {
            "text": (
                f"[Algorithm Platform][{tag}] {notification.title}\n"
                f"Rule: {notification.rule}\n"
                f"Event: {notification.event_type}\n"
                f"Summary: {notification.summary}\n"
                f"Time: {notification.timestamp}"
            )
        },
    }


def _format_dingtalk(notification: WebhookNotification) -> dict[str, Any]:
    tag = _severity_tag(notification)
    title = f"[{tag}] {notification.title}"
    return {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": (
                f"### [Algorithm Platform] {title}\n"
                f"- **Rule**: `{notification.rule}`\n"
                f"- **Event**: `{notification.event_type}`\n"
                f"- **Summary**: {notification.summary}\n"
                f"- **Time**: {notification.timestamp}"
            ),
        },
    }


def _format_wecom(notification: WebhookNotification) -> dict[str, Any]:
    tag = _severity_tag(notification)
    return {
        "msgtype": "markdown",
        "markdown": {
            "content": (
                f"**[Algorithm Platform] [{tag}] {notification.title}**\n"
                f"> Rule: `{notification.rule}`\n"
                f"> Event: `{notification.event_type}`\n"
                f"> Summary: {notification.summary}\n"
                f"> Time: {notification.timestamp}"
            )
        },
    }


WEBHOOK_FORMATTERS: dict[WebhookFormat, Callable[[WebhookNotification], dict[str, Any]]] = {
    "json": _format_json,
    "slack": _format_slack,
    "feishu": _format_feishu,
    "dingtalk": _format_dingtalk,
    "wecom": _format_wecom,
}


def format_webhook_payload(
    notification: WebhookNotification,
    webhook_format: WebhookFormat,
) -> dict[str, Any]:
    formatter = WEBHOOK_FORMATTERS.get(webhook_format)
    if formatter is None:
        raise ValueError(f"Unsupported alert webhook format: {webhook_format!r}")
    return formatter(notification)


def send_webhook_notification(
    *,
    url: str,
    webhook_format: WebhookFormat,
    notification: WebhookNotification,
    timeout_seconds: float = 5.0,
    max_retries: int = 2,
    backoff_seconds: float = 0.25,
    redactor: Redactor | None = None,
    transport: httpx.BaseTransport | None = None,
) -> WebhookDeliveryResult:
    validated_url = validate_webhook_url(url)
    payload = format_webhook_payload(notification, webhook_format)
    effective_redactor = redactor or Redactor([validated_url])
    sent_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    max_attempts = max(1, 1 + max(0, max_retries))
    last_status: int | None = None
    last_error: str | None = None

    with httpx.Client(
        timeout=timeout_seconds,
        follow_redirects=False,
        transport=transport,
    ) as client:
        for attempt in range(1, max_attempts + 1):
            try:
                response = client.post(
                    validated_url,
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "algorithm-platform-ops/1.0",
                    },
                )
                last_status = response.status_code
                if 200 <= response.status_code < 300:
                    logger.info(
                        "alert webhook delivered",
                        extra={
                            "rule": notification.rule,
                            "event_type": notification.event_type,
                            "format": webhook_format,
                            "status_code": response.status_code,
                            "attempts": attempt,
                        },
                    )
                    return WebhookDeliveryResult(
                        ok=True,
                        format=webhook_format,
                        status_code=response.status_code,
                        attempts=attempt,
                        sent_at=sent_at,
                    )

                last_error = f"Webhook returned HTTP {response.status_code}"
                if response.status_code not in _RETRYABLE_STATUS_CODES or attempt >= max_attempts:
                    break
            except httpx.HTTPError as exc:
                last_status = None
                last_error = effective_redactor.redact_text(
                    f"Webhook transport error ({type(exc).__name__})"
                )
                if attempt >= max_attempts:
                    break

            if backoff_seconds > 0:
                time.sleep(backoff_seconds * attempt)

    logger.warning(
        "alert webhook delivery failed",
        extra={
            "rule": notification.rule,
            "event_type": notification.event_type,
            "format": webhook_format,
            "status_code": last_status,
            "attempts": attempt,
            "error": last_error,
        },
    )
    return WebhookDeliveryResult(
        ok=False,
        format=webhook_format,
        status_code=last_status,
        attempts=attempt,
        sent_at=sent_at,
        error=effective_redactor.redact_text(last_error or "Webhook delivery failed"),
    )
