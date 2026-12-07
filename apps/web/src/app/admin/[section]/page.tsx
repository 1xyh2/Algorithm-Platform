import { notFound } from "next/navigation";

import { AdminAuditLogsView } from "@/components/AdminAuditLogsView";
import { AdminGovernanceView } from "@/components/AdminGovernanceView";
import { AdminOrgsView } from "@/components/AdminOrgsView";
import { AdminSystemHealthView } from "@/components/AdminSystemHealthView";
import { AppShell } from "@/components/AppShell";
import { ImportTokensView } from "@/components/ImportTokensView";
import { ProblemManagerView } from "@/components/ProblemManagerView";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_ADMIN_SECTIONS = new Set([
  "orgs",
  "problems",
  "import-tokens",
  "governance",
  "audit",
  "system",
]);

interface AdminSectionPageProps {
  params: Promise<{ section: string }>;
}

export default async function AdminSectionPage({ params }: AdminSectionPageProps) {
  const { section } = await params;
  const session = await requirePageAuth({
    currentPath: `/admin/${section}`,
    minRole: "super_admin",
  });
  if (
    !ALLOWED_ADMIN_SECTIONS.has(section) ||
    (section === "import-tokens" && !isFeatureEnabled("importApiTokens")) ||
    (section === "governance" && !isFeatureEnabled("problemGovernance")) ||
    (section === "audit" && !isFeatureEnabled("orgLifecycleExports")) ||
    (section === "system" && !isFeatureEnabled("systemAlertingOps"))
  ) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      {section === "orgs" ? (
        <AdminOrgsView />
      ) : section === "problems" ? (
        <ProblemManagerView mode="admin" />
      ) : section === "import-tokens" ? (
        <ImportTokensView mode="admin" />
      ) : section === "governance" ? (
        <AdminGovernanceView />
      ) : section === "audit" ? (
        <AdminAuditLogsView />
      ) : (
        <AdminSystemHealthView />
      )}
    </AppShell>
  );
}
