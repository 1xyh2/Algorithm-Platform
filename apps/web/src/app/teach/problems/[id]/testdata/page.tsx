import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ProblemTestdataView } from "@/components/ProblemTestdataView";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface TeachProblemTestdataPageProps {
  params: Promise<{ id: string }>;
}

export default async function TeachProblemTestdataPage({
  params,
}: TeachProblemTestdataPageProps) {
  const { id } = await params;
  const session = await requirePageAuth({
    currentPath: `/teach/problems/${id}/testdata`,
    minRole: "teacher",
  });
  if (!isFeatureEnabled("aiTestcaseGenerator")) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      <ProblemTestdataView mode="teach" problemIdOrCode={id} />
    </AppShell>
  );
}
