import type {
  BackupFreshnessSummary,
  SystemAlertItem,
  SystemAlertSeverity,
  SystemSubsystemStatus,
} from "./types.ts";

export function formatBytesCompact(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) {
    return "—";
  }
  if (bytes === 0) {
    return "0 B";
  }
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let value = Math.abs(bytes);
  let unitIdx = 0;
  while (value >= 1024 && unitIdx < units.length - 1) {
    value /= 1024;
    unitIdx += 1;
  }
  const formatted =
    unitIdx === 0 ? String(Math.round(value)) : value.toFixed(value >= 100 ? 0 : value >= 10 ? 1 : 2);
  return `${bytes < 0 ? "-" : ""}${formatted} ${units[unitIdx]}`;
}

export function subsystemBadgeClass(status: SystemSubsystemStatus): string {
  if (status === "ok") {
    return "badge-success";
  }
  if (status === "warn") {
    return "badge-warning";
  }
  return "badge-danger";
}

export function subsystemStatusLabel(status: SystemSubsystemStatus): string {
  if (status === "ok") {
    return "OK";
  }
  if (status === "warn") {
    return "WARN";
  }
  if (status === "critical") {
    return "CRITICAL";
  }
  return "ERROR";
}

export function alertSeverityBadgeClass(severity: SystemAlertSeverity): string {
  return severity === "critical" ? "badge-danger" : "badge-warning";
}

export function progressBarTone(pct: number | null | undefined, warnAt: number, criticalAt: number): string {
  if (pct === null || pct === undefined) {
    return "";
  }
  if (pct > criticalAt) {
    return "danger";
  }
  if (pct > warnAt) {
    return "warning";
  }
  return "";
}

export function sortSystemAlerts(items: readonly SystemAlertItem[]): SystemAlertItem[] {
  return [...items].sort((a, b) => {
    const aFiring = a.status === "firing" ? 0 : 1;
    const bFiring = b.status === "firing" ? 0 : 1;
    if (aFiring !== bFiring) {
      return aFiring - bFiring;
    }
    const aSev = a.severity === "critical" ? 0 : 1;
    const bSev = b.severity === "critical" ? 0 : 1;
    if (aSev !== bSev) {
      return aSev - bSev;
    }
    return a.rule.localeCompare(b.rule);
  });
}

export function describeBackupFreshness(backup: BackupFreshnessSummary): {
  label: string;
  badgeClass: string;
  headline: string;
} {
  if (!backup.exists) {
    return {
      label: backup.alert_enabled ? "MISSING" : "NOT YET RUN",
      badgeClass: backup.alert_enabled ? "badge-danger" : "",
      headline: "Not yet run",
    };
  }
  if (backup.status === "invalid") {
    return {
      label: "INVALID",
      badgeClass: "badge-danger",
      headline: backup.error || "Invalid backup status file",
    };
  }
  if (backup.status === "stale") {
    return {
      label: "STALE",
      badgeClass: backup.alert_enabled ? "badge-danger" : "badge-warning",
      headline: `${backup.age_hours?.toFixed(1) ?? "?"}h old (threshold ${backup.max_age_hours}h)`,
    };
  }
  return {
    label: "OK",
    badgeClass: "badge-success",
    headline: `${backup.age_hours?.toFixed(1) ?? "0.0"}h ago`,
  };
}

const ALERT_RULE_TITLES_ZH: Readonly<Record<string, string>> = {
  redis_cache_evictions: "缓存键淘汰异常",
  redis_mq_memory_high: "消息队列内存占用过高",
  judge_dlq_growth: "评测死信队列增长",
  judge_sandbox_unreachable_or_se_rate: "评测沙箱不可用或系统错误率过高",
  data_disk_critical: "数据磁盘空间严重不足",
  backup_stale: "备份时效过期",
  judge_high_lane_latency: "高优评测队列等待超时",
  judge_normal_backlog: "普通评测队列积压",
  mysql_connections_high: "主数据库连接数过高",
  data_disk_warn: "数据磁盘空间告警",
  ws_4408_slow_consumer: "实时通道慢消费者断连",
  test_webhook: "平台测试告警",
};

