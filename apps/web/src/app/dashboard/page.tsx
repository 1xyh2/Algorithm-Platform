import { AppShell } from "@/components/AppShell";
import { DashboardView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function DashboardPage() {
  const session = await requirePageAuth({ currentPath: "/dashboard" });
  return (
    <AppShell user={session.user}>
      <DashboardView />
    </AppShell>
  );
}
