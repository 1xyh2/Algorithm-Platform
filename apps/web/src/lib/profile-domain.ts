import type { AttendanceRecordStatus } from "@/lib/attendance-types";
import type { SubmissionStatus, SubmissionVerdict } from "@/lib/submission-domain";
import type { ClassStatus, UserRole, UserStatus, UserSummary } from "@/lib/types";
import type { WorkspaceLanguage } from "@/lib/workspace-domain";

export const PROFILE_BIO_MAX_LENGTH = 200;
export const PROFILE_AVATAR_URL_MAX_LENGTH = 512;

export interface ProfileClassRef {
  id: number;
  name: string;
  status: ClassStatus;
}

export interface ProfileAttendanceCounts {
  present: number;
  late: number;
  excused: number;
  absent: number;
  total_sessions: number;
  attendance_rate: number | null;
}

export interface ProfileClassAttendanceSummary extends ProfileAttendanceCounts {
  class_id: number;
  class_name: string;
  class_status: ClassStatus;
}

export interface ProfileAttendanceCalendarItem {
  session_id: number;
  class_id: number;
  class_name: string;
  session_title: string | null;
  local_date: string;
  opens_at: string;
  status: AttendanceRecordStatus;
  checked_in_at: string | null;
  note: string | null;
}

export interface ProfileAttendanceOverview {
  selected_class_id: number | null;
  summary: ProfileAttendanceCounts;
  by_class: ProfileClassAttendanceSummary[];
  calendar: ProfileAttendanceCalendarItem[];
}

export interface ProfileDifficultyBreakdown {
  easy: number;
  medium: number;
  hard: number;
}

export interface ProfileTopicMasteryItem {
  category_id: number;
  slug: string;
  name: string;
  solved_count: number;
}

export interface ProfileDailyCheckinBadge {
  total_days: number;
  current_streak: number;
  checked_in_today: boolean;
  last_checkin_date: string | null;
}

export interface ProfilePracticeOverview {
  distinct_ac_count: number;
  attempted_count: number;
  difficulty_breakdown: ProfileDifficultyBreakdown;
  heatmap_365d: Record<string, number>;
  heatmap_start_date: string;
  heatmap_end_date: string;
  total_submissions_365d: number;
  topic_tag_mastery: ProfileTopicMasteryItem[];
  daily_checkin_badge: ProfileDailyCheckinBadge;
}

export interface ProfileRecentSubmissionItem {
  submission_id: number;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  problem_status: string;
  problem_visibility: string;
  can_view_problem_statement: boolean;
  can_view_submission_detail: boolean;
  language: string;
  status: SubmissionStatus;
  verdict: SubmissionVerdict | null;
  raw_score: number | null;
  max_score: number | null;
  time_ms: number | null;
  memory_kb: number | null;
  passed_cases: number;
  total_cases: number;
  created_at: string;
}

export interface ProfileContestHistoryItem {
  contest_id: number;
  title: string;
  scoring_mode: "cf" | "icpc" | "oi" | "ioi" | string;
  start_at: string;
  final_score: number;
  solved_count: number;
  penalty: number;
  final_rank: number | null;
  total_participants: number;
  percentile: number | null;
  is_exam_mode: boolean;
  rank_hidden: boolean;
  proctor_alert_count?: number | null;
}

export interface ProfilePercentileTrendPoint {
  contest_id: number;
  title: string;
  start_at: string;
  final_rank: number;
  total_participants: number;
  percentile: number;
}

export interface ProfileAssignmentProgressItem {
  assignment_id: number;
  title: string;
  due_at: string | null;
  hard_deadline: boolean;
  is_overdue: boolean;
  completed_on_time: number;
  completed_late: number;
  total_problems: number;
  completion_rate: number;
}

export interface ProfileExamProctorAlertItem {
  contest_id: number;
  contest_title: string;
  switched_at: string;
  old_ip: string | null;
  new_ip: string | null;
  acknowledged_by: number | null;
  acknowledged_at: string | null;
}

