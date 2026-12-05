from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

AlertSeverity = Literal["critical", "warn"]
AlertStatus = Literal["firing", "ok"]
AlertEventType = Literal["firing", "resolved", "test"]
WebhookFormat = Literal["json", "slack", "feishu", "dingtalk", "wecom"]
SubsystemStatus = Literal["ok", "warn", "critical", "error"]
BackupStatus = Literal["ok", "stale", "missing", "invalid"]

OPS_WORKER_HEARTBEAT_KEY = "ops:worker:heartbeat"
OPS_ALERT_SNAPSHOT_KEY = "ops:alerts:snapshot"
OPS_ALERT_PREV_EVICTED_KEY = "ops:alerts:prev:redis_cache_evicted_keys"
OPS_ALERT_PREV_DLQ_KEY = "ops:alerts:prev:judge_dlq_cursor"
OPS_ALERT_ACTIVE_PREFIX = "ops:alerts:active:"
OPS_ALERT_COOLDOWN_PREFIX = "ops:alerts:cooldown:"
OPS_ALERT_SUSTAINED_PREFIX = "ops:alerts:sustained:"
OPS_ALERT_LAST_FIRED_PREFIX = "ops:alerts:last_fired:"

OPS_METRICS_HTTP_REQUESTS_PREFIX = "ops:metrics:http_requests:"
OPS_METRICS_HTTP_DURATION_BUCKETS_PREFIX = "ops:metrics:http_duration_buckets:"
OPS_METRICS_HTTP_DURATION_SUM_PREFIX = "ops:metrics:http_duration_sum:"
OPS_METRICS_HTTP_DURATION_COUNT_PREFIX = "ops:metrics:http_duration_count:"
OPS_METRICS_JUDGE_VERDICTS_KEY = "ops:metrics:judge_verdicts"
OPS_METRICS_AI_TESTGEN_KEY = "ops:metrics:ai_testgen"
OPS_METRICS_AI_TRANSLATIONS_KEY = "ops:metrics:ai_translations"
OPS_METRICS_WS_4408_KEY = "ops:metrics:ws_close_4408"
OPS_METRICS_WS_4408_EVENTS_KEY = "ops:metrics:ws_close_4408:events"
OPS_ALERT_WS_4408_WINDOW_KEY = "ops:alerts:window:ws_close_4408"
OPS_METRICS_WS_WORKER_CONNS_PREFIX = "ops:metrics:ws_worker_conns:"
OPS_METRICS_WS_WORKERS_SET_KEY = "ops:metrics:ws_workers"
OPS_METRICS_JUDGE_INFLIGHT_KEY = "ops:metrics:judge_inflight"
OPS_METRICS_ALERT_EVAL_KEY = "ops:metrics:alert_eval"
OPS_METRICS_ALERT_WEBHOOK_KEY = "ops:metrics:alert_webhook"

STREAM_JOBS_DLQ = "judge:jobs:dlq"
JUDGE_CONSUMER_GROUP = "judge-workers"

REDIS_MQ_MEMORY_CRITICAL_PCT = 80.0
SE_RATE_CRITICAL_THRESHOLD = 0.05
DISK_WARN_PCT = 85.0
DISK_CRITICAL_PCT = 92.0
HIGH_LANE_LATENCY_WARN_SECONDS = 15.0
NORMAL_BACKLOG_WARN_COUNT = 50
MYSQL_CONNECTIONS_WARN_PCT = 80.0
WS_4408_DELTA_WARN_THRESHOLD = 5

KNOWN_VERDICTS: tuple[str, ...] = ("AC", "WA", "TLE", "MLE", "RE", "CE", "OLE", "SE", "PA")
KNOWN_TESTGEN_STATUSES: tuple[str, ...] = (
    "succeeded",
    "failed",
    "halted_spj_required",
    "cancelled",
)
KNOWN_TRANSLATION_STATUSES: tuple[str, ...] = ("succeeded", "warning_draft", "failed")


@dataclass(frozen=True)
class MysqlHealthData:
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    threads_connected: int | None = None
    max_connections: int | None = None
    connection_usage_pct: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class RedisCacheHealthData:
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    used_memory_bytes: int | None = None
    maxmemory_bytes: int | None = None
    memory_usage_pct: float | None = None
    evicted_keys: int | None = None
    evicted_keys_delta: int = 0
    error: str | None = None


