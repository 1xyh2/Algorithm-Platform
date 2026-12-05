import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import type { WhiteboardSnapshotSummary } from "@/lib/live-session-api";
import { requirePageAuth } from "@/lib/server-auth";
import { readSnapshotResource } from "@/lib/server-whiteboard";

export default async function Snapshots({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const path = `/classes/${encodeURIComponent(id)}/whiteboard-snapshots`;
  const session = await requirePageAuth({ currentPath: path });
  const snapshots = await readSnapshotResource<WhiteboardSnapshotSummary[]>(`/api/v1${path}`);
  return (
    <AppShell user={session.user}>
      <h1>Whiteboard snapshots</h1>
      {snapshots.length ? (
        <ul>
          {snapshots.map((s) => (
            <li key={s.id}>
              <Link href={`${path}/${s.id}`}>{s.label || `Snapshot #${s.id}`}</Link> ·{" "}
              {s.page_count} pages
            </li>
          ))}
        </ul>
      ) : (
        <p>No snapshots from the last 30 days.</p>
      )}
    </AppShell>
  );
}