export interface ProfileAnalyticsResponse {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  org_id: number | null;
  org_name: string | null;
  org_timezone: string;
  avatar_url: string | null;
  preferred_language: string;
  bio: string | null;
  classes: ProfileClassRef[];
  is_self: boolean;
  can_manage: boolean;
  manage_class_id: number | null;
  attendance: ProfileAttendanceOverview;
  practice: ProfilePracticeOverview;
  recent_submissions: ProfileRecentSubmissionItem[];
  contest_history: ProfileContestHistoryItem[];
  percentile_trend: ProfilePercentileTrendPoint[];
  assignment_progress: ProfileAssignmentProgressItem[];
  exam_proctor_alerts?: ProfileExamProctorAlertItem[] | null;
}

export interface SelfProfileUpdatePayload {
  avatar_url?: string | null;
  preferred_language?: WorkspaceLanguage;
  bio?: string | null;
  current_password?: string;
  new_password?: string;
}

export interface SelfProfileUpdateResponse {
  user: UserSummary;
  password_changed: boolean;
  revoked_sessions: number;
}

export interface HeatmapCell {
  date: string | null;
  count: number;
  level: 0 | 1 | 2 | 3 | 4;
}

export interface HeatmapWeekColumn {
  weekIndex: number;
  days: HeatmapCell[];
}

const SAFE_ASSET_PATH_RE = /^\/api\/v1\/assets\/[A-Za-z0-9._/@:%+-]+$/;
const CONTROL_OR_SPACE_RE = /[\u0000-\u0020\u007F]/;
const BIO_CONTROL_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/;

export function validateClientAvatarUrl(raw: string): string | null {
  const cleaned = raw.trim();
  if (!cleaned) {
    return null;
  }
  if (cleaned.length > PROFILE_AVATAR_URL_MAX_LENGTH) {
    return `Avatar URL must be at most ${PROFILE_AVATAR_URL_MAX_LENGTH} characters.`;
  }
  if (CONTROL_OR_SPACE_RE.test(cleaned)) {
    return "Avatar URL cannot contain whitespace or control characters.";
  }
  if (cleaned.startsWith("/")) {
    if (cleaned.startsWith("//") || cleaned.includes("..") || cleaned.includes("\\")) {
      return "Relative avatar URL must point to /api/v1/assets/...";
    }
    if (!SAFE_ASSET_PATH_RE.test(cleaned)) {
      return "Relative avatar URL must point to /api/v1/assets/...";
    }
    return null;
  }
  try {
    const parsed = new URL(cleaned);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "Avatar URL must use http://, https://, or /api/v1/assets/...";
    }
    if (!parsed.hostname || parsed.username || parsed.password) {
      return "Avatar URL must include a valid host without embedded credentials.";
    }
    return null;
  } catch {
    return "Avatar URL must be a valid http(s) URL or /api/v1/assets/... path.";
  }
}

export function validateClientBio(raw: string): string | null {
  const cleaned = raw.trim();
  if (BIO_CONTROL_RE.test(cleaned)) {
    return "Bio cannot contain control characters.";
  }
  if (cleaned.length > PROFILE_BIO_MAX_LENGTH) {
    return `Bio must be at most ${PROFILE_BIO_MAX_LENGTH} characters.`;
  }
  return null;
}

export function heatmapLevelForCount(count: number): 0 | 1 | 2 | 3 | 4 {
  if (count <= 0) {
    return 0;
  }
  if (count === 1) {
    return 1;
  }
  if (count <= 3) {
    return 2;
  }
  if (count <= 6) {
    return 3;
  }
  return 4;
}

function parseIsoDateUtc(isoDate: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  if (!match) {
    return null;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(Date.UTC(year, month - 1, day));
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month - 1 ||
    date.getUTCDate() !== day
  ) {
    return null;
  }
  return date;
}