@dataclass(frozen=True)
class RedisStreamStatsData:
    stream: str
    length: int = 0
    pending: int = 0
    lag: int = 0
    backlog: int = 0
    oldest_pending_age_seconds: float = 0.0


@dataclass(frozen=True)
class RedisMqHealthData:
    up: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    used_memory_bytes: int | None = None
    maxmemory_bytes: int | None = None
    memory_usage_pct: float | None = None
    streams: dict[str, RedisStreamStatsData] = field(default_factory=dict)
    dlq_length: int = 0
    dlq_delta: int = 0
    error: str | None = None


@dataclass(frozen=True)
class JudgeLanguageData:
    id: str
    name: str
    compiler: str | None = None
    runtime: str | None = None


@dataclass(frozen=True)
class JudgeEngineHealthData:
    up: bool
    ready: bool
    sandbox_ok: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    languages: tuple[JudgeLanguageData, ...] = ()
    submissions_5m_total: int = 0
    submissions_5m_se: int = 0
    se_rate_5m_pct: float = 0.0
    dependencies: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ApiWorkerHealthData:
    up: bool
    ready: bool
    status: SubsystemStatus
    latency_ms: int | None = None
    heartbeat_age_seconds: float | None = None
    heartbeat_max_age_seconds: float = 20.0
    last_heartbeat_at: str | None = None
    dependencies: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class DiskUsageHealthData:
    path: str
    status: SubsystemStatus
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    usage_pct: float = 0.0
    error: str | None = None


@dataclass(frozen=True)
class BackupFreshnessData:
    exists: bool
    alert_enabled: bool
    max_age_hours: float
    status: BackupStatus
    last_success_at: str | None = None
    age_hours: float | None = None
    snapshot_id: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class AlertEvalContext:
    mysql: MysqlHealthData
    redis_cache: RedisCacheHealthData
    redis_mq: RedisMqHealthData
    judge_engine: JudgeEngineHealthData
    disk: DiskUsageHealthData
    backup: BackupFreshnessData
    evicted_keys_delta: int
    dlq_delta: int
    normal_backlog_sustained_seconds: float
    normal_backlog_sustained_threshold_seconds: float = 120.0
    se_min_samples: int = 10
    ws_4408_count: int = 0
    ws_4408_5m_delta: int = 0
    ws_4408_delta_threshold: int = WS_4408_DELTA_WARN_THRESHOLD


@dataclass(frozen=True)
class AlertRuleOutcome:
    rule: str
    title: str
    severity: AlertSeverity
    firing: bool
    summary: str
    value: str
    threshold: str


@dataclass(frozen=True)
class AlertRuleSpec:
    rule: str
    title: str
    severity: AlertSeverity
    threshold: str
    evaluate: Callable[[AlertEvalContext], tuple[bool, str, str]]


@dataclass(frozen=True)
class AlertSnapshotItem:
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "title": self.title,
            "severity": self.severity,
            "status": self.status,
            "summary": self.summary,
            "value": self.value,
            "threshold": self.threshold,
            "last_evaluated_at": self.last_evaluated_at,
            "last_fired_at": self.last_fired_at,
            "cooldown_active": self.cooldown_active,
            "cooldown_until": self.cooldown_until,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AlertSnapshotItem | None:
        try:
            severity_raw = str(data["severity"])
            severity: AlertSeverity = "critical" if severity_raw == "critical" else "warn"
            status_raw = str(data["status"])
            status: AlertStatus = "firing" if status_raw == "firing" else "ok"
            return cls(
                rule=str(data["rule"]),
                title=str(data.get("title") or data["rule"]),
                severity=severity,
                status=status,
                summary=str(data.get("summary") or ""),
                value=str(data.get("value") or ""),
                threshold=str(data.get("threshold") or ""),
                last_evaluated_at=str(data.get("last_evaluated_at") or ""),
                last_fired_at=str(data["last_fired_at"]) if data.get("last_fired_at") else None,
                cooldown_active=bool(data.get("cooldown_active", False)),
                cooldown_until=str(data["cooldown_until"]) if data.get("cooldown_until") else None,
            )
        except (KeyError, TypeError, ValueError):
            return None


