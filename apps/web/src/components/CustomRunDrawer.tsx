"use client";

import { useMemo } from "react";

import type { CustomRunResult } from "@/lib/custom-run-api";
import { compareStandardOutput } from "@/lib/output-diff";
import type { ProblemSample } from "@/lib/types";

export type CustomRunPhase =
  | { kind: "idle" }
  | { kind: "submitting" }
  | {
      kind: "waiting";
      jobId: string;
      status: "queued" | "running";
      transport: "sse" | "polling";
      timeLimitMs: number;
      memoryLimitKb: number;
    }
  | {
      kind: "finished";
      result: CustomRunResult;
      transport: "sse" | "polling";
    }
  | {
      kind: "error";
      message: string;
      retryAfterSeconds?: number | null;
    };

export interface CustomRunDrawerProps {
  open: boolean;
  onToggleOpen: () => void;
  phase: CustomRunPhase;
  samples: ProblemSample[];
  stdin: string;
  expectedOutput: string;
  onStdinChange: (value: string) => void;
  onExpectedOutputChange: (value: string) => void;
  onApplySample: (sample: ProblemSample) => void;
  onRun: () => void;
  runDisabled: boolean;
}

function formatMemoryKb(kb: number | null): string {
  if (kb === null) {
    return "-";
  }
  if (kb >= 1024) {
    const mib = kb / 1024;
    return `${mib >= 10 ? mib.toFixed(1) : mib.toFixed(2)} MiB`;
  }
  return `${kb} KiB`;
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "OK":
      return "ok";
    case "CE":
      return "ce";
    case "TLE":
    case "MLE":
    case "OLE":
      return "limit";
    case "RE":
    case "SE":
    case "error":
      return "err";
    default:
      return "pending";
  }
}

