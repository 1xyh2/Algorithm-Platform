import { AppShell } from "@/components/AppShell";
import { OrgHomeView } from "@/components/OrgHomeView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function OrgPage() {
  const session = await requirePageAuth({ currentPath: "/org", minRole: "org_admin" });
  return (
    <AppShell user={session.user}>
      <OrgHomeView />
    </AppShell>
  );
}
