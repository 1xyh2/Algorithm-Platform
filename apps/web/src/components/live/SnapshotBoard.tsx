"use client";

import { useState } from "react";
import { parseWhiteboardState } from "@/lib/live-session-domain";
import { WhiteboardCanvas } from "./WhiteboardCanvas";
import "./live.css";

export function SnapshotBoard({ scene }: { scene: Record<string, unknown> }) {
  const [page, setPage] = useState(String(scene.active_page_id));
  const pages = scene.pages_data as Record<
    string,
    { elements: Record<string, unknown>; files: Record<string, unknown> }
  >;
  const content = pages[page];
  const board = parseWhiteboardState({
    ...scene,
    active_page_id: page,
    files: content?.files,
    elements: Object.values(content?.elements ?? {}),
  });
  return (
    <section style={{ display: "flex", flexDirection: "column", height: "75vh" }}>
      <nav aria-label="Snapshot pages">
        {board.pages.map((p) => (
          <button key={p.id} aria-pressed={page === p.id} onClick={() => setPage(p.id)}>
            {p.title}
          </button>
        ))}
      </nav>
      <WhiteboardCanvas key={page} board={board} review />
    </section>
  );
}
