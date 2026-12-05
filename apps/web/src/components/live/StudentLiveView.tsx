"use client";

import Link from "next/link";
import { useEffect, useReducer, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CodeHighlightLines } from "@/components/live/CodeHighlightLines";
import { WhiteboardViewerSlot } from "@/components/live/WhiteboardViewerSlot";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import {
  buildLiveSessionWsUrl,
  fetchLiveSessionDetail,
  type LiveSessionDetail,
} from "@/lib/live-session-api";
import {
  createInitialLiveSessionState,
  formatStageDisplayLabel,
  getVisibleStageFileName,
  isExamModeApiError,
  reduceLiveSessionState,
  type LiveSessionAction,
  type LiveSessionClientState,
} from "@/lib/live-session-domain";
import { LiveSessionWsClient } from "@/lib/live-ws-client";

import "./live.css";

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
            ? "Live session not found or unavailable in your class."
            : err instanceof Error
              ? err.message
              : "Failed to load live session",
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
      <div className="sv-root" data-testid="student-live-view">
        <div className="sv-idle-stage">
          <p>Connecting to Live Classroom Broadcast Stage...</p>
        </div>
      </div>
    );
  }

  if (examBlocked || liveState.examModeBlocked) {
    return (
      <div className="sv-root" data-testid="student-live-exam-blocked">
        <div className="sv-idle-stage">
          <h1 style={{ margin: 0, fontSize: 20, color: "#fca5a5" }}>
            Live Classroom Unavailable During Exam Mode
          </h1>
          <p style={{ margin: 0, maxWidth: 460 }}>
            Live classroom broadcast and sharing surfaces are disabled while your Exam Mode contest
            is active.
          </p>
          <Link href="/contests" className="lb-btn lb-btn-primary">
            Return to Contests
          </Link>
        </div>
      </div>
    );
  }

  if (loadError || !detail) {
    return (
      <div className="sv-root" data-testid="student-live-error">
        <div className="sv-idle-stage">
          <h1 style={{ margin: 0, fontSize: 20, color: "#f8fafc" }}>Live Session Unavailable</h1>
          <p style={{ margin: 0, maxWidth: 460 }}>{loadError ?? "Session not found."}</p>
          <Link href="/dashboard" className="lb-btn lb-btn-primary">
            Back to Dashboard
          </Link>
        </div>
      </div>
    );
  }

  const sessionEnded = detail.status === "ended" || liveState.ended;
  const { stage, whiteboard } = liveState;
  const displayLabel = formatStageDisplayLabel(stage);

  const renderCodeStage = () => {
    const snap = stage.code_snapshot;
    const run = stage.custom_run;
    const visibleFileName = getVisibleStageFileName(stage);
    return (
      <section className="sv-code-stage" data-testid="student-stage-showcase-code">
        <div className="sv-code-header">
          <div className="tb-topbar-group">
            <span className="tb-badge tb-badge-onair">BROADCAST CODE</span>
            <strong
              style={{ fontSize: 13.5, color: "#f8fafc" }}
              data-testid="student-stage-author-label"
            >
              {displayLabel}
            </strong>
            {stage.anonymous ? (
              <span className="ws-quota-pill" data-testid="student-stage-anonymous-badge">
                Anonymous Showcase
              </span>
            ) : null}
            {visibleFileName ? (
              <span className="ws-quota-pill" data-testid="student-stage-file-name">
                {visibleFileName}
              </span>
            ) : null}
            {snap?.language ? <span className="ws-quota-pill">{snap.language}</span> : null}
            {snap?.problem_code ? <span className="ws-quota-pill">{snap.problem_code}</span> : null}
          </div>
          <span className="ws-quota-pill">
            {stage.annotations.length} teacher note{stage.annotations.length === 1 ? "" : "s"}
          </span>
        </div>

        <div className="sv-code-scroll" data-testid="student-stage-code-body">
          {snap ? (
            <CodeHighlightLines
              code={snap.code}
              language={snap.language}
              showLineNumbers
              annotations={stage.annotations}
            />
          ) : (
            <div style={{ padding: 20, color: "#94a3b8" }}>Waiting for code snapshot...</div>
          )}
        </div>

        {run ? (
          <div className="sv-custom-run-bar" data-testid="student-stage-custom-run">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <div className="tb-topbar-group">
                <strong style={{ fontSize: 12.5 }}>Teacher Custom Run Output</strong>
                <span
                  className={`tb-badge ${run.status === "OK" ? "tb-badge-ac" : "tb-badge-err"}`}
                  data-testid="student-stage-custom-run-status"
                >
                  {run.status}
                  {run.time_ms !== null ? ` · ${run.time_ms}ms` : ""}
                  {run.memory_kb !== null ? ` · ${run.memory_kb}KB` : ""}
                </span>
              </div>
              {run.language ? <span className="ws-quota-pill">{run.language}</span> : null}
            </div>
            <pre className="tb-io-pre" data-testid="student-stage-custom-run-output">
              {[
                run.compile_output ? `[compile]\n${run.compile_output}` : null,
                run.stdout ? run.stdout : "(empty stdout)",
                run.stderr ? `[stderr]\n${run.stderr}` : null,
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
      className="sv-root"
      data-testid="student-live-view"
      data-stage-mode={stage.mode}
      data-ws-status={liveState.connectionStatus}
    >
      <div className="sv-topbar">
        <div className="tb-topbar-group">
          <span
            className={`tb-dot ${sessionEnded ? "tb-dot-warn" : "tb-dot-live"}`}
            aria-hidden="true"
          />
          <strong style={{ fontSize: 14 }}>{detail.class_name}</strong>
          {detail.title ? <span style={{ color: "#94a3b8" }}>· {detail.title}</span> : null}
          <span
            className={`tb-badge ${stage.mode !== "idle" ? "tb-badge-onair" : ""}`}
            data-testid="student-stage-mode-badge"
          >
            Stage: {stage.mode}
          </span>
        </div>

        <div className="tb-topbar-group">
          <span className="ws-quota-pill" data-testid="student-ws-status">
            {sessionEnded
              ? `Ended (${liveState.endReason ?? detail.end_reason ?? "manual"})`
              : liveState.connectionStatus}
          </span>
          <Link href="/workspace" className="lb-btn">
            Open Coding Workspace
          </Link>
        </div>
      </div>

      <div className="sv-body">
        {sessionEnded ? (
          <div className="sv-idle-stage" data-testid="student-session-ended">
            <h1 style={{ margin: 0, fontSize: 20, color: "#f8fafc" }}>Live Session Ended</h1>
            <Link href={`/classes/${detail.class_id}/whiteboard-snapshots`}>Review whiteboard snapshots</Link>
            <p style={{ margin: 0, maxWidth: 440 }}>
              This classroom live session has ended (reason:{" "}
              {liveState.endReason ?? detail.end_reason ?? "manual"}).
            </p>
            <Link href="/workspace" className="lb-btn lb-btn-primary">
              Return to Coding Workspace
            </Link>
          </div>
        ) : stage.mode === "idle" ? (
          <div className="sv-idle-stage" data-testid="student-stage-idle">
            <h1 style={{ margin: 0, fontSize: 20, color: "#f8fafc" }}>
              Connected to {detail.class_name}
            </h1>
            <p style={{ margin: 0, maxWidth: 460 }}>
              Broadcast Stage is currently idle. When your teacher publishes the Live Whiteboard or
              a code showcase, it will appear here automatically.
            </p>
          </div>
        ) : stage.mode === "whiteboard" ? (
          <WhiteboardViewerSlot
            session={liveState.session}
            whiteboard={whiteboard}
            layout="full"
          />
        ) : stage.mode === "showcase_code" ? (
          renderCodeStage()
        ) : (
          <div className="sv-split" data-testid="student-stage-split">
            {renderCodeStage()}
            <WhiteboardViewerSlot
              session={liveState.session}
              whiteboard={whiteboard}
              layout="split"
            />
          </div>
        )}
      </div>
    </div>
  );
}
