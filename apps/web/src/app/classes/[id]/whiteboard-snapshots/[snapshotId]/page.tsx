import { ArrowLeft, Calendar, Layers } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { LiveBadge } from "@/components/live/LiveBadge";
import { SnapshotBoard } from "@/components/live/SnapshotBoard";
import { formatSnapshotTypeZh } from "@/components/live/live-labels";
import type { WhiteboardSnapshotDetail } from "@/lib/live-session-api";
import { requirePageAuth } from "@/lib/server-auth";
import { readSnapshotResource } from "@/lib/server-whiteboard";

export const dynamic = "force-dynamic";

export default async function Snapshot({
  params,
}: {
  params: Promise<{ id: string; snapshotId: string }>;
}) {
  const { id, snapshotId } = await params;
  const listPath = `/classes/${encodeURIComponent(id)}/whiteboard-snapshots`;
  const session = await requirePageAuth({
    currentPath: `${listPath}/${encodeURIComponent(snapshotId)}`,
  });
  const snapshot = await readSnapshotResource<WhiteboardSnapshotDetail>(
    `/api/v1/whiteboard-snapshots/${encodeURIComponent(snapshotId)}`,
  );
  if (String(snapshot.class_id) !== id) notFound();

  const typeMeta = formatSnapshotTypeZh(snapshot.snapshot_type);
  const title = snapshot.label || `白板快照 #${snapshot.id}`;

  return (
    <AppShell user={session.user}>
      <div className="space-y-4" data-testid="whiteboard-snapshot-detail">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-2">
            <Link
              href={listPath}
              className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[#0055b3] hover:underline dark:text-[#60a5fa]"
            >
              <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>返回白板快照列表</span>
            </Link>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]">
                {title}
              </h1>
              <LiveBadge tone={typeMeta.tone}>{typeMeta.label}</LiveBadge>
              <LiveBadge tone="neutral">
                <Layers className="h-3 w-3" strokeWidth={1.8} />
                <span>{snapshot.page_count} 页</span>
              </LiveBadge>
            </div>
          </div>

          <LiveBadge tone="neutral">
            <Calendar className="h-3 w-3" strokeWidth={1.8} />
            <span>{new Date(snapshot.created_at).toLocaleString("zh-CN")}</span>
          </LiveBadge>
        </div>

        <SnapshotBoard scene={snapshot.scene} />
      </div>
    </AppShell>
  );
}
