"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiClientError,
  fetchAdminSystemHealth,
  isAbortError,
  sendAdminTestWebhook,
} from "@/lib/api-client";
import {
  alertSeverityBadgeClass,
  describeBackupFreshness,
  formatBytesCompact,
  progressBarTone,
  sortSystemAlerts,
  subsystemBadgeClass,
  subsystemStatusLabel,
} from "@/lib/system-health-domain";
import type { SystemHealthResponse } from "@/lib/types";

const AUTO_REFRESH_MS = 30_000;

function formatDateTime(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  const normalized = raw.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) {
    return raw;
  }
  return parsed.toLocaleString();
}

export function AdminSystemHealthView() {
  const [health, setHealth] = useState<SystemHealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sendingWebhook, setSendingWebhook] = useState(false);
  const [webhookFeedback, setWebhookFeedback] = useState<{
    tone: "success" | "danger" | "warning";
    text: string;
  } | null>(null);

  const reqIdRef = useRef(0);
  const activeCtrlRef = useRef<AbortController | null>(null);

  const loadHealth = useCallback(async (opts?: { silent?: boolean }) => {
    activeCtrlRef.current?.abort();
    const controller = new AbortController();
    activeCtrlRef.current = controller;
    const reqId = ++reqIdRef.current;

    if (opts?.silent) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);

    try {
      const data = await fetchAdminSystemHealth(controller.signal);
      if (controller.signal.aborted || reqId !== reqIdRef.current) {
        return;
      }
      setHealth(data);
      setLoading(false);
      setRefreshing(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqIdRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load system health");
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
    const timer = window.setInterval(() => {
      void loadHealth({ silent: true });
    }, AUTO_REFRESH_MS);
    return () => {
      window.clearInterval(timer);
      activeCtrlRef.current?.abort();
    };
  }, [loadHealth]);

  const handleSendTestWebhook = async () => {
    setSendingWebhook(true);
    setWebhookFeedback(null);
    try {
      const res = await sendAdminTestWebhook();
      if (res.delivered) {
        setWebhookFeedback({
          tone: "success",
          text: `Test webhook delivered (${res.format}, HTTP ${res.status_code ?? 200}, ${res.attempts} attempt${res.attempts === 1 ? "" : "s"}).`,
        });
      } else {
        setWebhookFeedback({
          tone: "danger",
          text: `Test webhook failed (${res.format}, ${res.attempts} attempts): ${res.error ?? "unknown error"}`,
        });
      }
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setWebhookFeedback({
          tone: err.status === 400 ? "warning" : "danger",
          text: err.message,
        });
      } else {
        setWebhookFeedback({
          tone: "danger",
          text: "Failed to trigger test webhook",
        });
      }
    } finally {
      setSendingWebhook(false);
    }
  };

  const orderedAlerts = health ? sortSystemAlerts(health.alerts.items) : [];
  const backupView = health ? describeBackupFreshness(health.backup) : null;

  return (
    <div className="section-stack" data-testid="admin-system-health-view">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <div className="row-actions">
            <h1 className="page-title">Platform Admin · System Health</h1>
            {health ? (
              <span
                className={`badge ${subsystemBadgeClass(health.status)}`}
                data-testid="system-overall-status"
              >
                {subsystemStatusLabel(health.status)}
              </span>
            ) : null}
          </div>
          <p className="page-subtitle">
            Live status across MySQL, Redis, Judge Engine, API Worker, data disk, backup freshness, and 30-second ADR-0014 alerts.
          </p>
        </div>
        <div className="row-actions">
          <button
            type="button"
            className="btn"
            disabled={loading || refreshing}
            onClick={() => void loadHealth({ silent: Boolean(health) })}
            data-testid="system-health-refresh-btn"
          >
            {refreshing ? "Refreshing..." : "Refresh"}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={sendingWebhook}
            onClick={() => void handleSendTestWebhook()}
            data-testid="system-test-webhook-btn"
          >
            {sendingWebhook ? "Sending..." : "Send Test Webhook"}
          </button>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="system-health-error">
          {error}
        </div>
      ) : null}

      {webhookFeedback ? (
        <div
          className={`alert alert-${webhookFeedback.tone}`}
          role="status"
          data-testid="system-webhook-feedback"
        >
          {webhookFeedback.text}
        </div>
      ) : null}

      {loading && !health ? (
        <section className="card">
          <p className="muted-note">Loading live subsystem health...</p>
        </section>
      ) : null}

      {health ? (
        <>
          <div className="card-grid" style={{ marginBottom: 0 }}>
            <section className="card" data-testid="health-card-mysql">
              <div className="card-header-row">
                <span className="stat-label">MySQL 8</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.mysql.status)}`}>
                  {subsystemStatusLabel(health.subsystems.mysql.status)}
                </span>
              </div>
              <div className="stat-value mono">
                {health.subsystems.mysql.connection_usage_pct !== null
                  ? `${health.subsystems.mysql.connection_usage_pct.toFixed(1)}%`
                  : health.subsystems.mysql.up
                    ? "UP"
                    : "DOWN"}
              </div>
              <div className="stat-meta">
                Connections:{" "}
                <span className="mono">
                  {health.subsystems.mysql.threads_connected ?? "—"} /{" "}
                  {health.subsystems.mysql.max_connections ?? "—"}
                </span>{" "}
                · Latency: <span className="mono">{health.subsystems.mysql.latency_ms ?? "—"}ms</span>
              </div>
              {health.subsystems.mysql.connection_usage_pct !== null ? (
                <div className="quota-bar-track" style={{ marginTop: 10 }}>
                  <div
                    className={`quota-bar-fill ${progressBarTone(health.subsystems.mysql.connection_usage_pct, 80, 95)}`}
                    style={{ width: `${Math.min(100, health.subsystems.mysql.connection_usage_pct)}%` }}
                  />
                </div>
              ) : null}
              {health.subsystems.mysql.error ? (
                <p className="stat-meta" style={{ color: "var(--danger)" }}>
                  {health.subsystems.mysql.error}
                </p>
              ) : null}
            </section>

            <section className="card" data-testid="health-card-redis-cache">
              <div className="card-header-row">
                <span className="stat-label">Redis Cache</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.redis_cache.status)}`}>
                  {subsystemStatusLabel(health.subsystems.redis_cache.status)}
                </span>
              </div>
              <div className="stat-value mono">
                {formatBytesCompact(health.subsystems.redis_cache.used_memory_bytes)}
              </div>
              <div className="stat-meta">
                Limit: <span className="mono">{formatBytesCompact(health.subsystems.redis_cache.maxmemory_bytes)}</span> ·
                Evicted: <span className="mono">{health.subsystems.redis_cache.evicted_keys ?? "—"}</span>
                {health.subsystems.redis_cache.evicted_keys_delta > 0
                  ? ` (+${health.subsystems.redis_cache.evicted_keys_delta})`
                  : ""}
              </div>
              <div className="stat-meta">
                Latency: <span className="mono">{health.subsystems.redis_cache.latency_ms ?? "—"}ms</span>
              </div>
              {health.subsystems.redis_cache.error ? (
                <p className="stat-meta" style={{ color: "var(--danger)" }}>
                  {health.subsystems.redis_cache.error}
                </p>
              ) : null}
            </section>

            <section className="card" data-testid="health-card-redis-mq">
              <div className="card-header-row">
                <span className="stat-label">Redis MQ &amp; Streams</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.redis_mq.status)}`}>
                  {subsystemStatusLabel(health.subsystems.redis_mq.status)}
                </span>
              </div>
              <div className="stat-value mono">
                {health.subsystems.redis_mq.memory_usage_pct !== null
                  ? `${health.subsystems.redis_mq.memory_usage_pct.toFixed(1)}%`
                  : formatBytesCompact(health.subsystems.redis_mq.used_memory_bytes)}
              </div>
              <div className="stat-meta">
                Memory:{" "}
                <span className="mono">
                  {formatBytesCompact(health.subsystems.redis_mq.used_memory_bytes)} /{" "}
                  {formatBytesCompact(health.subsystems.redis_mq.maxmemory_bytes)}
                </span>{" "}
                · DLQ: <span className="mono">{health.subsystems.redis_mq.dlq_length}</span>
                {health.subsystems.redis_mq.dlq_delta > 0
                  ? ` (+${health.subsystems.redis_mq.dlq_delta})`
                  : ""}
              </div>
              <div className="stat-meta mono" style={{ marginTop: 8 }}>
                high: {health.subsystems.redis_mq.streams.high?.backlog ?? 0} (
                {health.subsystems.redis_mq.streams.high?.oldest_pending_age_seconds ?? 0}s) · normal:{" "}
                {health.subsystems.redis_mq.streams.normal?.backlog ?? 0} · low:{" "}
                {health.subsystems.redis_mq.streams.low?.backlog ?? 0}
              </div>
              {health.subsystems.redis_mq.error ? (
                <p className="stat-meta" style={{ color: "var(--danger)" }}>
                  {health.subsystems.redis_mq.error}
                </p>
              ) : null}
            </section>

            <section className="card" data-testid="health-card-judge-engine">
              <div className="card-header-row">
                <span className="stat-label">Judge Engine &amp; Sandbox</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.judge_engine.status)}`}>
                  {subsystemStatusLabel(health.subsystems.judge_engine.status)}
                </span>
              </div>
              <div className="stat-value mono">
                {health.subsystems.judge_engine.ready ? "READY" : "NOT READY"}
              </div>
              <div className="stat-meta">
                5m SE Rate:{" "}
                <span className="mono">
                  {health.subsystems.judge_engine.se_rate_5m_pct.toFixed(1)}% (
                  {health.subsystems.judge_engine.submissions_5m_se}/
                  {health.subsystems.judge_engine.submissions_5m_total})
                </span>
              </div>
              <div className="row-actions" style={{ marginTop: 8 }}>
                {health.subsystems.judge_engine.languages.length > 0 ? (
                  health.subsystems.judge_engine.languages.map((lang) => (
                    <span key={lang.id} className="badge mono">
                      {lang.id}
                    </span>
                  ))
                ) : (
                  <span className="stat-meta">Languages unavailable</span>
                )}
              </div>
              {health.subsystems.judge_engine.error ? (
                <p className="stat-meta" style={{ color: "var(--danger)" }}>
                  {health.subsystems.judge_engine.error}
                </p>
              ) : null}
            </section>

            <section className="card" data-testid="health-card-api-worker">
              <div className="card-header-row">
                <span className="stat-label">API Worker</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.api_worker.status)}`}>
                  {subsystemStatusLabel(health.subsystems.api_worker.status)}
                </span>
              </div>
              <div className="stat-value mono">
                {health.subsystems.api_worker.heartbeat_age_seconds !== null
                  ? `${health.subsystems.api_worker.heartbeat_age_seconds.toFixed(1)}s`
                  : health.subsystems.api_worker.ready
                    ? "READY"
                    : "DOWN"}
              </div>
              <div className="stat-meta">
                Heartbeat max:{" "}
                <span className="mono">{health.subsystems.api_worker.heartbeat_max_age_seconds}s</span> ·
                /readyz: <span className="mono">{health.subsystems.api_worker.ready ? "ready" : "not_ready"}</span>
              </div>
              <div className="stat-meta">
                Last beat: {formatDateTime(health.subsystems.api_worker.last_heartbeat_at)}
              </div>
              {health.subsystems.api_worker.error ? (
                <p className="stat-meta" style={{ color: "var(--danger)" }}>
                  {health.subsystems.api_worker.error}
                </p>
              ) : null}
            </section>

            <section className="card" data-testid="health-card-disk">
              <div className="card-header-row">
                <span className="stat-label">Data Disk ({health.subsystems.disk.path})</span>
                <span className={`badge ${subsystemBadgeClass(health.subsystems.disk.status)}`}>
                  {subsystemStatusLabel(health.subsystems.disk.status)}
                </span>
              </div>
              <div className="stat-value mono">{health.subsystems.disk.usage_pct.toFixed(1)}%</div>
              <div className="quota-bar-track" style={{ marginTop: 8 }}>
                <div
                  className={`quota-bar-fill ${progressBarTone(health.subsystems.disk.usage_pct, 85, 92)}`}
                  style={{ width: `${Math.min(100, health.subsystems.disk.usage_pct)}%` }}
                  data-testid="disk-usage-bar"
                />
              </div>
              <div className="stat-meta" style={{ marginTop: 8 }}>
                Used: <span className="mono">{formatBytesCompact(health.subsystems.disk.used_bytes)}</span> /{" "}
                <span className="mono">{formatBytesCompact(health.subsystems.disk.total_bytes)}</span> · Free:{" "}
                <span className="mono">{formatBytesCompact(health.subsystems.disk.free_bytes)}</span>
              </div>
            </section>
          </div>

          <section className="card" data-testid="health-card-backup">
            <div className="card-header-row">
              <div>
                <h2 className="section-heading" style={{ marginBottom: 2 }}>
                  Backup Freshness
                </h2>
                <span className="muted-note">
                  Source: <span className="mono">/backups/last_success.json</span> · Threshold:{" "}
                  <span className="mono">{health.backup.max_age_hours}h</span> · Alerting:{" "}
                  <span className="mono">{health.backup.alert_enabled ? "enabled" : "disabled"}</span>
                </span>
              </div>
              {backupView ? (
                <span className={`badge ${backupView.badgeClass}`} data-testid="backup-status-badge">
                  {backupView.label}
                </span>
              ) : null}
            </div>
            <div className="form-grid" style={{ marginTop: 12 }}>
              <div className="quota-metric-card">
                <span className="stat-label">Status</span>
                <span className="quota-metric-value" data-testid="backup-status-headline">
                  {backupView?.headline ?? "—"}
                </span>
              </div>
              <div className="quota-metric-card">
                <span className="stat-label">Last Snapshot Time</span>
                <span className="quota-metric-value mono" style={{ fontSize: 13.5 }}>
                  {formatDateTime(health.backup.last_success_at)}
                </span>
              </div>
              <div className="quota-metric-card">
                <span className="stat-label">Snapshot ID</span>
                <span className="quota-metric-value mono" style={{ fontSize: 13.5 }}>
                  {health.backup.snapshot_id ?? "—"}
                </span>
              </div>
              <div className="quota-metric-card">
                <span className="stat-label">Webhook Channel</span>
                <span className="quota-metric-value mono" style={{ fontSize: 13.5 }}>
                  {health.webhook.configured ? `Configured (${health.webhook.format})` : "Not configured"}
                </span>
              </div>
            </div>
          </section>

          <section className="card" data-testid="system-alerts-panel">
            <div className="card-header-row">
              <div>
                <h2 className="section-heading" style={{ marginBottom: 2 }}>
                  Active &amp; Evaluated Alerts ({health.alerts.firing_critical} critical ·{" "}
                  {health.alerts.firing_warn} warn)
                </h2>
                <span className="muted-note">
                  Last evaluated: {formatDateTime(health.alerts.last_evaluated_at)} · Interval:{" "}
                  <span className="mono">{health.alerts.interval_seconds}s</span> · Cooldown:{" "}
                  <span className="mono">{Math.round(health.alerts.cooldown_seconds / 60)}m</span>
                </span>
              </div>
              <span className="badge mono">{health.alerts.source}</span>
            </div>

            <div className="table-wrap" style={{ marginTop: 12 }}>
              <table className="data-table" data-testid="system-alerts-table">
                <thead>
                  <tr>
                    <th>Severity</th>
                    <th>Status</th>
                    <th>Rule</th>
                    <th>Summary</th>
                    <th>Value</th>
                    <th>Cooldown</th>
                  </tr>
                </thead>
                <tbody>
                  {orderedAlerts.map((item) => (
                    <tr key={item.rule} data-testid={`alert-row-${item.rule}`}>
                      <td>
                        <span className={`badge ${alertSeverityBadgeClass(item.severity)}`}>
                          {item.severity.toUpperCase()}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            item.status === "firing"
                              ? alertSeverityBadgeClass(item.severity)
                              : "badge-success"
                          }`}
                        >
                          {item.status === "firing" ? "FIRING" : "OK"}
                        </span>
                      </td>
                      <td>
                        <div>
                          <strong>{item.title}</strong>
                        </div>
                        <div className="stat-meta mono">{item.rule}</div>
                      </td>
                      <td>{item.summary}</td>
                      <td className="mono">{item.value}</td>
                      <td className="mono">
                        {item.cooldown_active
                          ? `Active until ${formatDateTime(item.cooldown_until)}`
                          : "Ready"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
