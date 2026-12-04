import { AppShell } from "@/components/AppShell";
import { TeachAssignmentDetailView } from "@/components/TeachAssignmentDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface TeachAssignmentDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function TeachAssignmentDetailPage({
  params,
}: TeachAssignmentDetailPageProps) {
  const { id } = await params;
  const session = await requirePageAuth({
    currentPath: `/teach/assignments/${id}`,
    minRole: "teacher",
  });
  return (
    <AppShell user={session.user}>
      <TeachAssignmentDetailView assignmentId={id} />
    </AppShell>
  );
}
