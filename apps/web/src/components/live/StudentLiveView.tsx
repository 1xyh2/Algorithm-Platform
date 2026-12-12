"use client";

import {
  ArrowLeft,
  Code2,
  EyeOff,
  Layers,
  Loader2,
  Radio,
  ShieldAlert,
  Terminal,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useReducer, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CodeHighlightLines } from "@/components/live/CodeHighlightLines";
import { LiveBadge } from "@/components/live/LiveBadge";
import { WhiteboardViewerSlot } from "@/components/live/WhiteboardViewerSlot";
import {
  formatCustomRunStatusZh,
  formatEndReasonZh,
  formatStageAuthorLabelZh,
  formatStageModeShortZh,
  formatWsStatusZh,
  getCustomRunBadgeTone,
} from "@/components/live/live-labels";
import { AppleCard } from "@/components/ui/ApplePrimitives";
import { ApiClientError, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  buildLiveSessionWsUrl,
  fetchLiveSessionDetail,
  type LiveSessionDetail,
} from "@/lib/live-session-api";
import {
  createInitialLiveSessionState,
  getVisibleStageFileName,
  isExamModeApiError,
  reduceLiveSessionState,
  type LiveSessionAction,
  type LiveSessionClientState,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";

export interface StudentLiveViewProps {
  sessionId: string;
}

function reducer(
  state: LiveSessionClientState,
  action: LiveSessionAction,
): LiveSessionClientState {
  return reduceLiveSessionState(state, action, Date.now());
}

export function StudentLiveView({ sessionId }: StudentLiveViewProps) {
  const { user, actingOrgId } = useActingOrg();
  const targetOrgId = user.role === "super_admin" ? actingOrgId : undefined;

  const [detail, setDetail] = useState<LiveSessionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [examBlocked, setExamBlocked] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [liveState, dispatch] = useReducer(reducer, undefined, createInitialLiveSessionState);
  const wsClientRef = useRef<LiveSessionWsClient | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setExamBlocked(false);
    setLoadError(null);
    setDetail(null);

    fetchLiveSessionDetail(sessionId, targetOrgId, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setDetail(res);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError && isExamModeApiError(err.status, err.code)) {
          setExamBlocked(true);
          setLoading(false);
          return;
        }
        setLoadError(
          err instanceof ApiClientError && err.status === 404
            ? "未找到该直播课堂或你不在对应班级中。"
            : getLocalizedApiError(err, "加载直播课堂失败"),
        );
        setLoading(false);
      });

    return () => controller.abort();
  }, [sessionId, targetOrgId]);

  const shouldConnect = Boolean(detail && detail.status === "active" && !examBlocked);

  useEffect(() => {
    wsClientRef.current?.disconnect();
    wsClientRef.current = null;
    dispatch({ kind: "local.reset" });

    if (!shouldConnect) {
      return;
    }

    const client = new LiveSessionWsClient({
      url: buildLiveSessionWsUrl(sessionId, targetOrgId),
      onAction: (action) => dispatch(action),
    });
    wsClientRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      if (wsClientRef.current === client) {
        wsClientRef.current = null;
      }
    };
  }, [sessionId, shouldConnect, targetOrgId]);

  if (loading) {
    return (
      <div
        className="flex flex-1 items-center justify-center bg-[var(--apple-canvas)] p-6 text-[var(--apple-ink)]"
        data-testid="student-live-view"
      >
        <AppleCard variant="glass" className="flex w-full max-w-[420px] items-center justify-center gap-3 !p-7">
          <Loader2 className="h-5 w-5 animate-spin text-[var(--apple-blue)]" strokeWidth={2} />
          <span className="text-[14px] font-medium text-[var(--apple-ink-secondary)]">
            正在接入直播课堂广播舞台...
          </span>
        </AppleCard>
      </div>
    );
  }

  if (examBlocked || liveState.examModeBlocked) {
    return (
      <div
        className="flex flex-1 items-center justify-center bg-[var(--apple-canvas)] p-6 text-[var(--apple-ink)]"
        data-testid="student-live-exam-blocked"
      >
        <AppleCard
          variant="glass"
          className="flex w-full max-w-[500px] flex-col items-start gap-4 !rounded-[26px] !p-8"
        >
          <LiveBadge tone="red">
            <ShieldAlert className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>考试模式限制</span>
          </LiveBadge>
          <h1 className="apple-display text-[24px] font-semibold text-[var(--apple-ink)]">
            考试进行中，直播课堂暂不可用
          </h1>
          <Link
            href="/contests"
            className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
            <span>返回比赛列表</span>
          </Link>
        </AppleCard>
      </div>
    );
  }

  if (loadError || !detail) {
    return (
      <div
        className="flex flex-1 items-center justify-center bg-[var(--apple-canvas)] p-6 text-[var(--apple-ink)]"
        data-testid="student-live-error"
      >
        <AppleCard
          variant="glass"
          className="flex w-full max-w-[500px] flex-col items-start gap-4 !rounded-[26px] !p-8"
        >
          <h1 className="apple-display text-[24px] font-semibold text-[var(--apple-ink)]">
            直播课堂不可用
          </h1>
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">
            {loadError ?? "未找到对应课堂。"}
          </div>
          <Link
            href="/dashboard"
            className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
            <span>返回学习首页</span>
          </Link>
        </AppleCard>
      </div>
    );
  }

  const sessionEnded = detail.status === "ended" || liveState.ended;
  const { stage, whiteboard } = liveState;
  const displayLabel = formatStageAuthorLabelZh(stage);

  const renderCodeStage = () => {
    const snap = stage.code_snapshot;
    const run = stage.custom_run;
    const visibleFileName = getVisibleStageFileName(stage);
    return (
      <section
        className="flex min-h-[320px] min-w-0 flex-1 flex-col bg-[var(--apple-surface)] lg:min-h-0 lg:overflow-hidden"
        data-testid="student-stage-showcase-code"
      >
        <div className="apple-glass-thick flex flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <LiveBadge tone="onair">
              <Radio className="h-3 w-3" strokeWidth={2} />
              <span>代码演示</span>
            </LiveBadge>
            <strong
              className="text-[14px] font-semibold text-[var(--apple-ink)]"
              data-testid="student-stage-author-label"
            >
              {displayLabel}
            </strong>
            {stage.anonymous ? (
              <LiveBadge tone="purple" data-testid="student-stage-anonymous-badge">
                <EyeOff className="h-3 w-3" strokeWidth={1.8} />
                <span>匿名演示</span>
              </LiveBadge>
            ) : null}
            {visibleFileName ? (
              <LiveBadge tone="neutral" data-testid="student-stage-file-name">
                {visibleFileName}
              </LiveBadge>
            ) : null}
            {snap?.language ? <LiveBadge tone="neutral">{snap.language}</LiveBadge> : null}
            {snap?.problem_code ? <LiveBadge tone="blue">{snap.problem_code}</LiveBadge> : null}
          </div>
          <LiveBadge tone="neutral">{stage.annotations.length} 条教师批注</LiveBadge>
        </div>

        <div
          className="min-h-[220px] flex-1 overflow-auto bg-[#15171c] py-3 font-mono text-[13px] leading-relaxed text-slate-100 lg:min-h-0"
          data-testid="student-stage-code-body"
        >
          {snap ? (
            <CodeHighlightLines
              code={snap.code}
              language={snap.language}
              showLineNumbers
              annotations={stage.annotations}
            />
          ) : (
            <div className="p-5 text-[13.5px] text-slate-400">等待教师推送代码快照...</div>
          )}
        </div>

        {run ? (
          <div
            className="flex max-h-[220px] shrink-0 flex-col gap-2 overflow-y-auto border-t border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 py-3"
            data-testid="student-stage-custom-run"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <Terminal className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
                <strong className="text-[13px] font-semibold text-[var(--apple-ink)]">
                  教师自测输出
                </strong>
                <LiveBadge
                  tone={getCustomRunBadgeTone(run.status)}
                  data-testid="student-stage-custom-run-status"
                >
                  {formatCustomRunStatusZh(run.status)}
                  {run.time_ms !== null ? ` · ${run.time_ms} ms` : ""}
                  {run.memory_kb !== null ? ` · ${run.memory_kb} KB` : ""}
                </LiveBadge>
              </div>
              {run.language ? <LiveBadge tone="neutral">{run.language}</LiveBadge> : null}
            </div>
            <pre
              className="m-0 max-h-[120px] overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[#15171c] p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words text-slate-200"
              data-testid="student-stage-custom-run-output"
            >
              {[
                run.compile_output ? `[编译输出]\n${run.compile_output}` : null,
                run.stdout ? run.stdout : "（无标准输出）",
                run.stderr ? `[错误输出]\n${run.stderr}` : null,
              ]
                .filter(Boolean)
                .join("\n")}
            </pre>
          </div>
        ) : null}
      </section>
    );
  };

  return (
    <div
      className="flex flex-1 flex-col bg-[var(--apple-canvas)] text-[var(--apple-ink)] lg:min-h-0 lg:overflow-hidden"
      data-testid="student-live-view"
      data-stage-mode={stage.mode}
      data-ws-status={liveState.connectionStatus}
    >
      <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[var(--apple-glass-border)] px-4 py-3">
        <div className="flex min-w-0 flex-[1_1_280px] flex-wrap items-center gap-2 [overflow-wrap:anywhere]">
          <span
            aria-hidden="true"
            className={`h-2.5 w-2.5 shrink-0 rounded-full ${
              sessionEnded
                ? "bg-[var(--apple-orange)]"
                : "bg-[var(--apple-green)] shadow-[0_0_0_3px_rgba(36,138,61,0.2)]"
            }`}
          />
          <div className="min-w-0 flex-1">
            <strong className="text-[16px] font-semibold text-[var(--apple-ink)]">{detail.class_name}</strong>
            {detail.title ? (
              <span className="mt-0.5 block text-[14px] text-[var(--apple-ink-secondary)]">{detail.title}</span>
            ) : null}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <LiveBadge
            tone={stage.mode !== "idle" ? "onair" : "neutral"}
            data-testid="student-stage-mode-badge"
          >
            广播舞台：{formatStageModeShortZh(stage.mode)}
          </LiveBadge>
          <LiveBadge
            tone={sessionEnded ? "orange" : liveState.connectionStatus === "connected" ? "green" : "neutral"}
            data-testid="student-ws-status"
          >
            {sessionEnded
              ? formatEndReasonZh(liveState.endReason ?? detail.end_reason)
              : formatWsStatusZh(liveState.connectionStatus)}
          </LiveBadge>
          <Link
            href="/workspace"
            className="inline-flex h-9 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[12.5px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:bg-[var(--apple-surface-secondary)]"
          >
            <Code2 className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>在线编程</span>
          </Link>
        </div>
      </div>

      <div className="flex flex-1 flex-col lg:min-h-0 lg:overflow-hidden">
        {sessionEnded ? (
          <div
            className="flex flex-1 items-center justify-center p-6"
            data-testid="student-session-ended"
          >
            <AppleCard
              variant="glass"
              className="flex w-full max-w-[480px] flex-col items-center gap-4 !rounded-[26px] !p-8 text-center"
            >
              <LiveBadge tone="orange">
                {formatEndReasonZh(liveState.endReason ?? detail.end_reason)}
              </LiveBadge>
              <h1 className="apple-display text-[22px] font-semibold text-[var(--apple-ink)]">
                本次直播课堂已结束
              </h1>
              <div className="flex flex-wrap items-center justify-center gap-2.5 pt-1">
                <Link
                  href={`/classes/${detail.class_id}/whiteboard-snapshots`}
                  className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
                >
                  <Layers className="h-4 w-4" strokeWidth={1.8} />
                  <span>查看白板快照</span>
                </Link>
                <Link
                  href="/workspace"
                  className="inline-flex h-10 items-center gap-2 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-4 text-[14px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
                >
                  <Code2 className="h-4 w-4" strokeWidth={1.8} />
                  <span>返回在线编程</span>
                </Link>
              </div>
            </AppleCard>
          </div>
        ) : stage.mode === "idle" ? (
          <div
            className="flex flex-1 items-center justify-center p-6"
            data-testid="student-stage-idle"
          >
            <AppleCard
              variant="glass"
              className="flex w-full max-w-[460px] flex-col items-center gap-4 !rounded-[26px] !p-8 text-center"
            >
              <span className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                <Radio className="h-6 w-6" strokeWidth={1.8} />
              </span>
              <h1 className="apple-display text-[22px] font-semibold text-[var(--apple-ink)]">
                已接入 {detail.class_name}
              </h1>
              <p className="text-[15px] text-[var(--apple-ink-secondary)]">正在等待老师开始广播</p>
              <Link
                href="/workspace"
                className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
              >
                <Code2 className="h-4 w-4" strokeWidth={1.8} />
                <span>前往在线编程共享代码</span>
              </Link>
            </AppleCard>
          </div>
        ) : stage.mode === "whiteboard" ? (
          <WhiteboardViewerSlot
            session={liveState.session}
            whiteboard={whiteboard}
            mode="full"
          />
        ) : stage.mode === "showcase_code" ? (
          renderCodeStage()
        ) : (
          <div
            className="grid flex-1 grid-cols-1 lg:h-full lg:min-h-0 lg:grid-cols-2 lg:grid-rows-[minmax(0,1fr)] lg:overflow-hidden"
            data-testid="student-stage-split"
          >
            <div className="flex min-h-[320px] min-w-0 flex-col border-b border-[var(--apple-glass-border)] lg:h-full lg:min-h-0 lg:overflow-hidden lg:border-r lg:border-b-0">
              {renderCodeStage()}
            </div>
            <WhiteboardViewerSlot
              session={liveState.session}
              whiteboard={whiteboard}
              mode="split"
            />
          </div>
        )}
      </div>
    </div>
  );
}
