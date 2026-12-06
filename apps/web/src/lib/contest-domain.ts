export type ContestScoringMode = "cf" | "icpc" | "oi" | "ioi";
export type ContestEnrollmentMode = "classes" | "org_open" | "whitelist";
export type ContestStatus = "draft" | "scheduled" | "running" | "ended" | "finalized";
export type ContestEnrolledVia = "class" | "self" | "whitelist";
export type ContestParticipationStatus = "enrolled" | "active" | "absent";

export interface ContestConfigWarning {
  code: string;
  severity: "warning";
  problem_id: number;
  problem_code: string;
  label: string;
  visibility: "private" | "org_only" | "platform_public";
  message: string;
}

export interface ContestAnnouncement {
  id: string;
  author_user_id: number;
  author_name: string;
  content: string;
  created_at: string;
}

export interface ContestTargetClass {
  class_id: number;
  class_name: string;
  status: string;
}

export interface ContestWhitelistUser {
  user_id: number;
  username: string;
  display_name: string;
  status: string;
  participation_status: ContestParticipationStatus;
  submission_count: number;
}

export interface TeachContestProblem {
  id: number;
  problem_id: number;
  problem_code: string;
  title: string;
  difficulty: "easy" | "medium" | "hard";
  status: "draft" | "published" | "archived";
  visibility: "private" | "org_only" | "platform_public";
  has_test_bundle: boolean;
  active_bundle_id: string | null;
  active_bundle_version: number | null;
  label: string;
  sort_order: number;
  max_score: number;
  wrong_penalty: number;
  pinned_bundle_id: string | null;
  pinned_bundle_version: number | null;
  pinned_time_limit_ms: number | null;
  pinned_memory_limit_kb: number | null;
  pinned_at: string | null;
  latest_bundle_version: number | null;
  update_available: boolean;
}

export interface ProctorAlert {
  switched_at: string;
  old_ip: string | null;
  new_ip: string | null;
  old_session_prefix: string | null;
  new_session_prefix: string | null;
  acknowledged_by: number | null;
  acknowledged_at: string | null;
}

export interface ActiveExamLockResponse {
  is_locked: boolean;
  in_active_exam: boolean;
  contest_id: number | null;
  contest_title: string | null;
  end_at: string | null;
  lock_workspace_tree: boolean;
  single_device_lock: boolean;
  server_time_utc: string;
}

export interface ExamEnterResponse {
  contest_id: number;
  is_exam_mode: boolean;
  lock_workspace_tree: boolean;
  single_device_lock: boolean;
  session_bound: boolean;
  handover_detected: boolean;
  revoked_other_sessions: number;
  active_exam_ip: string | null;
  server_time_utc: string;
}

export interface TeachContestParticipant {
  user_id: number;
  username: string;
  display_name: string;
  enrolled_via: ContestEnrolledVia;
  participation_status: ContestParticipationStatus;
  submission_count: number;
  score: number;
  solved_count: number;
  penalty: number;
  last_effective_at: string | null;
  problem_states: Record<string, Record<string, unknown>>;
  active_exam_ip?: string | null;
  active_exam_session_prefix?: string | null;
  proctor_alerts?: ProctorAlert[];
  unacknowledged_alert_count?: number;
  joined_at: string;
}

export interface TeachContestProctorParticipant {
  user_id: number;
  username: string;
  display_name: string;
  enrolled_via: ContestEnrolledVia;
  participation_status: ContestParticipationStatus;
  submission_count: number;
  score: number;
  solved_count: number;
  penalty: number;
  last_effective_at: string | null;
  problem_states: Record<string, Record<string, unknown>>;
  active_exam_ip: string | null;
  active_exam_session_prefix: string | null;
  proctor_alerts: ProctorAlert[];
  unacknowledged_alert_count: number;
  joined_at: string | null;
}

export interface TeachContestProctorResponse {
  contest_id: number;
  contest_title: string;
  scoring_mode: ContestScoringMode;
  status: ContestStatus;
  effective_status: ContestStatus;
  is_exam_mode: boolean;
  hide_standings_from_students: boolean;
  disclose_exam_rank_to_students: boolean;
  lock_workspace_tree: boolean;
  single_device_lock: boolean;
  total_participants: number;
  active_participants: number;
  total_alerts: number;
  unacknowledged_alerts: number;
  server_time_utc: string;
  participants: TeachContestProctorParticipant[];
}

export interface ProctorAlertsAcknowledgeResponse {
  contest_id: number;
  user_id: number;
  acknowledged_count: number;
  unacknowledged_alert_count: number;
  proctor_alerts: ProctorAlert[];
}