const ALERT_ENGLISH_TITLES_ZH: Readonly<Record<string, string>> = {
  "redis cache evictions": "缓存键淘汰异常",
  "redis mq memory high": "消息队列内存占用过高",
  "judge dlq growth": "评测死信队列增长",
  "judge sandbox unreachable or high se rate": "评测沙箱不可用或系统错误率过高",
  "data disk usage critical": "数据磁盘空间严重不足",
  "backup freshness stale": "备份时效过期",
  "judge high-lane wait latency": "高优评测队列等待超时",
  "judge normal-lane backlog": "普通评测队列积压",
  "mysql connections high": "主数据库连接数过高",
  "data disk usage warning": "数据磁盘空间告警",
  "websocket 4408 slow consumers": "实时通道慢消费者断连",
  "algorithm platform test alert": "平台测试告警",
};

function hasChineseChars(text: string): boolean {
  return /[\u4e00-\u9fff]/.test(text);
}

export function localizeBackupErrorZh(error: string | null | undefined): string {
  const trimmed = error?.trim() ?? "";
  if (!trimmed) {
    return "备份状态文件无效";
  }
  const lower = trimmed.toLowerCase();
  if (lower === "unparseable" || lower.includes("jsondecodeerror")) {
    return "备份状态文件格式无法解析";
  }
  if (lower.includes("root must be an object")) {
    return "备份状态文件根结构必须为对象";
  }
  if (lower.includes("missing valid utc timestamp")) {
    return "备份状态文件缺少有效时间戳";
  }
  if (hasChineseChars(trimmed)) {
    return trimmed;
  }
  return "备份状态文件格式无效";
}

function localizeHealthReasonZh(reason: string): string {
  const trimmed = reason.trim();
  if (!trimmed) {
    return "服务异常";
  }
  const lower = trimmed.toLowerCase();
  if (lower === "judge-engine or judge-sandbox is not ready") {
    return "评测引擎或沙箱未就绪";
  }
  if (lower.includes("timed out") || lower.includes("timeout")) {
    return "请求超时";
  }
  if (lower.includes("connection refused") || lower.includes("connect")) {
    return "服务连接失败";
  }
  if (lower.includes("not ready") || lower.includes("unhealthy")) {
    return "服务未就绪";
  }
  if (lower.includes("permission denied")) {
    return "访问权限不足";
  }
  if (lower.includes("no such file") || lower.includes("not found")) {
    return "目标路径不存在";
  }
  if (hasChineseChars(trimmed)) {
    return trimmed;
  }
  return "检查异常";
}

function localizeBackupAgeTokenZh(token: string): string {
  const trimmed = token.trim();
  const hoursMatch = trimmed.match(/^([0-9.]+)h$/i);
  if (hoursMatch) {
    return `最近备份距今 ${hoursMatch[1]} 小时`;
  }
  const lower = trimmed.toLowerCase();
  if (lower === "stale") return "最近备份已过期";
  if (lower === "missing") return "尚未发现备份文件";
  if (lower === "invalid") return "备份状态文件无效";
  if (lower === "ok") return "最近备份正常";
  return hasChineseChars(trimmed) ? trimmed : "状态未知";
}

export function localizeSystemAlertTitleZh(
  rule: string,
  fallbackTitle?: string | null,
): string {
  const normalizedRule = rule.trim().toLowerCase();
  if (ALERT_RULE_TITLES_ZH[normalizedRule]) {
    return ALERT_RULE_TITLES_ZH[normalizedRule];
  }
  const trimmedTitle = fallbackTitle?.trim() ?? "";
  if (trimmedTitle) {
    const mapped = ALERT_ENGLISH_TITLES_ZH[trimmedTitle.toLowerCase()];
    if (mapped) {
      return mapped;
    }
    if (hasChineseChars(trimmedTitle)) {
      return trimmedTitle;
    }
  }
  return "系统监控告警";
}

