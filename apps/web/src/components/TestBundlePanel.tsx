"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import {
  ApiClientError,
  fetchAdminProblemBundles,
  fetchTeachProblemBundles,
  isAbortError,
  publishAdminProblem,
  publishTeachProblem,
  uploadAdminProblemBundle,
  uploadTeachProblemBundle,
  verifyAdminProblemBundle,
  verifyTeachProblemBundle,
} from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import type {
  CheckerMode,
  ProblemStatus,
  TestBundleListResponse,
} from "@/lib/types";

interface TestBundlePanelProps {
  mode: "teach" | "admin";
  problemCode: string;
  problemTitle: string;
  problemStatus: ProblemStatus;
  hasTestBundle: boolean;
  actingOrgId?: number | null;
  scopeKey: string;
  switchingOrg?: boolean;
  hideClose?: boolean;
  hideTestdataStudioLink?: boolean;
  onClose?: () => void;
  onProblemMutated: () => Promise<void>;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KiB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

export function TestBundlePanel({
  mode,
  problemCode,
  problemTitle,
  problemStatus,
  hasTestBundle,
  actingOrgId,
  scopeKey,
  switchingOrg = false,
  hideClose = false,
  hideTestdataStudioLink = false,
  onClose,
  onProblemMutated,
}: TestBundlePanelProps) {
  const [bundleList, setBundleList] = useState<TestBundleListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploadMode, setUploadMode] = useState<"zip" | "files">("zip");
  const [fileInputKey, setFileInputKey] = useState(0);
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [caseFiles, setCaseFiles] = useState<File[]>([]);
  const [checkerType, setCheckerType] = useState<CheckerMode>("standard");
  const [checkerEps, setCheckerEps] = useState("1e-6");
  const [spjFile, setSpjFile] = useState<File | null>(null);
  const [spjSource, setSpjSource] = useState("");
  const [subtasksJson, setSubtasksJson] = useState("");

  const [uploading, setUploading] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [verifyingBundleId, setVerifyingBundleId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [currentStatus, setCurrentStatus] = useState<ProblemStatus>(problemStatus);
  const [currentHasBundle, setCurrentHasBundle] = useState<boolean>(hasTestBundle);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const spjInputRef = useRef<HTMLInputElement | null>(null);
  const listControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const scopeEpochRef = useRef(0);

  const panelKey = `${scopeKey}:${problemCode}`;
  const prevPanelKeyRef = useRef(panelKey);

  useEffect(() => {
    setCurrentStatus(problemStatus);
    setCurrentHasBundle(hasTestBundle);
  }, [problemStatus, hasTestBundle]);

  const abortAll = useCallback(() => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
  }, []);

  const resetUploadDrafts = useCallback(() => {
    setUploadMode("zip");
    setZipFile(null);
    setCaseFiles([]);
    setCheckerType("standard");
    setCheckerEps("1e-6");
    setSpjFile(null);
    setSpjSource("");
    setSubtasksJson("");
    setFileInputKey((prev) => prev + 1);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    if (spjInputRef.current) {
      spjInputRef.current.value = "";
    }
  }, []);

