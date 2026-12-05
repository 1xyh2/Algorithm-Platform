"use client";

import { useState } from "react";

import { CodeHighlightLines } from "@/components/live/CodeHighlightLines";
import type {
  GridFilterMode,
  GridViewResult,
  LiveAnnotation,
  LiveBroadcastStage,
  LiveCodeSnapshot,
  LiveRosterShare,
} from "@/lib/live-session-domain";
import type { ClassStudentMember } from "@/lib/types";

export interface LiveGridPanelProps {
  gridView: GridViewResult;
  filter: GridFilterMode;
  focusedStudentId: number | null;
  stage: LiveBroadcastStage;
  codeByStudentId: Readonly<Record<number, LiveCodeSnapshot>>;
  annotationsByStudentId: Readonly<Record<number, LiveAnnotation[]>>;
  classStudents: readonly ClassStudentMember[];
  onFilterChange: (next: GridFilterMode) => void;
  onPageChange: (nextPage: number) => void;
  onFocusStudent: (studentId: number) => void;
  onShowcaseStudent: (studentId: number, anonymous: boolean) => void;
  onForceStopStudent: (studentId: number) => void;
  onInviteStudent: (studentId: number, message?: string) => void;
}

const SCALE_CLASS: Record<GridViewResult["scaleMode"], string> = {
  empty: "scale-single",
  single: "scale-single",
  grid_3x2: "scale-3x2",
  grid_4x3: "scale-4x3",
};

function verdictBadgeClass(verdict: string | null): string {
  if (!verdict) {
    return "tb-badge";
  }
  return verdict === "AC" ? "tb-badge tb-badge-ac" : "tb-badge tb-badge-err";
}

