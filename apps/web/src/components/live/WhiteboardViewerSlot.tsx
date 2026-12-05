"use client";

import { WhiteboardCanvas } from "./WhiteboardCanvas";
import type { LiveSessionMeta, LiveWhiteboardState } from "@/lib/live-session-domain";

export interface WhiteboardViewerSlotProps {
  session: LiveSessionMeta | null;
  whiteboard: LiveWhiteboardState;
  layout: "full" | "split";
}

export function WhiteboardViewerSlot({
  session,
  whiteboard,
  layout,
}: WhiteboardViewerSlotProps) {
  const activePage =
    whiteboard.pages.find((p) => p.id === whiteboard.active_page_id) ?? whiteboard.pages[0];

  return (
    <section
      className="sv-code-stage"
      style={{ background: "#0f172a" }}
      data-testid="whiteboard-viewer-slot"
      data-layout={layout}
      data-session-public-id={session?.public_id ?? ""}
    >
      <div className="sv-code-header">
        <div className="tb-topbar-group">
          <strong style={{ fontSize: 13 }}>Live Whiteboard (Read-Only)</strong>
          <span className="ws-quota-pill">
            {activePage?.title ?? "Page 1"} ({whiteboard.pages.length} page
            {whiteboard.pages.length > 1 ? "s" : ""})
          </span>
        </div>
        <span className="ws-quota-pill">
          Zoom {Math.round(whiteboard.viewport.zoom * 100)}% · {whiteboard.elements.length} elem
        </span>
      </div>
      <WhiteboardCanvas key={whiteboard.active_page_id} board={whiteboard} />
    </section>
  );
}
