export type AssignmentStatus = "draft" | "published" | "archived";

export type AssignmentCellStatus =
  | "not_started"
  | "attempted"
  | "pre_assigned_ac"
  | "on_time_ac"
  | "late_ac";

export interface AssignmentProblemItem {
  problem_id: number;
  problem_code: string;
  title: string;
  difficulty: "easy" | "medium" | "hard";
  status: "draft" | "published" | "archived";
  visibility: "private" | "org_only" | "platform_public";
  sort_order: number;
}

export interface AssignmentClassTarget {
  class_id: number;
  class_name: string;
  status: string;
}

export interface AssignmentStudentTarget {
  student_id: number;
  username: string;
  display_name: string;
  status: string;
}

export interface AssignmentTargets {
  classes: AssignmentClassTarget[];
  students: AssignmentStudentTarget[];
}

export interface TeachAssignmentSummary {
  id: number;
  org_id: number;
  title: string;
  description: string | null;
  created_by: number;
  created_by_username: string;
  created_by_display_name: string;
  status: AssignmentStatus;
  published_at: string | null;
  due_at: string | null;
  hard_deadline: boolean;
  problem_count: number;
  target_class_count: number;
  target_student_count: number;
  target_classes: AssignmentClassTarget[];
  resolved_student_count: number;
  created_at: string;
  updated_at: string;
}

export interface TeachAssignmentListResponse {
  items: TeachAssignmentSummary[];
}

export interface TeachAssignmentDetail extends TeachAssignmentSummary {
  problems: AssignmentProblemItem[];
  targets: AssignmentTargets;
}

export interface AssignmentMatrixCell {
  problem_id: number;
  problem_code: string;
  status: AssignmentCellStatus;
  first_ac_at: string | null;
  attempt_count: number;
}

export interface AssignmentMatrixStudentRow {
  student_id: number;
  username: string;
  display_name: string;
  class_ids: number[];
  class_names: string[];
  cells: AssignmentMatrixCell[];
  pre_assigned_count: number;
  on_time_count: number;
  completed_on_time: number;
  completed_late: number;
  completed_total: number;
  total_problems: number;
  completion_rate: number;
}

export interface AssignmentMatrixProblemSummary {
  problem_id: number;
  problem_code: string;
  title: string;
  completed_on_time: number;
  completed_late: number;
  completed_total: number;
  completion_rate: number;
}

export interface AssignmentMatrixSummary {
  total_students: number;
  total_problems: number;
  average_completion_rate: number;
  per_problem: AssignmentMatrixProblemSummary[];
}

export interface AssignmentMatrixHeader {
  id: number;
  org_id: number;
  title: string;
  description: string | null;
  status: AssignmentStatus;
  published_at: string | null;
  due_at: string | null;
  hard_deadline: boolean;
}

export interface AssignmentMatrixResponse {
  assignment: AssignmentMatrixHeader;
  filter_class_id: number | null;
  available_classes: AssignmentClassTarget[];
  problems: AssignmentProblemItem[];
  rows: AssignmentMatrixStudentRow[];
  summary: AssignmentMatrixSummary;
}

export interface AssignmentSubmissionItem {
  id: number;
  org_id: number | null;
  user_id: number;
  username: string | null;
  display_name: string | null;
  problem_id: number;
  problem_code: string | null;
  judge_job_id: string;
  context_type: "practice" | "contest" | "upsolving";
  context_id: number | null;
  language: string;
  bundle_id: string;
  bundle_version: number;
  status: "pending" | "compiling" | "judging" | "finished";
  verdict: string | null;
  time_ms: number | null;
  memory_kb: number | null;
  raw_score: number | null;
  max_score: number | null;
  passed_cases: number;
  total_cases: number;
  is_terminal: boolean;
  created_at: string;
  finished_at: string | null;
  source_code: string;
  compile_output: string | null;
  case_results: Array<{
    case_id: string;
    subtask_id: string | null;
    verdict: string;
    time_ms: number;
    memory_kb: number;
    score_ratio: number;
    checker_message: string;
    exit_code: number | null;
  }>;
  error_message: string | null;
}

export interface AssignmentCellSubmissionsResponse {
  assignment_id: number;
  student_id: number;
  username: string;
  display_name: string;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  cell_status: AssignmentCellStatus;
  first_ac_at: string | null;
  attempt_count: number;
  items: AssignmentSubmissionItem[];
}

