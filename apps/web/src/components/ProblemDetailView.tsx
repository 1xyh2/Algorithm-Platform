"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ProblemStatementPanel } from "@/components/ProblemStatementPanel";
import { ApiClientError, fetchProblemDetail, isAbortError } from "@/lib/api-client";
import { hasRoleAtLeast, type ProblemDetail } from "@/lib/types";

interface ProblemDetailViewProps {
  problemId: string;
}

interface LoadedProblemDetail {
  scopeKey: string;
  problemId: string;
  data: ProblemDetail;
}

export function ProblemDetailView({ problemId }: ProblemDetailViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedProblemDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const scopeEpochRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    const epoch = scopeEpochRef.current;

    setLoaded(null);
    setError(null);
    setLoading(true);

    if (waitingForInitialOrg || switchingOrg) {
      return;
    }

    const controller = new AbortController();
    fetchProblemDetail(
      problemId,
      isSuperAdmin ? actingOrgId : undefined,
      controller.signal,
    )
      .then((detail) => {
        if (!controller.signal.aborted && epoch === scopeEpochRef.current) {
          setLoaded({ scopeKey, problemId, data: detail });
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
          return;
        }
        const message =
          err instanceof ApiClientError && err.status === 404
            ? "Problem not found or unavailable in your organization."
            : err instanceof Error
              ? err.message
              : "Failed to load problem";
        setLoaded(null);
        setError(message);
        setLoading(false);
      });
    return () => {
      scopeEpochRef.current += 1;
      controller.abort();
    };
  }, [actingOrgId, isSuperAdmin, problemId, scopeKey, switchingOrg, waitingForInitialOrg]);

  const problem =
    !waitingForInitialOrg &&
    !switchingOrg &&
    loaded?.scopeKey === scopeKey &&
    loaded?.problemId === problemId
      ? loaded.data
      : null;

  return (
    <div className="section-stack" data-testid="problem-detail-view">
      <div className="row-actions" style={{ justifyContent: "space-between" }}>
        <Link href="/problems" className="btn btn-sm">
          Back to Problems
        </Link>
        {problem && hasRoleAtLeast(user.role, "teacher") ? (
          <Link
            href={problem.visibility === "platform_public" ? "/admin/problems" : "/teach/problems"}
            className="btn btn-sm"
          >
            Manage in Problem Bank
          </Link>
        ) : null}
      </div>

      {loading ? (
        <div className="card">
          <p className="muted-note">Loading problem statement...</p>
        </div>
      ) : error || !problem ? (
        <div className="card error-card" data-testid="problem-not-found-card">
          <h1 className="page-title" style={{ marginBottom: 8 }}>
            Problem Unavailable
          </h1>
          <p className="page-subtitle" style={{ marginBottom: 16 }}>
            {error ?? "Problem not found."}
          </p>
          <Link href="/problems" className="btn btn-primary">
            Return to Problem Bank
          </Link>
        </div>
      ) : (
        <ProblemStatementPanel problem={problem} />
      )}
    </div>
  );
}