export function LiveGridPanel({
  gridView,
  filter,
  focusedStudentId,
  stage,
  codeByStudentId,
  annotationsByStudentId,
  classStudents,
  onFilterChange,
  onPageChange,
  onFocusStudent,
  onShowcaseStudent,
  onForceStopStudent,
  onInviteStudent,
}: LiveGridPanelProps) {
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteMessage, setInviteMessage] = useState("");
  const [recentlyInvitedIds, setRecentlyInvitedIds] = useState<Record<number, boolean>>({});

  const sharingIds = new Set(gridView.filtered.map((item) => item.student_id));
  for (const item of gridView.visibleItems) {
    sharingIds.add(item.student_id);
  }
  const activeClassStudents = classStudents.filter((stu) => stu.status === "active");
  const previewMaxLines =
    gridView.scaleMode === "single" ? 18 : gridView.scaleMode === "grid_4x3" ? 6 : 9;

  const handleInvite = (studentId: number) => {
    onInviteStudent(studentId, inviteMessage.trim() || undefined);
    setRecentlyInvitedIds((prev) => ({ ...prev, [studentId]: true }));
  };

  return (
    <div className="tb-workspace-body" data-testid="live-grid-panel">
      <div className="tb-subbar">
        <div className="tb-topbar-group">
          <div className="tb-segmented" role="tablist" aria-label="Grid student filters">
            <button
              type="button"
              role="tab"
              aria-selected={filter === "all"}
              className={filter === "all" ? "active" : ""}
              data-testid="grid-filter-all"
              onClick={() => onFilterChange("all")}
            >
              All ({gridView.counts.all})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={filter === "hand_raised"}
              className={filter === "hand_raised" ? "active" : ""}
              data-testid="grid-filter-hand_raised"
              onClick={() => onFilterChange("hand_raised")}
            >
              Hand Raised ({gridView.counts.hand_raised})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={filter === "not_ac"}
              className={filter === "not_ac" ? "active" : ""}
              data-testid="grid-filter-not_ac"
              onClick={() => onFilterChange("not_ac")}
            >
              Not AC ({gridView.counts.not_ac})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={filter === "typing"}
              className={filter === "typing" ? "active" : ""}
              data-testid="grid-filter-typing"
              onClick={() => onFilterChange("typing")}
            >
              Typing ({gridView.counts.typing})
            </button>
          </div>
          <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
            Subscribed: {gridView.visibleStudentIds.length}/12 · 500ms lightweight preview
          </span>
        </div>

        <div className="tb-topbar-group">
          {gridView.totalPages > 1 ? (
            <div className="tb-topbar-group" data-testid="grid-pagination">
              <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                Page {gridView.page} / {gridView.totalPages} (12/page)
              </span>
              <button
                type="button"
                className="tb-btn tb-btn-xs"
                data-testid="grid-page-prev"
                disabled={gridView.page <= 1}
                onClick={() => onPageChange(gridView.page - 1)}
              >
                Prev
              </button>
              <button
                type="button"
                className="tb-btn tb-btn-xs"
                data-testid="grid-page-next"
                disabled={gridView.page >= gridView.totalPages}
                onClick={() => onPageChange(gridView.page + 1)}
              >
                Next
              </button>
            </div>
          ) : null}

          <div className="tb-invite-popover">
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              data-testid="grid-invite-menu-btn"
              onClick={() => setInviteOpen((prev) => !prev)}
            >
              Invite to Share ({activeClassStudents.length})
            </button>
            {inviteOpen ? (
              <div
                className="tb-invite-menu"
                role="dialog"
                aria-label="Invite student to share code"
                data-testid="grid-invite-popover"
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    marginBottom: 4,
                  }}
                >
                  <strong style={{ fontSize: 12.5 }}>Invite Enrolled Student</strong>
                  <button
                    type="button"
                    className="tb-btn tb-btn-xs"
                    onClick={() => setInviteOpen(false)}
                  >
                    Close
                  </button>
                </div>
                <input
                  type="text"
                  className="input"
                  style={{ fontSize: 12, padding: "4px 8px" }}
                  placeholder="Optional note (e.g. Please share your DP solution)"
                  data-testid="grid-invite-message-input"
                  value={inviteMessage}
                  onChange={(event) => setInviteMessage(event.target.value)}
                />
                {activeClassStudents.length === 0 ? (
                  <p className="muted-note" style={{ margin: "6px 0" }}>
                    No enrolled students in this class.
                  </p>
                ) : (
                  activeClassStudents.map((stu) => {
                    const alreadySharing = sharingIds.has(stu.user_id);
                    const invited = Boolean(recentlyInvitedIds[stu.user_id]);
                    return (
                      <div
                        key={stu.user_id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 6,
                          padding: "4px 0",
                          borderTop: "1px solid var(--border)",
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontSize: 12, fontWeight: 600 }}>{stu.display_name}</div>
                          <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                            {stu.username}
                          </div>
                        </div>
                        <button
                          type="button"
                          className="tb-btn tb-btn-xs tb-btn-primary"
                          data-testid={`invite-student-btn-${stu.user_id}`}
                          disabled={alreadySharing}
                          onClick={() => handleInvite(stu.user_id)}
                        >
                          {alreadySharing ? "Sharing" : invited ? "Invited" : "Invite"}
                        </button>
                      </div>
                    );
                  })
                )}
              </div>
            ) : null}
          </div>
        </div>
      </div>

      <div className="tb-grid-scroll">
        {gridView.visibleItems.length === 0 ? (
          <div
            className="tb-wb-canvas-placeholder"
            style={{ margin: 0, minHeight: 280 }}
            data-testid="live-grid-empty"
          >
            <strong style={{ fontSize: 15, color: "var(--text-primary)" }}>
              {gridView.counts.all === 0
                ? "Waiting for students to opt in and share code"
                : "No sharing students match the selected filter"}
            </strong>
            <p style={{ margin: 0, maxWidth: 460, fontSize: 13 }}>
              Students in this class see an opt-in live bar in Coding Workspace and Problem View.
              Use Invite to Share above to prompt a student without silent snooping.
            </p>
          </div>
        ) : (
          <div
            className={`tb-grid ${SCALE_CLASS[gridView.scaleMode]}`}
            data-testid="live-student-grid"
            data-grid-scale={gridView.scaleMode}
          >
            {gridView.visibleItems.map((student: LiveRosterShare) => {
              const snapshot = codeByStudentId[student.student_id];
              const anns = annotationsByStudentId[student.student_id] ?? [];
              const isFocused = focusedStudentId === student.student_id;
              const isOnStage =
                (stage.mode === "showcase_code" || stage.mode === "split") &&
                stage.student_id === student.student_id;
              const isReconnecting = student.status === "reconnecting";

              const cardClasses = [
                "tb-card",
                isFocused ? "is-focused" : "",
                isOnStage ? "is-broadcast" : "",
                student.hand_raised ? "is-hand-raised" : "",
                isReconnecting ? "is-reconnecting" : "",
              ]
                .filter(Boolean)
                .join(" ");

              return (
                <article
                  key={student.student_id}
                  className={cardClasses}
                  data-testid={`live-grid-card-${student.student_id}`}
                  data-share-status={student.status}
                  data-hand-raised={student.hand_raised ? "true" : "false"}
                  onClick={() => onFocusStudent(student.student_id)}
                >
                  <div className="tb-card-head">
                    <div className="tb-card-name">
                      <span>{student.display_name}</span>
                      <span className="tb-route-pill">{student.username}</span>
                      {isOnStage ? (
                        <span className="tb-badge tb-badge-onair">
                          ON AIR{stage.anonymous ? " (Anon)" : ""}
                        </span>
                      ) : null}
                      {student.takeover ? (
                        <span className="tb-badge tb-badge-takeover">
                          Takeover: {student.takeover.teacher_name}
                        </span>
                      ) : null}
                    </div>
                    <div className="tb-topbar-group" style={{ gap: 4 }}>
                      {student.latest_verdict ? (
                        <span className={verdictBadgeClass(student.latest_verdict)}>
                          {student.latest_verdict}
                        </span>
                      ) : null}
                      {student.hand_raised ? (
                        <span className="tb-badge tb-badge-hand">Hand Raised</span>
                      ) : null}
                      {isReconnecting ? (
                        <span className="tb-badge tb-badge-reconnecting">Reconnecting (30s)</span>
                      ) : null}
                    </div>
                  </div>

                  <div className="tb-card-preview">
                    {snapshot ? (
                      <CodeHighlightLines
                        code={snapshot.code}
                        language={snapshot.language}
                        maxLines={previewMaxLines}
                      />
                    ) : (
                      <div style={{ color: "#94a3b8" }}>Loading code snapshot...</div>
                    )}
                  </div>

                  <div className="tb-card-foot">
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      {student.file_name ?? `${student.language} draft`}
                      {student.problem_code ? ` · ${student.problem_code}` : ""}
                      {anns.length > 0 ? ` · ${anns.length} note${anns.length > 1 ? "s" : ""}` : ""}
                    </span>
                    <div
                      className="tb-topbar-group"
                      style={{ gap: 4 }}
                      onClick={(event) => event.stopPropagation()}
                    >
                      <button
                        type="button"
                        className="tb-btn tb-btn-xs"
                        data-testid={`card-focus-btn-${student.student_id}`}
                        onClick={() => onFocusStudent(student.student_id)}
                      >
                        Focus
                      </button>
                      <button
                        type="button"
                        className="tb-btn tb-btn-xs tb-btn-broadcast-soft"
                        data-testid={`card-showcase-anon-btn-${student.student_id}`}
                        onClick={() => onShowcaseStudent(student.student_id, true)}
                      >
                        Showcase Anon
                      </button>
                      <button
                        type="button"
                        className="tb-btn tb-btn-xs tb-btn-danger-soft"
                        data-testid={`card-force-stop-btn-${student.student_id}`}
                        onClick={() => onForceStopStudent(student.student_id)}
                      >
                        Force Stop
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
