"use client";

import { motion } from "motion/react";
import { Loader2, PenTool, Plus, Radio, Square, Trash2 } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { WhiteboardCanvas } from "@/components/live/WhiteboardCanvas";
import { formatWhiteboardPageTitleZh } from "@/components/live/live-labels";
import { AppleButton } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_SNAPPY, APPLE_TAP_SCALE } from "@/components/ui/motion-presets";
import type {
  BoardWorkspaceMode,
  LiveWhiteboardState,
  WhiteboardPageCommand,
} from "@/lib/live-session-domain";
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
  const activeIdx = Math.max(
    0,
    whiteboard.pages.findIndex((p) => p.id === whiteboard.active_page_id),
  );
  const activePage = whiteboard.pages[activeIdx] ?? whiteboard.pages[0];

  const prepareToLeave = useRef<(() => Promise<void>) | null>(null);
  const navigating = useRef(false);
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState("");
  const [delayed, setDelayed] = useState<WhiteboardPageCommand | null>(null);
  const changing = preparing || pendingCommand !== null;

  useLayoutEffect(
    () => () => {
      navigating.current = false;
    },
    [],
  );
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
      if (!sendPageCommand(command)) {
        throw new Error("无法切换页面，请检查网络连接后重试。");
      }
    } catch (err) {
      if (navigating.current) {
        setError(err instanceof Error ? err.message : "当前页面同步失败。");
      }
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
      className="flex min-h-[380px] min-w-0 flex-1 flex-col bg-[var(--apple-canvas)] lg:min-h-0"
      data-testid="whiteboard-stage-slot"
      data-wb-mode={mode}
      data-session-public-id={sessionPublicId}
    >
      <div className="apple-glass-thick flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--apple-glass-border)] px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-[var(--apple-ink)]">
            <PenTool className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
            <span>互动白板</span>
          </div>
          <div
            role="tablist"
            aria-label="白板页面"
            className="inline-flex flex-wrap items-center gap-1 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
          >
            {whiteboard.pages.map((page, idx) => {
              const selected = page.id === whiteboard.active_page_id;
              return (
                <button
                  key={page.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-testid={`wb-page-tab-${idx + 1}`}
                  disabled={changing}
                  onClick={() => {
                    if (page.id !== activePage?.id) {
                      void changePage({ kind: "select", pageId: page.id });
                    }
                  }}
                  className={`cursor-pointer rounded-full px-2.5 py-1 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                    selected
                      ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                      : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  第 {idx + 1} 页
                </button>
              );
            })}
            <motion.button
              type="button"
              whileTap={changing || whiteboard.pages.length >= 10 ? undefined : APPLE_TAP_SCALE}
              transition={APPLE_SPRING_SNAPPY}
              title="新增白板页（最多 10 页）"
              aria-label="新增白板页"
              data-testid="wb-page-add-btn"
              disabled={changing || whiteboard.pages.length >= 10}
              onClick={() => void changePage({ kind: "create" })}
              className="inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-full text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface)] hover:text-[var(--apple-ink)] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Plus className="h-3.5 w-3.5" strokeWidth={2} />
            </motion.button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {whiteboard.pages.length > 1 && activePage ? (
            <AppleButton
              type="button"
              variant="secondary"
              size="sm"
              disabled={changing}
              data-testid="wb-page-delete-btn"
              onClick={() => void changePage({ kind: "delete", pageId: activePage.id })}
            >
              <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>删除{formatWhiteboardPageTitleZh(activePage.title, activeIdx + 1)}</span>
            </AppleButton>
          ) : null}
          {onToggleBroadcastWhiteboard ? (
            <AppleButton
              type="button"
              variant={isOnAir ? "danger" : "primary"}
              size="sm"
              data-testid="wb-broadcast-toggle-btn"
              onClick={onToggleBroadcastWhiteboard}
              className={
                isOnAir
                  ? "!bg-[#e11d48] !text-white hover:!bg-[#be123c] shadow-[0_2px_10px_rgba(225,29,72,0.28)]"
                  : ""
              }
            >
              {isOnAir ? (
                <Square className="h-3.5 w-3.5" strokeWidth={2} />
              ) : (
                <Radio className="h-3.5 w-3.5" strokeWidth={1.8} />
              )}
              <span>{isOnAir ? "停止广播白板" : "广播互动白板"}</span>
            </AppleButton>
          ) : null}
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          className="border-b border-[var(--apple-red)]/20 bg-[var(--apple-red-soft)] px-4 py-2 text-[13px] font-medium text-[var(--apple-red)]"
        >
          {error}
        </div>
      ) : null}

      {pendingCommand && delayed === pendingCommand ? (
        <div
          role="alert"
          className="border-b border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)] px-4 py-2 text-[13px] font-medium text-[var(--apple-orange)]"
        >
          等待服务器响应超时，请刷新看板查看当前页面。
        </div>
      ) : null}

      {changing ? (
        <div
          role="status"
          className="flex items-center gap-2 border-b border-[var(--apple-blue)]/20 bg-[var(--apple-blue-soft)] px-4 py-1.5 text-[12.5px] font-medium text-[var(--apple-blue)]"
        >
          <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={2} />
          <span>正在同步页面变更…</span>
        </div>
      ) : null}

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