export function localizeSystemAlertSummaryZh(
  summary: string | null | undefined,
  rule?: string | null,
): string {
  const trimmed = summary?.trim() ?? "";
  if (!trimmed) {
    return "—";
  }

  const resolvedMatch = trimmed.match(/^Resolved:\s*(.+)$/i);
  if (resolvedMatch) {
    return `已恢复：${localizeSystemAlertSummaryZh(resolvedMatch[1], rule)}`;
  }

  let m: RegExpMatchArray | null;

  // 1. redis_cache_evictions
  m = trimmed.match(/^redis-cache evicted (\d+) key\(s\) since last check$/i);
  if (m) {
    return `上次检查以来缓存服务淘汰了 ${m[1]} 个键`;
  }
  if (/^No redis-cache evictions detected$/i.test(trimmed)) {
    return "未检测到缓存键淘汰";
  }

  // 2. redis_mq_memory_high
  if (/^redis-mq maxmemory is unlimited or unavailable$/i.test(trimmed)) {
    return "消息队列未限制最大内存或指标暂不可用";
  }
  m = trimmed.match(/^redis-mq memory usage is ([0-9.]+)%\s*\(>=\s*([0-9.]+)%\)$/i);
  if (m) {
    return `消息队列内存使用率达到 ${m[1]}%（≥ ${m[2]}% 阈值）`;
  }
  m = trimmed.match(/^redis-mq memory usage is ([0-9.]+)%$/i);
  if (m) {
    return `消息队列当前内存使用率为 ${m[1]}%`;
  }

  // 3. judge_dlq_growth
  m = trimmed.match(/^judge:jobs:dlq grew by (\d+) entry\(ies\)\s*\(total (\d+)\)$/i);
  if (m) {
    return `评测死信队列新增 ${m[1]} 条任务（累计 ${m[2]} 条）`;
  }
  m = trimmed.match(/^No new judge DLQ entries\s*\(total (\d+)\)$/i);
  if (m) {
    return `评测死信队列无新增任务（累计 ${m[1]} 条）`;
  }

  // 4. judge_sandbox_unreachable_or_se_rate
  m = trimmed.match(/^Judge sandbox\/engine unhealthy:\s*(.+)$/i);
  if (m) {
    const localized = localizeHealthReasonZh(m[1]);
    return localized === "评测引擎或沙箱未就绪" ? localized : `评测引擎或沙箱异常（${localized}）`;
  }
  m = trimmed.match(
    /^5-minute submission SE rate is ([0-9.]+)%\s*\((\d+)\/(\d+)\s*>\s*([0-9.]+)%\)$/i,
  );
  if (m) {
    return `近 5 分钟提交 SE 率达到 ${m[1]}%（${m[2]}/${m[3]}，超过 ${m[4]}% 阈值）`;
  }
  m = trimmed.match(/^Judge sandbox healthy;\s*5m SE rate ([0-9.]+)%\s*\((\d+)\/(\d+)\)$/i);
  if (m) {
    return `评测沙箱正常；近 5 分钟 SE 率 ${m[1]}%（${m[2]}/${m[3]}）`;
  }

  // 5 & 10. data_disk_critical / data_disk_warn
  m = trimmed.match(/^Disk check unavailable:\s*(.+)$/i);
  if (m) {
    return `磁盘状态检查暂不可用（${localizeHealthReasonZh(m[1])}）`;
  }
  m = trimmed.match(/^(.+?)\s+disk usage is ([0-9.]+)%\s*\(>\s*([0-9.]+)%\)$/i);
  if (m) {
    return `${m[1]} 磁盘使用率达到 ${m[2]}%（超过 ${m[3]}% 阈值）`;
  }
  m = trimmed.match(/^(.+?)\s+disk usage is ([0-9.]+)%$/i);
  if (m) {
    return `${m[1]} 当前磁盘使用率为 ${m[2]}%`;
  }

  // 6. backup_stale
  if (/^Backup alerting disabled \(not yet run\)$/i.test(trimmed)) {
    return "备份告警未启用（尚未执行备份）";
  }
  m = trimmed.match(/^Backup alerting disabled \(last backup age ([^)]+)\)$/i);
  if (m) {
    return `备份告警未启用（${localizeBackupAgeTokenZh(m[1])}）`;
  }
  m = trimmed.match(/^Backup status file (.+?) is missing$/i);
  if (m) {
    return `备份状态文件 ${m[1]} 缺失`;
  }
  m = trimmed.match(/^Backup status file is invalid:\s*(.+)$/i);
  if (m) {
    return `备份状态文件无效（${localizeBackupErrorZh(m[1])}）`;
  }
  m = trimmed.match(/^Last successful backup is ([0-9.]+)h old\s*\(>\s*([0-9.]+)h\)$/i);
  if (m) {
    return `最近一次成功备份距今 ${m[1]} 小时（超过 ${m[2]} 小时阈值）`;
  }
  m = trimmed.match(/^Last successful backup is ([0-9.]+)h old$/i);
  if (m) {
    return `最近一次成功备份距今 ${m[1]} 小时`;
  }

  // 7. judge_high_lane_latency
  m = trimmed.match(
    /^judge:jobs:high oldest pending entry is ([0-9.]+)s old\s*\(>\s*([0-9.]+)s\)$/i,
  );
  if (m) {
    return `高优评测队列最长等待已达 ${m[1]} 秒（超过 ${m[2]} 秒阈值）`;
  }
  m = trimmed.match(/^judge:jobs:high oldest pending entry age is ([0-9.]+)s$/i);
  if (m) {
    return `高优评测队列当前最长等待 ${m[1]} 秒`;
  }

  // 8. judge_normal_backlog
  m = trimmed.match(/^judge:jobs:normal backlog is (\d+)\s*\(>\s*(\d+)\)\s*for\s*([0-9.]+)s$/i);
  if (m) {
    return `普通评测队列积压 ${m[1]} 条（超过 ${m[2]} 条，已持续 ${m[3]} 秒）`;
  }
  m = trimmed.match(
    /^judge:jobs:normal backlog is (\d+)\s*\(sustained ([0-9.]+)s\s*<\s*([0-9.]+)s\)$/i,
  );
  if (m) {
    return `普通评测队列积压 ${m[1]} 条（已持续 ${m[2]} 秒，低于 ${m[3]} 秒触发阈值）`;
  }
  m = trimmed.match(/^judge:jobs:normal backlog is (\d+)$/i);
  if (m) {
    return `普通评测队列当前积压 ${m[1]} 条`;
  }

  // 9. mysql_connections_high
  if (/^MySQL connection metrics unavailable$/i.test(trimmed)) {
    return "主数据库连接指标暂不可用";
  }
  m = trimmed.match(/^MySQL connections at ([0-9.]+)%\s*\((\d+)\/(\d+)\s*>\s*([0-9.]+)%\)$/i);
  if (m) {
    return `主数据库连接占用率达到 ${m[1]}%（${m[2]}/${m[3]}，超过 ${m[4]}% 阈值）`;
  }
  m = trimmed.match(/^MySQL connections at ([0-9.]+)%$/i);
  if (m) {
    return `主数据库当前连接占用率为 ${m[1]}%`;
  }

  // 11. ws_4408_slow_consumer
  m = trimmed.match(
    /^WebSocket 4408 slow-consumer disconnects reached (\d+) in 5m\s*\(>=\s*(\d+),\s*total (\d+)\)$/i,
  );
  if (m) {
    return `近 5 分钟慢消费者断连（4408）达到 ${m[1]} 次（≥ ${m[2]} 次阈值，累计 ${m[3]} 次）`;
  }
  m = trimmed.match(
    /^WebSocket 4408 slow-consumer disconnects:\s*(\d+) in 5m\s*\(threshold\s*>=\s*(\d+),\s*total (\d+)\)$/i,
  );
  if (m) {
    return `近 5 分钟慢消费者断连（4408）为 ${m[1]} 次（阈值 ≥ ${m[2]} 次，累计 ${m[3]} 次）`;
  }

  // 12. test_webhook
  m = trimmed.match(/^Manual test alert triggered by (.+)$/i);
  if (m) {
    return `由 ${m[1]} 手动触发的测试告警`;
  }

  if (hasChineseChars(trimmed)) {
    return trimmed;
  }

  const ruleTitle = rule ? ALERT_RULE_TITLES_ZH[rule.trim().toLowerCase()] : undefined;
  return ruleTitle ? `${ruleTitle}状态已更新` : "系统监控状态已更新";
}

export function localizeSystemAlertValueZh(value: string | null | undefined): string {
  const trimmed = value?.trim() ?? "";
  if (!trimmed) {
    return "—";
  }
  const lower = trimmed.toLowerCase();
  if (lower === "disabled") return "未启用";
  if (lower === "missing") return "缺失";
  if (lower === "invalid") return "无效";
  if (lower === "unhealthy") return "异常";
  if (lower === "n/a") return "暂无数据";

  const deltaTotal = trimmed.match(/^delta=(\d+)\s*\(total=(\d+)\)$/i);
  if (deltaTotal) {
    return `新增 ${deltaTotal[1]}（累计 ${deltaTotal[2]}）`;
  }
  const deltaOnly = trimmed.match(/^delta=(\d+)$/i);
  if (deltaOnly) {
    return `新增 ${deltaOnly[1]}`;
  }
  return trimmed;
}

export function localizeWebhookFormatZh(format: string | null | undefined): string {
  const lower = format?.trim().toLowerCase() ?? "";
  if (lower === "feishu") return "飞书";
  if (lower === "dingtalk") return "钉钉";
  if (lower === "wecom") return "企业微信";
  if (lower === "slack") return "Slack";
  if (lower === "json") return "JSON";
  return format || "默认";
}
