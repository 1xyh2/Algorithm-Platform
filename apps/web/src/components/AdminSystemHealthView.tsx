"use client";

import { motion } from "motion/react";
import {
  Activity,
  Bell,
  Cpu,
  Database,
  HardDrive,
  Layers,
  RefreshCw,
  Send,
  ShieldCheck,
  Zap,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  fetchAdminSystemHealth,
  getLocalizedApiError,
  isAbortError,
  sendAdminTestWebhook,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import { formatDateTime } from "@/lib/console-format";
import { localizeApiError } from "@/lib/error-messages-zh";
import {
  formatBytesCompact,
  localizeBackupErrorZh,
  localizeSystemAlertSummaryZh,
  localizeSystemAlertTitleZh,
  localizeSystemAlertValueZh,
  localizeWebhookFormatZh,
  progressBarTone,
  sortSystemAlerts,
} from "@/lib/system-health-domain";
import type {
  BackupFreshnessSummary,
  SystemAlertSeverity,
  SystemHealthResponse,
  SystemSubsystemStatus,
} from "@/lib/types";

const AUTO_REFRESH_MS = 30_000;

function subsystemMetaZh(
  status: SystemSubsystemStatus,
): { label: string; tone: "green" | "orange" | "red" } {
  if (status === "ok") return { label: "正常", tone: "green" };
  if (status === "warn") return { label: "告警", tone: "orange" };
  if (status === "critical") return { label: "严重", tone: "red" };
  return { label: "异常", tone: "red" };
}

function alertSeverityMetaZh(
  severity: SystemAlertSeverity,
): { label: string; tone: "orange" | "red" } {
  return severity === "critical"
    ? { label: "严重", tone: "red" }
    : { label: "告警", tone: "orange" };
}

function backupMetaZh(backup: BackupFreshnessSummary): {
  label: string;
  tone: "green" | "orange" | "red" | "neutral";
  headline: string;
} {
  if (!backup.exists) {
    return {
      label: backup.alert_enabled ? "缺失" : "尚未执行",
      tone: backup.alert_enabled ? "red" : "neutral",
      headline: "尚未执行备份",
    };
  }
  if (backup.status === "invalid") {
    return {
      label: "无效",
      tone: "red",
      headline: localizeBackupErrorZh(backup.error),
    };
  }
  if (backup.status === "stale") {
    return {
      label: "已过期",
      tone: backup.alert_enabled ? "red" : "orange",
      headline: `距今 ${backup.age_hours?.toFixed(1) ?? "?"} 小时（阈值 ${backup.max_age_hours} 小时）`,
    };
  }
  return {
    label: "正常",
    tone: "green",
    headline: `${backup.age_hours?.toFixed(1) ?? "0.0"} 小时前完成`,
  };
}

function barFillColor(tone: string): string {
  if (tone === "danger") return "bg-[var(--apple-red)]";
  if (tone === "warning") return "bg-[var(--apple-orange)]";
  return "bg-[var(--apple-blue)]";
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
      setError(getLocalizedApiError(err, "加载系统健康状态失败"));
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
          text: `测试告警通知已送达（状态码 ${res.status_code ?? 200}，尝试 ${res.attempts} 次）`,
        });
      } else {
        setWebhookFeedback({
          tone: "danger",
          text: `测试告警通知发送失败（尝试 ${res.attempts} 次）：${localizeApiError(res.error, "请检查告警通道配置")}`,
        });
      }
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setWebhookFeedback({
          tone: err.status === 400 ? "warning" : "danger",
          text: getLocalizedApiError(err, "发送测试告警通知失败"),
        });
      } else {
        setWebhookFeedback({
          tone: "danger",
          text: "发送测试告警通知失败",
        });
      }
    } finally {
      setSendingWebhook(false);
    }
  };

  const orderedAlerts = health ? sortSystemAlerts(health.alerts.items) : [];
  const backupView = health ? backupMetaZh(health.backup) : null;
  const overallStatus = health ? subsystemMetaZh(health.status) : null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="admin-system-health-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            系统健康
          </h1>
          {overallStatus ? (
            <span
              className={consoleBadgeClass(overallStatus.tone)}
              data-testid="system-overall-status"
            >
              {overallStatus.label}
            </span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {health ? (
            <a
              href="#system-alerts"
              className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-surface)] px-3 text-[14px] font-medium hover:text-[var(--apple-blue)]"
            >
              <Bell className="h-4 w-4" />
              查看告警
              <span className={consoleBadgeClass(health.alerts.firing_critical ? "red" : health.alerts.firing_warn ? "orange" : "neutral")}>
                {health.alerts.firing_critical + health.alerts.firing_warn}
              </span>
            </a>
          ) : null}
          <AppleButton
            variant="secondary"
            size="md"
            disabled={loading || refreshing}
            onClick={() => void loadHealth({ silent: Boolean(health) })}
            data-testid="system-health-refresh-btn"
          >
            <RefreshCw className="h-4 w-4" strokeWidth={1.8} />
            <span>{refreshing ? "刷新中..." : "刷新"}</span>
          </AppleButton>
          <AppleButton
            variant="primary"
            size="md"
            disabled={sendingWebhook}
            onClick={() => void handleSendTestWebhook()}
            data-testid="system-test-webhook-btn"
          >
            <Send className="h-4 w-4" strokeWidth={1.8} />
            <span>{sendingWebhook ? "发送中..." : "发送测试告警"}</span>
          </AppleButton>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="system-health-error"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      {webhookFeedback ? (
        <div
          role="status"
          data-testid="system-webhook-feedback"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${
            webhookFeedback.tone === "success"
              ? CONSOLE_BANNER_TONES.green
              : webhookFeedback.tone === "warning"
                ? CONSOLE_BANNER_TONES.orange
                : CONSOLE_BANNER_TONES.red
          }`}
        >
          {webhookFeedback.text}
        </div>
      ) : null}

      {loading && !health ? (
        <AppleCard>正在加载系统健康状态...</AppleCard>
      ) : null}

      {health ? (
        <>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            <AppleCard data-testid="health-card-mysql">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <Database className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">主数据库</span>
                </div>
                <span className={consoleBadgeClass(subsystemMetaZh(health.subsystems.mysql.status).tone)}>
                  {subsystemMetaZh(health.subsystems.mysql.status).label}
                </span>
              </div>
              <div className="apple-tabular mt-3 font-mono text-[26px] font-semibold text-[var(--apple-ink)]">
                {health.subsystems.mysql.connection_usage_pct !== null
                  ? `${health.subsystems.mysql.connection_usage_pct.toFixed(1)}%`
                  : health.subsystems.mysql.up
                    ? "在线"
                    : "离线"}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                连接 {health.subsystems.mysql.threads_connected ?? "—"} /{" "}
                {health.subsystems.mysql.max_connections ?? "—"} · 延迟{" "}
                {health.subsystems.mysql.latency_ms ?? "—"} ms
              </div>
              {health.subsystems.mysql.connection_usage_pct !== null ? (
                <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                  <div
                    className={`h-full rounded-full transition-all ${barFillColor(progressBarTone(health.subsystems.mysql.connection_usage_pct, 80, 95))}`}
                    style={{
                      width: `${Math.min(100, health.subsystems.mysql.connection_usage_pct)}%`,
                    }}
                  />
                </div>
              ) : null}
              {health.subsystems.mysql.error ? (
                <div role="alert" className={`mt-2 text-[12px] font-medium ${CONSOLE_ERROR_TEXT_CLASS}`}>
                  {localizeApiError(health.subsystems.mysql.error, "主数据库连接异常")}
                </div>
              ) : null}
            </AppleCard>

            <AppleCard data-testid="health-card-redis-cache">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.orange}`}
                  >
                    <Zap className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">缓存服务</span>
                </div>
                <span
                  className={consoleBadgeClass(
                    subsystemMetaZh(health.subsystems.redis_cache.status).tone,
                  )}
                >
                  {subsystemMetaZh(health.subsystems.redis_cache.status).label}
                </span>
              </div>
              <div className="apple-tabular mt-3 font-mono text-[26px] font-semibold text-[var(--apple-ink)]">
                {formatBytesCompact(health.subsystems.redis_cache.used_memory_bytes)}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                上限 {formatBytesCompact(health.subsystems.redis_cache.maxmemory_bytes)} · 淘汰键{" "}
                {health.subsystems.redis_cache.evicted_keys ?? "—"}
                {health.subsystems.redis_cache.evicted_keys_delta > 0
                  ? ` (+${health.subsystems.redis_cache.evicted_keys_delta})`
                  : ""}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                延迟 {health.subsystems.redis_cache.latency_ms ?? "—"} ms
              </div>
              {health.subsystems.redis_cache.error ? (
                <div role="alert" className={`mt-2 text-[12px] font-medium ${CONSOLE_ERROR_TEXT_CLASS}`}>
                  {localizeApiError(health.subsystems.redis_cache.error, "缓存服务连接异常")}
                </div>
              ) : null}
            </AppleCard>

            <AppleCard data-testid="health-card-redis-mq">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.purple}`}
                  >
                    <Layers className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">消息队列</span>
                </div>
                <span
                  className={consoleBadgeClass(
                    subsystemMetaZh(health.subsystems.redis_mq.status).tone,
                  )}
                >
                  {subsystemMetaZh(health.subsystems.redis_mq.status).label}
                </span>
              </div>
              <div className="apple-tabular mt-3 font-mono text-[26px] font-semibold text-[var(--apple-ink)]">
                {health.subsystems.redis_mq.memory_usage_pct !== null
                  ? `${health.subsystems.redis_mq.memory_usage_pct.toFixed(1)}%`
                  : formatBytesCompact(health.subsystems.redis_mq.used_memory_bytes)}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                内存 {formatBytesCompact(health.subsystems.redis_mq.used_memory_bytes)} /{" "}
                {formatBytesCompact(health.subsystems.redis_mq.maxmemory_bytes)} · 死信队列{" "}
                {health.subsystems.redis_mq.dlq_length}
                {health.subsystems.redis_mq.dlq_delta > 0
                  ? ` (+${health.subsystems.redis_mq.dlq_delta})`
                  : ""}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                高优 {health.subsystems.redis_mq.streams.high?.backlog ?? 0} (
                {health.subsystems.redis_mq.streams.high?.oldest_pending_age_seconds ?? 0}s) · 普通{" "}
                {health.subsystems.redis_mq.streams.normal?.backlog ?? 0} · 低优{" "}
                {health.subsystems.redis_mq.streams.low?.backlog ?? 0}
              </div>
              {health.subsystems.redis_mq.error ? (
                <div role="alert" className={`mt-2 text-[12px] font-medium ${CONSOLE_ERROR_TEXT_CLASS}`}>
                  {localizeApiError(health.subsystems.redis_mq.error, "消息队列连接异常")}
                </div>
              ) : null}
            </AppleCard>

            <AppleCard data-testid="health-card-judge-engine">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.green}`}
                  >
                    <Cpu className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">评测引擎</span>
                </div>
                <span
                  className={consoleBadgeClass(
                    subsystemMetaZh(health.subsystems.judge_engine.status).tone,
                  )}
                >
                  {subsystemMetaZh(health.subsystems.judge_engine.status).label}
                </span>
              </div>
              <div className="mt-3 text-[26px] font-semibold text-[var(--apple-ink)]">
                {health.subsystems.judge_engine.ready ? "就绪" : "未就绪"}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                5 分钟 SE 率 {health.subsystems.judge_engine.se_rate_5m_pct.toFixed(1)}% (
                {health.subsystems.judge_engine.submissions_5m_se}/
                {health.subsystems.judge_engine.submissions_5m_total})
              </div>
              <div className="mt-3 flex flex-wrap gap-1.5">
                {health.subsystems.judge_engine.languages.length > 0 ? (
                  health.subsystems.judge_engine.languages.map((lang) => (
                    <span key={lang.id} className={consoleBadgeClass("neutral", "font-mono")}>
                      {lang.id}
                    </span>
                  ))
                ) : (
                  <span className="text-[12px] text-[var(--apple-ink-secondary)]">暂无可用语言</span>
                )}
              </div>
              {health.subsystems.judge_engine.error ? (
                <div role="alert" className={`mt-2 text-[12px] font-medium ${CONSOLE_ERROR_TEXT_CLASS}`}>
                  {localizeApiError(health.subsystems.judge_engine.error, "评测引擎状态异常")}
                </div>
              ) : null}
            </AppleCard>

            <AppleCard data-testid="health-card-api-worker">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <Activity className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">
                    后台任务进程
                  </span>
                </div>
                <span
                  className={consoleBadgeClass(
                    subsystemMetaZh(health.subsystems.api_worker.status).tone,
                  )}
                >
                  {subsystemMetaZh(health.subsystems.api_worker.status).label}
                </span>
              </div>
              <div className="apple-tabular mt-3 font-mono text-[26px] font-semibold text-[var(--apple-ink)]">
                {health.subsystems.api_worker.heartbeat_age_seconds !== null
                  ? `${health.subsystems.api_worker.heartbeat_age_seconds.toFixed(1)}s`
                  : health.subsystems.api_worker.ready
                    ? "就绪"
                    : "离线"}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                心跳阈值 {health.subsystems.api_worker.heartbeat_max_age_seconds}s · 就绪检查{" "}
                {health.subsystems.api_worker.ready ? "通过" : "未通过"}
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-1 text-[12px] text-[var(--apple-ink-secondary)]"
              >
                最近心跳 {formatDateTime(health.subsystems.api_worker.last_heartbeat_at)}
              </div>
              {health.subsystems.api_worker.error ? (
                <div role="alert" className={`mt-2 text-[12px] font-medium ${CONSOLE_ERROR_TEXT_CLASS}`}>
                  {localizeApiError(health.subsystems.api_worker.error, "后台任务进程心跳异常")}
                </div>
              ) : null}
            </AppleCard>

            <AppleCard data-testid="health-card-disk">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-flex h-7 w-7 items-center justify-center rounded-lg ${CONSOLE_ICON_TONES.green}`}
                  >
                    <HardDrive className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <span className="text-[13px] font-semibold text-[var(--apple-ink)]">数据磁盘</span>
                </div>
                <span
                  className={consoleBadgeClass(subsystemMetaZh(health.subsystems.disk.status).tone)}
                >
                  {subsystemMetaZh(health.subsystems.disk.status).label}
                </span>
              </div>
              <div className="apple-tabular mt-3 font-mono text-[26px] font-semibold text-[var(--apple-ink)]">
                {health.subsystems.disk.usage_pct.toFixed(1)}%
              </div>
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]">
                <div
                  data-testid="disk-usage-bar"
                  className={`h-full rounded-full transition-all ${barFillColor(progressBarTone(health.subsystems.disk.usage_pct, 85, 92))}`}
                  style={{ width: `${Math.min(100, health.subsystems.disk.usage_pct)}%` }}
                />
              </div>
              <div
                data-ui-meta
                className="apple-tabular mt-2 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                已用 {formatBytesCompact(health.subsystems.disk.used_bytes)} /{" "}
                {formatBytesCompact(health.subsystems.disk.total_bytes)} · 剩余{" "}
                {formatBytesCompact(health.subsystems.disk.free_bytes)}
              </div>
              <div
                data-ui-meta
                data-testid="disk-mount-path"
                className="mt-0.5 truncate font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                {health.subsystems.disk.path}
              </div>
            </AppleCard>
          </div>

          <AppleCard data-testid="health-card-backup">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                >
                  <ShieldCheck className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  备份与告警通道
                </h2>
                <span className={consoleBadgeClass("neutral")}>
                  阈值 {health.backup.max_age_hours} 小时
                </span>
                <span className={consoleBadgeClass(health.backup.alert_enabled ? "blue" : "neutral")}>
                  {health.backup.alert_enabled ? "备份告警已启用" : "备份告警未启用"}
                </span>
              </div>
              {backupView ? (
                <span
                  className={consoleBadgeClass(backupView.tone)}
                  data-testid="backup-status-badge"
                >
                  {backupView.label}
                </span>
              ) : null}
            </div>

            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <div className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5">
                <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                  备份状态
                </div>
                <div
                  data-testid="backup-status-headline"
                  className="apple-tabular mt-1.5 text-[15px] font-semibold text-[var(--apple-ink)]"
                >
                  {backupView?.headline ?? "—"}
                </div>
              </div>
              <div className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5">
                <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                  最近快照时间
                </div>
                <div className="apple-tabular mt-1.5 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                  {formatDateTime(health.backup.last_success_at)}
                </div>
              </div>
              <div className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5">
                <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                  快照 ID
                </div>
                <div className="mt-1.5 truncate font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                  {health.backup.snapshot_id ?? "—"}
                </div>
              </div>
              <div className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5">
                <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                  告警通知通道
                </div>
                <div className="mt-1.5 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                  {health.webhook.configured
                    ? `已配置 (${localizeWebhookFormatZh(health.webhook.format)})`
                    : "未配置"}
                </div>
              </div>
            </div>
          </AppleCard>

          <AppleCard id="system-alerts" className="scroll-mt-20" data-testid="system-alerts-panel">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
                >
                  <Bell className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  告警规则与评估状态
                </h2>
                <span className={consoleBadgeClass(health.alerts.firing_critical > 0 ? "red" : "neutral")}>
                  {health.alerts.firing_critical} 项严重
                </span>
                <span className={consoleBadgeClass(health.alerts.firing_warn > 0 ? "orange" : "neutral")}>
                  {health.alerts.firing_warn} 项告警
                </span>
              </div>
              <div
                data-ui-meta
                className="apple-tabular flex flex-wrap items-center gap-2 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
              >
                <span>评估周期 {health.alerts.interval_seconds}s</span>
                <span>·</span>
                <span>冷却 {Math.round(health.alerts.cooldown_seconds / 60)} 分钟</span>
                <span>·</span>
                <span>{formatDateTime(health.alerts.last_evaluated_at)}</span>
              </div>
            </div>

            <div className="@container/records overflow-x-auto">
              <table data-records="standard"
                className="w-full border-collapse text-left text-[13px]"
                data-testid="system-alerts-table"
              >
                <thead>
                  <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    <th className="px-3 py-2.5 whitespace-nowrap">级别</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">规则</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">摘要</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">当前值</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">冷却状态</th>
                  </tr>
                </thead>
                <tbody>
                  {orderedAlerts.map((item) => {
                    const sevMeta = alertSeverityMetaZh(item.severity);
                    return (
                      <tr
                        key={item.rule}
                        data-testid={`alert-row-${item.rule}`}
                        className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                      >
                        <td data-label="级别" className="px-3 py-3">
                          <span className={consoleBadgeClass(sevMeta.tone)}>{sevMeta.label}</span>
                        </td>
                        <td data-label="状态" className="px-3 py-3">
                          <span
                            className={consoleBadgeClass(
                              item.status === "firing" ? sevMeta.tone : "green",
                            )}
                          >
                            {item.status === "firing" ? "触发中" : "正常"}
                          </span>
                        </td>
                        <td data-cell="title" className="px-3 py-3">
                          <div className="font-semibold text-[var(--apple-ink)]">
                            {localizeSystemAlertTitleZh(item.rule, item.title)}
                          </div>
                          <div
                            data-ui-meta
                            className="mt-0.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                          >
                            {item.rule}
                          </div>
                        </td>
                        <td data-label="摘要" className="px-3 py-3 text-[var(--apple-ink)]">
                          {localizeSystemAlertSummaryZh(item.summary, item.rule)}
                        </td>
                        <td data-label="当前值" className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink)]">
                          {localizeSystemAlertValueZh(item.value)}
                        </td>
                        <td data-label="冷却状态" className="apple-tabular px-3 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                          {item.cooldown_active
                            ? `冷却至 ${formatDateTime(item.cooldown_until)}`
                            : "就绪"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </AppleCard>
        </>
      ) : null}
    </motion.div>
  );
}
