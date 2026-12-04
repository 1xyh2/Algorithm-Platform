import type { ActingOrg, ClassStatus, UserRole, UserStatus } from "@/lib/types";

export type AttendanceSessionStatus = "open" | "closed";
export type AttendanceRecordStatus = "present" | "late" | "excused" | "absent";
export type FortuneLevel = "大吉" | "中吉" | "小吉" | "平" | "小凶" | "大凶";

export interface FortuneAdviceItem {
  title: string;
  detail: string;
}

export interface DailyFortune {
  level: FortuneLevel;
  good: FortuneAdviceItem[];
  bad: FortuneAdviceItem[];
}

export interface DailyCheckinStatus {
  checked_in: boolean;
  checkin_date: string;
  timezone: string;
  streak: number;
  total_checkins: number;
  checked_in_at: string | null;
  fortune: DailyFortune | null;
}

export interface DailyCheckinAction extends DailyCheckinStatus {
  already_checked_in: boolean;
}

export interface ActiveAttendanceSession {
  session_id: number;
  class_id: number;
  class_name: string;
  title: string | null;
  status: AttendanceSessionStatus;
  opens_at: string;
  closes_at: string;
  late_until: string;
  is_late_window: boolean;
  my_status: AttendanceRecordStatus;
  checked_in_at: string | null;
}

export interface StudentCheckinResponse {
  session_id: number;
  status: AttendanceRecordStatus;
  checked_in_at: string | null;
  already_checked_in: boolean;
}

export interface AttendanceCounts {
  present: number;
  late: number;
  excused: number;
  absent: number;
  total_students: number;
  attendance_rate: number | null;
}

export interface AttendanceRecordItem {
  id: number;
  session_id: number;
  student_id: number;
  username: string;
  display_name: string;
  student_status: UserStatus;
  status: AttendanceRecordStatus;
  checked_in_at: string | null;
  note: string | null;
  updated_by: number | null;
  updated_by_username: string | null;
  updated_at: string;
}

export interface AttendanceOverrideResponse {
  record: AttendanceRecordItem;
  audit_log_id: number;
}

export interface AttendanceAuditLogItem {
  id: number;
  session_id: number;
  record_id: number;
  student_id: number;
  student_username: string;
  student_display_name: string;
  actor_user_id: number;
  actor_username: string;
  actor_display_name: string;
  from_status: AttendanceRecordStatus;
  to_status: AttendanceRecordStatus;
  note: string | null;
  created_at: string;
}

export interface AttendanceSessionSummary {
  id: number;
  org_id: number;
  class_id: number;
  class_name: string;
  created_by: number;
  live_session_id: number | null;
  title: string | null;
  checkin_code: string;
  status: AttendanceSessionStatus;
  is_active_window: boolean;
  opens_at: string;
  closes_at: string;
  late_until: string;
  closed_at: string | null;
  counts: AttendanceCounts;
  created_at: string;
  updated_at: string;
}

export interface AttendanceSessionDetail extends AttendanceSessionSummary {
  records: AttendanceRecordItem[];
}

export interface StudentAttendanceSummaryItem {
  student_id: number;
  username: string;
  display_name: string;
  student_status: UserStatus;
  is_currently_enrolled: boolean;
  present: number;
  late: number;
  excused: number;
  absent: number;
  total_sessions: number;
  attendance_rate: number | null;
}

export interface ClassAttendanceSummary {
  class_id: number;
  class_name: string;
  timezone: string;
  session_count: number;
  open_session_count: number;
  closed_session_count: number;
  present_count: number;
  late_count: number;
  excused_count: number;
  absent_count: number;
  attendance_rate: number | null;
  students: StudentAttendanceSummaryItem[];
}

export interface HomeProblemSummaryItem {
  id: number;
  problem_code: string;
  title: string;
  difficulty: string;
  visibility: string;
  status: string;
  has_test_bundle: boolean;
  updated_at: string;
}

export interface DashboardDifficultyBreakdown {
  easy: number;
  medium: number;
  hard: number;
}

export interface DashboardPracticeSummary {
  distinct_ac_count: number;
  attempted_count: number;
  total_submissions: number;
  difficulty_breakdown: DashboardDifficultyBreakdown;
}

export interface DashboardRecentSubmissionItem {
  submission_id: number;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  problem_status: string;
  problem_visibility: string;
  can_view_problem_statement: boolean;
  language: string;
  status: string;
  verdict: string | null;
  raw_score: number | null;
  max_score: number | null;
  time_ms: number | null;
  memory_kb: number | null;
  passed_cases: number;
  total_cases: number;
  created_at: string;
}

