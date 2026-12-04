"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchStudentAssignmentDetail } from "@/lib/assignment-api";
import {
  ASSIGNMENT_CELL_META,
  formatAssignmentTimestamp,
  formatCompletionPercent,
  type StudentAssignmentDetail,
} from "@/lib/assignment-domain";
import "./assignments.css";

interface StudentAssignmentDetailViewProps {
  assignmentId: string;
}

export function StudentAssignmentDetailView({ assignmentId }: StudentAssignmentDetailViewProps) {
  const [detail, setDetail] = useState<StudentAssignmentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchStudentAssignmentDetail(assignmentId, controller.signal)
      .then((resp) => {
        if (!controller.signal.aborted) {
          setDetail(resp);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load assignment");
        setLoading(false);
      });
    return () => controller.abort();
  }, [assignmentId]);

  if (loading) {
    return (
      <div className="card">
        <p className="muted-note">Loading assignment...</p>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="card error-card" data-testid="student-assignment-not-found">
        <h2 className="section-heading">Assignment unavailable</h2>
        <p className="muted-note">{error ?? "This assignment is not accessible."}</p>
        <div style={{ marginTop: 14 }}>
          <Link href="/assignments" className="btn">
            Back to Assignments
          </Link>
        </div>
      </div>
    );
  }

  const onTimePct =
    detail.progress.total_problems > 0
      ? (detail.progress.completed_on_time / detail.progress.total_problems) * 100
      : 0;
  const latePct =
    detail.progress.total_problems > 0
      ? (detail.progress.completed_late / detail.progress.total_problems) * 100
      : 0;

  return (
    <div className="section-stack" data-testid="student-assignment-detail-view">
      <div className="page-header">
        <div>
          <div className="row-actions" style={{ marginBottom: 6 }}>
            <Link href="/assignments" className="text-link">
              ← My Assignments
            </Link>
            <span className={detail.hard_deadline ? "badge badge-danger" : "badge"}>
              {detail.hard_deadline ? "Hard Deadline" : "Soft Deadline"}
            </span>
            {detail.is_overdue ? <span className="badge badge-warning">Past Due</span> : null}
          </div>
          <h1 className="page-title" data-testid="student-assignment-title">
            {detail.title}
          </h1>
          <p className="page-subtitle">
            Due: {formatAssignmentTimestamp(detail.due_at)}
            {detail.description ? ` · ${detail.description}` : ""}
          </p>
        </div>
      </div>

      <div className="card section-stack" style={{ gap: 10 }}>
        <div className="row-actions" style={{ justifyContent: "space-between" }}>
          <strong>Personal Progress</strong>
          <span className="mono" style={{ fontWeight: 700 }} data-testid="student-assignment-progress">
            {detail.progress.completed_total}/{detail.progress.total_problems} completed (
            {formatCompletionPercent(detail.progress.completion_rate)})
          </span>
        </div>
        <div className="asgn-progress-bar">
          <div className="asgn-progress-ontime" style={{ width: `${onTimePct}%` }} />
          <div className="asgn-progress-late" style={{ width: `${latePct}%` }} />
        </div>
        <div className="muted-note">
          {detail.progress.pre_assigned_count} pre-assigned AC · {detail.progress.on_time_count}{" "}
          on-time AC · {detail.progress.completed_late} late AC
        </div>
      </div>

      <div className="card">
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Problem</th>
                <th>Difficulty</th>
                <th>Status</th>
                <th>First AC</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {detail.problems.map((prob, index) => {
                const meta = ASSIGNMENT_CELL_META[prob.cell_status];
                return (
                  <tr
                    key={prob.problem_id}
                    data-testid={`student-assignment-problem-${prob.problem_code}`}
                    data-cell-status={prob.cell_status}
                  >
                    <td className="mono">{index + 1}</td>
                    <td>
                      <Link
                        href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                        className="text-link"
                        style={{ fontWeight: 700 }}
                      >
                        <span className="mono">{prob.problem_code}</span> · {prob.title}
                      </Link>
                    </td>
                    <td>
                      <span className="badge">{prob.difficulty}</span>
                    </td>
                    <td>
                      <span className={meta.badgeClass}>{meta.label}</span>
                    </td>
                    <td className="mono muted-note">
                      {prob.first_ac_at ? formatAssignmentTimestamp(prob.first_ac_at) : "—"}
                    </td>
                    <td>
                      <Link
                        href={`/problems/${encodeURIComponent(prob.problem_code)}`}
                        className="btn btn-sm btn-primary"
                        data-testid={`student-solve-problem-${prob.problem_code}`}
                      >
                        Solve
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
