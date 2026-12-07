import assert from "node:assert/strict";
import test from "node:test";

import {
  describeBackupFreshness,
  formatBytesCompact,
  localizeBackupErrorZh,
  localizeSystemAlertSummaryZh,
  localizeSystemAlertTitleZh,
  localizeSystemAlertValueZh,
  localizeWebhookFormatZh,
  progressBarTone,
  sortSystemAlerts,
} from "../src/lib/system-health-domain.ts";
import type { SystemAlertItem } from "../src/lib/types.ts";

test("sortSystemAlerts orders firing critical first, then firing warn, then ok rules", () => {
  const base = {
    title: "Rule",
    summary: "Summary",
    value: "0",
    threshold: "t",
    last_evaluated_at: "2026-12-04T00:00:00Z",
    last_fired_at: null,
    cooldown_active: false,
    cooldown_until: null,
  };
  const items: SystemAlertItem[] = [
    { ...base, rule: "z_ok_warn", severity: "warn", status: "ok" },
    { ...base, rule: "b_firing_warn", severity: "warn", status: "firing" },
    { ...base, rule: "a_ok_critical", severity: "critical", status: "ok" },
    { ...base, rule: "c_firing_critical", severity: "critical", status: "firing" },
  ];

  const sorted = sortSystemAlerts(items);
  assert.deepEqual(
    sorted.map((item) => item.rule),
    ["c_firing_critical", "b_firing_warn", "a_ok_critical", "z_ok_warn"],
  );
});

test("describeBackupFreshness handles missing, stale, invalid, and ok backups", () => {
  const missingDisabled = describeBackupFreshness({
    exists: false,
    alert_enabled: false,
    max_age_hours: 26,
    status: "missing",
    last_success_at: null,
    age_hours: null,
    snapshot_id: null,
    error: null,
  });
  assert.equal(missingDisabled.label, "NOT YET RUN");
  assert.equal(missingDisabled.headline, "Not yet run");

  const staleEnabled = describeBackupFreshness({
    exists: true,
    alert_enabled: true,
    max_age_hours: 26,
    status: "stale",
    last_success_at: "2026-12-01T00:00:00Z",
    age_hours: 48.5,
    snapshot_id: "snap_01",
    error: null,
  });
  assert.equal(staleEnabled.label, "STALE");
  assert.equal(staleEnabled.badgeClass, "badge-danger");
  assert.match(staleEnabled.headline, /48\.5h old/);
});

test("formatBytesCompact and progressBarTone produce expected display values", () => {
  assert.equal(formatBytesCompact(0), "0 B");
  assert.equal(formatBytesCompact(1536), "1.50 KiB");
  assert.equal(formatBytesCompact(null), "—");
  assert.equal(progressBarTone(80, 85, 92), "");
  assert.equal(progressBarTone(88, 85, 92), "warning");
  assert.equal(progressBarTone(95, 85, 92), "danger");
});

test("localizeSystemAlertTitleZh localizes all backend alert rule codes and English titles", () => {
  const cases: Array<[string, string, string]> = [
    ["redis_cache_evictions", "Redis Cache Evictions", "缓存键淘汰异常"],
    ["redis_mq_memory_high", "Redis MQ Memory High", "消息队列内存占用过高"],
    ["judge_dlq_growth", "Judge DLQ Growth", "评测死信队列增长"],
    [
      "judge_sandbox_unreachable_or_se_rate",
      "Judge Sandbox Unreachable or High SE Rate",
      "评测沙箱不可用或系统错误率过高",
    ],
    ["data_disk_critical", "Data Disk Usage Critical", "数据磁盘空间严重不足"],
    ["backup_stale", "Backup Freshness Stale", "备份时效过期"],
    ["judge_high_lane_latency", "Judge High-Lane Wait Latency", "高优评测队列等待超时"],
    ["judge_normal_backlog", "Judge Normal-Lane Backlog", "普通评测队列积压"],
    ["mysql_connections_high", "MySQL Connections High", "主数据库连接数过高"],
    ["data_disk_warn", "Data Disk Usage Warning", "数据磁盘空间告警"],
    ["ws_4408_slow_consumer", "WebSocket 4408 Slow Consumers", "实时通道慢消费者断连"],
    ["test_webhook", "Algorithm Platform Test Alert", "平台测试告警"],
  ];

  for (const [rule, rawTitle, expected] of cases) {
    assert.equal(localizeSystemAlertTitleZh(rule, rawTitle), expected);
    assert.equal(localizeSystemAlertTitleZh("unknown_rule", rawTitle), expected);
  }

  assert.equal(localizeSystemAlertTitleZh("unknown_rule", "Some Unmapped English Title"), "系统监控告警");
  assert.equal(localizeSystemAlertTitleZh("unknown_rule", "自定义中文告警"), "自定义中文告警");
});