def _eval_redis_cache_evictions(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    delta = max(0, ctx.evicted_keys_delta)
    if delta > 0:
        return (
            True,
            f"redis-cache evicted {delta} key(s) since last check",
            f"delta={delta}",
        )
    return (False, "No redis-cache evictions detected", f"delta={delta}")


def _eval_redis_mq_memory_high(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    pct = ctx.redis_mq.memory_usage_pct
    if pct is None:
        return (False, "redis-mq maxmemory is unlimited or unavailable", "n/a")
    value = f"{pct:.1f}%"
    if pct >= REDIS_MQ_MEMORY_CRITICAL_PCT:
        return (
            True,
            f"redis-mq memory usage is {pct:.1f}% (>= {REDIS_MQ_MEMORY_CRITICAL_PCT:.0f}%)",
            value,
        )
    return (False, f"redis-mq memory usage is {pct:.1f}%", value)


def _eval_judge_dlq_growth(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    delta = max(0, ctx.dlq_delta)
    total = max(0, ctx.redis_mq.dlq_length)
    if delta > 0:
        return (
            True,
            f"judge:jobs:dlq grew by {delta} entry(ies) (total {total})",
            f"delta={delta} (total={total})",
        )
    return (False, f"No new judge DLQ entries (total {total})", f"delta=0 (total={total})")


def _eval_judge_sandbox_or_se_rate(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    je = ctx.judge_engine
    if not je.up or not je.ready or not je.sandbox_ok:
        reason = je.error or "judge-engine or judge-sandbox is not ready"
        return (True, f"Judge sandbox/engine unhealthy: {reason}", "unhealthy")
    total = je.submissions_5m_total
    se_count = je.submissions_5m_se
    rate = (se_count / total) if total > 0 else 0.0
    value = f"{rate * 100.0:.1f}% ({se_count}/{total})"
    if total >= ctx.se_min_samples and rate > SE_RATE_CRITICAL_THRESHOLD:
        return (
            True,
            f"5-minute submission SE rate is {rate * 100.0:.1f}% ({se_count}/{total} > 5%)",
            value,
        )
    return (
        False,
        f"Judge sandbox healthy; 5m SE rate {rate * 100.0:.1f}% ({se_count}/{total})",
        value,
    )


def _eval_data_disk_critical(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    if ctx.disk.error:
        return (False, f"Disk check unavailable: {ctx.disk.error}", "n/a")
    pct = ctx.disk.usage_pct
    value = f"{pct:.1f}%"
    if pct > DISK_CRITICAL_PCT:
        return (
            True,
            f"{ctx.disk.path} disk usage is {pct:.1f}% (> {DISK_CRITICAL_PCT:.0f}%)",
            value,
        )
    return (False, f"{ctx.disk.path} disk usage is {pct:.1f}%", value)


def _eval_backup_stale(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    b = ctx.backup
    if not b.alert_enabled:
        if not b.exists:
            return (False, "Backup alerting disabled (not yet run)", "disabled")
        age_str = f"{b.age_hours:.1f}h" if b.age_hours is not None else b.status
        return (False, f"Backup alerting disabled (last backup age {age_str})", age_str)
    if not b.exists:
        return (True, "Backup status file /backups/last_success.json is missing", "missing")
    if b.status == "invalid" or b.age_hours is None:
        return (True, f"Backup status file is invalid: {b.error or 'unparseable'}", "invalid")
    value = f"{b.age_hours:.1f}h"
    if b.age_hours > b.max_age_hours:
        return (
            True,
            f"Last successful backup is {b.age_hours:.1f}h old (> {b.max_age_hours:.0f}h)",
            value,
        )
    return (False, f"Last successful backup is {b.age_hours:.1f}h old", value)


def _eval_judge_high_lane_latency(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    high = ctx.redis_mq.streams.get("high")
    age = high.oldest_pending_age_seconds if high is not None else 0.0
    value = f"{age:.1f}s"
    if age > HIGH_LANE_LATENCY_WARN_SECONDS:
        return (
            True,
            f"judge:jobs:high oldest pending entry is {age:.1f}s old (> {HIGH_LANE_LATENCY_WARN_SECONDS:.0f}s)",
            value,
        )
    return (False, f"judge:jobs:high oldest pending entry age is {age:.1f}s", value)


def _eval_judge_normal_backlog(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    normal = ctx.redis_mq.streams.get("normal")
    backlog = normal.backlog if normal is not None else 0
    sustained = max(0.0, ctx.normal_backlog_sustained_seconds)
    threshold_secs = max(0.0, ctx.normal_backlog_sustained_threshold_seconds)
    value = f"{backlog} ({sustained:.0f}s)"
    if backlog > NORMAL_BACKLOG_WARN_COUNT and sustained >= threshold_secs:
        return (
            True,
            f"judge:jobs:normal backlog is {backlog} (> {NORMAL_BACKLOG_WARN_COUNT}) for {sustained:.0f}s",
            value,
        )
    if backlog > NORMAL_BACKLOG_WARN_COUNT:
        return (
            False,
            f"judge:jobs:normal backlog is {backlog} (sustained {sustained:.0f}s < {threshold_secs:.0f}s)",
            value,
        )
    return (False, f"judge:jobs:normal backlog is {backlog}", str(backlog))


def _eval_mysql_connections_high(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    pct = ctx.mysql.connection_usage_pct
    if pct is None:
        return (False, "MySQL connection metrics unavailable", "n/a")
    value = f"{pct:.1f}% ({ctx.mysql.threads_connected}/{ctx.mysql.max_connections})"
    if pct > MYSQL_CONNECTIONS_WARN_PCT:
        return (
            True,
            f"MySQL connections at {pct:.1f}% ({ctx.mysql.threads_connected}/{ctx.mysql.max_connections} > 80%)",
            value,
        )
    return (False, f"MySQL connections at {pct:.1f}%", value)


def _eval_data_disk_warn(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    if ctx.disk.error:
        return (False, f"Disk check unavailable: {ctx.disk.error}", "n/a")
    pct = ctx.disk.usage_pct
    value = f"{pct:.1f}%"
    if DISK_WARN_PCT < pct <= DISK_CRITICAL_PCT:
        return (
            True,
            f"{ctx.disk.path} disk usage is {pct:.1f}% (> {DISK_WARN_PCT:.0f}%)",
            value,
        )
    return (False, f"{ctx.disk.path} disk usage is {pct:.1f}%", value)


def _eval_ws_4408_slow_consumer(ctx: AlertEvalContext) -> tuple[bool, str, str]:
    delta = max(0, ctx.ws_4408_5m_delta)
    threshold = max(1, ctx.ws_4408_delta_threshold)
    total = max(0, ctx.ws_4408_count)
    if delta >= threshold:
        return (
            True,
            f"WebSocket 4408 slow-consumer disconnects reached {delta} in 5m (>= {threshold}, total {total})",
            str(delta),
        )
    return (
        False,
        f"WebSocket 4408 slow-consumer disconnects: {delta} in 5m (threshold >= {threshold}, total {total})",
        str(delta),
    )


ALERT_RULE_SPECS: tuple[AlertRuleSpec, ...] = (
    AlertRuleSpec(
        rule="redis_cache_evictions",
        title="Redis Cache Evictions",
        severity="critical",
        threshold="evicted_keys delta > 0",
        evaluate=_eval_redis_cache_evictions,
    ),
    AlertRuleSpec(
        rule="redis_mq_memory_high",
        title="Redis MQ Memory High",
        severity="critical",
        threshold="used_memory / maxmemory >= 80%",
        evaluate=_eval_redis_mq_memory_high,
    ),
    AlertRuleSpec(
        rule="judge_dlq_growth",
        title="Judge DLQ Growth",
        severity="critical",
        threshold="judge:jobs:dlq delta > 0",
        evaluate=_eval_judge_dlq_growth,
    ),
    AlertRuleSpec(
        rule="judge_sandbox_unreachable_or_se_rate",
        title="Judge Sandbox Unreachable or High SE Rate",
        severity="critical",
        threshold="sandbox unhealthy OR 5m SE rate > 5%",
        evaluate=_eval_judge_sandbox_or_se_rate,
    ),
    AlertRuleSpec(
        rule="data_disk_critical",
        title="Data Disk Usage Critical",
        severity="critical",
        threshold="/data usage > 92%",
        evaluate=_eval_data_disk_critical,
    ),
    AlertRuleSpec(
        rule="backup_stale",
        title="Backup Freshness Stale",
        severity="critical",
        threshold="backup age > 26h (when enabled)",
        evaluate=_eval_backup_stale,
    ),
    AlertRuleSpec(
        rule="judge_high_lane_latency",
        title="Judge High-Lane Wait Latency",
        severity="warn",
        threshold="oldest pending > 15s",
        evaluate=_eval_judge_high_lane_latency,
    ),
    AlertRuleSpec(
        rule="judge_normal_backlog",
        title="Judge Normal-Lane Backlog",
        severity="warn",
        threshold="backlog > 50 for >= 2m",
        evaluate=_eval_judge_normal_backlog,
    ),
    AlertRuleSpec(
        rule="mysql_connections_high",
        title="MySQL Connections High",
        severity="warn",
        threshold="Threads_connected / max_connections > 80%",
        evaluate=_eval_mysql_connections_high,
    ),
    AlertRuleSpec(
        rule="data_disk_warn",
        title="Data Disk Usage Warning",
        severity="warn",
        threshold="85% < /data usage <= 92%",
        evaluate=_eval_data_disk_warn,
    ),
    AlertRuleSpec(
        rule="ws_4408_slow_consumer",
        title="WebSocket 4408 Slow Consumers",
        severity="warn",
        threshold="5m delta >= 5",
        evaluate=_eval_ws_4408_slow_consumer,
    ),
)

ALERT_RULE_SEVERITIES: dict[str, AlertSeverity] = {
    spec.rule: spec.severity for spec in ALERT_RULE_SPECS
}


def evaluate_alert_rules(ctx: AlertEvalContext) -> list[AlertRuleOutcome]:
    outcomes: list[AlertRuleOutcome] = []
    for spec in ALERT_RULE_SPECS:
        firing, summary, value = spec.evaluate(ctx)
        outcomes.append(
            AlertRuleOutcome(
                rule=spec.rule,
                title=spec.title,
                severity=spec.severity,
                firing=firing,
                summary=summary,
                value=value,
                threshold=spec.threshold,
            )
        )
    return outcomes


def parse_utc_timestamp(raw: Any) -> dt.datetime | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            return dt.datetime.fromtimestamp(float(raw), tz=dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            parsed = dt.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    return None


def parse_backup_status_payload(
    raw_data: Any,
    *,
    now: dt.datetime,
    alert_enabled: bool,
    max_age_hours: float,
) -> BackupFreshnessData:
    if not isinstance(raw_data, Mapping):
        return BackupFreshnessData(
            exists=True,
            alert_enabled=alert_enabled,
            max_age_hours=max_age_hours,
            status="invalid",
            error="Backup status JSON root must be an object",
        )

    parsed_ts: dt.datetime | None = None
    for key in (
        "timestamp_utc",
        "completed_at",
        "finished_at",
        "timestamp",
        "ts",
        "created_at",
        "backup_time",
    ):
        if key in raw_data:
            parsed_ts = parse_utc_timestamp(raw_data[key])
            if parsed_ts is not None:
                break

    snapshot_id: str | None = None
    for key in ("snapshot_id", "snapshot", "id"):
        val = raw_data.get(key)
        if isinstance(val, str) and val.strip():
            snapshot_id = val.strip()
            break

    if parsed_ts is None:
        return BackupFreshnessData(
            exists=True,
            alert_enabled=alert_enabled,
            max_age_hours=max_age_hours,
            status="invalid",
            snapshot_id=snapshot_id,
            error="Backup status JSON missing valid UTC timestamp",
        )

    now_utc = now.astimezone(dt.timezone.utc) if now.tzinfo else now.replace(tzinfo=dt.timezone.utc)
    age_hours = round(max(0.0, (now_utc - parsed_ts).total_seconds() / 3600.0), 2)
    status: BackupStatus = "stale" if age_hours > max_age_hours else "ok"
    return BackupFreshnessData(
        exists=True,
        alert_enabled=alert_enabled,
        max_age_hours=max_age_hours,
        status=status,
        last_success_at=parsed_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
        age_hours=age_hours,
        snapshot_id=snapshot_id,
    )
