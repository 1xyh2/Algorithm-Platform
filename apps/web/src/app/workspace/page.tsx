import { AppShell } from "@/components/AppShell";
import { ModuleShellView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function WorkspacePage() {
  const session = await requirePageAuth({ currentPath: "/workspace" });
  return (
    <AppShell user={session.user}>
      <ModuleShellView
        title="Coding Workspace"
        subtitle="Unified file tree and editor environment."
      />
    </AppShell>
  );
}
