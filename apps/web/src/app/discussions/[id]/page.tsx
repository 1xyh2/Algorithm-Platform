import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { DiscussionDetailView } from "@/components/DiscussionDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface DiscussionDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function DiscussionDetailPage({ params }: DiscussionDetailPageProps) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) {
    notFound();
  }
  const threadId = Number.parseInt(id, 10);
  if (!Number.isFinite(threadId) || threadId <= 0) {
    notFound();
  }

  const session = await requirePageAuth({ currentPath: `/discussions/${threadId}` });

  return (
    <AppShell user={session.user}>
      <DiscussionDetailView threadId={threadId} />
    </AppShell>
  );
}
