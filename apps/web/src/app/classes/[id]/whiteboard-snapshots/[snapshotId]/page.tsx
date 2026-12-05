import { notFound } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { SnapshotBoard } from "@/components/live/SnapshotBoard";
import type { WhiteboardSnapshotDetail } from "@/lib/live-session-api";
import { requirePageAuth } from "@/lib/server-auth";
import { readSnapshotResource } from "@/lib/server-whiteboard";

export default async function Snapshot({
  params,
}: {
  params: Promise<{ id: string; snapshotId: string }>;
}) {
  const { id, snapshotId } = await params;
  const session = await requirePageAuth({
    currentPath: `/classes/${id}/whiteboard-snapshots/${snapshotId}`,
  });
  const snapshot = await readSnapshotResource<WhiteboardSnapshotDetail>(
    `/api/v1/whiteboard-snapshots/${encodeURIComponent(snapshotId)}`,
  );
  if (String(snapshot.class_id) !== id) notFound();
  return (
    <AppShell user={session.user}>
      <h1>{snapshot.label || `Whiteboard snapshot #${snapshot.id}`}</h1>
      <SnapshotBoard scene={snapshot.scene} />
    </AppShell>
  );
}