test("localizeSystemAlertSummaryZh translates every backend alert summary without leaking English prose", () => {
  const cases: Array<[string, string, string]> = [
    [
      "redis_cache_evictions",
      "redis-cache evicted 1 key(s) since last check",
      "上次检查以来缓存服务淘汰了 1 个键",
    ],
    ["redis_cache_evictions", "No redis-cache evictions detected", "未检测到缓存键淘汰"],
    [
      "redis_mq_memory_high",
      "redis-mq maxmemory is unlimited or unavailable",
      "消息队列未限制最大内存或指标暂不可用",
    ],
    [
      "redis_mq_memory_high",
      "redis-mq memory usage is 84.5% (>= 80%)",
      "消息队列内存使用率达到 84.5%（≥ 80% 阈值）",
    ],
    ["redis_mq_memory_high", "redis-mq memory usage is 12.3%", "消息队列当前内存使用率为 12.3%"],
    [
      "judge_dlq_growth",
      "judge:jobs:dlq grew by 3 entry(ies) (total 7)",
      "评测死信队列新增 3 条任务（累计 7 条）",
    ],
    ["judge_dlq_growth", "No new judge DLQ entries (total 0)", "评测死信队列无新增任务（累计 0 条）"],
    [
      "judge_sandbox_unreachable_or_se_rate",
      "Judge sandbox/engine unhealthy: judge-engine or judge-sandbox is not ready",
      "评测引擎或沙箱未就绪",
    ],
    [
      "judge_sandbox_unreachable_or_se_rate",
      "5-minute submission SE rate is 12.5% (2/16 > 5%)",
      "近 5 分钟提交 SE 率达到 12.5%（2/16，超过 5% 阈值）",
    ],
    [
      "judge_sandbox_unreachable_or_se_rate",
      "Judge sandbox healthy; 5m SE rate 0.0% (0/0)",
      "评测沙箱正常；近 5 分钟 SE 率 0.0%（0/0）",
    ],
    [
      "data_disk_critical",
      "/data disk usage is 94.2% (> 92%)",
      "/data 磁盘使用率达到 94.2%（超过 92% 阈值）",
    ],
    ["data_disk_warn", "/data disk usage is 41.3%", "/data 当前磁盘使用率为 41.3%"],
    [
      "data_disk_warn",
      "Disk check unavailable: Permission denied",
      "磁盘状态检查暂不可用（访问权限不足）",
    ],
    [
      "backup_stale",
      "Backup alerting disabled (not yet run)",
      "备份告警未启用（尚未执行备份）",
    ],
    [
      "backup_stale",
      "Backup alerting disabled (last backup age 12.5h)",
      "备份告警未启用（最近备份距今 12.5 小时）",
    ],
    [
      "backup_stale",
      "Backup status file /backups/last_success.json is missing",
      "备份状态文件 /backups/last_success.json 缺失",
    ],
    [
      "backup_stale",
      "Backup status file is invalid: Backup status JSON missing valid UTC timestamp",
      "备份状态文件无效（备份状态文件缺少有效时间戳）",
    ],
    [
      "backup_stale",
      "Last successful backup is 30.2h old (> 26h)",
      "最近一次成功备份距今 30.2 小时（超过 26 小时阈值）",
    ],
    ["backup_stale", "Last successful backup is 4.0h old", "最近一次成功备份距今 4.0 小时"],
    [
      "judge_high_lane_latency",
      "judge:jobs:high oldest pending entry is 22.4s old (> 15s)",
      "高优评测队列最长等待已达 22.4 秒（超过 15 秒阈值）",
    ],
    [
      "judge_high_lane_latency",
      "judge:jobs:high oldest pending entry age is 0.0s",
      "高优评测队列当前最长等待 0.0 秒",
    ],
    [
      "judge_normal_backlog",
      "judge:jobs:normal backlog is 65 (> 50) for 180s",
      "普通评测队列积压 65 条（超过 50 条，已持续 180 秒）",
    ],
    [
      "judge_normal_backlog",
      "judge:jobs:normal backlog is 55 (sustained 45s < 120s)",
      "普通评测队列积压 55 条（已持续 45 秒，低于 120 秒触发阈值）",
    ],
    ["judge_normal_backlog", "judge:jobs:normal backlog is 0", "普通评测队列当前积压 0 条"],
    [
      "mysql_connections_high",
      "MySQL connection metrics unavailable",
      "主数据库连接指标暂不可用",
    ],
    [
      "mysql_connections_high",
      "MySQL connections at 85.0% (85/100 > 80%)",
      "主数据库连接占用率达到 85.0%（85/100，超过 80% 阈值）",
    ],
    ["mysql_connections_high", "MySQL connections at 6.0%", "主数据库当前连接占用率为 6.0%"],
    [
      "ws_4408_slow_consumer",
      "WebSocket 4408 slow-consumer disconnects reached 6 in 5m (>= 5, total 12)",
      "近 5 分钟慢消费者断连（4408）达到 6 次（≥ 5 次阈值，累计 12 次）",
    ],
    [
      "ws_4408_slow_consumer",
      "WebSocket 4408 slow-consumer disconnects: 0 in 5m (threshold >= 5, total 0)",
      "近 5 分钟慢消费者断连（4408）为 0 次（阈值 ≥ 5 次，累计 0 次）",
    ],
    ["test_webhook", "Manual test alert triggered by admin", "由 admin 手动触发的测试告警"],
    [
      "redis_cache_evictions",
      "Resolved: No redis-cache evictions detected",
      "已恢复：未检测到缓存键淘汰",
    ],
  ];

  for (const [rule, rawSummary, expected] of cases) {
    assert.equal(localizeSystemAlertSummaryZh(rawSummary, rule), expected);
  }

  assert.equal(
    localizeSystemAlertSummaryZh("Unknown raw English prose", "redis_cache_evictions"),
    "缓存键淘汰异常状态已更新",
  );
  assert.equal(localizeSystemAlertSummaryZh("", "redis_cache_evictions"), "—");
});

test("localizeSystemAlertValueZh, localizeBackupErrorZh, and localizeWebhookFormatZh localize technical tokens", () => {
  assert.equal(localizeSystemAlertValueZh("disabled"), "未启用");
  assert.equal(localizeSystemAlertValueZh("missing"), "缺失");
  assert.equal(localizeSystemAlertValueZh("invalid"), "无效");
  assert.equal(localizeSystemAlertValueZh("unhealthy"), "异常");
  assert.equal(localizeSystemAlertValueZh("n/a"), "暂无数据");
  assert.equal(localizeSystemAlertValueZh("delta=1"), "新增 1");
  assert.equal(localizeSystemAlertValueZh("delta=2 (total=9)"), "新增 2（累计 9）");
  assert.equal(localizeSystemAlertValueZh("42.0%"), "42.0%");

  assert.equal(
    localizeBackupErrorZh("Backup status JSON root must be an object"),
    "备份状态文件根结构必须为对象",
  );
  assert.equal(localizeWebhookFormatZh("feishu"), "飞书");
  assert.equal(localizeWebhookFormatZh("json"), "JSON");
});
