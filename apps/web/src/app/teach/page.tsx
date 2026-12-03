import { AppShell } from "@/components/AppShell";
import { TeachHomeView } from "@/components/TeachHomeView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachPage() {
  const session = await requirePageAuth({ currentPath: "/teach", minRole: "teacher" });
  return (
    <AppShell user={session.user}>
      <TeachHomeView />
    </AppShell>
  );
}
