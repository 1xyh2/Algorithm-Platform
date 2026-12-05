import { AppShell } from "@/components/AppShell";
import { CodeTemplatesView } from "@/components/CodeTemplatesView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TemplatesPage() {
  const session = await requirePageAuth({ currentPath: "/templates" });

  return (
    <AppShell user={session.user}>
      <CodeTemplatesView />
    </AppShell>
  );
}
