import { AppShell } from "@/components/AppShell";
import { StudentAssignmentDetailView } from "@/components/StudentAssignmentDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface AssignmentDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function AssignmentDetailPage({ params }: AssignmentDetailPageProps) {
  const { id } = await params;
  const session = await requirePageAuth({ currentPath: `/assignments/${id}` });
  return (
    <AppShell user={session.user}>
      <StudentAssignmentDetailView assignmentId={id} />
    </AppShell>
  );
}