export interface StudentAssignmentProgress {
  total_problems: number;
  pre_assigned_count: number;
  on_time_count: number;
  completed_on_time: number;
  completed_late: number;
  completed_total: number;
  completion_rate: number;
}

export interface StudentAssignmentSummary {
  id: number;
  title: string;
  description: string | null;
  status: AssignmentStatus;
  published_at: string | null;
  due_at: string | null;
  hard_deadline: boolean;
  is_overdue: boolean;
  progress: StudentAssignmentProgress;
}

export interface StudentAssignmentListResponse {
  items: StudentAssignmentSummary[];
}

export interface StudentAssignmentProblem {
  problem_id: number;
  problem_code: string;
  title: string;
  difficulty: "easy" | "medium" | "hard";
  sort_order: number;
  cell_status: AssignmentCellStatus;
  first_ac_at: string | null;
  attempt_count: number;
}

export interface StudentAssignmentDetail extends StudentAssignmentSummary {
  problems: StudentAssignmentProblem[];
}

export interface AssignmentCellVisualMeta {
  label: string;
  shortLabel: string;
  badgeClass: string;
  description: string;
}

export const ASSIGNMENT_CELL_META: Readonly<Record<AssignmentCellStatus, AssignmentCellVisualMeta>> =
  Object.freeze({
    pre_assigned_ac: {
      label: "Pre-Assigned AC",
      shortLabel: "Pre-AC",
      badgeClass: "asgn-cell-badge asgn-cell-pre",
      description: "Solved before the assignment was published",
    },
    on_time_ac: {
      label: "On-Time AC",
      shortLabel: "On Time",
      badgeClass: "asgn-cell-badge asgn-cell-ontime",
      description: "Accepted on or before the deadline",
    },
    late_ac: {
      label: "Late AC",
      shortLabel: "Late AC",
      badgeClass: "asgn-cell-badge asgn-cell-late",
      description: "Accepted after a soft deadline",
    },
    attempted: {
      label: "Attempted",
      shortLabel: "Attempted",
      badgeClass: "asgn-cell-badge asgn-cell-attempted",
      description: "Submitted without credited AC before a hard deadline",
    },
    not_started: {
      label: "Not Started",
      shortLabel: "—",
      badgeClass: "asgn-cell-badge asgn-cell-empty",
      description: "No submissions yet",
    },
  });

export const ASSIGNMENT_STATUS_META: Readonly<
  Record<AssignmentStatus, { label: string; badgeClass: string }>
> = Object.freeze({
  draft: { label: "Draft", badgeClass: "badge badge-warning" },
  published: { label: "Published", badgeClass: "badge badge-success" },
  archived: { label: "Archived", badgeClass: "badge" },
});

export function reorderProblemList<T>(
  items: readonly T[],
  fromIndex: number,
  toIndex: number,
): T[] {
  if (
    fromIndex === toIndex ||
    fromIndex < 0 ||
    toIndex < 0 ||
    fromIndex >= items.length ||
    toIndex >= items.length
  ) {
    return [...items];
  }
  const next = [...items];
  const [moved] = next.splice(fromIndex, 1);
  next.splice(toIndex, 0, moved);
  return next;
}

export function formatCompletionPercent(rate: number): string {
  if (!Number.isFinite(rate) || rate <= 0) {
    return "0.0%";
  }
  return `${(Math.min(1, rate) * 100).toFixed(1)}%`;
}

export function parseUtcIsoString(value: string | null | undefined): Date | null {
  if (!value) {
    return null;
  }
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) {
    return null;
  }
  return parsed;
}

export function formatAssignmentTimestamp(
  iso: string | null | undefined,
  timeZone?: string,
): string {
  const date = parseUtcIsoString(iso);
  if (!date) {
    return "No deadline";
  }
  try {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: timeZone || "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date);
  } catch {
    return date.toISOString().slice(0, 16).replace("T", " ") + " UTC";
  }
}

export function toDateTimeLocalValue(iso: string | null | undefined): string {
  const date = parseUtcIsoString(iso);
  if (!date) {
    return "";
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function fromDateTimeLocalValue(localValue: string): string | null {
  const trimmed = localValue.trim();
  if (!trimmed) {
    return null;
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) {
    return null;
  }
  return parsed.toISOString();
}
