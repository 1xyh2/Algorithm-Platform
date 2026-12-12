"use client";

import { AnimatePresence, motion } from "motion/react";
import { ChevronDown, ChevronUp, Play, Terminal } from "lucide-react";
import { useMemo } from "react";

import { AppleBadge, AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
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
    return "—";
  }
  if (kb >= 1024) {
    const mib = kb / 1024;
    return `${mib >= 10 ? mib.toFixed(1) : mib.toFixed(2)} MiB`;
  }
  return `${kb} KiB`;
}

function statusBadgeTone(status: string): "green" | "orange" | "red" | "blue" | "neutral" {
  switch (status) {
    case "OK":
      return "green";
    case "CE":
    case "TLE":
    case "MLE":
    case "OLE":
      return "orange";
    case "RE":
    case "SE":
    case "error":
      return "red";
    default:
      return "blue";
  }
}

function formatRunStatusLabel(status: string): string {
  if (status === "submitting") return "提交中...";
  if (status === "queued") return "排队中";
  if (status === "running") return "运行中...";
  if (status === "error") return "运行异常";
  return status;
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
      aria-label="自测运行控制台"
      data-testid="custom-run-drawer"
      className={`apple-glass-thick flex min-w-0 shrink-0 flex-col border-t ${open ? "lg:max-h-[46%]" : ""}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <AppleButton
            variant="secondary"
            size="sm"
            data-testid="custom-run-console-toggle"
            aria-label={open ? "收起自测运行面板" : "展开自测运行面板"}
            onClick={onToggleOpen}
            className="!h-7 !px-2.5 !text-[12px]"
          >
            <Terminal className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>自测运行</span>
            {open ? (
              <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.8} />
            ) : (
              <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.8} />
            )}
          </AppleButton>

          {samples.length > 0 ? (
            <div
              data-testid="custom-run-sample-fill-group"
              className="flex flex-wrap items-center gap-1"
            >
              {samples.map((sample, idx) => (
                <button
                  key={idx}
                  type="button"
                  data-testid={`custom-run-sample-fill-${idx}`}
                  onClick={() => onApplySample(sample)}
                  className="cursor-pointer rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 py-0.5 text-[11.5px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
                >
                  样例 {idx + 1}
                </button>
              ))}
            </div>
          ) : null}

          {activeStatus ? (
            <span
              data-testid="custom-run-status-badge"
              data-status={activeStatus}
              className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap ${
                statusBadgeTone(activeStatus) === "green"
                  ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                  : statusBadgeTone(activeStatus) === "orange"
                    ? "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]"
                    : statusBadgeTone(activeStatus) === "red"
                      ? "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
                      : "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]"
              }`}
            >
              {formatRunStatusLabel(activeStatus)}
            </span>
          ) : null}

          {phase.kind === "waiting" || phase.kind === "finished" ? (
            <span
              data-testid="custom-run-transport"
              data-transport={phase.transport}
              className="rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2 py-0.5 text-[11px] font-medium text-[var(--apple-ink-secondary)]"
            >
              {phase.transport === "sse" ? "实时推送" : "轮询更新"}
            </span>
          ) : null}

          {result ? (
            <div className="apple-tabular flex flex-wrap items-center gap-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
              <span data-testid="custom-run-time-ms">
                {result.time_ms !== null ? `${result.time_ms} ms` : "—"}
              </span>
              <span data-testid="custom-run-memory-kb">{formatMemoryKb(result.memory_kb)}</span>
              {result.exit_code !== null ? (
                <span data-testid="custom-run-exit-code">退出码 {result.exit_code}</span>
              ) : null}
            </div>
          ) : phase.kind === "waiting" ? (
            <span className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]">
              限制 {phase.timeLimitMs} ms / {formatMemoryKb(phase.memoryLimitKb)}
            </span>
          ) : null}

          {diffResult ? (
            <span
              data-testid="custom-run-diff-badge"
              data-diff-match={diffResult.isMatch ? "true" : "false"}
              className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold whitespace-nowrap ${
                diffResult.isMatch
                  ? "bg-[var(--apple-green-soft)] text-[var(--apple-green)]"
                  : "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
              }`}
            >
              {diffResult.isMatch ? "一致" : "不一致"}
            </span>
          ) : null}
        </div>

        <div className="flex items-center gap-2">
          <AppleButton
            variant={open ? "primary" : "secondary"}
            size="sm"
            data-testid="custom-run-drawer-run-btn"
            disabled={runDisabled || isRunning}
            onClick={onRun}
            className={
              open
                ? "!h-7 !bg-[#146c2e] !px-3 !text-[12px] !text-white !shadow-none hover:!bg-[#0f5a25]"
                : "!h-7 !px-2.5 !text-[12px]"
            }
          >
            <Play className="h-3 w-3 fill-current" strokeWidth={2} />
            <span>{isRunning ? "运行中..." : open ? "自测运行" : "快速自测"}</span>
          </AppleButton>
        </div>
      </div>

      <AnimatePresence initial={false}>
        {open ? (
          <motion.div
            key="custom-run-body"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={APPLE_SPRING_DEFAULT}
            className="overflow-hidden border-t border-[var(--apple-glass-border)]"
          >
            <div className="grid max-h-[340px] grid-cols-1 gap-3 overflow-y-auto bg-[var(--apple-canvas)]/70 p-3.5 md:grid-cols-[minmax(0,44%)_minmax(0,56%)] lg:max-h-[320px]">
              <div className="flex min-w-0 flex-col gap-2.5">
                <label className="flex flex-col gap-1">
                  <span className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    输入数据
                  </span>
                  <textarea
                    data-testid="custom-run-stdin"
                    rows={4}
                    value={stdin}
                    placeholder="输入自定义测试数据，或点击上方样例按钮填入"
                    onChange={(event) => onStdinChange(event.target.value)}
                    className="w-full resize-y rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  />
                </label>

                <label className="flex flex-col gap-1">
                  <span className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    期望输出（选填）
                  </span>
                  <textarea
                    data-testid="custom-run-expected-output"
                    rows={3}
                    value={expectedOutput}
                    placeholder="选填期望输出，用于自动比对结果"
                    onChange={(event) => onExpectedOutputChange(event.target.value)}
                    className="w-full resize-y rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12.5px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                  />
                </label>
              </div>

              <div className="flex min-w-0 flex-col gap-2.5" data-testid="custom-run-output-panel">
                {phase.kind === "error" ? (
                  <div
                    role="alert"
                    data-testid="custom-run-error"
                    className="rounded-xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--apple-red)]"
                  >
                    {phase.message}
                  </div>
                ) : null}

                {phase.kind === "idle" ? (
                  <div
                    data-ui-state="empty"
                    className="flex flex-1 items-center justify-center rounded-2xl border border-dashed border-[var(--apple-glass-border)] bg-[var(--apple-surface)]/60 p-5 text-center text-[13px] text-[var(--apple-ink-secondary)]"
                  >
                    暂无自测输出
                  </div>
                ) : null}

                {phase.kind === "submitting" || phase.kind === "waiting" ? (
                  <div
                    data-testid="custom-run-waiting"
                    className="rounded-2xl border border-[var(--apple-blue)]/25 bg-[var(--apple-blue-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-blue)]"
                  >
                    {phase.kind === "submitting"
                      ? "正在保存代码并提交自测运行..."
                      : `任务 ${phase.jobId} ${phase.status === "running" ? "正在执行" : "排队中"}...`}
                  </div>
                ) : null}

                {result ? (
                  <div className="space-y-2.5">
                    {result.error_message ? (
                      <div
                        role="alert"
                        data-testid="custom-run-system-error"
                        className="rounded-xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--apple-red)]"
                      >
                        {result.error_message}
                      </div>
                    ) : null}

                    {result.compile_output ? (
                      <div className="space-y-1">
                        <div className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                          编译输出
                        </div>
                        <pre
                          data-testid="custom-run-compile-output"
                          className="m-0 max-h-40 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-[var(--apple-ink)]"
                        >
                          {result.compile_output}
                        </pre>
                      </div>
                    ) : null}

                    <div className="space-y-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                          标准输出
                        </span>
                        {result.stdout_truncated ? (
                          <AppleBadge tone="orange" data-testid="custom-run-stdout-truncated">
                            已截断
                          </AppleBadge>
                        ) : null}
                      </div>
                      <pre
                        data-testid="custom-run-stdout"
                        className="m-0 max-h-40 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 py-2 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-[var(--apple-ink)]"
                      >
                        {result.stdout || "（无输出）"}
                      </pre>
                    </div>

                    {result.stderr || result.stderr_truncated ? (
                      <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[12px] font-semibold text-[var(--apple-red)]">
                            标准错误
                          </span>
                          {result.stderr_truncated ? (
                            <AppleBadge tone="orange" data-testid="custom-run-stderr-truncated">
                              已截断
                            </AppleBadge>
                          ) : null}
                        </div>
                        <pre
                          data-testid="custom-run-stderr"
                          className="m-0 max-h-40 overflow-auto rounded-xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)] px-3 py-2 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-[var(--apple-red)]"
                        >
                          {result.stderr}
                        </pre>
                      </div>
                    ) : null}

                    {diffResult ? (
                      <div className="space-y-1.5" data-testid="custom-run-diff-panel">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            输出比对
                          </span>
                          <AppleBadge tone={diffResult.isMatch ? "green" : "red"}>
                            {diffResult.isMatch
                              ? "完全一致"
                              : `第 ${diffResult.firstMismatchLine} 行存在差异`}
                          </AppleBadge>
                        </div>
                        {!diffResult.isMatch ? (
                          <div
                            data-testid="custom-run-diff-lines"
                            className="max-h-40 overflow-y-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] font-mono text-[12px]"
                          >
                            <div
                              data-ui-meta
                              className="grid grid-cols-[40px_1fr_1fr] gap-2 border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--apple-ink-secondary)]"
                            >
                              <span className="text-right">行</span>
                              <span>期望输出</span>
                              <span>实际输出</span>
                            </div>
                            {diffResult.lines.map((line) => (
                              <div
                                key={line.lineNumber}
                                className={`grid grid-cols-[40px_1fr_1fr] gap-2 border-b border-[var(--apple-glass-border)] px-2.5 py-1 last:border-b-0 ${
                                  line.matches
                                    ? "text-[var(--apple-ink)]"
                                    : "bg-[var(--apple-red-soft)] text-[var(--apple-red)]"
                                }`}
                              >
                                <span className="apple-tabular text-right text-[var(--apple-ink-tertiary)]">
                                  {line.lineNumber}
                                </span>
                                <span className="whitespace-pre-wrap break-words">
                                  {line.expected !== null ? line.expected : "（末尾）"}
                                </span>
                                <span className="whitespace-pre-wrap break-words">
                                  {line.actual !== null ? line.actual : "（末尾）"}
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
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
  );
}