  const loadBundles = useCallback(async () => {
    listControllerRef.current?.abort();
    const controller = new AbortController();
    listControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setLoading(true);
    try {
      const res =
        mode === "admin"
          ? await fetchAdminProblemBundles(problemCode, controller.signal)
          : await fetchTeachProblemBundles(problemCode, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setBundleList(res);
      setCurrentHasBundle(res.active_test_bundle_id !== null);
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load test bundles");
      setLoading(false);
    }
  }, [actingOrgId, mode, problemCode]);

  useEffect(() => {
    const panelChanged = prevPanelKeyRef.current !== panelKey;
    prevPanelKeyRef.current = panelKey;

    scopeEpochRef.current += 1;
    abortAll();
    setBundleList(null);
    setError(null);
    setFeedback(null);
    setUploading(false);
    setPublishing(false);
    setVerifyingBundleId(null);
    if (panelChanged || switchingOrg) {
      resetUploadDrafts();
    }
    if (!switchingOrg) {
      void loadBundles();
    }
    return () => {
      scopeEpochRef.current += 1;
      abortAll();
    };
  }, [panelKey, switchingOrg, abortAll, loadBundles, resetUploadDrafts]);

  const handleUpload = async (event: FormEvent) => {
    event.preventDefault();
    if (switchingOrg) {
      return;
    }
    setError(null);
    setFeedback(null);

    if (uploadMode === "zip" && !zipFile) {
      setError("Select a .zip archive containing .in/.out pairs before uploading.");
      return;
    }
    if (uploadMode === "files" && caseFiles.length === 0) {
      setError("Select at least one .in/.out pair before uploading.");
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    setUploading(true);

    try {
      const params = {
        zipFile: uploadMode === "zip" ? zipFile : null,
        caseFiles: uploadMode === "files" ? caseFiles : undefined,
        checkerType,
        checkerEps,
        spjFile: checkerType === "custom_spj" ? spjFile : null,
        spjSource: checkerType === "custom_spj" ? spjSource : undefined,
        subtasksJson,
      };
      const created =
        mode === "admin"
          ? await uploadAdminProblemBundle(problemCode, params, controller.signal)
          : await uploadTeachProblemBundle(problemCode, params, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(
        `Uploaded immutable Test Bundle ${created.bundle_id} v${created.version} (${created.testcase_count} cases, ${created.checker_type}).`,
      );
      setCurrentHasBundle(true);
      setZipFile(null);
      setCaseFiles([]);
      setSpjFile(null);
      setFileInputKey((prev) => prev + 1);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      if (spjInputRef.current) {
        spjInputRef.current.value = "";
      }
      await loadBundles();
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Test bundle upload failed",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setUploading(false);
      }
    }
  };

  const handlePublish = async () => {
    if (switchingOrg) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    setPublishing(true);
    try {
      const updated =
        mode === "admin"
          ? await publishAdminProblem(problemCode, controller.signal)
          : await publishTeachProblem(problemCode, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setCurrentStatus(updated.status);
      setFeedback(`Published ${updated.problem_code}. Students can now view and solve this problem.`);
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Publish failed",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setPublishing(false);
      }
    }
  };

  const handleVerifyBundle = async (bundleId: number) => {
    if (switchingOrg) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setError(null);
    setFeedback(null);
    setVerifyingBundleId(bundleId);
    try {
      const verified =
        mode === "admin"
          ? await verifyAdminProblemBundle(problemCode, bundleId, controller.signal)
          : await verifyTeachProblemBundle(problemCode, bundleId, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setFeedback(
        `Verified Test Bundle v${verified.version}${
          verified.verified_by_username ? ` as ${verified.verified_by_username}` : ""
        }.`,
      );
      await loadBundles();
      await onProblemMutated();
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setError(
        err instanceof ApiClientError
          ? `${err.message} (${err.code})`
          : err instanceof Error
            ? err.message
            : "Test bundle verification failed",
      );
    } finally {
      if (epoch === scopeEpochRef.current) {
        setVerifyingBundleId(null);
      }
    }
  };

  const activeBundle =
    bundleList?.items.find((b) => b.id === bundleList.active_test_bundle_id) ?? null;

  return (
    <section className="card" data-testid="test-bundle-panel">
      <div className="card-header-row">
        <div>
          <h2 className="section-heading" style={{ margin: 0 }}>
            Test Bundles &amp; Publish Gate · <span className="mono">{problemCode}</span> ({problemTitle})
          </h2>
          <p className="muted-note" style={{ marginTop: 4 }}>
            Uploads materialize a new immutable version under{" "}
            <span className="mono">/data/testcases/&lt;bundle_id&gt;/&lt;version&gt;/</span> with SHA-256{" "}
            <span className="mono">manifest.json</span>. Prior versions are never mutated.
          </p>
        </div>
        <div className="row-actions">
          <span
            className={`badge ${
              currentStatus === "published"
                ? "badge-success"
                : currentStatus === "draft"
                  ? "badge-warning"
                  : ""
            }`}
            data-testid="bundle-problem-status"
          >
            {currentStatus}
          </span>
          {currentStatus !== "published" ? (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={publishing || switchingOrg}
              data-testid="bundle-publish-btn"
              onClick={() => void handlePublish()}
            >
              {publishing ? "Publishing..." : "Publish Problem"}
            </button>
          ) : null}
          {!hideTestdataStudioLink && isFeatureEnabled("aiTestcaseGenerator") ? (
            <Link
              href={
                mode === "admin"
                  ? `/admin/problems/${problemCode}/testdata`
                  : `/teach/problems/${problemCode}/testdata`
              }
              className="btn btn-sm"
              data-testid="open-testdata-studio-link"
            >
              AI Test Data Studio
            </Link>
          ) : null}
          {!hideClose && onClose ? (
            <button type="button" className="btn btn-sm" onClick={onClose}>
              Close
            </button>
          ) : null}
        </div>
      </div>

      {!currentHasBundle && currentStatus === "draft" ? (
        <div className="alert alert-warning" style={{ marginBottom: 12 }}>
          No active Test Bundle bound yet. Upload test data below before publishing (attempting to publish
          without a valid bundle returns HTTP 422 <span className="mono">TEST_BUNDLE_REQUIRED</span>).
        </div>
      ) : null}

      {feedback ? (
        <div
          className="alert alert-success"
          role="status"
          data-testid="bundle-feedback-alert"
          style={{ marginBottom: 12 }}
        >
          {feedback}
        </div>
      ) : null}

      {error ? (
        <div
          className="alert alert-danger"
          role="alert"
          data-testid="bundle-error-alert"
          style={{ marginBottom: 12 }}
        >
          {error}
        </div>
      ) : null}

      {activeBundle ? (
        <div className="problem-meta-strip" style={{ marginTop: 0, marginBottom: 14, paddingTop: 0, borderTop: "none" }}>
          <span className="badge badge-success">Active v{activeBundle.version}</span>
          <span>
            <strong>Bundle:</strong> <span className="mono">{activeBundle.bundle_id}</span>
          </span>
          <span>
            <strong>Checker:</strong> <span className="mono">{activeBundle.checker_type}</span>
          </span>
          <span>
            <strong>Cases:</strong> {activeBundle.testcase_count}
          </span>
          <span>
            <strong>Size:</strong> {formatBytes(activeBundle.total_size_bytes)}
          </span>
          <span>
            <strong>Provenance:</strong> {activeBundle.provenance}
          </span>
          <span>
            <strong>Manifest SHA-256:</strong>{" "}
            <span className="mono">{activeBundle.manifest_sha256.slice(0, 12)}</span>
          </span>
          {activeBundle.verified_at ? (
            <span className="badge badge-success" data-testid="active-bundle-verified-badge">
              Verified
              {activeBundle.verified_by_username ? ` by ${activeBundle.verified_by_username}` : ""}
            </span>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={verifyingBundleId !== null || switchingOrg}
              data-testid="verify-active-bundle-btn"
              onClick={() => void handleVerifyBundle(activeBundle.id)}
            >
              {verifyingBundleId === activeBundle.id ? "Verifying..." : "Verify Bundle"}
            </button>
          )}
        </div>
      ) : null}

      <form className="form-stack" onSubmit={(e) => void handleUpload(e)}>
        <div className="row-actions">
          <button
            type="button"
            className={`btn btn-sm ${uploadMode === "zip" ? "btn-primary" : ""}`}
            data-testid="bundle-upload-mode-zip"
            onClick={() => {
              setUploadMode("zip");
              setCaseFiles([]);
              if (fileInputRef.current) fileInputRef.current.value = "";
            }}
          >
            ZIP Archive (.zip)
          </button>
          <button
            type="button"
            className={`btn btn-sm ${uploadMode === "files" ? "btn-primary" : ""}`}
            data-testid="bundle-upload-mode-files"
            onClick={() => {
              setUploadMode("files");
              setZipFile(null);
              if (fileInputRef.current) fileInputRef.current.value = "";
            }}
          >
            Individual .in / .out Files
          </button>
        </div>

        <div className="form-grid">
          <div className="field">
            <label htmlFor="bundle-upload-input">
              {uploadMode === "zip"
                ? "Test Bundle ZIP (<= 16 MiB/file, <= 64 MiB total)"
                : "Select matching .in and .out files (<= 16 MiB/file, <= 64 MiB total)"}
            </label>
            <input
              key={`bundle-file-${uploadMode}-${fileInputKey}`}
              ref={fileInputRef}
              id="bundle-upload-input"
              type="file"
              className="input"
              accept={uploadMode === "zip" ? ".zip" : ".in,.out,.cpp"}
              multiple={uploadMode === "files"}
              data-testid="bundle-file-input"
              onChange={(e) => {
                const selected = Array.from(e.target.files ?? []);
                if (uploadMode === "zip") {
                  setZipFile(selected[0] ?? null);
                } else {
                  setCaseFiles(selected);
                }
              }}
            />
          </div>

          <div className="field">
            <label htmlFor="bundle-checker-mode">Checker Mode</label>
            <select
              id="bundle-checker-mode"
              className="select"
              value={checkerType}
              data-testid="bundle-checker-select"
              onChange={(e) => setCheckerType(e.target.value as CheckerMode)}
            >
              <option value="standard">Standard (token / trailing-whitespace normalized)</option>
              <option value="float_tolerance">Float Tolerance (eps &gt; 0)</option>
              <option value="custom_spj">Testlib Special Judge (spj/checker.cpp)</option>
            </select>
          </div>

          {checkerType === "float_tolerance" ? (
            <div className="field">
              <label htmlFor="bundle-checker-eps">Tolerance Epsilon (eps &gt; 0)</label>
              <input
                id="bundle-checker-eps"
                className="input mono"
                value={checkerEps}
                placeholder="1e-6"
                data-testid="bundle-checker-eps-input"
                onChange={(e) => setCheckerEps(e.target.value)}
              />
            </div>
          ) : null}

          {checkerType === "custom_spj" ? (
            <div className="field">
              <label htmlFor="bundle-spj-file">
                spj/checker.cpp (optional if already inside ZIP)
              </label>
              <input
                key={`bundle-spj-${fileInputKey}`}
                ref={spjInputRef}
                id="bundle-spj-file"
                type="file"
                className="input"
                accept=".cpp,.cc,.cxx"
                data-testid="bundle-spj-file-input"
                onChange={(e) => setSpjFile(e.target.files?.[0] ?? null)}
              />
            </div>
          ) : null}
        </div>

        {checkerType === "custom_spj" ? (
          <div className="field">
            <label htmlFor="bundle-spj-source">Or paste Testlib checker.cpp source</label>
            <textarea
              id="bundle-spj-source"
              className="md-textarea mono"
              rows={4}
              value={spjSource}
              placeholder='#include "testlib.h"'
              data-testid="bundle-spj-source-input"
              onChange={(e) => setSpjSource(e.target.value)}
            />
          </div>
        ) : null}

        <div className="field">
          <label htmlFor="bundle-subtasks-json">
            OI Subtasks JSON (optional; points must sum to 100 and cover every case)
          </label>
          <textarea
            id="bundle-subtasks-json"
            className="md-textarea mono"
            rows={3}
            value={subtasksJson}
            placeholder='[{"subtask_id":"st1","max_score":40,"cases":["1"]},{"subtask_id":"st2","max_score":60,"cases":["2"]}]'
            data-testid="bundle-subtasks-input"
            onChange={(e) => setSubtasksJson(e.target.value)}
          />
        </div>

        <div className="row-actions">
          <button
            type="submit"
            className="btn btn-primary"
            disabled={uploading || switchingOrg}
            data-testid="bundle-upload-submit"
          >
            {uploading ? "Uploading & Materializing..." : "Upload New Bundle Version"}
          </button>
        </div>
      </form>

      <div style={{ marginTop: 18 }}>
        <h3 className="section-heading" style={{ fontSize: 14.5 }}>
          Immutable Version History ({bundleList?.items.length ?? 0})
        </h3>
        {loading && !bundleList ? (
          <p className="muted-note">Loading bundle history...</p>
        ) : !bundleList || bundleList.items.length === 0 ? (
          <p className="muted-note">No test bundle versions uploaded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table" data-testid="bundle-history-table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Provenance</th>
                  <th>Checker</th>
                  <th>Cases</th>
                  <th>Size</th>
                  <th>Manifest SHA-256</th>
                  <th>Verification</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {bundleList.items.map((item) => {
                  const isActive = item.id === bundleList.active_test_bundle_id;
                  return (
                    <tr key={item.id} data-testid={`bundle-version-row-${item.version}`}>
                      <td className="mono" style={{ fontWeight: 700 }}>
                        v{item.version}{" "}
                        {isActive ? <span className="badge badge-success">Active</span> : null}
                      </td>
                      <td>
                        <span className="badge">{item.provenance}</span>
                      </td>
                      <td className="mono">{item.checker_type}</td>
                      <td>{item.testcase_count}</td>
                      <td>{formatBytes(item.total_size_bytes)}</td>
                      <td className="mono">{item.manifest_sha256.slice(0, 16)}</td>
                      <td>
                        {item.verified_at ? (
                          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                            <span
                              className="badge badge-success"
                              data-testid={`bundle-verified-badge-${item.id}`}
                            >
                              Verified
                              {item.verified_by_username ? ` · ${item.verified_by_username}` : ""}
                            </span>
                            <span className="muted-note" style={{ fontSize: 11 }}>
                              {new Date(item.verified_at).toLocaleString()}
                            </span>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={verifyingBundleId !== null || switchingOrg}
                            data-testid={`bundle-verify-btn-${item.id}`}
                            onClick={() => void handleVerifyBundle(item.id)}
                          >
                            {verifyingBundleId === item.id ? "Verifying..." : "Verify"}
                          </button>
                        )}
                      </td>
                      <td className="muted-note">
                        {new Date(item.created_at).toLocaleString()}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
