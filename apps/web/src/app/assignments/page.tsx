import { AppShell } from "@/components/AppShell";
import { StudentAssignmentsView } from "@/components/StudentAssignmentsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function AssignmentsPage() {
  const session = await requirePageAuth({ currentPath: "/assignments" });
  return (
    <AppShell user={session.user}>
      <StudentAssignmentsView />
    </AppShell>
  );
}
