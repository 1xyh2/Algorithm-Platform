"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiClientError,
  applyAdminEditProposal,
  approveAdminPromotionRequest,
  demoteAdminProblem,
  fetchAdminDataIssueReports,
  fetchAdminEditProposals,
  fetchAdminProblems,
  fetchAdminPromotionRequests,
  isAbortError,
  rejectAdminEditProposal,
  rejectAdminPromotionRequest,
  triageAdminDataIssueReport,
  triggerAdminPracticeRejudge,
} from "@/lib/api-client";
import {
  DATA_ISSUE_REASON_LABELS,
  dataIssueStatusBadgeClass,
  EDIT_PROPOSAL_TYPE_LABELS,
  editProposalStatusBadgeClass,
  formatPatchSummaryLines,
  promotionStatusBadgeClass,
} from "@/lib/governance-domain";
import type {
  DataIssueReportItem,
  DataIssueReportStatus,
  EditProposalItem,
  EditProposalStatus,
  ProblemListItem,
  PromotionRequestItem,
  PromotionRequestStatus,
} from "@/lib/types";

type GovernanceTab = "promotions" | "proposals" | "reports" | "stewardship";

function formatDateTime(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  const normalized = raw.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  return Number.isNaN(parsed.getTime()) ? raw : parsed.toLocaleString();
}

