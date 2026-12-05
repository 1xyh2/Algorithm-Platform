from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Request, Response

from app.core.config import Settings
from app.core.logging import Redactor
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import require_super_admin
from app.modules.auth.types import AuthContext
from app.modules.ops.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    record_alert_webhook_metric,
    render_prometheus_metrics,
)
from app.modules.ops.schemas import SystemHealthResponse, TestWebhookResponse
from app.modules.ops.service import build_system_health_report
from app.modules.ops.webhook import (
    WebhookNotification,
    WebhookValidationError,
    send_webhook_notification,
    validate_webhook_url,
)

router = APIRouter(tags=["system-ops"])


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    redis_clients = getattr(request.app.state, "redis_clients", None)
    redis_cache = redis_clients.cache if redis_clients is not None else None
    hub = getattr(request.app.state, "live_session_hub", None)
    local_ws_conns = int(getattr(hub, "active_connection_count", 0)) if hub is not None else 0
    body = render_prometheus_metrics(
        service_name=settings.service_name,
        db_engine=getattr(request.app.state, "db_engine", None),
        redis_cache=redis_cache,
        http_collector=getattr(request.app.state, "metrics_collector", None),
        local_ws_connections=local_ws_conns,
    )
    return Response(content=body, media_type=PROMETHEUS_CONTENT_TYPE)


@router.get("/api/v1/admin/system/health", response_model=SystemHealthResponse)
def get_admin_system_health(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin),
) -> SystemHealthResponse:
    settings: Settings = request.app.state.settings
    db_engine = request.app.state.db_engine
    redis_clients = request.app.state.redis_clients
    redactor: Redactor = getattr(request.app.state, "redactor", Redactor(settings.secret_values()))
    hub = getattr(request.app.state, "live_session_hub", None)
    local_ws_conns = int(getattr(hub, "active_connection_count", 0)) if hub is not None else 0
    report = build_system_health_report(
        settings=settings,
        db_engine=db_engine,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        redactor=redactor,
        local_ws_connections=local_ws_conns,
    )
    return SystemHealthResponse.model_validate(report)


@router.post("/api/v1/admin/system/alerts/test-webhook", response_model=TestWebhookResponse)
def trigger_admin_test_webhook(
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
) -> TestWebhookResponse:
    settings: Settings = request.app.state.settings
    raw_url = settings.effective_alert_webhook_url()
    if not raw_url:
        raise ApiError(
            400,
            "ALERT_WEBHOOK_NOT_CONFIGURED",
            "ALERT_WEBHOOK_URL is not configured on the API server.",
        )

    redactor: Redactor = getattr(request.app.state, "redactor", Redactor(settings.secret_values()))
    try:
        validated_url = validate_webhook_url(raw_url)
    except WebhookValidationError as exc:
        raise ApiError(
            422,
            "INVALID_WEBHOOK_URL",
            redactor.redact_text(str(exc)),
        ) from exc

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    notification = WebhookNotification(
        event_type="test",
        severity="info",
        rule="test_webhook",
        title="Algorithm Platform Test Alert",
        summary=f"Manual test alert triggered by {ctx.actor_user.username}",
        timestamp=now_iso,
        details={"triggered_by": ctx.actor_user.username},
    )
    delivery = send_webhook_notification(
        url=validated_url,
        webhook_format=settings.alert_webhook_format,
        notification=notification,
        timeout_seconds=settings.alert_webhook_timeout_seconds,
        max_retries=settings.alert_webhook_max_retries,
        redactor=redactor,
    )

    redis_clients = getattr(request.app.state, "redis_clients", None)
    redis_cache = redis_clients.cache if redis_clients is not None else None
    record_alert_webhook_metric(
        redis_cache,
        settings.alert_webhook_format,
        "ok" if delivery.ok else "error",
    )

    audit_recorder: AuditRecorder = request.app.state.audit_recorder
    audit_recorder.record(
        AuditEvent(
            event_type="system.alert_test_webhook",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=None,
            resource_type="system_alert",
            resource_id="test_webhook",
            metadata={
                "format": delivery.format,
                "delivered": delivery.ok,
                "status_code": delivery.status_code,
                "attempts": delivery.attempts,
                "error": delivery.error,
            },
        )
    )

    return TestWebhookResponse(
        delivered=delivery.ok,
        format=delivery.format,
        status_code=delivery.status_code,
        attempts=delivery.attempts,
        sent_at=delivery.sent_at,
        error=delivery.error,
    )
