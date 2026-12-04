import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ContestStandingsView } from "@/components/ContestStandingsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function ContestStandingsPage({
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
    currentPath: `/contests/${contestId}/standings`,
    minRole: "student",
  });
  return (
    <AppShell user={session.user}>
      <ContestStandingsView contestId={contestId} />
    </AppShell>
  );
}
