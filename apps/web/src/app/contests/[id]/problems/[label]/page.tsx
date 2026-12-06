import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ContestProblemView } from "@/components/ContestProblemView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function ContestProblemPage({
  params,
}: {
  params: Promise<{ id: string; label: string }>;
}) {
  const { id, label } = await params;
  const contestId = Number.parseInt(id, 10);
  if (!Number.isInteger(contestId) || contestId <= 0 || !label.trim()) {
    notFound();
  }
  const session = await requirePageAuth({
    currentPath: `/contests/${contestId}/problems/${encodeURIComponent(label)}`,
    minRole: "student",
  });
  return (
    <AppShell user={session.user} fullBleed>
      <ContestProblemView contestId={contestId} label={label} />
    </AppShell>
  );
}
