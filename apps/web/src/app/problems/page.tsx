import { AppShell } from "@/components/AppShell";
import { ModuleShellView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function ProblemsPage() {
  const session = await requirePageAuth({ currentPath: "/problems" });
  return (
    <AppShell user={session.user}>
      <ModuleShellView
        title="Problems"
        subtitle="Published problem bank filtered by organization visibility."
      />
    </AppShell>
  );
}
