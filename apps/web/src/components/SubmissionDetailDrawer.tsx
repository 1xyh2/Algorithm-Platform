"use client";

import { useState } from "react";

import {
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
} from "@/lib/submission-api";

export interface SubmissionDetailDrawerProps {
  submission: SubmissionDetail | null;
  loading?: boolean;
  error?: string | null;
  onClose: () => void;
  onReportDataIssue?: (submission: SubmissionDetail) => void;
}

export function SubmissionDetailDrawer({
  submission,
  loading = false,
  error = null,
  onClose,
  onReportDataIssue,
}: SubmissionDetailDrawerProps) {
  const [copied, setCopied] = useState(false);

  if (!submission && !loading && !error) {
    return null;
  }

  const handleCopyCode = async () => {
    if (!submission) {
      return;
    }
    try {
      await navigator.clipboard.writeText(submission.source_code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div
      className="ws-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Submission detail"
      data-testid="submission-detail-drawer"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="ws-sub-detail-modal">
        <div className="ws-sub-detail-header">
          <div className="ws-editor-toolbar-group">
            <h2 style={{ margin: 0, fontSize: 16 }}>
              {submission ? `Submission #${submission.id}` : "Submission Detail"}
            </h2>
            {submission ? (
              <span
                className={`ws-verdict-pill ${
                  submission.blind_masked
                    ? "pending"
                    : verdictToneClass(submission.verdict ?? submission.status)
                }`}
                data-testid="submission-detail-verdict"
              >
                {submission.blind_masked
                  ? "OI Blind (Hidden)"
                  : (submission.verdict ?? submission.status)}
              </span>
            ) : null}
            {submission?.raw_score !== null &&
            submission?.raw_score !== undefined &&
            submission.max_score !== null ? (
              <span className="ws-console-chip mono" data-testid="submission-detail-score">
                Score {submission.raw_score} / {submission.max_score}
              </span>
            ) : null}
          </div>
          <div className="ws-editor-toolbar-group">
            {submission && onReportDataIssue ? (
              <button
                type="button"
                className="ws-btn"
                data-testid="submission-report-data-issue-btn"
                onClick={() => onReportDataIssue(submission)}
              >
                Report Data Issue
              </button>
            ) : null}
            <button
              type="button"
              className="ws-btn"
              data-testid="submission-detail-close"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        </div>

        <div className="ws-sub-detail-body">
          {loading ? (
            <div className="ws-console-placeholder">Loading submission details...</div>
          ) : error ? (
            <div className="ws-console-alert" role="alert">
              {error}
            </div>
          ) : submission ? (
            <>
              <div className="ws-sub-meta-grid mono">
                <div>
                  <span className="ws-console-label">Problem</span>
                  <div>{submission.problem_code ?? `#${submission.problem_id}`}</div>
                </div>
                <div>
                  <span className="ws-console-label">Language</span>
                  <div>{submission.language}</div>
                </div>
                <div>
                  <span className="ws-console-label">Time</span>
                  <div>{submission.time_ms !== null ? `${submission.time_ms} ms` : "-"}</div>
                </div>
                <div>
                  <span className="ws-console-label">Memory</span>
                  <div>{formatSubmissionMemoryKb(submission.memory_kb)}</div>
                </div>
                <div>
                  <span className="ws-console-label">Passed Cases</span>
                  <div>
                    {submission.blind_masked
                      ? "Hidden"
                      : `${submission.passed_cases ?? 0} / ${submission.total_cases}`}
                  </div>
                </div>
                <div>
                  <span className="ws-console-label">Test Bundle</span>
                  <div>
                    {submission.bundle_id} v{submission.bundle_version}
                  </div>
                </div>
                <div>
                  <span className="ws-console-label">Submitted</span>
                  <div>{new Date(submission.created_at).toLocaleString()}</div>
                </div>
                {submission.username ? (
                  <div>
                    <span className="ws-console-label">Author</span>
                    <div>{submission.display_name || submission.username}</div>
                  </div>
                ) : null}
              </div>

              {submission.blind_masked ? (
                <div className="ws-console-placeholder" data-testid="submission-detail-blind-notice">
                  Verdict, score, time, memory, and per-case results are hidden until this OI contest ends.
                </div>
              ) : null}

              {submission.error_message ? (
                <div className="ws-console-alert" role="alert">
                  {submission.error_message}
                </div>
              ) : null}

              {submission.compile_output ? (
                <div className="ws-console-block">
                  <div className="ws-console-block-head">
                    <span className="ws-console-label">Compiler Output</span>
                  </div>
                  <pre className="ws-console-pre mono" data-testid="submission-detail-compile-output">
                    {submission.compile_output}
                  </pre>
                </div>
              ) : null}

              {(submission.case_results ?? []).length > 0 ? (
                <div className="ws-console-block">
                  <div className="ws-console-block-head">
                    <span className="ws-console-label">Per-Case Breakdown</span>
                  </div>
                  <div className="ws-case-grid" data-testid="submission-detail-case-grid">
                    {(submission.case_results ?? []).map((tc) => (
                      <div
                        key={tc.case_id}
                        className={`ws-case-tile ${verdictToneClass(tc.verdict)}`}
                        data-testid={`submission-detail-case-${tc.case_id}`}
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

              <div className="ws-console-block">
                <div className="ws-console-block-head">
                  <span className="ws-console-label">Submitted Source Code Snapshot</span>
                  <button
                    type="button"
                    className="ws-btn ws-btn-subtle"
                    onClick={() => void handleCopyCode()}
                  >
                    {copied ? "Copied" : "Copy Code"}
                  </button>
                </div>
                <pre
                  className="ws-console-pre ws-sub-code-pre mono"
                  data-testid="submission-detail-source-code"
                >
                  {submission.source_code}
                </pre>
              </div>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
