"use client";

import type { LiveSessionMeta, LiveWhiteboardState } from "@/lib/live-session-domain";
import type { LiveSessionWsClient } from "@/lib/live-ws-client";

export interface WhiteboardStageSlotProps {
  session: LiveSessionMeta;
  wsClient: LiveSessionWsClient | null;
  whiteboard: LiveWhiteboardState;
  mode: "whiteboard" | "split";
  isOnAir: boolean;
  savingSnapshot?: boolean;
  onSaveSnapshot?: (label?: string) => Promise<void>;
  onToggleBroadcastWhiteboard?: () => void;
}

export function WhiteboardStageSlot({
  session,
  wsClient,
  whiteboard,
  mode,
  isOnAir,
  savingSnapshot = false,
  onSaveSnapshot,
  onToggleBroadcastWhiteboard,
}: WhiteboardStageSlotProps) {
  const activePage =
    whiteboard.pages.find((p) => p.id === whiteboard.active_page_id) ?? whiteboard.pages[0];

  return (
    <section
      className="tb-wb-slot"
      data-testid="whiteboard-stage-slot"
      data-wb-mode={mode}
      data-session-public-id={session.public_id}
    >
      <div className="tb-wb-toolbar">
        <div className="tb-topbar-group">
          <strong style={{ fontSize: 13 }}>Live Whiteboard</strong>
          <span className="tb-route-pill">S8.3 Excalidraw Slot</span>
          <div className="tb-segmented" role="tablist" aria-label="Whiteboard pages">
            {whiteboard.pages.map((page, idx) => (
              <button
                key={page.id}
                type="button"
                role="tab"
                aria-selected={page.id === whiteboard.active_page_id}
                className={page.id === whiteboard.active_page_id ? "active" : ""}
                data-testid={`wb-page-tab-${idx + 1}`}
                onClick={() => wsClient?.sendWbPageSelect(page.id)}
              >
                P{idx + 1}
              </button>
            ))}
            <button
              type="button"
              title="Add whiteboard page (max 10)"
              data-testid="wb-page-add-btn"
              disabled={whiteboard.pages.length >= 10}
              onClick={() => wsClient?.sendWbPageCreate()}
            >
              +
            </button>
          </div>
        </div>

        <div className="tb-topbar-group">
          {whiteboard.pages.length > 1 && activePage ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              data-testid="wb-page-delete-btn"
              onClick={() => wsClient?.sendWbPageDelete(activePage.id)}
            >
              Delete {activePage.title}
            </button>
          ) : null}
          {onSaveSnapshot ? (
            <button
              type="button"
              className="tb-btn tb-btn-xs"
              data-testid="wb-save-snapshot-btn"
              disabled={savingSnapshot}
              onClick={() => void onSaveSnapshot()}
            >
              {savingSnapshot ? "Saving..." : "Save Snapshot"}
            </button>
          ) : null}
          {onToggleBroadcastWhiteboard ? (
            <button
              type="button"
              className={`tb-btn tb-btn-xs ${isOnAir ? "tb-btn-broadcast" : "tb-btn-broadcast-soft"}`}
              data-testid="wb-broadcast-toggle-btn"
              onClick={onToggleBroadcastWhiteboard}
            >
              {isOnAir ? "Stop Whiteboard Broadcast" : "Broadcast Whiteboard"}
            </button>
          ) : null}
        </div>
      </div>

      <div className="tb-wb-canvas-placeholder">
        <strong style={{ fontSize: 15, color: "var(--text-primary)" }}>
          {activePage?.title ?? "Page 1"} · Live Whiteboard Ready
        </strong>
        <p style={{ margin: 0, maxWidth: 460, fontSize: 13 }}>
          Synchronized multi-page whiteboard container ({whiteboard.pages.length}/10 pages,{" "}
          {whiteboard.elements.length} elements, v{whiteboard.page_version}). Excalidraw canvas
          mounts directly into this slot in S8.3.
        </p>
        <div className="tb-topbar-group">
          <span className="tb-badge">Mode: {mode}</span>
          <span className="tb-badge">
            Stage: {isOnAir ? "Broadcasting Whiteboard" : "Private Local Canvas"}
          </span>
        </div>
      </div>
    </section>
  );
}