export function CustomRunDrawer({
  open,
  onToggleOpen,
  phase,
  samples,
  stdin,
  expectedOutput,
  onStdinChange,
  onExpectedOutputChange,
  onApplySample,
  onRun,
  runDisabled,
}: CustomRunDrawerProps) {
  const result = phase.kind === "finished" ? phase.result : null;
  const activeStatus =
    phase.kind === "submitting"
      ? "submitting"
      : phase.kind === "waiting"
        ? phase.status
        : phase.kind === "finished"
          ? phase.result.status
          : phase.kind === "error"
            ? "error"
            : null;

  const diffResult = useMemo(() => {
    if (!result || result.status !== "OK" || expectedOutput.length === 0) {
      return null;
    }
    return compareStandardOutput(expectedOutput, result.stdout);
  }, [expectedOutput, result]);

  const isRunning = phase.kind === "submitting" || phase.kind === "waiting";

  return (
    <section
      className={`ws-console-drawer${open ? " open" : ""}`}
      aria-label="Custom Run console"
      data-testid="custom-run-drawer"
    >
      <div className="ws-console-header">
        <div className="ws-editor-toolbar-group">
          <button
            type="button"
            className="ws-btn"
            data-testid="custom-run-console-toggle"
            aria-expanded={open}
            onClick={onToggleOpen}
          >
            {open ? "Console ▾" : "Console ▴"}
          </button>

          {samples.length > 0 ? (
            <div className="ws-sample-fill-group" data-testid="custom-run-sample-fill-group">
              {samples.map((sample, idx) => (
                <button
                  key={idx}
                  type="button"
                  className="ws-btn ws-btn-subtle"
                  data-testid={`custom-run-sample-fill-${idx}`}
                  onClick={() => onApplySample(sample)}
                >
                  Sample {idx + 1}
                </button>
              ))}
            </div>
          ) : null}

          {activeStatus ? (
            <span
              className={`ws-run-status ${statusBadgeClass(activeStatus)}`}
              data-testid="custom-run-status-badge"
              data-status={activeStatus}
            >
              {activeStatus === "submitting"
                ? "Submitting..."
                : activeStatus === "queued"
                  ? "Queued"
                  : activeStatus === "running"
                    ? "Running..."
                    : activeStatus === "error"
                      ? "Error"
                      : activeStatus}
            </span>
          ) : null}

          {phase.kind === "waiting" || phase.kind === "finished" ? (
            <span
              className="ws-console-chip mono"
              data-testid="custom-run-transport"
              data-transport={phase.transport}
            >
              {phase.transport === "sse" ? "SSE" : "Polling"}
            </span>
          ) : null}

          {result ? (
            <div className="ws-console-metrics mono">
              <span data-testid="custom-run-time-ms">
                {result.time_ms !== null ? `${result.time_ms} ms` : "-"}
              </span>
              <span data-testid="custom-run-memory-kb">{formatMemoryKb(result.memory_kb)}</span>
              {result.exit_code !== null ? (
                <span data-testid="custom-run-exit-code">exit {result.exit_code}</span>
              ) : null}
            </div>
          ) : phase.kind === "waiting" ? (
            <span className="ws-console-metrics mono">
              limit {phase.timeLimitMs} ms / {formatMemoryKb(phase.memoryLimitKb)}
            </span>
          ) : null}

          {diffResult ? (
            <span
              className={`ws-diff-badge ${diffResult.isMatch ? "match" : "mismatch"}`}
              data-testid="custom-run-diff-badge"
              data-diff-match={diffResult.isMatch ? "true" : "false"}
            >
              {diffResult.isMatch ? "Match" : "Mismatch"}
            </span>
          ) : null}
        </div>

        <div className="ws-editor-toolbar-group">
          <button
            type="button"
            className="ws-btn ws-btn-run"
            data-testid="custom-run-drawer-run-btn"
            disabled={runDisabled || isRunning}
            onClick={onRun}
          >
            {isRunning ? "Running..." : "Run"}
          </button>
        </div>
      </div>

      {open ? (
        <div className="ws-console-body">
          <div className="ws-console-pane">
            <label className="ws-console-field">
              <span className="ws-console-label">Input (stdin)</span>
              <textarea
                className="ws-console-textarea mono"
                data-testid="custom-run-stdin"
                rows={4}
                value={stdin}
                placeholder="Enter custom stdin or click a Sample button..."
                onChange={(event) => onStdinChange(event.target.value)}
              />
            </label>

            <label className="ws-console-field">
              <span className="ws-console-label">Expected Output (Optional, local diff)</span>
              <textarea
                className="ws-console-textarea mono"
                data-testid="custom-run-expected-output"
                rows={3}
                value={expectedOutput}
                placeholder="Optional expected stdout for whitespace-normalized comparison..."
                onChange={(event) => onExpectedOutputChange(event.target.value)}
              />
            </label>
          </div>

          <div className="ws-console-pane" data-testid="custom-run-output-panel">
            {phase.kind === "error" ? (
              <div className="ws-console-alert" role="alert" data-testid="custom-run-error">
                {phase.message}
              </div>
            ) : null}

            {phase.kind === "idle" ? (
              <div className="ws-console-placeholder">
                Click Run to execute your code in the sandbox. Results stay ephemeral and never
                create a submission.
              </div>
            ) : null}

            {phase.kind === "submitting" || phase.kind === "waiting" ? (
              <div className="ws-console-placeholder" data-testid="custom-run-waiting">
                {phase.kind === "submitting"
                  ? "Saving workspace and submitting custom run..."
                  : `Executing job ${phase.jobId} (${phase.status}) via ${phase.transport.toUpperCase()}...`}
              </div>
            ) : null}

            {result ? (
              <div className="ws-console-results">
                {result.error_message ? (
                  <div className="ws-console-alert" role="alert" data-testid="custom-run-system-error">
                    {result.error_message}
                  </div>
                ) : null}

                {result.compile_output ? (
                  <div className="ws-console-block">
                    <div className="ws-console-block-head">
                      <span className="ws-console-label">Compiler Output</span>
                    </div>
                    <pre className="ws-console-pre mono" data-testid="custom-run-compile-output">
                      {result.compile_output}
                    </pre>
                  </div>
                ) : null}

                <div className="ws-console-block">
                  <div className="ws-console-block-head">
                    <span className="ws-console-label">Stdout</span>
                    {result.stdout_truncated ? (
                      <span className="ws-truncated-badge" data-testid="custom-run-stdout-truncated">
                        Truncated
                      </span>
                    ) : null}
                  </div>
                  <pre className="ws-console-pre mono" data-testid="custom-run-stdout">
                    {result.stdout || "(empty)"}
                  </pre>
                </div>

                {result.stderr || result.stderr_truncated ? (
                  <div className="ws-console-block">
                    <div className="ws-console-block-head">
                      <span className="ws-console-label">Stderr</span>
                      {result.stderr_truncated ? (
                        <span className="ws-truncated-badge" data-testid="custom-run-stderr-truncated">
                          Truncated
                        </span>
                      ) : null}
                    </div>
                    <pre className="ws-console-pre ws-console-pre-err mono" data-testid="custom-run-stderr">
                      {result.stderr}
                    </pre>
                  </div>
                ) : null}

                {diffResult ? (
                  <div className="ws-console-block" data-testid="custom-run-diff-panel">
                    <div className="ws-console-block-head">
                      <span className="ws-console-label">
                        Expected Output Diff (standard whitespace)
                      </span>
                      <span className={`ws-diff-badge ${diffResult.isMatch ? "match" : "mismatch"}`}>
                        {diffResult.isMatch
                          ? "Match"
                          : `Mismatch at line ${diffResult.firstMismatchLine}`}
                      </span>
                    </div>
                    {!diffResult.isMatch ? (
                      <div className="ws-diff-table mono" data-testid="custom-run-diff-lines">
                        {diffResult.lines.map((line) => (
                          <div
                            key={line.lineNumber}
                            className={`ws-diff-row${line.matches ? "" : " mismatch"}`}
                          >
                            <span className="ws-diff-lineno">{line.lineNumber}</span>
                            <span className="ws-diff-col">
                              {line.expected !== null ? line.expected : "(EOF)"}
                            </span>
                            <span className="ws-diff-col">
                              {line.actual !== null ? line.actual : "(EOF)"}
                            </span>
                          </div>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
