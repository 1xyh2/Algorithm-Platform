"use client";

import { useEffect, useState, type FormEvent } from "react";

import { ApiClientError, createTeachEditProposal } from "@/lib/api-client";
import { EDIT_PROPOSAL_TYPE_LABELS } from "@/lib/governance-domain";
import type { EditProposalItem, EditProposalType, ProblemDifficulty } from "@/lib/types";

export interface EditProposalModalProps {
  open: boolean;
  problemCode: string;
  problemTitle: string;
  initialTimeLimitMs?: number;
  initialMemoryLimitKb?: number;
  actingOrgId?: number | null;
  onClose: () => void;
  onSubmitted?: (proposal: EditProposalItem) => void;
}

const PROPOSAL_TYPES: EditProposalType[] = [
  "statement",
  "limits",
  "testdata_note",
  "general",
];

export function EditProposalModal({
  open,
  problemCode,
  problemTitle,
  initialTimeLimitMs = 1000,
  initialMemoryLimitKb = 262144,
  actingOrgId,
  onClose,
  onSubmitted,
}: EditProposalModalProps) {
  const [proposalType, setProposalType] = useState<EditProposalType>("statement");
  const [summary, setSummary] = useState("");
  const [lang, setLang] = useState("zh");
  const [title, setTitle] = useState("");
  const [descriptionMd, setDescriptionMd] = useState("");
  const [timeLimitMs, setTimeLimitMs] = useState(String(initialTimeLimitMs));
  const [memoryLimitKb, setMemoryLimitKb] = useState(String(initialMemoryLimitKb));
  const [note, setNote] = useState("");
  const [difficulty, setDifficulty] = useState<ProblemDifficulty | "">("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setProposalType("statement");
    setSummary("");
    setLang("zh");
    setTitle(problemTitle);
    setDescriptionMd("");
    setTimeLimitMs(String(initialTimeLimitMs));
    setMemoryLimitKb(String(initialMemoryLimitKb));
    setNote("");
    setDifficulty("");
    setError(null);
  }, [initialMemoryLimitKb, initialTimeLimitMs, open, problemTitle]);

  if (!open) {
    return null;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleanedSummary = summary.trim();
    if (!cleanedSummary) {
      setError("Summary is required.");
      return;
    }

    let patchJson: Record<string, unknown>;
    if (proposalType === "statement") {
      patchJson = { lang: lang.trim().toLowerCase() || "zh" };
      if (title.trim()) {
        patchJson.title = title.trim();
      }
      if (descriptionMd.trim()) {
        patchJson.description_md = descriptionMd;
      }
      if (Object.keys(patchJson).length <= 1) {
        setError("Provide a revised title or description for the statement proposal.");
        return;
      }
    } else if (proposalType === "limits") {
      const parsedTime = Number.parseInt(timeLimitMs.trim(), 10);
      const parsedMem = Number.parseInt(memoryLimitKb.trim(), 10);
      if (!Number.isInteger(parsedTime) || parsedTime < 100 || parsedTime > 30000) {
        setError("Time limit must be between 100 and 30000 ms.");
        return;
      }
      if (!Number.isInteger(parsedMem) || parsedMem < 16384 || parsedMem > 2097152) {
        setError("Memory limit must be between 16384 and 2097152 KiB.");
        return;
      }
      patchJson = { time_limit_ms: parsedTime, memory_limit_kb: parsedMem };
    } else if (proposalType === "testdata_note") {
      if (!note.trim()) {
        setError("Provide details for the test data note.");
        return;
      }
      patchJson = { note: note.trim() };
    } else {
      patchJson = {};
      if (note.trim()) {
        patchJson.note = note.trim();
      }
      if (difficulty) {
        patchJson.difficulty = difficulty;
      }
      if (Object.keys(patchJson).length === 0) {
        setError("Provide a note or difficulty update.");
        return;
      }
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await createTeachEditProposal(
        problemCode,
        {
          proposal_type: proposalType,
          summary: cleanedSummary,
          patch_json: patchJson,
        },
        actingOrgId,
      );
      onSubmitted?.(created);
      onClose();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to submit edit proposal",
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
      aria-label="Submit Edit Proposal"
      data-testid="edit-proposal-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget && !submitting) {
          onClose();
        }
      }}
    >
      <div className="modal-card" style={{ maxWidth: 580 }}>
        <div className="card-header-row" style={{ marginBottom: 12 }}>
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              Propose Errata for Platform Public Problem
            </h2>
            <p className="muted-note" style={{ margin: 0 }}>
              {problemCode} · {problemTitle}
            </p>
          </div>
          <button type="button" className="btn btn-sm" disabled={submitting} onClick={onClose}>
            Close
          </button>
        </div>

        {error ? (
          <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
            {error}
          </div>
        ) : null}

        <form className="form-stack" onSubmit={(event) => void handleSubmit(event)}>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="proposal-type">Proposal Type</label>
              <select
                id="proposal-type"
                className="select"
                data-testid="edit-proposal-type-select"
                value={proposalType}
                onChange={(event) => setProposalType(event.target.value as EditProposalType)}
              >
                {PROPOSAL_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {EDIT_PROPOSAL_TYPE_LABELS[t]}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="proposal-summary">Summary</label>
              <input
                id="proposal-summary"
                className="input"
                maxLength={255}
                placeholder="e.g. Fix sample constraint typo"
                data-testid="edit-proposal-summary-input"
                value={summary}
                onChange={(event) => setSummary(event.target.value)}
              />
            </div>
          </div>

          {proposalType === "statement" ? (
            <>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="proposal-lang">Statement Language</label>
                  <select
                    id="proposal-lang"
                    className="select mono"
                    value={lang}
                    onChange={(event) => setLang(event.target.value)}
                  >
                    <option value="zh">zh</option>
                    <option value="en">en</option>
                    <option value="ja">ja</option>
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="proposal-title">Updated Title</label>
                  <input
                    id="proposal-title"
                    className="input"
                    data-testid="edit-proposal-title-input"
                    value={title}
                    onChange={(event) => setTitle(event.target.value)}
                  />
                </div>
              </div>
              <div className="field">
                <label htmlFor="proposal-desc">Updated Description Markdown (optional)</label>
                <textarea
                  id="proposal-desc"
                  className="md-textarea"
                  rows={5}
                  placeholder="Leave blank to keep current description unchanged."
                  data-testid="edit-proposal-description-input"
                  value={descriptionMd}
                  onChange={(event) => setDescriptionMd(event.target.value)}
                />
              </div>
            </>
          ) : proposalType === "limits" ? (
            <div className="form-grid">
              <div className="field">
                <label htmlFor="proposal-time-ms">Time Limit (ms)</label>
                <input
                  id="proposal-time-ms"
                  className="input mono"
                  inputMode="numeric"
                  data-testid="edit-proposal-time-input"
                  value={timeLimitMs}
                  onChange={(event) => setTimeLimitMs(event.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="proposal-mem-kb">Memory Limit (KiB)</label>
                <input
                  id="proposal-mem-kb"
                  className="input mono"
                  inputMode="numeric"
                  data-testid="edit-proposal-memory-input"
                  value={memoryLimitKb}
                  onChange={(event) => setMemoryLimitKb(event.target.value)}
                />
              </div>
            </div>
          ) : proposalType === "testdata_note" ? (
            <div className="field">
              <label htmlFor="proposal-note">Test Data Note</label>
              <textarea
                id="proposal-note"
                className="md-textarea"
                rows={4}
                placeholder="Describe suggested test data adjustments for Super Admin."
                data-testid="edit-proposal-note-input"
                value={note}
                onChange={(event) => setNote(event.target.value)}
              />
            </div>
          ) : (
            <>
              <div className="field">
                <label htmlFor="proposal-difficulty">Difficulty (optional)</label>
                <select
                  id="proposal-difficulty"
                  className="select"
                  value={difficulty}
                  onChange={(event) => setDifficulty(event.target.value as ProblemDifficulty | "")}
                >
                  <option value="">Unchanged</option>
                  <option value="easy">Easy</option>
                  <option value="medium">Medium</option>
                  <option value="hard">Hard</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="proposal-general-note">Note</label>
                <textarea
                  id="proposal-general-note"
                  className="md-textarea"
                  rows={3}
                  value={note}
                  onChange={(event) => setNote(event.target.value)}
                />
              </div>
            </>
          )}

          <div className="row-actions" style={{ justifyContent: "flex-end" }}>
            <button type="button" className="btn" disabled={submitting} onClick={onClose}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
              data-testid="edit-proposal-submit-btn"
            >
              {submitting ? "Submitting..." : "Submit Edit Proposal"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
