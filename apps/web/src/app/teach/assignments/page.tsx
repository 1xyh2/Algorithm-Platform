import { Suspense } from "react";

import { AppShell } from "@/components/AppShell";
import { TeachAssignmentsView } from "@/components/TeachAssignmentsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachAssignmentsPage() {
  const session = await requirePageAuth({
    currentPath: "/teach/assignments",
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user}>
      <Suspense fallback={<div className="card">Loading...</div>}>
        <TeachAssignmentsView />
      </Suspense>
    </AppShell>
  );
}
