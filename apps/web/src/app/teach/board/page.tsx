import { AppShell } from "@/components/AppShell";
import { TeachingBoardView } from "@/components/live/TeachingBoardView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachBoardPage() {
  const session = await requirePageAuth({
    currentPath: "/teach/board",
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user} fullBleed>
      <TeachingBoardView />
    </AppShell>
  );
}
