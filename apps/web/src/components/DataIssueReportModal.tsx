"use client";

import { useEffect, useState, type FormEvent } from "react";

import { ApiClientError, createDataIssueReport } from "@/lib/api-client";
import { DATA_ISSUE_REASON_LABELS } from "@/lib/governance-domain";
import type { SubmissionSummary } from "@/lib/submission-api";
import type { DataIssueReasonCategory, DataIssueReportCreateResponse } from "@/lib/types";

export interface DataIssueReportModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  submissions: SubmissionSummary[];
  initialSubmissionId?: number | null;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (result: DataIssueReportCreateResponse) => void;
}

const REASON_OPTIONS: DataIssueReasonCategory[] = [
  "wrong_output",
  "invalid_input",
  "time_limit",
  "spj_needed",
  "other",
];

export function DataIssueReportModal({
  open,
  problemCode,
  problemTitle,
  submissions,
  initialSubmissionId = null,
  actingOrgId,
  onClose,
  onSubmitted,
}: DataIssueReportModalProps) {
  const [submissionIdInput, setSubmissionIdInput] = useState("");
  const [reasonCategory, setReasonCategory] = useState<DataIssueReasonCategory>("wrong_output");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setSubmissionIdInput(initialSubmissionId !== null ? String(initialSubmissionId) : "");
    setReasonCategory("wrong_output");
    setDescription("");
    setError(null);
  }, [initialSubmissionId, open]);

  useEffect(() => {
    if (!open || submissionIdInput) {
      return;
    }
    if (submissions.length > 0) {
      setSubmissionIdInput(String(submissions[0].id));
    }
  }, [open, submissionIdInput, submissions]);

  if (!open) {
    return null;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsedSubId = Number.parseInt(submissionIdInput.trim(), 10);
    if (!Number.isInteger(parsedSubId) || parsedSubId <= 0) {
      setError("Select or enter a valid submission ID for this problem.");
      return;
    }
    const cleanedDesc = description.trim();
    if (!cleanedDesc) {
      setError("Describe the suspected test data issue.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await createDataIssueReport(
        problemCode,
        {
          submission_id: parsedSubId,
          reason_category: reasonCategory,
          description: cleanedDesc,
        },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to submit data issue report",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Report Test Data Issue"
      data-testid="data-issue-report-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget && !submitting) {
          onClose();
        }
      }}
    >
      <div className="modal-card" style={{ maxWidth: 520 }}>
        <div className="card-header-row" style={{ marginBottom: 12 }}>
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              Report Test Data Issue
            </h2>
            <p className="muted-note" style={{ margin: 0 }}>
              {problemCode} · {problemTitle}
            </p>
          </div>
          <button
            type="button"
            className="btn btn-sm"
            disabled={submitting}
            onClick={onClose}
          >
            Close
          </button>
        </div>

        {error ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
            {error}
          </div>
        ) : null}

        <form className="form-stack" onSubmit={(event) => void handleSubmit(event)}>
          <div className="field">
            <label htmlFor="data-issue-submission-id">Reference Submission</label>
            {submissions.length > 0 ? (
              <select
                id="data-issue-submission-id"
                className="select mono"
                data-testid="data-issue-submission-select"
                value={submissionIdInput}
                onChange={(event) => setSubmissionIdInput(event.target.value)}
              >
                {submissions.map((sub) => (
                  <option key={sub.id} value={String(sub.id)}>
                    #{sub.id} · {sub.verdict ?? sub.status} · {sub.language} (bundle v
                    {sub.bundle_version})
                  </option>
                ))}
              </select>
            ) : (
              <input
                id="data-issue-submission-id"
                className="input mono"
                inputMode="numeric"
                placeholder="Enter your submission ID"
                data-testid="data-issue-submission-input"
                value={submissionIdInput}
                onChange={(event) => setSubmissionIdInput(event.target.value)}
              />
            )}
          </div>

          <div className="field">
            <label htmlFor="data-issue-reason">Issue Category</label>
            <select
              id="data-issue-reason"
              className="select"
              data-testid="data-issue-reason-select"
              value={reasonCategory}
              onChange={(event) => setReasonCategory(event.target.value as DataIssueReasonCategory)}
            >
              {REASON_OPTIONS.map((cat) => (
                <option key={cat} value={cat}>
                  {DATA_ISSUE_REASON_LABELS[cat]}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="data-issue-description">Details</label>
            <textarea
              id="data-issue-description"
              className="md-textarea"
              rows={4}
              placeholder="Explain which case or constraint appears inconsistent with the statement."
              data-testid="data-issue-description-input"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
          </div>

          <div className="row-actions" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn" disabled={submitting} onClick={onClose}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
              data-testid="data-issue-submit-btn"
            >
              {submitting ? "Submitting..." : "Submit Report"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
