import { AppShell } from "@/components/AppShell";
import { ProblemDetailView } from "@/components/ProblemDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface ProblemDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function ProblemDetailPage({ params }: ProblemDetailPageProps) {
  const { id } = await params;
  const session = await requirePageAuth({ currentPath: `/problems/${id}` });
  return (
    <AppShell user={session.user} fullBleed>
      <ProblemDetailView problemId={id} />
    </AppShell>
  );
}
