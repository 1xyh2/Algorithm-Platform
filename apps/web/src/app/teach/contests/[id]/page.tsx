import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { TeachContestDetailView } from "@/components/TeachContestDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachContestDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const contestId = Number.parseInt(id, 10);
  if (!Number.isInteger(contestId) || contestId <= 0) {
    notFound();
  }
  const session = await requirePageAuth({
    currentPath: `/teach/contests/${contestId}`,
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user}>
      <TeachContestDetailView contestId={contestId} />
    </AppShell>
  );
}
