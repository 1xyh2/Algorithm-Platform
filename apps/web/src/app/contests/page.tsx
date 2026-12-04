import { AppShell } from "@/components/AppShell";
import { StudentContestsView } from "@/components/StudentContestsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function ContestsPage() {
  const session = await requirePageAuth({
    currentPath: "/contests",
    minRole: "student",
  });
  return (
    <AppShell user={session.user}>
      <StudentContestsView />
    </AppShell>
  );
}
