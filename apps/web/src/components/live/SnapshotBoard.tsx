"use client";

import { Layers } from "lucide-react";
import { useState } from "react";

import { LiveBadge } from "@/components/live/LiveBadge";
import { WhiteboardCanvas } from "@/components/live/WhiteboardCanvas";
import { formatWhiteboardPageTitleZh } from "@/components/live/live-labels";
import { parseWhiteboardState } from "@/lib/live-session-domain";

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
    <section
      data-testid="snapshot-board"
      className="flex h-[calc(100dvh-240px)] min-h-[420px] flex-col overflow-hidden rounded-[18px] sm:h-[calc(100dvh-195px)] border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] shadow-[var(--apple-shadow-card)]"
    >
      <div className="apple-glass-thick flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-glass-border)] px-4 py-2.5">
        <nav aria-label="快照页面" className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto py-1 whitespace-nowrap">
          <span className="mr-1 inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--apple-ink-secondary)]">
            <Layers className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>画板页</span>
          </span>
          {board.pages.map((p, idx) => {
            const active = page === p.id;
            return (
              <button
                key={p.id}
                type="button"
                aria-pressed={active}
                onClick={() => setPage(p.id)}
                className={`shrink-0 cursor-pointer rounded-xl px-3 py-1.5 text-[13px] font-medium transition-colors ${
                  active
                    ? "bg-[var(--apple-blue-solid)] text-white shadow-[0_2px_8px_rgba(0,113,227,0.28)]"
                    : "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)] hover:bg-[var(--apple-surface-tertiary)] hover:text-[var(--apple-ink)]"
                }`}
              >
                {formatWhiteboardPageTitleZh(p.title, idx + 1)}
              </button>
            );
          })}
        </nav>
        <LiveBadge tone="neutral">{board.elements.length} 个元素</LiveBadge>
      </div>
      <WhiteboardCanvas key={page} board={board} review />
    </section>
  );
}
