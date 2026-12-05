from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SubsystemStatus = Literal["ok", "warn", "critical", "error"]
AlertSeverity = Literal["critical", "warn"]
AlertStatus = Literal["firing", "ok"]
BackupStatus = Literal["ok", "stale", "missing", "invalid"]
WebhookFormat = Literal["json", "slack", "feishu", "dingtalk", "wecom"]


class MysqlHealthSchema(BaseModel):
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    threads_connected: int | None = None
    max_connections: int | None = None
    connection_usage_pct: float | None = None
    error: str | None = None


class RedisCacheHealthSchema(BaseModel):
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    used_memory_bytes: int | None = None
    maxmemory_bytes: int | None = None
    memory_usage_pct: float | None = None
    evicted_keys: int | None = None
    evicted_keys_delta: int = 0
    error: str | None = None


class RedisStreamStatsSchema(BaseModel):
    stream: str
    length: int = 0
    pending: int = 0
    lag: int = 0
    backlog: int = 0
    oldest_pending_age_seconds: float = 0.0


class RedisMqHealthSchema(BaseModel):
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    used_memory_bytes: int | None = None
    maxmemory_bytes: int | None = None
    memory_usage_pct: float | None = None
    dlq_length: int = 0
    dlq_delta: int = 0
    streams: dict[str, RedisStreamStatsSchema]
    error: str | None = None


class JudgeLanguageSchema(BaseModel):
    id: str
    name: str
    compiler: str | None = None
    runtime: str | None = None


class JudgeEngineHealthSchema(BaseModel):
    up: bool
    ready: bool
    sandbox_ok: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    languages: list[JudgeLanguageSchema]
    submissions_5m_total: int = 0
    submissions_5m_se: int = 0
    se_rate_5m_pct: float = 0.0
    dependencies: dict[str, Any]
    error: str | None = None


class ApiWorkerHealthSchema(BaseModel):
    up: bool
    ready: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    heartbeat_age_seconds: float | None = None
    heartbeat_max_age_seconds: float = 20.0
    last_heartbeat_at: str | None = None
    dependencies: dict[str, Any]
    error: str | None = None


class DiskUsageHealthSchema(BaseModel):
    path: str
    status: SubsystemStatus
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    usage_pct: float = 0.0
    error: str | None = None


class SubsystemsHealthSchema(BaseModel):
    mysql: MysqlHealthSchema
    redis_cache: RedisCacheHealthSchema
    redis_mq: RedisMqHealthSchema
    judge_engine: JudgeEngineHealthSchema
    api_worker: ApiWorkerHealthSchema
    disk: DiskUsageHealthSchema


class BackupFreshnessSchema(BaseModel):
    exists: bool
    alert_enabled: bool
    max_age_hours: float
    status: BackupStatus
    last_success_at: str | None = None
    age_hours: float | None = None
    snapshot_id: str | None = None
    error: str | None = None


class AlertItemSchema(BaseModel):
    rule: str
    title: str
    severity: AlertSeverity
    status: AlertStatus
    summary: str
    value: str
    threshold: str
    last_evaluated_at: str
    last_fired_at: str | None = None
    cooldown_active: bool = False
    cooldown_until: str | None = None


class AlertsOverviewSchema(BaseModel):
    source: Literal["worker_snapshot", "live_fallback"]
    last_evaluated_at: str
    interval_seconds: float
    cooldown_seconds: int
    firing_critical: int
    firing_warn: int
    total_rules: int
    items: list[AlertItemSchema]


class WebhookConfigStatusSchema(BaseModel):
    configured: bool
    format: WebhookFormat


class LiveClassroomHealthSchema(BaseModel):
    active_sessions: int = 0
    active_ws_connections: int = 0
    ws_close_4408_total: int = 0
    ws_close_4408_5m_delta: int = 0


class SystemHealthResponse(BaseModel):
    status: SubsystemStatus
    generated_at: str
    subsystems: SubsystemsHealthSchema
    backup: BackupFreshnessSchema
    alerts: AlertsOverviewSchema
    webhook: WebhookConfigStatusSchema
    live_classroom: LiveClassroomHealthSchema = Field(default_factory=LiveClassroomHealthSchema)


class TestWebhookResponse(BaseModel):
    delivered: bool
    format: WebhookFormat
    status_code: int | None = None
    attempts: int
    sent_at: str
    error: str | None = None
