"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { WhiteboardCanvas } from "./WhiteboardCanvas";
import type { BoardWorkspaceMode, LiveWhiteboardState, WhiteboardPageCommand } from "@/lib/live-session-domain";
import type { LiveSessionWsClient } from "@/lib/live-ws-client";

export interface WhiteboardStageSlotProps {
  sessionPublicId: string;
  wsClient: LiveSessionWsClient | null;
  whiteboard: LiveWhiteboardState;
  mode: BoardWorkspaceMode;
  pendingCommand: WhiteboardPageCommand | null;
  sendPageCommand: (command: WhiteboardPageCommand) => boolean;
  isOnAir: boolean;
  onSaveSnapshot?: (label?: string, preview?: string) => Promise<void>;
  onToggleBroadcastWhiteboard?: () => void;
}

export function WhiteboardStageSlot(props: WhiteboardStageSlotProps) {
  return <WhiteboardPage key={props.whiteboard.active_page_id} {...props} />;
}

function WhiteboardPage({
  sessionPublicId,
  wsClient,
  whiteboard,
  mode,
  pendingCommand,
  sendPageCommand,
  isOnAir,
  onSaveSnapshot,
  onToggleBroadcastWhiteboard,
}: WhiteboardStageSlotProps) {
  const activePage =
    whiteboard.pages.find((p) => p.id === whiteboard.active_page_id) ?? whiteboard.pages[0];

  const prepareToLeave = useRef<(() => Promise<void>) | null>(null);
  const navigating = useRef(false);
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState("");
  const [delayed, setDelayed] = useState<WhiteboardPageCommand | null>(null);
  const changing = preparing || pendingCommand !== null;

  useLayoutEffect(() => () => {
    navigating.current = false;
  }, []);
  useEffect(() => {
    if (!pendingCommand) return;
    const timeout = setTimeout(() => setDelayed(pendingCommand), 5000);
    return () => clearTimeout(timeout);
  }, [pendingCommand]);

  async function changePage(command: WhiteboardPageCommand) {
    if (navigating.current || pendingCommand) return;
    navigating.current = true;
    setPreparing(true);
    setError("");
    try {
      await prepareToLeave.current?.();
      if (!navigating.current) return;
      if (!sendPageCommand(command))
        throw new Error("Could not change pages. Check your connection and try again.");
    } catch (err) {
      if (navigating.current)
        setError(err instanceof Error ? err.message : "Could not sync this page.");
    } finally {
      navigating.current = false;
      setPreparing(false);
    }
  }

  // Keep the source editor alive while it drains uploads, including after a failed attempt.
  if (mode === "grid" && !preparing && !error) return null;

  return (
    <section
      style={mode === "grid" ? { display: "none" } : undefined}
      inert={mode === "grid"}
      className="tb-wb-slot"
      data-testid="whiteboard-stage-slot"
      data-wb-mode={mode}
      data-session-public-id={sessionPublicId}
    >
      <div className="tb-wb-toolbar">
        <div className="tb-topbar-group">
          <strong style={{ fontSize: 13 }}>Live Whiteboard</strong>
          <div className="tb-segmented" role="tablist" aria-label="Whiteboard pages">
            {whiteboard.pages.map((page, idx) => (
              <button
                key={page.id}
                type="button"
                role="tab"
                aria-selected={page.id === whiteboard.active_page_id}
                className={page.id === whiteboard.active_page_id ? "active" : ""}
                data-testid={`wb-page-tab-${idx + 1}`}
                disabled={changing}
                onClick={() => {
                  if (page.id !== activePage?.id)
                    void changePage({ kind: "select", pageId: page.id });
                }}
              >
                P{idx + 1}
              </button>
            ))}
            <button
              type="button"
              title="Add whiteboard page (max 10)"
              data-testid="wb-page-add-btn"
              disabled={changing || whiteboard.pages.length >= 10}
              onClick={() => void changePage({ kind: "create" })}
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
              disabled={changing}
              data-testid="wb-page-delete-btn"
              onClick={() => void changePage({ kind: "delete", pageId: activePage.id })}
            >
              Delete {activePage.title}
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

      {error && <div role="alert">{error}</div>}
      {pendingCommand && delayed === pendingCommand && (
        <div role="alert">Still waiting for the server. Reload the board to see the current page.</div>
      )}
      {changing && <div role="status">Syncing page changes…</div>}
      <WhiteboardCanvas
        board={whiteboard}
        client={pendingCommand ? null : wsClient}
        save={onSaveSnapshot}
        prepareToLeave={prepareToLeave}
        changingPage={changing}
      />
    </section>
  );
}
