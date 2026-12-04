"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiClientError, isAbortError } from "@/lib/api-client";
import { fetchStudentAssignments } from "@/lib/assignment-api";
import {
  formatAssignmentTimestamp,
  formatCompletionPercent,
  type StudentAssignmentSummary,
} from "@/lib/assignment-domain";
import "./assignments.css";

export function StudentAssignmentsView() {
  const [items, setItems] = useState<StudentAssignmentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchStudentAssignments(controller.signal)
      .then((resp) => {
        if (!controller.signal.aborted) {
          setItems(resp.items);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        setError(err instanceof ApiClientError ? err.message : "Failed to load assignments");
        setLoading(false);
      });
    return () => controller.abort();
  }, []);

  return (
    <div className="section-stack" data-testid="student-assignments-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">My Assignments</h1>
          <p className="page-subtitle">
            Published practice assignments for your classes. Any accepted solution in the Problem Bank counts automatically.
          </p>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      {loading ? (
        <div className="card">
          <p className="muted-note">Loading your assignments...</p>
        </div>
      ) : items.length === 0 ? (
        <div className="card" data-testid="student-assignments-empty">
          <p className="muted-note">No active assignments are assigned to you right now.</p>
        </div>
      ) : (
        <div className="section-stack">
          {items.map((item) => {
            const onTimePct =
              item.progress.total_problems > 0
                ? (item.progress.completed_on_time / item.progress.total_problems) * 100
                : 0;
            const latePct =
              item.progress.total_problems > 0
                ? (item.progress.completed_late / item.progress.total_problems) * 100
                : 0;
            return (
              <div
                key={item.id}
                className="asgn-student-card"
                data-testid={`student-assignment-card-${item.id}`}
              >
                <div className="card-header-row" style={{ marginBottom: 0 }}>
                  <div>
                    <Link
                      href={`/assignments/${item.id}`}
                      className="text-link"
                      style={{ fontSize: 17, fontWeight: 700 }}
                      data-testid={`student-open-assignment-${item.id}`}
                    >
                      {item.title}
                    </Link>
                    {item.description ? (
                      <p className="muted-note" style={{ marginTop: 4 }}>
                        {item.description}
                      </p>
                    ) : null}
                  </div>
                  <div className="row-actions">
                    <span className={item.hard_deadline ? "badge badge-danger" : "badge"}>
                      {item.hard_deadline ? "Hard Deadline" : "Soft Deadline"}
                    </span>
                    {item.is_overdue ? (
                      <span className="badge badge-warning">Past Due</span>
                    ) : null}
                    <Link href={`/assignments/${item.id}`} className="btn btn-sm btn-primary">
                      Open
                    </Link>
                  </div>
                </div>

                <div className="row-actions" style={{ justifyContent: "space-between" }}>
                  <span className="muted-note">
                    Due: {formatAssignmentTimestamp(item.due_at)}
                  </span>
                  <span className="mono" style={{ fontWeight: 700, fontSize: 13 }}>
                    {item.progress.completed_total}/{item.progress.total_problems} solved (
                    {formatCompletionPercent(item.progress.completion_rate)})
                  </span>
                </div>

                <div className="asgn-progress-bar">
                  <div className="asgn-progress-ontime" style={{ width: `${onTimePct}%` }} />
                  <div className="asgn-progress-late" style={{ width: `${latePct}%` }} />
                </div>
                <div className="muted-note">
                  {item.progress.completed_on_time} on-time · {item.progress.completed_late} late
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
