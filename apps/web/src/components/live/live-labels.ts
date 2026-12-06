import {
  formatStageDisplayLabel,
  type BoardWorkspaceMode,
  type LiveBroadcastStage,
  type StageMode,
  type WsConnectionStatus,
} from "@/lib/live-session-domain";
import type { AnnotationColor } from "@/lib/workspace-seams";

export const STAGE_MODE_LABELS_ZH: Record<StageMode, string> = {
  idle: "待机（等待发布）",
  whiteboard: "互动白板",
  showcase_code: "代码演示",
  split: "分屏（代码 + 白板）",
};

export const STAGE_MODE_SHORT_ZH: Record<StageMode, string> = {
  idle: "待机",
  whiteboard: "互动白板",
  showcase_code: "代码演示",
  split: "分屏",
};

export const WORKSPACE_MODE_LABELS_ZH: Record<BoardWorkspaceMode, string> = {
  grid: "代码网格",
  whiteboard: "互动白板",
  split: "分屏",
};

export const WS_STATUS_LABELS_ZH: Record<WsConnectionStatus, string> = {
  idle: "未连接",
  connecting: "连接中",
  connected: "已连接",
  reconnecting: "重连中",
  closed: "已断开",
};

export const ANNOTATION_COLOR_LABELS_ZH: Record<AnnotationColor, string> = {
  amber: "琥珀黄",
  red: "警示红",
  blue: "海蔚蓝",
  green: "翡翠绿",
  purple: "紫罗兰",
  rose: "玫红色",
  sky: "天青蓝",
  emerald: "碧玉绿",
};

export const ANNOTATION_COLOR_HEX: Record<AnnotationColor, string> = {
  amber: "#f59e0b",
  red: "#ef4444",
  blue: "#3b82f6",
  green: "#22c55e",
  purple: "#a855f7",
  rose: "#f43f5e",
  sky: "#0ea5e9",
  emerald: "#10b981",
};

export function formatWsStatusZh(status: WsConnectionStatus): string {
  return WS_STATUS_LABELS_ZH[status] ?? "未连接";
}

export function formatStageModeZh(mode: StageMode): string {
  return STAGE_MODE_LABELS_ZH[mode] ?? "待机";
}

export function formatStageModeShortZh(mode: StageMode): string {
  return STAGE_MODE_SHORT_ZH[mode] ?? "待机";
}

export function formatWorkspaceModeZh(mode: BoardWorkspaceMode): string {
  return WORKSPACE_MODE_LABELS_ZH[mode] ?? "代码网格";
}

export function formatWhiteboardPageTitleZh(
  title: string | null | undefined,
  fallbackIndex = 1,
): string {
  const trimmed = title?.trim() ?? "";
  if (!trimmed) {
    return `第 ${fallbackIndex} 页`;
  }
  const match = /^Page\s+(\d+)$/i.exec(trimmed);
  if (match) {
    return `第 ${match[1]} 页`;
  }
  return trimmed;
}

export function formatStageAuthorLabelZh(stage: LiveBroadcastStage): string {
  if (stage.mode === "idle") {
    return "等待发布";
  }
  if (stage.mode === "whiteboard") {
    return "互动白板";
  }
  if (stage.anonymous) {
    const raw = formatStageDisplayLabel(stage);
    const num = raw.split("#")[1]?.trim();
    return num ? `匿名学生 #${num}` : "匿名学生 #1";
  }
  return (
    stage.student_display_label?.trim() ||
    stage.student_display_name?.trim() ||
    (stage.student_id !== null ? `学生 #${stage.student_id}` : "学生")
  );
}

export function formatEndReasonZh(reason: string | null | undefined): string {
  switch (reason) {
    case "manual":
      return "教师已结束";
    case "idle_timeout":
      return "超时自动结束";
    case "teacher_disconnect":
    case "teacher_offline":
      return "教师离线自动结束";
    default:
      return reason && /[\u4e00-\u9fff]/.test(reason) ? reason : "课堂已结束";
  }
}

export function formatForceStopReasonZh(reason: string | null | undefined): string {
  if (!reason) {
    return "教师操作";
  }
  if (/[\u4e00-\u9fff]/.test(reason)) {
    return reason;
  }
  if (reason === "teacher_force_stop" || reason === "manual") {
    return "教师操作";
  }
  if (reason.includes("exam")) {
    return "考试模式限制";
  }
  return "教师操作";
}

export function formatAttendanceStatusZh(status: string): {
  label: string;
  tone: "green" | "neutral" | "orange";
} {
  const normalized = status.toLowerCase();
  if (normalized === "open" || normalized === "active") {
    return { label: "进行中", tone: "green" };
  }
  if (normalized === "closed" || normalized === "ended") {
    return { label: "已结束", tone: "neutral" };
  }
  return { label: "点名中", tone: "orange" };
}

export function formatCustomRunPhaseStatusZh(status: string): string {
  const normalized = status.toLowerCase();
  if (normalized === "queued" || normalized === "pending") return "排队中";
  if (normalized === "compiling") return "编译中";
  if (normalized === "running") return "运行中";
  if (normalized === "completed") return "已完成";
  return status;
}

export function formatSnapshotTypeZh(snapshotType: "manual" | "auto_end"): {
  label: string;
  tone: "blue" | "neutral";
} {
  return snapshotType === "manual"
    ? { label: "手动保存", tone: "blue" }
    : { label: "结课自动保存", tone: "neutral" };
}
