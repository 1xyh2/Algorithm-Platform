import { AppShell } from "@/components/AppShell";
import { DiscussionsView } from "@/components/DiscussionsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function DiscussionsPage() {
  const session = await requirePageAuth({ currentPath: "/discussions" });

  return (
    <AppShell user={session.user}>
      <DiscussionsView />
    </AppShell>
  );
}
