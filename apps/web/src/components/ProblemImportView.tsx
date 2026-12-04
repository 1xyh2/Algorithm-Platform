"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  importAdminProblems,
  importTeachProblems,
  isAbortError,
} from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import type {
  ImportConflictPolicy,
  ProblemImportReport,
  ProblemVisibility,
} from "@/lib/types";

interface ProblemImportViewProps {
  mode: "teach" | "admin";
}

export function ProblemImportView({ mode }: ProblemImportViewProps) {
  const { user, actingOrgId, actingOrg, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const requiresActingOrg = mode === "teach" && isSuperAdmin;
  const waitingForInitialOrg = requiresActingOrg && loadingOrgs;
  const needsActingOrg = requiresActingOrg && !loadingOrgs && actingOrgId === null;
  const targetOrgId = mode === "teach" && isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = `${mode}:${
    isSuperAdmin
      ? actingOrgId !== null
        ? `acting:${actingOrgId}`
        : "none"
      : `native:${user.org_id ?? "none"}`
  }`;

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [fileInputKey, setFileInputKey] = useState(0);
  const [onConflict, setOnConflict] = useState<ImportConflictPolicy>("skip");
  const [visibility, setVisibility] = useState<ProblemVisibility>(
    mode === "admin" ? "platform_public" : "org_only",
  );
  const [autoGenerateTests, setAutoGenerateTests] = useState(false);
  const [autoTranslate, setAutoTranslate] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<ProblemImportReport | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const scopeEpochRef = useRef(0);
  const prevScopeKeyRef = useRef(scopeKey);

  const abortInFlight = useCallback(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
  }, []);

  const resetScopeState = useCallback(() => {
    scopeEpochRef.current += 1;
    abortInFlight();
    setSelectedFile(null);
    setFileInputKey((prev) => prev + 1);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    setOnConflict("skip");
    setAutoGenerateTests(false);
    setAutoTranslate(false);
    setVisibility(mode === "admin" ? "platform_public" : "org_only");
    setReport(null);
    setError(null);
    setSubmitting(false);
  }, [mode, abortInFlight]);

  useEffect(() => {
    if (prevScopeKeyRef.current === scopeKey) {
      return;
    }
    prevScopeKeyRef.current = scopeKey;
    resetScopeState();
  }, [scopeKey, resetScopeState]);

  useEffect(() => {
    if (!switchingOrg) {
      return;
    }
    resetScopeState();
  }, [switchingOrg, resetScopeState]);

  useEffect(() => {
    return () => {
      scopeEpochRef.current += 1;
      abortInFlight();
    };
  }, [abortInFlight]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (switchingOrg || waitingForInitialOrg || needsActingOrg) {
      return;
    }
    setError(null);
    setReport(null);

    if (!selectedFile) {
      setError("Select a .json or .zip Problem Importer v1 package to upload.");
      return;
    }
    if (mode === "admin" && visibility !== "platform_public" && actingOrgId === null) {
      setError("Select an acting organization or switch visibility to Platform Public.");
      return;
    }

    abortInFlight();
    const controller = new AbortController();
    controllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setSubmitting(true);

    try {
      const params = {
        file: selectedFile,
        onConflict,
        visibility,
        autoGenerateTests,
        autoTranslate,
      };
      const result =
        mode === "admin"
          ? await importAdminProblems(params, actingOrgId, controller.signal)
          : await importTeachProblems(params, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setReport(result);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Problem import failed",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  if (waitingForInitialOrg) {
    return (
      <div className="card">
        <p className="muted-note">Loading organization context...</p>
      </div>
    );
  }

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Teaching · Problem Importer" />;
  }

  const backHref = mode === "admin" ? "/admin/problems" : "/teach/problems";

  return (
    <div className="section-stack" data-testid={`problem-import-${mode}`}>
      <div className="page-header">
        <div>
          <h1 className="page-title">
            {mode === "admin"
              ? "Platform Admin · Import Public Problems"
              : "Teaching · Import Problems"}
          </h1>
          <p className="page-subtitle">
            Upload a <span className="mono">schema_version: &quot;1.0&quot;</span>{" "}
            <span className="mono">.json</span> (1–100 problems) or{" "}
            <span className="mono">.zip</span> archive (
            <span className="mono">problems.json</span> + optional{" "}
            <span className="mono">assets/&lt;external_id&gt;/*</span> and{" "}
            <span className="mono">testcases/&lt;external_id&gt;/*</span>).
            {mode === "teach" && (actingOrg?.name || user.org_name)
              ? ` Target org: ${actingOrg?.name ?? user.org_name}.`
              : ""}
          </p>
        </div>

        <div className="row-actions">
          <Link href={backHref} className="btn">
            Back to Problems
          </Link>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="import-error-alert">
          {error}
        </div>
      ) : null}

      <section className="card">
        <h2 className="section-heading">Problem Importer v1 Upload</h2>
        <form className="form-stack" onSubmit={(e) => void handleSubmit(e)}>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="import-package-file">JSON or ZIP Package</label>
              <input
                key={`import-file-${fileInputKey}`}
                ref={fileInputRef}
                id="import-package-file"
                type="file"
                className="input"
                accept=".json,.zip,application/json,application/zip"
                data-testid="import-file-input"
                onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
              />
            </div>

            <div className="field">
              <label htmlFor="import-on-conflict">Duplicate Policy (on_conflict)</label>
              <select
                id="import-on-conflict"
                className="select"
                value={onConflict}
                data-testid="import-on-conflict-select"
                onChange={(e) => setOnConflict(e.target.value as ImportConflictPolicy)}
              >
                <option value="skip">skip — Keep existing problems untouched (default)</option>
                <option value="update_statement">
                  update_statement — Update statements only (preserve Test Bundles, tags &amp; visibility)
                </option>
              </select>
            </div>

            <div className="field">
              <label htmlFor="import-visibility">Default Visibility</label>
              <select
                id="import-visibility"
                className="select"
                value={visibility}
                data-testid="import-visibility-select"
                onChange={(e) => setVisibility(e.target.value as ProblemVisibility)}
              >
                {mode === "admin" ? (
                  <>
                    <option value="platform_public">Platform Public</option>
                    {actingOrgId !== null ? (
                      <>
                        <option value="org_only">Org Only (Acting Org #{actingOrgId})</option>
                        <option value="private">Private (Acting Org #{actingOrgId})</option>
                      </>
                    ) : null}
                  </>
                ) : (
                  <>
                    <option value="org_only">Org Only</option>
                    <option value="private">Private (Author Only)</option>
                  </>
                )}
              </select>
            </div>
          </div>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={autoGenerateTests}
              data-testid="import-auto-generate-checkbox"
              onChange={(e) => setAutoGenerateTests(e.target.checked)}
            />
            <span>
              Request <span className="mono">auto_generate_tests</span> for problems without bundled
              testcases (problems without bundles remain in Draft until testcases are materialized)
            </span>
          </label>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={autoTranslate}
              data-testid="import-auto-translate-checkbox"
              onChange={(e) => setAutoTranslate(e.target.checked)}
            />
            <span>
              Request <span className="mono">auto_translate</span> for non-Chinese original
              statements
            </span>
          </label>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting || switchingOrg}
              data-testid="import-submit-btn"
            >
              {submitting ? "Importing..." : "Import Problems"}
            </button>
          </div>
        </form>
      </section>

      {report ? (
        <section className="card" data-testid="import-report-card">
          <div className="card-header-row">
            <h2 className="section-heading" style={{ margin: 0 }}>
              Import Report ({report.total} {report.total === 1 ? "item" : "items"})
            </h2>
            <div className="row-actions">
              <span className="badge badge-success" data-testid="import-count-created">
                Created: {report.created}
              </span>
              <span className="badge badge-accent" data-testid="import-count-updated">
                Updated: {report.updated}
              </span>
              <span className="badge" data-testid="import-count-skipped">
                Skipped: {report.skipped}
              </span>
              <span
                className={`badge ${report.failed > 0 ? "badge-danger" : ""}`}
                data-testid="import-count-failed"
              >
                Failed: {report.failed}
              </span>
            </div>
          </div>

          {report.warnings.length > 0 ? (
            <div className="alert alert-warning" style={{ marginBottom: 12 }} data-testid="import-warnings-box">
              <strong>Non-blocking warnings:</strong>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {report.warnings.map((warn, idx) => (
                  <li key={idx}>{warn}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="table-wrap">
            <table className="data-table" data-testid="import-report-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Source / External ID</th>
                  <th>Title</th>
                  <th>Result</th>
                  <th>Test Data</th>
                  <th>Details / Warnings</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {report.items.map((item) => (
                  <tr key={item.index} data-testid={`import-item-row-${item.index}`}>
                    <td className="mono">{item.index + 1}</td>
                    <td className="mono">
                      {item.source_platform ?? "—"}
                      {item.external_id ? ` · ${item.external_id}` : ""}
                    </td>
                    <td>{item.title ?? "—"}</td>
                    <td>
                      <span
                        className={`badge ${
                          item.status === "created"
                            ? "badge-success"
                            : item.status === "updated"
                              ? "badge-accent"
                              : item.status === "failed"
                                ? "badge-danger"
                                : ""
                        }`}
                      >
                        {item.status}
                      </span>
                      {item.translation_stale ? (
                        <span
                          className="badge badge-warning"
                          style={{ marginLeft: 6 }}
                          data-testid={`import-item-stale-${item.index}`}
                        >
                          Translation Stale
                        </span>
                      ) : null}
                    </td>
                    <td>
                      {item.status === "failed" ? (
                        "—"
                      ) : item.has_test_bundle ? (
                        <span className="badge badge-success">
                          Bundle {item.bundle_version ? `v${item.bundle_version}` : "Ready"}
                        </span>
                      ) : (
                        <span className="badge badge-warning">Draft (No Bundle)</span>
                      )}
                    </td>
                    <td>
                      {item.error ? (
                        <span style={{ color: "var(--danger)" }}>
                          {item.error_code ? `[${item.error_code}] ` : ""}
                          {item.error}
                        </span>
                      ) : item.warnings.length > 0 ? (
                        <span className="muted-note">{item.warnings.join("; ")}</span>
                      ) : (
                        <span className="muted-note">OK</span>
                      )}
                    </td>
                    <td>
                      {item.problem_code ? (
                        <div className="row-actions">
                          <Link
                            href={`/problems/${item.problem_code}`}
                            className="btn btn-sm"
                            data-testid={`import-view-${item.problem_code}`}
                          >
                            {item.problem_code}
                          </Link>
                          <Link
                            href={`${backHref}?bundle=${encodeURIComponent(item.problem_code)}`}
                            className="btn btn-sm"
                            data-testid={`import-manage-bundle-${item.problem_code}`}
                          >
                            Test Bundles
                          </Link>
                          {isFeatureEnabled("aiTestcaseGenerator") ? (
                            <Link
                              href={`${backHref}/${encodeURIComponent(item.problem_code)}/testdata`}
                              className="btn btn-sm"
                              data-testid={`import-testdata-studio-${item.problem_code}`}
                            >
                              AI Generator
                            </Link>
                          ) : null}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </div>
  );
}
