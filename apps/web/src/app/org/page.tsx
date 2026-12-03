import { AppShell } from "@/components/AppShell";
import { OrgView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function OrgPage() {
  const session = await requirePageAuth({ currentPath: "/org", minRole: "org_admin" });
  return (
    <AppShell user={session.user}>
      <OrgView section="Overview" />
    </AppShell>
  );
}