function formatIsoDateUtc(date: Date): string {
  const y = String(date.getUTCFullYear()).padStart(4, "0");
  const m = String(date.getUTCMonth() + 1).padStart(2, "0");
  const d = String(date.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function buildHeatmapWeeks(
  startDateIso: string,
  endDateIso: string,
  counts: Readonly<Record<string, number>>,
): HeatmapWeekColumn[] {
  const start = parseIsoDateUtc(startDateIso);
  const end = parseIsoDateUtc(endDateIso);
  if (!start || !end || start.getTime() > end.getTime()) {
    return [];
  }

  const weeks: HeatmapWeekColumn[] = [];
  let currentDays: HeatmapCell[] = [];
  const startWeekday = start.getUTCDay();
  for (let pad = 0; pad < startWeekday; pad += 1) {
    currentDays.push({ date: null, count: 0, level: 0 });
  }

  const cursor = new Date(start.getTime());
  while (cursor.getTime() <= end.getTime()) {
    const key = formatIsoDateUtc(cursor);
    const count = Math.max(0, Math.floor(counts[key] ?? 0));
    currentDays.push({
      date: key,
      count,
      level: heatmapLevelForCount(count),
    });
    if (currentDays.length === 7) {
      weeks.push({ weekIndex: weeks.length, days: currentDays });
      currentDays = [];
    }
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }

  if (currentDays.length > 0) {
    while (currentDays.length < 7) {
      currentDays.push({ date: null, count: 0, level: 0 });
    }
    weeks.push({ weekIndex: weeks.length, days: currentDays });
  }

  return weeks;
}

export function computeDifficultySharePercent(count: number, total: number): number {
  if (total <= 0 || count <= 0) {
    return 0;
  }
  return Math.min(100, Math.round((count / total) * 100));
}

export function buildAvatarInitials(displayName: string, username: string): string {
  const source = (displayName || username || "?").trim();
  const parts = source.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  }
  return source.slice(0, 2).toUpperCase();
}

export function formatContestPercentile(
  percentile: number | null,
  rankHidden: boolean,
): string {
  if (rankHidden) {
    return "Hidden (Exam Mode)";
  }
  if (percentile === null || !Number.isFinite(percentile)) {
    return "—";
  }
  return `Top ${percentile.toFixed(1)}%`;
}

export function computeProgressBarPercent(rate: number): number {
  if (!Number.isFinite(rate) || rate <= 0) {
    return 0;
  }
  return Math.min(100, Math.max(0, Math.round(rate * 100)));
}

export interface PercentileTrendChartDot {
  contest_id: number;
  title: string;
  start_at: string;
  final_rank: number;
  total_participants: number;
  percentile: number;
  x: number;
  y: number;
}

export interface PercentileTrendGridLine {
  label: string;
  value: number;
  y: number;
}

export interface PercentileTrendChartModel {
  width: number;
  height: number;
  padLeft: number;
  padRight: number;
  padTop: number;
  padBottom: number;
  gridLines: PercentileTrendGridLine[];
  polylinePoints: string;
  dots: PercentileTrendChartDot[];
}

export function buildPercentileTrendChartModel(
  points: readonly ProfilePercentileTrendPoint[],
  width = 640,
  height = 176,
): PercentileTrendChartModel {
  const padLeft = 56;
  const padRight = 24;
  const padTop = 18;
  const padBottom = 28;
  const plotW = Math.max(1, width - padLeft - padRight);
  const plotH = Math.max(1, height - padTop - padBottom);

  const yForPercentile = (pct: number): number => {
    const clamped = Math.min(100, Math.max(0, pct));
    return Number((padTop + (clamped / 100) * plotH).toFixed(2));
  };

  const gridLines: PercentileTrendGridLine[] = [0, 25, 50, 75, 100].map((val) => ({
    label: `Top ${val}%`,
    value: val,
    y: yForPercentile(val),
  }));

  const dots: PercentileTrendChartDot[] = points.map((pt, idx) => {
    const x =
      points.length === 1
        ? Number((padLeft + plotW / 2).toFixed(2))
        : Number((padLeft + (idx / (points.length - 1)) * plotW).toFixed(2));
    const y = yForPercentile(pt.percentile);
    return {
      contest_id: pt.contest_id,
      title: pt.title,
      start_at: pt.start_at,
      final_rank: pt.final_rank,
      total_participants: pt.total_participants,
      percentile: pt.percentile,
      x,
      y,
    };
  });

  const polylinePoints = dots.map((dot) => `${dot.x},${dot.y}`).join(" ");

  return {
    width,
    height,
    padLeft,
    padRight,
    padTop,
    padBottom,
    gridLines,
    polylinePoints,
    dots,
  };
}
