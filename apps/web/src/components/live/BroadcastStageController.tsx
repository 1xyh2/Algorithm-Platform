"use client";

import { useEffect, useState } from "react";

import {
  formatStageDisplayLabel,
  type LiveBroadcastStage,
  type LiveRosterShare,
  type StageMode,
} from "@/lib/live-session-domain";

export interface BroadcastStageControllerProps {
  stage: LiveBroadcastStage;
  roster: readonly LiveRosterShare[];
  focusedStudentId: number | null;
  onSetStage: (
    mode: StageMode,
    options?: { studentId?: number | null; anonymous?: boolean },
  ) => void;
}

const STAGE_MODE_LABELS: Record<StageMode, string> = {
  idle: "Idle (Waiting)",
  whiteboard: "Whiteboard",
  showcase_code: "Showcase Code",
  split: "Split (Code + WB)",
};

export function BroadcastStageController({
  stage,
  roster,
  focusedStudentId,
  onSetStage,
}: BroadcastStageControllerProps) {
  const [open, setOpen] = useState(false);
  const [selectedStudentId, setSelectedStudentId] = useState<number | null>(
    stage.student_id ?? focusedStudentId ?? roster[0]?.student_id ?? null,
  );
  const [anonymous, setAnonymous] = useState<boolean>(stage.anonymous);

  useEffect(() => {
    setAnonymous(stage.anonymous);
  }, [stage.anonymous]);

  useEffect(() => {
    if (stage.student_id !== null) {
      setSelectedStudentId(stage.student_id);
      return;
    }
    if (
      selectedStudentId !== null &&
      roster.some((item) => item.student_id === selectedStudentId)
    ) {
      return;
    }
    if (
      focusedStudentId !== null &&
      roster.some((item) => item.student_id === focusedStudentId)
    ) {
      setSelectedStudentId(focusedStudentId);
      return;
    }
    setSelectedStudentId(roster[0]?.student_id ?? null);
  }, [focusedStudentId, roster, selectedStudentId, stage.student_id]);

  const isOnAir = stage.mode !== "idle";
  const resolvedTargetId =
    selectedStudentId ?? stage.student_id ?? focusedStudentId ?? roster[0]?.student_id ?? null;

  const handleSelectMode = (nextMode: StageMode) => {
    if (nextMode === "showcase_code" || nextMode === "split") {
      if (resolvedTargetId === null) {
        return;
      }
      onSetStage(nextMode, { studentId: resolvedTargetId, anonymous });
      return;
    }
    onSetStage(nextMode);
  };

  const handleToggleAnonymous = (nextAnonymous: boolean) => {
    setAnonymous(nextAnonymous);
    if (
      (stage.mode === "showcase_code" || stage.mode === "split") &&
      stage.student_id !== null
    ) {
      onSetStage(stage.mode, {
        studentId: stage.student_id,
        anonymous: nextAnonymous,
      });
    }
  };

  return (
    <div className="tb-stage-wrap">
      <button
        type="button"
        className={`tb-btn ${isOnAir ? "tb-btn-broadcast" : ""}`}
        data-testid="broadcast-stage-pill"
        data-stage-mode={stage.mode}
        data-stage-anonymous={stage.anonymous ? "true" : "false"}
        onClick={() => setOpen((prev) => !prev)}
      >
        {isOnAir ? <span className="tb-dot tb-dot-onair" /> : null}
        <span>
          Broadcast Stage: {stage.mode}
          {stage.anonymous && (stage.mode === "showcase_code" || stage.mode === "split")
            ? " (Anon)"
            : ""}
        </span>
        <span>{open ? "▴" : "▾"}</span>
      </button>

      {open ? (
        <div
          className="tb-stage-popover"
          role="dialog"
          aria-label="Broadcast Stage Controller"
          data-testid="broadcast-stage-popover"
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <strong style={{ fontSize: 13 }}>Broadcast Stage (Class View)</strong>
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              onClick={() => setOpen(false)}
            >
              Close
            </button>
          </div>

          <div className="tb-stage-summary" data-testid="broadcast-stage-summary">
            Students see:{" "}
            <strong>
              {STAGE_MODE_LABELS[stage.mode]}
              {stage.mode === "showcase_code" || stage.mode === "split"
                ? ` · ${formatStageDisplayLabel(stage)}`
                : ""}
            </strong>
          </div>

          <div className="tb-stage-mode-grid">
            {(["idle", "whiteboard", "showcase_code", "split"] as const).map((mode) => {
              const needsStudent = mode === "showcase_code" || mode === "split";
              const disabled = needsStudent && resolvedTargetId === null;
              const active = stage.mode === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  className={`tb-btn tb-btn-xs ${
                    active ? (mode === "idle" ? "tb-btn-primary" : "tb-btn-broadcast") : ""
                  }`}
                  data-testid={`broadcast-mode-${mode}`}
                  disabled={disabled}
                  onClick={() => handleSelectMode(mode)}
                >
                  {STAGE_MODE_LABELS[mode]}
                </button>
              );
            })}
          </div>

          <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
            <span style={{ color: "var(--text-secondary)" }}>Showcase Student</span>
            <select
              className="select"
              data-testid="broadcast-student-select"
              value={resolvedTargetId !== null ? String(resolvedTargetId) : ""}
              disabled={roster.length === 0}
              onChange={(event) => {
                const nextId = Number.parseInt(event.target.value, 10);
                if (Number.isInteger(nextId) && nextId > 0) {
                  setSelectedStudentId(nextId);
                  if (stage.mode === "showcase_code" || stage.mode === "split") {
                    onSetStage(stage.mode, { studentId: nextId, anonymous });
                  }
                }
              }}
            >
              {roster.length === 0 ? (
                <option value="">No students sharing yet</option>
              ) : (
                roster.map((item) => (
                  <option key={item.student_id} value={String(item.student_id)}>
                    {item.display_name} ({item.username})
                  </option>
                ))
              )}
            </select>
          </label>

          <label
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              fontSize: 12.5,
              borderTop: "1px solid var(--border)",
              paddingTop: 8,
              cursor: "pointer",
            }}
          >
            <span>Anonymous showcase (hide student identity)</span>
            <input
              type="checkbox"
              data-testid="broadcast-anonymous-toggle"
              checked={anonymous}
              onChange={(event) => handleToggleAnonymous(event.target.checked)}
            />
          </label>

          <p style={{ margin: 0, fontSize: 11.5, color: "var(--text-muted)" }}>
            Private grid navigation and Focus Drawer never overwrite Broadcast Stage.
          </p>
        </div>
      ) : null}
    </div>
  );
}
