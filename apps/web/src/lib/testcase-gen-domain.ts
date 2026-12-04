import type { TestcaseGenStatus } from "./types.ts";

export const ACTIVE_TESTCASE_GEN_STATUSES: ReadonlySet<TestcaseGenStatus> = new Set([
  "queued",
  "analyzing",
  "generating_solution",
  "verifying_samples",
  "generating_inputs",
  "cross_checking",
  "generating_outputs",
  "materializing",
]);

export function isActiveTestcaseGenStatus(status: TestcaseGenStatus): boolean {
  return ACTIVE_TESTCASE_GEN_STATUSES.has(status);
}

export interface TierBreakdown {
  small: number;
  edge: number;
  large: number;
}

export function computeTierBreakdown(count: number): TierBreakdown {
  const clamped = Math.max(1, Math.min(50, Math.floor(count)));
  if (clamped === 1) {
    return { small: 1, edge: 0, large: 0 };
  }
  if (clamped === 2) {
    return { small: 1, edge: 0, large: 1 };
  }
  const small = Math.max(1, Math.round(clamped * 0.25));
  let edge = Math.max(1, Math.round(clamped * 0.25));
  if (small + edge >= clamped) {
    edge = Math.max(1, clamped - small - 1);
  }
  const large = clamped - small - edge;
  return { small, edge, large };
}

export function testcaseGenStatusBadgeClass(status: TestcaseGenStatus): string {
  if (status === "succeeded") {
    return "badge badge-success";
  }
  if (status === "failed") {
    return "badge badge-danger";
  }
  if (status === "halted_spj_required" || status === "cancelled") {
    return "badge badge-warning";
  }
  return "badge badge-accent";
}

export function testcaseGenStatusLabel(status: TestcaseGenStatus): string {
  const labels: Record<TestcaseGenStatus, string> = {
    queued: "Queued",
    analyzing: "Analyzing SPJ",
    generating_solution: "Generating Solution",
    verifying_samples: "Verifying Samples",
    generating_inputs: "Generating Inputs",
    cross_checking: "Brute-Force Cross-Check",
    generating_outputs: "Generating Outputs",
    materializing: "Materializing Bundle",
    succeeded: "Succeeded",
    halted_spj_required: "Halted · SPJ Required",
    failed: "Failed",
    cancelled: "Cancelled",
  };
  return labels[status] ?? status;
}
