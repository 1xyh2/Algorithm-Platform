export type SubmissionContextType = "practice" | "contest" | "upsolving";
export type SubmissionStatus = "pending" | "compiling" | "judging" | "finished";
export type SubmissionVerdict =
  | "AC"
  | "WA"
  | "TLE"
  | "MLE"
  | "RE"
  | "CE"
  | "OLE"
  | "SE"
  | "PA";

export interface SubmissionCaseResult {
  case_id: string;
  subtask_id: string | null;
  verdict: string;
  time_ms: number;
  memory_kb: number;
  score_ratio: number;
  checker_message: string;
  exit_code: number | null;
}

export interface SubmissionSummary {
  id: number;
  org_id: number | null;
  user_id: number;
  username: string | null;
  display_name: string | null;
  problem_id: number;
  problem_code: string | null;
  judge_job_id: string;
  context_type: SubmissionContextType;
  context_id: number | null;
  language: string;
  bundle_id: string;
  bundle_version: number;
  status: SubmissionStatus;
  verdict: SubmissionVerdict | null;
  time_ms: number | null;
  memory_kb: number | null;
  raw_score: number | null;
  max_score: number | null;
  passed_cases: number | null;
  total_cases: number;
  is_terminal: boolean;
  blind_masked?: boolean;
  created_at: string;
  finished_at: string | null;
}

export interface SubmissionDetail extends SubmissionSummary {
  source_code: string;
  compile_output: string | null;
  case_results: SubmissionCaseResult[] | null;
  error_message: string | null;
}

export interface SubmissionListResponse {
  items: SubmissionSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface SubmissionProgressPayload {
  event_type: string;
  submission_id: number;
  judge_job_id: string;
  status: SubmissionStatus;
  passed_cases: number | null;
  judged_cases: number | null;
  total_cases: number;
  blind_masked?: boolean;
  case?: SubmissionCaseResult;
}

export function submissionEventsUrl(submissionId: number): string {
  return `/api/v1/submissions/${submissionId}/events`;
}

export function formatSubmissionMemoryKb(kb: number | null): string {
  if (kb === null) {
    return "-";
  }
  if (kb >= 1024) {
    const mib = kb / 1024;
    return `${mib >= 10 ? mib.toFixed(1) : mib.toFixed(2)} MiB`;
  }
  return `${kb} KiB`;
}

export function verdictToneClass(verdict: string | null): string {
  switch ((verdict ?? "").toUpperCase()) {
    case "AC":
      return "ac";
    case "PA":
      return "pa";
    case "CE":
      return "ce";
    case "TLE":
    case "MLE":
    case "OLE":
      return "limit";
    case "WA":
    case "RE":
    case "SE":
    case "PE":
      return "err";
    default:
      return "pending";
  }
}

export function formatSubmissionStageLabel(
  status: SubmissionStatus,
  judgedCases: number,
  totalCases: number,
): string {
  if (status === "compiling") {
    return "Compiling";
  }
  if (status === "judging") {
    return totalCases > 0 ? `Judging (${judgedCases}/${totalCases})` : "Judging";
  }
  if (status === "finished") {
    return "Finished";
  }
  return "Pending";
}
