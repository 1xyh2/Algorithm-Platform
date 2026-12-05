import { AppShell } from "@/components/AppShell";
import { TeachingBoardView } from "@/components/live/TeachingBoardView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

export default async function TeachBoardPage({
  searchParams,
}: {
  searchParams: Promise<{ class?: string }>;
}) {
  const requestedClass = Number((await searchParams).class);
  const classId = Number.isSafeInteger(requestedClass) && requestedClass > 0 ? requestedClass : undefined;
  const session = await requirePageAuth({
    currentPath: "/teach/board",
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user} fullBleed>
      <TeachingBoardView key={classId ?? "default"} initialClassId={classId} />
    </AppShell>
  );
}