export interface TeachContestSummary {
  id: number;
  org_id: number;
  title: string;
  description: string | null;
  created_by: number;
  created_by_username: string;
  created_by_display_name: string;
  scoring_mode: ContestScoringMode;
  enrollment_mode: ContestEnrollmentMode;
  has_access_code: boolean;
  status: ContestStatus;
  effective_status: ContestStatus;
  start_at: string;
  end_at: string;
  freeze_minutes_before_end: number;
  unfrozen_at: string | null;
  upsolving_enabled: boolean;
  is_exam_mode: boolean;
  hide_standings_from_students: boolean;
  disclose_exam_rank_to_students: boolean;
  lock_workspace_tree: boolean;
  single_device_lock: boolean;
  problem_count: number;
  target_class_count: number;
  participant_count: number;
  active_participant_count: number;
  announcement_count: number;
  warning_count: number;
  unacknowledged_alert_count?: number;
  server_time_utc: string;
  created_at: string;
  updated_at: string;
}

export interface TeachContestDetail extends TeachContestSummary {
  access_code: string | null;
  problems: TeachContestProblem[];
  target_classes: ContestTargetClass[];
  whitelist_users: ContestWhitelistUser[];
  participants: TeachContestParticipant[];
  announcements: ContestAnnouncement[];
  warnings: ContestConfigWarning[];
}

export interface TeachContestListResponse {
  items: TeachContestSummary[];
  total: number;
}

export interface StudentContestSummary {
  id: number;
  org_id: number;
  title: string;
  description: string | null;
  scoring_mode: ContestScoringMode;
  enrollment_mode: ContestEnrollmentMode;
  requires_access_code: boolean;
  status: ContestStatus;
  effective_status: ContestStatus;
  start_at: string;
  end_at: string;
  freeze_minutes_before_end: number;
  upsolving_enabled: boolean;
  is_exam_mode: boolean;
  hide_standings_from_students: boolean;
  disclose_exam_rank_to_students?: boolean;
  lock_workspace_tree?: boolean;
  single_device_lock?: boolean;
  problem_count: number;
  is_enrolled: boolean;
  enrolled_via: ContestEnrolledVia | null;
  participation_status: ContestParticipationStatus | null;
  server_time_utc: string;
}

export interface StudentContestListResponse {
  items: StudentContestSummary[];
  total: number;
}

export interface StudentContestProblemSummary {
  label: string;
  sort_order: number;
  title: string;
  difficulty: "easy" | "medium" | "hard";
  max_score: number;
  wrong_penalty: number;
  my_score: number | null;
  my_solved: boolean | null;
  my_attempts: number;
  my_wrong_attempts: number | null;
  my_last_verdict: string | null;
  blind_masked: boolean;
}

export interface StudentContestParticipantSummary {
  enrolled_via: ContestEnrolledVia;
  participation_status: ContestParticipationStatus;
  submission_count: number;
  score: number | null;
  solved_count: number | null;
  penalty: number | null;
  last_effective_at: string | null;
  blind_masked: boolean;
  problem_states: Record<string, Record<string, unknown>>;
}

export interface StudentContestDetail extends StudentContestSummary {
  announcements: ContestAnnouncement[];
  problems: StudentContestProblemSummary[];
  my_participant: StudentContestParticipantSummary | null;
}

export interface ContestProblemNavItem {
  label: string;
  title: string;
  max_score: number;
}

