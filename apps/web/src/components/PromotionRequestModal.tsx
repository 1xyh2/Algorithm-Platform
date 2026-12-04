"use client";

import { useEffect, useState, type FormEvent } from "react";

import { ApiClientError, createTeachPromotionRequest } from "@/lib/api-client";
import type { PromotionRequestItem } from "@/lib/types";

export interface PromotionRequestModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (request: PromotionRequestItem) => void;
}

export function PromotionRequestModal({
  open,
  problemCode,
  problemTitle,
  actingOrgId,
  onClose,
  onSubmitted,
}: PromotionRequestModalProps) {
  const [requestNote, setRequestNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setRequestNote("");
    setError(null);
  }, [open, problemCode]);

  if (!open) {
    return null;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const created = await createTeachPromotionRequest(
        problemCode,
        { request_note: requestNote.trim() || null },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to submit promotion request",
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
      aria-label="Request Promotion to Platform Public"
      data-testid="promotion-request-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget && !submitting) {
          onClose();
        }
      }}
    >
      <div className="modal-card" style={{ maxWidth: 500 }}>
        <div className="card-header-row" style={{ marginBottom: 12 }}>
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              Request Promotion to Platform Public
            </h2>
            <p className="muted-note" style={{ margin: 0 }}>
              {problemCode} · {problemTitle}
            </p>
          </div>
          <button type="button" className="btn btn-sm" disabled={submitting} onClick={onClose}>
            Close
          </button>
        </div>

        <p className="muted-note" style={{ marginTop: 0 }}>
          Once approved by Platform Super Admin, write stewardship moves to Platform Admin while
          preserving your organization attribution. Future edits go through Edit Proposals.
        </p>

        {error ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
            {error}
          </div>
        ) : null}

        <form className="form-stack" onSubmit={(event) => void handleSubmit(event)}>
          <div className="field">
            <label htmlFor="promotion-request-note">Reviewer Note (optional)</label>
            <textarea
              id="promotion-request-note"
              className="md-textarea"
              rows={3}
              placeholder="Explain why this problem is ready for Platform Public."
              data-testid="promotion-request-note-input"
              value={requestNote}
              onChange={(event) => setRequestNote(event.target.value)}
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
              data-testid="promotion-request-submit-btn"
            >
              {submitting ? "Submitting..." : "Submit Promotion Request"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
