"use client";

import {
  formatSubmissionMemoryKb,
  formatSubmissionStageLabel,
  verdictToneClass,
  type SubmissionCaseResult,
  type SubmissionDetail,
  type SubmissionStatus,
} from "@/lib/submission-api";

export type SubmissionPhase =
  | { kind: "idle" }
  | { kind: "submitting" }
  | {
      kind: "waiting";
      submissionId: number;
      status: SubmissionStatus;
      passedCases: number;
      judgedCases: number;
      totalCases: number;
      liveCases: SubmissionCaseResult[];
      transport: "sse" | "polling";
    }
  | {
      kind: "finished";
      result: SubmissionDetail;
      transport: "sse" | "polling";
    }
  | {
      kind: "error";
      message: string;
      retryAfterSeconds?: number | null;
    };

export interface SubmissionStatusPanelProps {
  phase: SubmissionPhase;
  open: boolean;
  onToggleOpen: () => void;
  onDismiss: () => void;
  onInspectDetail?: (detail: SubmissionDetail) => void;
  onReportDataIssue?: (detail: SubmissionDetail) => void;
}

export function SubmissionStatusPanel({
  phase,
  open,
  onToggleOpen,
  onDismiss,
  onInspectDetail,
  onReportDataIssue,
}: SubmissionStatusPanelProps) {
  if (phase.kind === "idle") {
    return null;
  }

  const finished = phase.kind === "finished" ? phase.result : null;
  const isBlindMasked = Boolean(finished?.blind_masked);
  const casesToShow: SubmissionCaseResult[] =
    finished !== null
      ? (finished.case_results ?? [])
      : phase.kind === "waiting"
        ? phase.liveCases
        : [];

  return (
    <section
      className={`ws-sub-panel${open ? " open" : ""}`}
      aria-label="Submission status"
      data-testid="submission-status-panel"
    >
      <div className="ws-sub-panel-header">
        <div className="ws-editor-toolbar-group">
          <button
            type="button"
            className="ws-btn"
            data-testid="submission-panel-toggle"
            aria-expanded={open}
            onClick={onToggleOpen}
          >
            {open ? "Submission ▾" : "Submission ▴"}
          </button>

          {phase.kind === "submitting" ? (
            <span
              className="ws-verdict-pill pending"
              data-testid="submission-stage-badge"
              data-status="submitting"
            >
              Submitting...
            </span>
          ) : phase.kind === "waiting" ? (
            <>
              <span className="mono ws-console-chip" data-testid="submission-active-id">
                #{phase.submissionId}
              </span>
              <span
                className="ws-verdict-pill pending"
                data-testid="submission-stage-badge"
                data-status={phase.status}
              >
                {formatSubmissionStageLabel(
                  phase.status,
                  phase.judgedCases,
                  phase.totalCases,
                )}
              </span>
              <span
                className="ws-console-chip mono"
                data-testid="submission-transport"
                data-transport={phase.transport}
              >
                {phase.transport === "sse" ? "SSE" : "Polling"}
              </span>
            </>
          ) : phase.kind === "finished" ? (
            <>
              <span className="mono ws-console-chip" data-testid="submission-active-id">
                #{phase.result.id}
              </span>
              {isBlindMasked ? (
                <span
                  className="ws-verdict-pill pending"
                  data-testid="submission-blind-badge"
                  data-blind-masked="true"
                >
                  Recorded (OI Blind)
                </span>
              ) : (
                <>
                  <span
                    className={`ws-verdict-pill ${verdictToneClass(phase.result.verdict)}`}
                    data-testid="submission-verdict-badge"
                    data-verdict={phase.result.verdict ?? ""}
                  >
                    {phase.result.verdict ?? "SE"}
                  </span>
                  {phase.result.raw_score !== null && phase.result.max_score !== null ? (
                    <span className="ws-console-chip mono" data-testid="submission-score">
                      {phase.result.raw_score} / {phase.result.max_score}
                    </span>
                  ) : null}
                </>
              )}
              <span
                className="ws-console-chip mono"
                data-testid="submission-transport"
                data-transport={phase.transport}
              >
                {phase.transport === "sse" ? "SSE" : "Polling"}
              </span>
              {!isBlindMasked ? (
                <div className="ws-console-metrics mono">
                  <span data-testid="submission-time-ms">
                    {phase.result.time_ms !== null ? `${phase.result.time_ms} ms` : "-"}
                  </span>
                  <span data-testid="submission-memory-kb">
                    {formatSubmissionMemoryKb(phase.result.memory_kb)}
                  </span>
                  <span data-testid="submission-cases-ratio">
                    {phase.result.passed_cases ?? 0}/{phase.result.total_cases} cases
                  </span>
                </div>
              ) : null}
            </>
          ) : (
            <span
              className="ws-verdict-pill err"
              data-testid="submission-stage-badge"
              data-status="error"
            >
              Error
            </span>
          )}
        </div>

        <div className="ws-editor-toolbar-group">
          {finished && onReportDataIssue ? (
            <button
              type="button"
              className="ws-btn ws-btn-subtle"
              data-testid="submission-panel-report-btn"
              onClick={() => onReportDataIssue(finished)}
            >
              Report Data Issue
            </button>
          ) : null}
          {finished && onInspectDetail ? (
            <button
              type="button"
              className="ws-btn ws-btn-subtle"
              data-testid="submission-open-detail-btn"
              onClick={() => onInspectDetail(finished)}
            >
              View Details
            </button>
          ) : null}
          <button
            type="button"
            className="ws-btn ws-btn-subtle"
            data-testid="submission-panel-dismiss"
            onClick={onDismiss}
          >
            Close
          </button>
        </div>
      </div>

      {open ? (
        <div className="ws-sub-panel-body">
          {phase.kind === "error" ? (
            <div className="ws-console-alert" role="alert" data-testid="submission-error">
              {phase.message}
            </div>
          ) : null}

          {phase.kind === "submitting" ? (
            <div className="ws-console-placeholder" data-testid="submission-waiting">
              Saving workspace and submitting solution for judging...
            </div>
          ) : null}

          {phase.kind === "waiting" && casesToShow.length === 0 ? (
            <div className="ws-console-placeholder" data-testid="submission-waiting">
              Submission #{phase.submissionId} is{" "}
              {formatSubmissionStageLabel(
                phase.status,
                phase.judgedCases,
                phase.totalCases,
              ).toLowerCase()}{" "}
              via {phase.transport.toUpperCase()}...
            </div>
          ) : null}

          {finished && isBlindMasked ? (
            <div className="ws-console-placeholder" data-testid="submission-blind-notice">
              OI blind mode active. Your submission has been recorded and judged in the background;
              verdict and score remain hidden until the contest ends. Only your last submission counts.
            </div>
          ) : null}

          {finished?.error_message ? (
            <div className="ws-console-alert" role="alert" data-testid="submission-system-error">
              {finished.error_message}
            </div>
          ) : null}

          {finished?.compile_output ? (
            <div className="ws-console-block">
              <div className="ws-console-block-head">
                <span className="ws-console-label">Compiler Output</span>
              </div>
              <pre className="ws-console-pre mono" data-testid="submission-compile-output">
                {finished.compile_output}
              </pre>
            </div>
          ) : null}

          {casesToShow.length > 0 ? (
            <div className="ws-console-block">
              <div className="ws-console-block-head">
                <span className="ws-console-label">Test Cases</span>
              </div>
              <div className="ws-case-grid" data-testid="submission-case-grid">
                {casesToShow.map((tc) => (
                  <div
                    key={tc.case_id}
                    className={`ws-case-tile ${verdictToneClass(tc.verdict)}`}
                    data-testid={`submission-case-${tc.case_id}`}
                    title={tc.checker_message || undefined}
                  >
                    <div className="ws-case-tile-top">
                      <span className="mono">#{tc.case_id}</span>
                      {tc.subtask_id ? (
                        <span className="ws-case-subtask mono">{tc.subtask_id}</span>
                      ) : null}
                      <strong>{tc.verdict}</strong>
                    </div>
                    <div className="ws-case-tile-meta mono">
                      <span>{tc.time_ms} ms</span>
                      <span>{formatSubmissionMemoryKb(tc.memory_kb)}</span>
                    </div>
                    {tc.checker_message ? (
                      <div className="ws-case-tile-msg">{tc.checker_message}</div>
                    ) : null}
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
