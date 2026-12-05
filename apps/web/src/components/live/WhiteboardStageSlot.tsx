"use client";

import { useEffect, useRef, useState } from "react";
import { WhiteboardCanvas } from "./WhiteboardCanvas";
import type { LiveSessionMeta, LiveWhiteboardState } from "@/lib/live-session-domain";
import type { LiveSessionWsClient } from "@/lib/live-ws-client";

export interface WhiteboardStageSlotProps {
  session: LiveSessionMeta;
  wsClient: LiveSessionWsClient | null;
  whiteboard: LiveWhiteboardState;
  mode: "whiteboard" | "split";
  isOnAir: boolean;
  onSaveSnapshot?: (label?: string, preview?: string) => Promise<void>;
  onToggleBroadcastWhiteboard?: () => void;
}

export function WhiteboardStageSlot(props: WhiteboardStageSlotProps) {
  return <WhiteboardPage key={props.whiteboard.active_page_id} {...props} />;
}

function WhiteboardPage({
  session,
  wsClient,
  whiteboard,
  mode,
  isOnAir,
  onSaveSnapshot,
  onToggleBroadcastWhiteboard,
}: WhiteboardStageSlotProps) {
  const activePage =
    whiteboard.pages.find((p) => p.id === whiteboard.active_page_id) ?? whiteboard.pages[0];

  const prepareToLeave = useRef<(() => Promise<void>) | null>(null);
  const navigating = useRef(false);
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [changing, setChanging] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => () => {
    navigating.current = false;
    clearTimeout(timeout.current);
  }, []);

  async function changePage(send: () => boolean) {
    if (navigating.current) return;
    navigating.current = true;
    setChanging(true);
    setError("");
    try {
      await prepareToLeave.current?.();
      if (!navigating.current) return;
      if (!send()) throw new Error("Could not change pages. Check your connection and try again.");
      timeout.current = setTimeout(() => {
        navigating.current = false;
        setChanging(false);
        setError("Page change was not confirmed. Try again.");
      }, 5000);
    } catch (err) {
      if (!navigating.current) return;
      navigating.current = false;
      setChanging(false);
      setError(err instanceof Error ? err.message : "Could not sync this page.");
    }
  }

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
                  if (page.id !== activePage?.id && wsClient)
                    void changePage(() => wsClient.sendWbPageSelect(page.id));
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
              onClick={() => wsClient && void changePage(() => wsClient.sendWbPageCreate())}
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
              onClick={() => wsClient?.sendWbPageDelete(activePage.id)}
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
      {changing && <div role="status">Syncing page changes…</div>}
      <WhiteboardCanvas
        board={whiteboard}
        client={wsClient}
        save={onSaveSnapshot}
        prepareToLeave={prepareToLeave}
        changingPage={changing}
      />
    </section>
  );
}
