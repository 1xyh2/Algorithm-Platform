import { AppShell } from "@/components/AppShell";
import { ProblemBankView } from "@/components/ProblemBankView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function ProblemsPage() {
  const session = await requirePageAuth({ currentPath: "/problems" });
  return (
    <AppShell user={session.user}>
      <ProblemBankView />
    </AppShell>
  );
}