export interface ContestSubmissionItem {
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
  passed_cases: number | null;
  total_cases: number;
  is_terminal: boolean;
  blind_masked?: boolean;
  label: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface ContestSubmissionListResponse {
  items: ContestSubmissionItem[];
  total: number;
  page: number;
  page_size: number;
  blind_masked: boolean;
}

export type ContestStandingsViewScope = "live" | "frozen" | "oi_blind";

export interface ContestStandingsProblemColumn {
  problem_id: number;
  label: string;
  max_score: number;
  sort_order: number;
}

export interface ContestStandingsCell {
  problem_id: number;
  label: string;
  attempts: number;
  wrong_before_ac: number | null;
  solved: boolean | null;
  score: number | null;
  max_score: number | null;
  penalty: number | null;
  first_ac_at: string | null;
  effective_submission_id: number | null;
  effective_at: string | null;
  last_verdict: string | null;
  pending_after_freeze: number;
  blind_masked: boolean;
}

export interface ContestStandingsRow {
  rank: number | null;
  user_id: number;
  username: string;
  display_name: string;
  participation_status: ContestParticipationStatus;
  submission_count: number;
  score: number | null;
  solved_count: number | null;
  penalty: number | null;
  last_effective_at: string | null;
  pending_after_freeze: number;
  is_finalized: boolean;
  blind_masked: boolean;
  problems: Record<string, ContestStandingsCell>;
}

export interface ContestStandingsResponse {
  contest_id: number;
  contest_title: string;
  scoring_mode: ContestScoringMode;
  status: ContestStatus;
  effective_status: ContestStatus;
  standings_version: number;
  view_scope: ContestStandingsViewScope;
  is_frozen: boolean;
  blind_masked: boolean;
  start_at: string;
  end_at: string;
  freeze_minutes_before_end: number;
  freeze_at: string | null;
  unfrozen_at: string | null;
  is_finalized: boolean;
  finalized_at: string | null;
  total_participants: number;
  server_time_utc: string;
  etag: string;
  problems: ContestStandingsProblemColumn[];
  rows: ContestStandingsRow[];
}

export interface ContestRejudgeRequestPayload {
  submission_ids?: number[] | null;
  problem_id?: number | null;
  label?: string | null;
  upgrade_pinned_bundle?: boolean;
}

export interface ContestRejudgeResponse {
  contest_id: number;
  upgraded_problem_ids: number[];
  queued_count: number;
  submission_ids: number[];
  org_pending_queue_length: number;
}

export interface ContestRejudgeStatusResponse {
  contest_id: number;
  total_submissions: number;
  pending_count: number;
  queued_count: number;
  running_count: number;
  in_progress: boolean;
}

export interface StandingsCellDisplay {
  primary: string;
  secondary: string | null;
  tone: "solved" | "pending" | "attempted" | "blind" | "empty";
}

export const SCORING_MODE_META: Readonly<
  Record<
    ContestScoringMode,
    { label: string; shortLabel: string; defaultPenalty: number; summary: string }
  >
> = Object.freeze({
  cf: {
    label: "CF (Time Decay)",
    shortLabel: "CF",
    defaultPenalty: 50,
    summary: "50% duration-normalized linear decay, -50 wrong penalty (CE/SE excluded), 30% floor, first-AC lock.",
  },
  icpc: {
    label: "ICPC (Solved + Penalty)",
    shortLabel: "ICPC",
    defaultPenalty: 20,
    summary: "Ranked by solved count then minutes + 20m per wrong attempt on solved problems (CE/SE excluded).",
  },
  oi: {
    label: "OI (Blind, Last Counts)",
    shortLabel: "OI",
    defaultPenalty: 0,
    summary: "Blind results until contest end; judged immediately in background; only the last submission counts.",
  },
  ioi: {
    label: "IOI (Real-Time Best)",
    shortLabel: "IOI",
    defaultPenalty: 0,
    summary: "Real-time subtask partial scoring; highest score per problem counts (earliest timestamp breaks ties).",
  },
});

export const ENROLLMENT_MODE_META: Readonly<
  Record<ContestEnrollmentMode, { label: string; description: string }>
> = Object.freeze({
  classes: {
    label: "Classes",
    description: "Students currently enrolled in targeted classes automatically participate.",
  },
  org_open: {
    label: "Org Open",
    description: "Any student in this organization can self-register (optionally with an access code).",
  },
  whitelist: {
    label: "Whitelist",
    description: "Only explicitly whitelisted students in this organization can enter.",
  },
});

export const CONTEST_STATUS_META: Readonly<
  Record<ContestStatus, { label: string; badgeClass: string }>
> = Object.freeze({
  draft: { label: "Draft", badgeClass: "badge-draft" },
  scheduled: { label: "Upcoming", badgeClass: "badge-scheduled" },
  running: { label: "Running", badgeClass: "badge-running" },
  ended: { label: "Ended", badgeClass: "badge-ended" },
  finalized: { label: "Finalized", badgeClass: "badge-finalized" },
});

export function defaultContestLabel(index: number): string {
  if (index < 0) {
    return "A";
  }
  const chars: string[] = [];
  let n = index;
  while (true) {
    chars.push(String.fromCharCode(65 + (n % 26)));
    n = Math.floor(n / 26) - 1;
    if (n < 0) {
      break;
    }
  }
  return chars.reverse().join("");
}

export function defaultWrongPenaltyForMode(mode: ContestScoringMode): number {
  return SCORING_MODE_META[mode].defaultPenalty;
}

export function parseUtcIsoMs(iso: string | null | undefined): number {
  if (!iso) {
    return Number.NaN;
  }
  const trimmed = iso.trim();
  const normalized =
    trimmed.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(trimmed)
      ? trimmed
      : `${trimmed}Z`;
  return Date.parse(normalized);
}

export function formatContestCountdown(targetIso: string, nowMs: number): string {
  const targetMs = parseUtcIsoMs(targetIso);
  if (Number.isNaN(targetMs)) {
    return "-";
  }
  const diffSec = Math.max(0, Math.floor((targetMs - nowMs) / 1000));
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const minutes = Math.floor((diffSec % 3600) / 60);
  const seconds = diffSec % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  if (days > 0) {
    return `${days}d ${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
  }
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
}

export function formatContestCountdownZh(targetIso: string, nowMs: number): string {
  const targetMs = parseUtcIsoMs(targetIso);
  if (Number.isNaN(targetMs)) {
    return "-";
  }
  const diffSec = Math.max(0, Math.floor((targetMs - nowMs) / 1000));
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const minutes = Math.floor((diffSec % 3600) / 60);
  const seconds = diffSec % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  if (days > 0) {
    return `${days}天 ${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
  }
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
}

export function formatContestTimestamp(iso: string | null | undefined, timeZone: string): string {
  const ms = parseUtcIsoMs(iso);
  if (Number.isNaN(ms)) {
    return "-";
  }
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(new Date(ms));
  } catch {
    return new Date(ms).toISOString().slice(0, 16).replace("T", " ");
  }
}

export function validateContestWindowClient(
  startIso: string | null,
  endIso: string | null,
  freezeMinutes: number,
): string | null {
  if (!startIso || !endIso) {
    return "Start time and end time are required.";
  }
  const startMs = parseUtcIsoMs(startIso);
  const endMs = parseUtcIsoMs(endIso);
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
    return "Invalid start or end timestamp.";
  }
  if (endMs <= startMs) {
    return "End time must be after start time.";
  }
  const durationMinutes = (endMs - startMs) / 60000;
  if (freezeMinutes < 0 || freezeMinutes >= durationMinutes) {
    return "Scoreboard freeze minutes must be less than contest duration.";
  }
  return null;
}