export function AdminGovernanceView() {
  const [activeTab, setActiveTab] = useState<GovernanceTab>("promotions");

  const [promoStatus, setPromoStatus] = useState<PromotionRequestStatus | "">("pending");
  const [promotions, setPromotions] = useState<PromotionRequestItem[]>([]);
  const [promoTotal, setPromoTotal] = useState(0);

  const [proposalStatus, setProposalStatus] = useState<EditProposalStatus | "">("pending");
  const [proposals, setProposals] = useState<EditProposalItem[]>([]);
  const [proposalTotal, setProposalTotal] = useState(0);

  const [reportStatus, setReportStatus] = useState<DataIssueReportStatus | "">("open");
  const [reports, setReports] = useState<DataIssueReportItem[]>([]);
  const [reportTotal, setReportTotal] = useState(0);

  const [publicProblems, setPublicProblems] = useState<ProblemListItem[]>([]);
  const [publicTotal, setPublicTotal] = useState(0);

  const [notesByKey, setNotesByKey] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const ctrlRef = useRef<AbortController | null>(null);

  const loadActiveTab = useCallback(async () => {
    ctrlRef.current?.abort();
    const controller = new AbortController();
    ctrlRef.current = controller;
    const seq = ++reqSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      if (activeTab === "promotions") {
        const res = await fetchAdminPromotionRequests(
          { status: promoStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setPromotions(res.items);
        setPromoTotal(res.total);
      } else if (activeTab === "proposals") {
        const res = await fetchAdminEditProposals(
          { status: proposalStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setProposals(res.items);
        setProposalTotal(res.total);
      } else if (activeTab === "reports") {
        const res = await fetchAdminDataIssueReports(
          { status: reportStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setReports(res.items);
        setReportTotal(res.total);
      } else {
        const res = await fetchAdminProblems(
          { visibility: "platform_public", page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setPublicProblems(res.items);
        setPublicTotal(res.total);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || seq !== reqSeqRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load governance queue");
      setLoading(false);
    }
  }, [activeTab, promoStatus, proposalStatus, reportStatus]);

  useEffect(() => {
    void loadActiveTab();
    return () => {
      ctrlRef.current?.abort();
    };
  }, [loadActiveTab]);

  const setNote = (key: string, value: string) => {
    setNotesByKey((prev) => ({ ...prev, [key]: value }));
  };

  const handlePromotionDecision = async (req: PromotionRequestItem, decision: "approve" | "reject") => {
    const key = `promo:${req.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      if (decision === "approve") {
        await approveAdminPromotionRequest(req.id, note);
        setFeedback(`Approved promotion for ${req.problem_code} into Platform Public.`);
      } else {
        await rejectAdminPromotionRequest(req.id, note);
        setFeedback(`Rejected promotion request #${req.id} for ${req.problem_code}.`);
      }
      await loadActiveTab();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to process promotion request",
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleProposalDecision = async (prop: EditProposalItem, decision: "apply" | "reject") => {
    const key = `prop:${prop.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      if (decision === "apply") {
        await applyAdminEditProposal(prop.id, note);
        setFeedback(`Applied edit proposal #${prop.id} to ${prop.problem_code}.`);
      } else {
        await rejectAdminEditProposal(prop.id, note);
        setFeedback(`Rejected edit proposal #${prop.id}.`);
      }
      await loadActiveTab();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to process edit proposal",
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleReportTriage = async (
    rep: DataIssueReportItem,
    action: "downgrade" | "resolve" | "dismiss",
  ) => {
    const key = `rep:${rep.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      await triageAdminDataIssueReport(rep.id, action, note);
      setFeedback(
        action === "downgrade"
          ? `Downgraded ${rep.problem_code} to draft and marked report #${rep.id} downgraded.`
          : `Marked report #${rep.id} as ${action === "resolve" ? "resolved" : "dismissed"}.`,
      );
      await loadActiveTab();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to triage data issue report",
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleRejudgePractice = async (problem: ProblemListItem) => {
    const key = `rejudge:${problem.problem_code}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const res = await triggerAdminPracticeRejudge(problem.problem_code);
      setFeedback(
        `Queued ${res.queued_count} practice submission(s) on low lane for ${res.problem_code} (bundle ${res.bundle_id} v${res.bundle_version}).`,
      );
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to trigger practice rejudge",
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleDemoteProblem = async (problem: ProblemListItem) => {
    const key = `demote:${problem.problem_code}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      await demoteAdminProblem(problem.problem_code, {
        reason: notesByKey[key]?.trim() || null,
      });
      setFeedback(`Demoted ${problem.problem_code} back to org_only.`);
      await loadActiveTab();
    } catch (err: unknown) {
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : "Failed to demote problem",
      );
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="section-stack" data-testid="admin-governance-view">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1 className="page-title">Platform Admin · Problem Governance</h1>
          <p className="page-subtitle">
            Curate Promotion Requests into Platform Public, apply original-org Edit Proposals,
            triage Data Issue Reports, and trigger low-lane Practice Rejudges.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-sm"
          disabled={loading}
          onClick={() => void loadActiveTab()}
        >
          Refresh
        </button>
      </div>

      <div className="row-actions" role="tablist" aria-label="Governance queues">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "promotions"}
          data-testid="gov-tab-promotions"
          className={`btn btn-sm ${activeTab === "promotions" ? "btn-primary" : ""}`}
          onClick={() => setActiveTab("promotions")}
        >
          Promotion Requests
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "proposals"}
          data-testid="gov-tab-proposals"
          className={`btn btn-sm ${activeTab === "proposals" ? "btn-primary" : ""}`}
          onClick={() => setActiveTab("proposals")}
        >
          Edit Proposals
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "reports"}
          data-testid="gov-tab-reports"
          className={`btn btn-sm ${activeTab === "reports" ? "btn-primary" : ""}`}
          onClick={() => setActiveTab("reports")}
        >
          Data Issue Reports
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "stewardship"}
          data-testid="gov-tab-stewardship"
          className={`btn btn-sm ${activeTab === "stewardship" ? "btn-primary" : ""}`}
          onClick={() => setActiveTab("stewardship")}
        >
          Public Stewardship &amp; Rejudge
        </button>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="governance-error">
          {error}
        </div>
      ) : null}

      {feedback ? (
        <div className="alert alert-success" role="status" data-testid="governance-feedback">
          {feedback}
        </div>
      ) : null}

      {activeTab === "promotions" ? (
        <section className="card" data-testid="admin-promotions-queue">
          <div className="card-header-row">
            <h2 className="section-heading" style={{ marginBottom: 0 }}>
              Promotion Requests ({promoTotal})
            </h2>
            <select
              aria-label="Filter promotion requests by status"
              className="select"
              style={{ width: "auto" }}
              data-testid="admin-promotions-status-filter"
              value={promoStatus}
              onChange={(e) => setPromoStatus(e.target.value as PromotionRequestStatus | "")}
            >
              <option value="pending">Pending</option>
              <option value="approved">Approved</option>
              <option value="rejected">Rejected</option>
              <option value="withdrawn">Withdrawn</option>
              <option value="">All</option>
            </select>
          </div>

          {loading ? (
            <p className="muted-note">Loading promotion requests...</p>
          ) : promotions.length === 0 ? (
            <p className="muted-note">No promotion requests match this filter.</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Problem</th>
                    <th>Origin Org</th>
                    <th>Requester</th>
                    <th>Note</th>
                    <th>Status</th>
                    <th>Created</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {promotions.map((req) => {
                    const key = `promo:${req.id}`;
                    return (
                      <tr key={req.id} data-testid={`admin-promotion-row-${req.id}`}>
                        <td className="mono">#{req.id}</td>
                        <td>
                          <Link href={`/problems/${req.problem_code}`} className="text-link">
                            <span className="mono">{req.problem_code}</span> · {req.problem_title}
                          </Link>
                        </td>
                        <td>{req.origin_org_name ?? `#${req.origin_org_id}`}</td>
                        <td className="mono">{req.requested_by_username ?? `#${req.requested_by}`}</td>
                        <td>{req.request_note ?? "—"}</td>
                        <td>
                          <span className={`badge ${promotionStatusBadgeClass(req.status)}`}>
                            {req.status}
                          </span>
                        </td>
                        <td>{formatDateTime(req.created_at)}</td>
                        <td>
                          {req.status === "pending" ? (
                            <div className="row-actions">
                              <input
                                className="inline-input"
                                placeholder="Review note..."
                                value={notesByKey[key] ?? ""}
                                onChange={(e) => setNote(key, e.target.value)}
                              />
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                disabled={busyKey === key}
                                data-testid={`approve-promotion-${req.id}`}
                                onClick={() => void handlePromotionDecision(req, "approve")}
                              >
                                Approve
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={busyKey === key}
                                data-testid={`reject-promotion-${req.id}`}
                                onClick={() => void handlePromotionDecision(req, "reject")}
                              >
                                Reject
                              </button>
                            </div>
                          ) : (
                            <span className="muted-note">{req.review_note ?? "—"}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : activeTab === "proposals" ? (
        <section className="card" data-testid="admin-proposals-queue">
          <div className="card-header-row">
            <h2 className="section-heading" style={{ marginBottom: 0 }}>
              Problem Edit Proposals ({proposalTotal})
            </h2>
            <select
              aria-label="Filter edit proposals by status"
              className="select"
              style={{ width: "auto" }}
              data-testid="admin-proposals-status-filter"
              value={proposalStatus}
              onChange={(e) => setProposalStatus(e.target.value as EditProposalStatus | "")}
            >
              <option value="pending">Pending</option>
              <option value="applied">Applied</option>
              <option value="rejected">Rejected</option>
              <option value="withdrawn">Withdrawn</option>
              <option value="">All</option>
            </select>
          </div>

          {loading ? (
            <p className="muted-note">Loading edit proposals...</p>
          ) : proposals.length === 0 ? (
            <p className="muted-note">No edit proposals match this filter.</p>
          ) : (
            <div className="section-stack" style={{ gap: 12 }}>
              {proposals.map((prop) => {
                const key = `prop:${prop.id}`;
                const patchLines = formatPatchSummaryLines(prop.patch_json);
                return (
                  <div
                    key={prop.id}
                    className="override-card"
                    data-testid={`admin-proposal-card-${prop.id}`}
                  >
                    <div className="card-header-row" style={{ marginBottom: 0 }}>
                      <div className="row-actions">
                        <span className="mono" style={{ fontWeight: 700 }}>
                          #{prop.id}
                        </span>
                        <Link href={`/problems/${prop.problem_code}`} className="text-link">
                          <span className="mono">{prop.problem_code}</span> · {prop.problem_title}
                        </Link>
                        <span className="badge badge-accent">
                          {EDIT_PROPOSAL_TYPE_LABELS[prop.proposal_type]}
                        </span>
                        <span className={`badge ${editProposalStatusBadgeClass(prop.status)}`}>
                          {prop.status}
                        </span>
                      </div>
                      <span className="muted-note">
                        {prop.origin_org_name ?? `Org #${prop.origin_org_id}`} · by{" "}
                        {prop.proposed_by_username ?? `#${prop.proposed_by}`} ·{" "}
                        {formatDateTime(prop.created_at)}
                      </span>
                    </div>

                    <div style={{ fontWeight: 600 }}>{prop.summary}</div>

                    <pre
                      className="sample-pre mono"
                      style={{ margin: 0, maxHeight: 180, overflow: "auto" }}
                      data-testid={`proposal-patch-${prop.id}`}
                    >
                      {patchLines.join("\n") || JSON.stringify(prop.patch_json, null, 2)}
                    </pre>

                    {prop.status === "pending" ? (
                      <div className="row-actions">
                        <input
                          className="inline-input"
                          placeholder="Review note..."
                          value={notesByKey[key] ?? ""}
                          onChange={(e) => setNote(key, e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          disabled={busyKey === key}
                          data-testid={`apply-proposal-${prop.id}`}
                          onClick={() => void handleProposalDecision(prop, "apply")}
                        >
                          Apply Proposal
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          disabled={busyKey === key}
                          data-testid={`reject-proposal-${prop.id}`}
                          onClick={() => void handleProposalDecision(prop, "reject")}
                        >
                          Reject
                        </button>
                      </div>
                    ) : (
                      <div className="muted-note">
                        Reviewed by {prop.reviewed_by_username ?? "—"} · {prop.review_note ?? "No note"}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : activeTab === "reports" ? (
        <section className="card" data-testid="admin-reports-queue">
          <div className="card-header-row">
            <h2 className="section-heading" style={{ marginBottom: 0 }}>
              Data Issue Reports ({reportTotal})
            </h2>
            <select
              aria-label="Filter data issue reports by status"
              className="select"
              style={{ width: "auto" }}
              data-testid="admin-reports-status-filter"
              value={reportStatus}
              onChange={(e) => setReportStatus(e.target.value as DataIssueReportStatus | "")}
            >
              <option value="open">Open</option>
              <option value="downgraded">Downgraded</option>
              <option value="resolved">Resolved</option>
              <option value="dismissed">Dismissed</option>
              <option value="">All</option>
            </select>
          </div>

          {loading ? (
            <p className="muted-note">Loading data issue reports...</p>
          ) : reports.length === 0 ? (
            <p className="muted-note">No data issue reports match this filter.</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Problem</th>
                    <th>Bundle</th>
                    <th>Submission</th>
                    <th>Reporter</th>
                    <th>Reason &amp; Description</th>
                    <th>Status</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {reports.map((rep) => {
                    const key = `rep:${rep.id}`;
                    return (
                      <tr key={rep.id} data-testid={`admin-report-row-${rep.id}`}>
                        <td className="mono">#{rep.id}</td>
                        <td>
                          <div>
                            <Link href={`/problems/${rep.problem_code}`} className="text-link">
                              <span className="mono">{rep.problem_code}</span> · {rep.problem_title}
                            </Link>
                          </div>
                          <div className="row-actions" style={{ marginTop: 4 }}>
                            <span className="badge">{rep.problem_status}</span>
                            <span className="badge">{rep.problem_visibility}</span>
                          </div>
                        </td>
                        <td className="mono">
                          <div>
                            {rep.bundle_id ?? `#${rep.test_bundle_id}`}
                            {rep.bundle_version !== null ? ` v${rep.bundle_version}` : ""}
                          </div>
                          <div className="row-actions" style={{ marginTop: 4 }}>
                            {rep.bundle_provenance ? (
                              <span className="badge">{rep.bundle_provenance}</span>
                            ) : null}
                            {rep.bundle_verified ? (
                              <span className="badge badge-success">verified</span>
                            ) : null}
                          </div>
                        </td>
                        <td className="mono">#{rep.submission_id}</td>
                        <td className="mono">
                          {rep.reporter_username ?? `#${rep.reporter_user_id}`} ({rep.reporter_role ?? "user"})
                        </td>
                        <td style={{ maxWidth: 280 }}>
                          <span className="badge badge-warning" style={{ marginBottom: 4 }}>
                            {DATA_ISSUE_REASON_LABELS[rep.reason_category]}
                          </span>
                          <div>{rep.description}</div>
                        </td>
                        <td>
                          <span className={`badge ${dataIssueStatusBadgeClass(rep.status)}`}>
                            {rep.status}
                          </span>
                        </td>
                        <td>
                          {rep.status === "open" ? (
                            <div className="row-actions">
                              <input
                                className="inline-input"
                                placeholder="Resolution note..."
                                value={notesByKey[key] ?? ""}
                                onChange={(e) => setNote(key, e.target.value)}
                              />
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={busyKey === key}
                                data-testid={`downgrade-report-${rep.id}`}
                                onClick={() => void handleReportTriage(rep, "downgrade")}
                              >
                                Downgrade
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                disabled={busyKey === key}
                                data-testid={`resolve-report-${rep.id}`}
                                onClick={() => void handleReportTriage(rep, "resolve")}
                              >
                                Resolve
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={busyKey === key}
                                data-testid={`dismiss-report-${rep.id}`}
                                onClick={() => void handleReportTriage(rep, "dismiss")}
                              >
                                Dismiss
                              </button>
                            </div>
                          ) : (
                            <span className="muted-note">{rep.resolution_note ?? "—"}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : (
        <section className="card" data-testid="admin-stewardship-section">
          <div className="card-header-row">
            <h2 className="section-heading" style={{ marginBottom: 0 }}>
              Platform Public Problems ({publicTotal})
            </h2>
          </div>

          {loading ? (
            <p className="muted-note">Loading Platform Public problems...</p>
          ) : publicProblems.length === 0 ? (
            <p className="muted-note">No Platform Public problems yet.</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Code</th>
                    <th>Title</th>
                    <th>Status</th>
                    <th>Origin Org</th>
                    <th>Submissions (AC / Total)</th>
                    <th>Stewardship Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {publicProblems.map((prob) => {
                    const rejudgeKey = `rejudge:${prob.problem_code}`;
                    const demoteKey = `demote:${prob.problem_code}`;
                    return (
                      <tr key={prob.id} data-testid={`stewardship-row-${prob.problem_code}`}>
                        <td className="mono" style={{ fontWeight: 700 }}>
                          {prob.problem_code}
                        </td>
                        <td>
                          <Link href={`/problems/${prob.problem_code}`} className="text-link">
                            {prob.title}
                          </Link>
                        </td>
                        <td>
                          <span className="badge">{prob.status}</span>
                        </td>
                        <td className="mono">
                          {prob.origin_org_id !== null ? `Org #${prob.origin_org_id}` : "Platform"}
                        </td>
                        <td className="mono">
                          {prob.accepted_count} / {prob.submission_count}
                        </td>
                        <td>
                          <div className="row-actions">
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              disabled={busyKey === rejudgeKey || !prob.has_test_bundle}
                              data-testid={`gov-rejudge-${prob.problem_code}`}
                              onClick={() => void handleRejudgePractice(prob)}
                            >
                              {busyKey === rejudgeKey ? "Queueing..." : "Rejudge Practice"}
                            </button>
                            {prob.origin_org_id !== null ? (
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={busyKey === demoteKey}
                                data-testid={`gov-demote-${prob.problem_code}`}
                                onClick={() => void handleDemoteProblem(prob)}
                              >
                                Demote to Org Only
                              </button>
                            ) : null}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
