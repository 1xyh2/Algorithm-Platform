import { AppShell } from "@/components/AppShell";
import { ProblemImportView } from "@/components/ProblemImportView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachProblemsImportPage() {
  const session = await requirePageAuth({
    currentPath: "/teach/problems/import",
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user}>
      <ProblemImportView mode="teach" />
    </AppShell>
  );
}