export interface DashboardAssignmentItem {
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

export interface DashboardContestItem {
  contest_id: number;
  title: string;
  scoring_mode: string;
  effective_phase: "scheduled" | "running" | string;
  start_at: string;
  end_at: string;
  is_exam_mode: boolean;
  is_enrolled: boolean;
  single_device_lock: boolean;
  lock_workspace_tree: boolean;
}

export interface DashboardHomeResponse {
  daily_checkin: DailyCheckinStatus;
  active_attendance_sessions: ActiveAttendanceSession[];
  recent_problems: HomeProblemSummaryItem[];
  practice_summary?: DashboardPracticeSummary;
  recent_submissions?: DashboardRecentSubmissionItem[];
  upcoming_assignments?: DashboardAssignmentItem[];
  upcoming_contests?: DashboardContestItem[];
  server_time_utc?: string | null;
}

export interface TeachClassOption {
  id: number;
  name: string;
  status: ClassStatus;
  student_count: number;
}

export interface HomeAttendanceSessionItem {
  id: number;
  class_id: number;
  class_name: string;
  title: string | null;
  status: AttendanceSessionStatus;
  is_active_window: boolean;
  opens_at: string;
  closes_at: string;
  late_until: string;
  present_count: number;
  late_count: number;
  excused_count: number;
  absent_count: number;
  total_students: number;
}

export interface TeachTodayAttendanceSummary {
  sessions_today: number;
  open_sessions: number;
  present_count: number;
  late_count: number;
  excused_count: number;
  absent_count: number;
  attendance_rate: number | null;
  recent_sessions: HomeAttendanceSessionItem[];
}

export interface TeachProblemQueueSummary {
  draft_count: number;
  missing_test_data_count: number;
  items: HomeProblemSummaryItem[];
}

export interface TeachHomeAssignmentItem {
  assignment_id: number;
  title: string;
  due_at: string | null;
  hard_deadline: boolean;
  problem_count: number;
  target_student_count: number;
  avg_completion_rate: number;
}

export interface TeachHomeContestItem {
  contest_id: number;
  title: string;
  scoring_mode: string;
  effective_phase: "scheduled" | "running" | string;
  start_at: string;
  end_at: string;
  is_exam_mode: boolean;
  participant_count: number;
  unacknowledged_alert_count: number;
}

export interface StudentNeedingAttentionItem {
  student_id: number;
  username: string;
  display_name: string;
  class_id: number;
  class_name: string;
  recent_submissions_7d: number;
  absent_latest_closed_session: boolean;
  latest_closed_session_id: number | null;
  overdue_assignment_count?: number;
  reasons: string[];
}

export interface TeachHomeResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
  today_local_date: string;
  selected_class_id: number | null;
  classes: TeachClassOption[];
  today_attendance: TeachTodayAttendanceSummary;
  problem_queue: TeachProblemQueueSummary;
  students_needing_attention: StudentNeedingAttentionItem[];
  ongoing_assignments?: TeachHomeAssignmentItem[];
  active_contests?: TeachHomeContestItem[];
  server_time_utc?: string | null;
}

export interface OrgAttendanceSummary {
  total_sessions: number;
  open_sessions: number;
  sessions_today: number;
  present_count: number;
  late_count: number;
  excused_count: number;
  absent_count: number;
  attendance_rate: number | null;
  recent_sessions: HomeAttendanceSessionItem[];
}

export interface OrgHomeResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
  member_count: number;
  active_class_count: number;
  total_class_count: number;
  active_teacher_count: number;
  total_teacher_count: number;
  active_student_count: number;
  total_student_count: number;
  attendance_summary: OrgAttendanceSummary;
  active_assignments_count?: number;
  active_contests_count?: number;
  running_contests_count?: number;
  finalized_contests_count?: number;
}

export interface JudgeLanguageSummary {
  id: string;
  name: string;
  compiler: string;
  runtime: string | null;
  source_file: string;
}

export interface JudgeEngineStatus {
  status: string;
  ready: boolean;
  readyz_http_status: number | null;
  latency_ms: number | null;
  dependencies: Record<string, string>;
  languages: JudgeLanguageSummary[];
  error: string | null;
}

export interface AdminHomeResponse {
  actor_user_id: number;
  acting_org: ActingOrg | null;
  active_organization_count: number;
  total_organization_count: number;
  user_count: number;
  platform_public_problem_count: number;
  published_platform_public_problem_count: number;
  total_problem_count: number;
  judge_engine: JudgeEngineStatus;
}

export function formatAttendanceRate(rate: number | null): string {
  if (rate === null || !Number.isFinite(rate)) {
    return "—";
  }
  return `${(rate * 100).toFixed(1)}%`;
}

export function formatUtcTimestamp(iso: string | null, timeZone?: string): string {
  if (!iso) {
    return "—";
  }
  const normalized = iso.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(iso) ? iso : `${iso}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: timeZone || undefined,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(parsed);
  } catch {
    return parsed.toISOString();
  }
}

export function attendanceStatusBadgeClass(status: AttendanceRecordStatus): string {
  switch (status) {
    case "present":
      return "badge badge-success";
    case "late":
      return "badge badge-warning";
    case "excused":
      return "badge badge-accent";
    case "absent":
      return "badge badge-danger";
  }
}

export function attendanceSessionStatusLabel(
  status: AttendanceSessionStatus,
  isActiveWindow: boolean,
): "open" | "expired" | "closed" {
  if (status === "closed") {
    return "closed";
  }
  return isActiveWindow ? "open" : "expired";
}

export function attendanceSessionBadgeClass(
  status: AttendanceSessionStatus,
  isActiveWindow: boolean,
): string {
  if (status === "closed") {
    return "badge";
  }
  return isActiveWindow ? "badge badge-success" : "badge badge-warning";
}
