import { AppShell } from "@/components/AppShell";
import { StudentLiveView } from "@/components/live/StudentLiveView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface LiveSessionPageProps {
  params: Promise<{ sessionId: string }>;
}

export default async function LiveSessionPage({ params }: LiveSessionPageProps) {
  const { sessionId } = await params;
  const session = await requirePageAuth({
    currentPath: `/live/${encodeURIComponent(sessionId)}`,
  });
  return (
    <AppShell user={session.user} fullBleed>
      <StudentLiveView sessionId={sessionId} />
    </AppShell>
  );
}