export function buildNonPrivateContestWarnings(
  problems: ReadonlyArray<{
    problem_code: string;
    label: string;
    visibility: "private" | "org_only" | "platform_public";
  }>,
  isExamMode: boolean,
): string[] {
  const kind = isExamMode ? "exam" : "contest";
  return problems
    .filter((p) => p.visibility === "platform_public" || p.visibility === "org_only")
    .map(
      (p) =>
        `${p.label} (${p.problem_code}) is ${p.visibility} and may already be visible outside this ${kind}.`,
    );
}

export function isUpsolvingActive(
  effectiveStatus: ContestStatus,
  upsolvingEnabled: boolean,
): boolean {
  return (effectiveStatus === "ended" || effectiveStatus === "finalized") && upsolvingEnabled;
}

export function formatStandingsCellDisplay(
  cell: ContestStandingsCell | undefined,
  scoringMode: ContestScoringMode,
  startAtIso: string,
): StandingsCellDisplay {
  if (!cell) {
    return { primary: "—", secondary: null, tone: "empty" };
  }
  if (cell.blind_masked) {
    if (cell.attempts > 0) {
      return {
        primary: "?",
        secondary: `${cell.attempts} sub`,
        tone: "blind",
      };
    }
    return { primary: "—", secondary: null, tone: "empty" };
  }

  const startMs = parseUtcIsoMs(startAtIso);
  const effMs = parseUtcIsoMs(cell.effective_at);
  const elapsedMin =
    !Number.isNaN(startMs) && !Number.isNaN(effMs)
      ? Math.max(0, Math.floor((effMs - startMs) / 60000))
      : null;

  if (cell.pending_after_freeze > 0) {
    if (cell.solved) {
      const base =
        scoringMode === "icpc"
          ? cell.wrong_before_ac && cell.wrong_before_ac > 0
            ? `+${cell.wrong_before_ac}`
            : "+"
          : String(cell.score ?? 0);
      return {
        primary: `${base} ?`,
        secondary: `+${cell.pending_after_freeze} pending`,
        tone: "pending",
      };
    }
    const prior =
      cell.wrong_before_ac && cell.wrong_before_ac > 0
        ? `-${cell.wrong_before_ac} · +${cell.pending_after_freeze}?`
        : `+${cell.pending_after_freeze} pending`;
    return {
      primary: "?",
      secondary: prior,
      tone: "pending",
    };
  }

  if (cell.solved) {
    if (scoringMode === "icpc") {
      const wrongs = cell.wrong_before_ac ?? 0;
      return {
        primary: wrongs > 0 ? `+${wrongs}` : "+",
        secondary: elapsedMin !== null ? `${elapsedMin}m` : null,
        tone: "solved",
      };
    }
    return {
      primary: String(cell.score ?? 0),
      secondary: elapsedMin !== null ? `${elapsedMin}m` : null,
      tone: "solved",
    };
  }

  if (cell.attempts > 0) {
    if (scoringMode === "icpc") {
      const count = cell.wrong_before_ac && cell.wrong_before_ac > 0 ? cell.wrong_before_ac : cell.attempts;
      return {
        primary: `-${count}`,
        secondary: cell.last_verdict,
        tone: "attempted",
      };
    }
    return {
      primary: String(cell.score ?? 0),
      secondary: cell.last_verdict ? `${cell.last_verdict} (${cell.attempts})` : `${cell.attempts} try`,
      tone: "attempted",
    };
  }

  return { primary: "—", secondary: null, tone: "empty" };
}

