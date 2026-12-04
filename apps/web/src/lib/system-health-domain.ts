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
