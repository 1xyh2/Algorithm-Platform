import type {
  DataIssueReasonCategory,
  DataIssueReportStatus,
  EditProposalStatus,
  EditProposalType,
  PromotionRequestStatus,
} from "./types.ts";

export const DATA_ISSUE_REASON_LABELS: Readonly<Record<DataIssueReasonCategory, string>> =
  Object.freeze({
    wrong_output: "Wrong Expected Output",
    invalid_input: "Invalid Test Input",
    time_limit: "Time Limit Too Tight",
    spj_needed: "Special Judge Needed",
    other: "Other Data Issue",
  });

export const EDIT_PROPOSAL_TYPE_LABELS: Readonly<Record<EditProposalType, string>> =
  Object.freeze({
    statement: "Statement Fix",
    limits: "Time / Memory Limits",
    tags: "Topic Tags",
    testdata_note: "Test Data Note",
    general: "General Metadata",
  });

export function promotionStatusBadgeClass(status: PromotionRequestStatus): string {
  if (status === "approved") {
    return "badge-success";
  }
  if (status === "pending") {
    return "badge-warning";
  }
  if (status === "rejected") {
    return "badge-danger";
  }
  return "";
}

export function editProposalStatusBadgeClass(status: EditProposalStatus): string {
  if (status === "applied") {
    return "badge-success";
  }
  if (status === "pending") {
    return "badge-warning";
  }
  if (status === "rejected") {
    return "badge-danger";
  }
  return "";
}

export function dataIssueStatusBadgeClass(status: DataIssueReportStatus): string {
  if (status === "open") {
    return "badge-warning";
  }
  if (status === "downgraded") {
    return "badge-danger";
  }
  if (status === "resolved") {
    return "badge-success";
  }
  return "";
}

export function formatPatchSummaryLines(patch: Record<string, unknown>): string[] {
  const lines: string[] = [];
  for (const [key, value] of Object.entries(patch)) {
    if (typeof value === "string") {
      const compact = value.length > 160 ? `${value.slice(0, 157)}...` : value;
      lines.push(`${key}: ${compact}`);
    } else {
      lines.push(`${key}: ${JSON.stringify(value)}`);
    }
  }
  return lines;
}
