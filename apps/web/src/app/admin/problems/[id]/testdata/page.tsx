import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ProblemTestdataView } from "@/components/ProblemTestdataView";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface AdminProblemTestdataPageProps {
  params: Promise<{ id: string }>;
}

export default async function AdminProblemTestdataPage({
  params,
}: AdminProblemTestdataPageProps) {
  const { id } = await params;
  const session = await requirePageAuth({
    currentPath: `/admin/problems/${id}/testdata`,
    minRole: "super_admin",
  });
  if (!isFeatureEnabled("aiTestcaseGenerator")) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      <ProblemTestdataView mode="admin" problemIdOrCode={id} />
    </AppShell>
  );
}
