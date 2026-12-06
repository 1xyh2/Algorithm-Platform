export type SubmissionBadgeTone = "green" | "red" | "orange" | "blue" | "neutral";

const KNOWN_OI_VERDICTS = new Set([
  "AC",
  "WA",
  "TLE",
  "MLE",
  "RE",
  "CE",
  "OLE",
  "PE",
  "SE",
  "PA",
]);

const SUBMISSION_STATUS_LABELS_ZH: Readonly<Record<string, string>> = {
  pending: "排队中",
  queued: "排队中",
  waiting: "排队中",
  compiling: "编译中",
  running: "评测中",
  judging: "评测中",
  finished: "已完成",
  done: "已完成",
  completed: "已完成",
  failed: "评测异常",
  error: "评测异常",
  system_error: "评测异常",
  cancelled: "已取消",
  canceled: "已取消",
};

const CJK_RE = /[\u4e00-\u9fff]/;

/**
 * Formats a submission's display label for Chinese UI surfaces:
 * - Preserves canonical OI verdict tokens (AC/WA/TLE/MLE/RE/CE/OLE/PE/SE/PA) when present.
 * - Maps non-verdict lifecycle statuses (pending/queued/compiling/running/judging/finished/failed/...)
 *   to canonical Chinese labels so raw English statuses never leak into the UI.
 */
export function formatSubmissionStatusZh(
  verdict: string | null | undefined,
  status?: string | null,
): string {
  const normalizedVerdict = (verdict ?? "").trim();
  if (normalizedVerdict) {
    const upper = normalizedVerdict.toUpperCase();
    if (KNOWN_OI_VERDICTS.has(upper)) {
      return upper;
    }
    const mapped = SUBMISSION_STATUS_LABELS_ZH[normalizedVerdict.toLowerCase()];
    if (mapped) {
      return mapped;
    }
    if (CJK_RE.test(normalizedVerdict)) {
      return normalizedVerdict;
    }
    return "处理中";
  }

  const normalizedStatus = (status ?? "").trim();
  if (!normalizedStatus) {
    return "排队中";
  }
  const upperStatus = normalizedStatus.toUpperCase();
  if (KNOWN_OI_VERDICTS.has(upperStatus)) {
    return upperStatus;
  }
  const mappedStatus = SUBMISSION_STATUS_LABELS_ZH[normalizedStatus.toLowerCase()];
  if (mappedStatus) {
    return mappedStatus;
  }
  if (CJK_RE.test(normalizedStatus)) {
    return normalizedStatus;
  }
  return "处理中";
}

export function getSubmissionBadgeTone(
  verdict: string | null | undefined,
  status?: string | null,
): SubmissionBadgeTone {
  const token = ((verdict ?? "").trim() || (status ?? "").trim()).toUpperCase();
  if (token === "AC") return "green";
  if (
    token === "WA" ||
    token === "RE" ||
    token === "SE" ||
    token === "FAILED" ||
    token === "ERROR" ||
    token === "SYSTEM_ERROR"
  ) {
    return "red";
  }
  if (
    token === "TLE" ||
    token === "MLE" ||
    token === "OLE" ||
    token === "PE" ||
    token === "CE" ||
    token === "PA"
  ) {
    return "orange";
  }
  if (
    token === "PENDING" ||
    token === "QUEUED" ||
    token === "WAITING" ||
    token === "COMPILING" ||
    token === "RUNNING" ||
    token === "JUDGING"
  ) {
    return "blue";
  }
  return "neutral";
}
