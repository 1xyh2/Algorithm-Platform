import { AppShell } from "@/components/AppShell";
import { AdminHomeView } from "@/components/AdminHomeView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function AdminPage() {
  const session = await requirePageAuth({ currentPath: "/admin", minRole: "super_admin" });
  return (
    <AppShell user={session.user}>
      <AdminHomeView />
    </AppShell>
  );
}
