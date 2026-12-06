"use client";

import { PenTool } from "lucide-react";

import { WhiteboardCanvas } from "@/components/live/WhiteboardCanvas";
import { formatWhiteboardPageTitleZh } from "@/components/live/live-labels";
import { AppleBadge } from "@/components/ui/ApplePrimitives";
import type { LiveSessionMeta, LiveWhiteboardState } from "@/lib/live-session-domain";

export interface WhiteboardViewerSlotProps {
  session: LiveSessionMeta | null;
  whiteboard: LiveWhiteboardState;
  mode: "full" | "split";
}

export function WhiteboardViewerSlot({
  session,
  whiteboard,
  mode,
}: WhiteboardViewerSlotProps) {
  const activeIdx = Math.max(
    0,
    whiteboard.pages.findIndex((p) => p.id === whiteboard.active_page_id),
  );
  const activePage = whiteboard.pages[activeIdx] ?? whiteboard.pages[0];

  return (
    <section
      className="flex min-h-[360px] min-w-0 flex-1 flex-col bg-[var(--apple-surface)] lg:min-h-0 lg:overflow-hidden"
      data-testid="whiteboard-viewer-slot"
      data-layout={mode}
      data-session-public-id={session?.public_id ?? ""}
    >
      <div className="apple-glass-thick flex flex-wrap items-center justify-between gap-2 border-b border-[var(--apple-glass-border)] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <PenTool className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          <strong className="text-[13.5px] font-semibold text-[var(--apple-ink)]">互动白板</strong>
          <AppleBadge tone="neutral">只读</AppleBadge>
          <AppleBadge tone="blue">
            {formatWhiteboardPageTitleZh(activePage?.title, activeIdx + 1)} · 共{" "}
            {whiteboard.pages.length} 页
          </AppleBadge>
        </div>
        <AppleBadge tone="neutral">
          缩放 {Math.round(whiteboard.viewport.zoom * 100)}% · {whiteboard.elements.length} 个元素
        </AppleBadge>
      </div>
      <WhiteboardCanvas key={whiteboard.active_page_id} board={whiteboard} />
    </section>
  );
}
