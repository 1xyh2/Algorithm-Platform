import { ArrowLeft, ArrowUpRight, Calendar, Layers } from "lucide-react";
import Link from "next/link";

import { AppShell } from "@/components/AppShell";
import { LiveBadge } from "@/components/live/LiveBadge";
import { formatSnapshotTypeZh } from "@/components/live/live-labels";
import { AppleCard } from "@/components/ui/ApplePrimitives";
import type { WhiteboardSnapshotSummary } from "@/lib/live-session-api";
import { requirePageAuth } from "@/lib/server-auth";
import { readSnapshotResource } from "@/lib/server-whiteboard";

export const dynamic = "force-dynamic";

export default async function Snapshots({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const path = `/classes/${encodeURIComponent(id)}/whiteboard-snapshots`;
  const session = await requirePageAuth({ currentPath: path });
  const snapshots = await readSnapshotResource<WhiteboardSnapshotSummary[]>(`/api/v1${path}`);
  const isTeacher = session.user.role !== "student";
  const backHref = isTeacher ? `/teach/board?class=${encodeURIComponent(id)}` : "/dashboard";
  const backLabel = isTeacher ? "返回教学看板" : "返回学习首页";

  return (
    <AppShell user={session.user}>
      <div className="space-y-6" data-testid="whiteboard-snapshots-gallery">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-2">
            <Link
              href={backHref}
              className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[#0055b3] hover:underline dark:text-[#60a5fa]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>{backLabel}</span>
            </Link>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
                白板快照
              </h1>
              <LiveBadge tone="blue">共 {snapshots.length} 份</LiveBadge>
              <LiveBadge tone="neutral">保留 30 天</LiveBadge>
            </div>
          </div>
        </div>

        {snapshots.length > 0 ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {snapshots.map((snapshot) => {
              const typeMeta = formatSnapshotTypeZh(snapshot.snapshot_type);
              const title = snapshot.label || `白板快照 #${snapshot.id}`;
              return (
                <AppleCard
                  key={snapshot.id}
                  data-testid={`whiteboard-snapshot-card-${snapshot.id}`}
                  className="transition-shadow hover:shadow-[var(--apple-shadow-float)]"
                >
                  <Link
                    href={`${path}/${snapshot.id}`}
                    className="group flex h-full flex-col gap-3.5 rounded-xl"
                  >
                    {snapshot.preview_asset_url ? (
                      <div className="flex aspect-video w-full items-center justify-center overflow-hidden rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]">
                        <img
                          src={snapshot.preview_asset_url}
                          alt=""
                          loading="lazy"
                          className="h-full w-full object-contain"
                        />
                      </div>
                    ) : null}
                    <div className="flex items-start justify-between gap-2">
                      <span className="flex min-w-0 items-center gap-2 text-[16px] font-semibold [overflow-wrap:anywhere] group-hover:text-[var(--apple-blue)]">
                        {title}
                        <ArrowUpRight aria-hidden className="h-4 w-4 shrink-0 text-[var(--apple-blue)]" />
                      </span>
                      <LiveBadge tone={typeMeta.tone}>{typeMeta.label}</LiveBadge>
                    </div>
                    <div className="apple-tabular mt-auto flex flex-wrap gap-x-4 gap-y-2 text-[13px] text-[var(--apple-ink-secondary)]">
                      <span className="inline-flex items-center gap-1.5">
                        <Layers className="h-4 w-4" strokeWidth={1.8} />
                        {snapshot.page_count} 页
                      </span>
                      <span className="inline-flex items-center gap-1.5">
                        <Calendar className="h-4 w-4" strokeWidth={1.8} />
                        {new Date(snapshot.created_at).toLocaleString("zh-CN")}
                      </span>
                    </div>
                  </Link>
                </AppleCard>
              );
            })}
          </div>
        ) : (
          <AppleCard
            variant="glass"
            data-ui-state="empty"
            className="mx-auto flex max-w-[460px] flex-col items-center gap-4 !rounded-[24px] !p-8 text-center"
          >
            <span className="inline-flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]">
              <Layers className="h-6 w-6" strokeWidth={1.8} />
            </span>
            <div className="text-[15px] font-semibold text-[var(--apple-ink)]">
              近 30 天内暂无白板快照
            </div>
            <Link
              href={backHref}
              className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
            >
              <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
              <span>{backLabel}</span>
            </Link>
          </AppleCard>
        )}
      </div>
    </AppShell>
  );
}
