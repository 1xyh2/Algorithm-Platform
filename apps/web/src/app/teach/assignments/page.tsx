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
      <Suspense
        fallback={
          <section className="rounded-[22px] border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] p-5 text-[14px] text-[var(--apple-ink-secondary)] shadow-[var(--apple-shadow-card)]">
            正在加载作业与比赛...
          </section>
        }
      >
        <TeachAssignmentsView />
      </Suspense>
    </AppShell>
  );
}
