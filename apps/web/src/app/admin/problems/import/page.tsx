import { AppShell } from "@/components/AppShell";
import { ProblemImportView } from "@/components/ProblemImportView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function AdminProblemsImportPage() {
  const session = await requirePageAuth({
    currentPath: "/admin/problems/import",
    minRole: "super_admin",
  });
  return (
    <AppShell user={session.user}>
      <ProblemImportView mode="admin" />
    </AppShell>
  );
}