export function formatStandingsCountdown(
  standings: Pick<
    ContestStandingsResponse,
    "effective_status" | "start_at" | "end_at" | "is_frozen" | "is_finalized"
  >,
  nowMs: number,
): string {
  if (standings.effective_status === "scheduled") {
    return `Starts in ${formatContestCountdown(standings.start_at, nowMs)}`;
  }
  if (standings.effective_status === "running") {
    const remaining = formatContestCountdown(standings.end_at, nowMs);
    return standings.is_frozen ? `Frozen · Ends in ${remaining}` : `Ends in ${remaining}`;
  }
  if (standings.is_finalized || standings.effective_status === "finalized") {
    return "Finalized";
  }
  return "Ended · Finalizing";
}

export interface ExamModePresetState {
  isExamMode: boolean;
  enrollmentMode: ContestEnrollmentMode;
  accessCode: string;
  hideStandingsFromStudents: boolean;
  lockWorkspaceTree: boolean;
  singleDeviceLock: boolean;
  discloseExamRankToStudents: boolean;
}

export function applyExamModePreset(
  current: ExamModePresetState,
  nextIsExamMode: boolean,
): ExamModePresetState {
  if (!nextIsExamMode) {
    return {
      ...current,
      isExamMode: false,
      lockWorkspaceTree: false,
      singleDeviceLock: false,
      discloseExamRankToStudents: false,
    };
  }
  return {
    ...current,
    isExamMode: true,
    enrollmentMode: current.enrollmentMode === "org_open" ? "classes" : current.enrollmentMode,
    accessCode: current.enrollmentMode === "org_open" ? "" : current.accessCode,
    hideStandingsFromStudents: true,
    lockWorkspaceTree: current.isExamMode ? current.lockWorkspaceTree : true,
  };
}

export function canStudentViewContestStandings(
  contest: {
    is_exam_mode: boolean;
    hide_standings_from_students?: boolean;
    disclose_exam_rank_to_students?: boolean;
    effective_status: ContestStatus;
  },
  role: string,
): boolean {
  if (role !== "student") {
    return true;
  }
  const hidden = Boolean(contest.hide_standings_from_students) || contest.is_exam_mode;
  if (!hidden) {
    return true;
  }
  return Boolean(
    contest.disclose_exam_rank_to_students &&
      (contest.effective_status === "ended" || contest.effective_status === "finalized"),
  );
}

export function countUnacknowledgedProctorAlerts(
  alerts: ReadonlyArray<ProctorAlert> | null | undefined,
): number {
  if (!alerts || alerts.length === 0) {
    return 0;
  }
  return alerts.filter((item) => item.acknowledged_at === null).length;
}

export function formatProctorAlertIpTransition(alert: ProctorAlert): string {
  const fromIp = alert.old_ip && alert.old_ip.trim() ? alert.old_ip : "unknown";
  const toIp = alert.new_ip && alert.new_ip.trim() ? alert.new_ip : "unknown";
  return `${fromIp} -> ${toIp}`;
}

export interface ExamWorkspaceLockNotice {
  contestId: number | null;
  contestTitle: string | null;
  endAt: string | null;
}

export function extractExamWorkspaceLockFromPayload(
  code: string | undefined,
  payload: Record<string, unknown> | undefined,
): ExamWorkspaceLockNotice | null {
  if (code !== "EXAM_MODE_WORKSPACE_LOCKED") {
    return null;
  }
  const rawCid = payload?.contest_id;
  const contestId =
    typeof rawCid === "number" && Number.isFinite(rawCid) ? rawCid : null;
  const contestTitle =
    typeof payload?.contest_title === "string" && payload.contest_title.trim()
      ? payload.contest_title
      : null;
  const endAt =
    typeof payload?.end_at === "string" && payload.end_at.trim() ? payload.end_at : null;
  return { contestId, contestTitle, endAt };
}
