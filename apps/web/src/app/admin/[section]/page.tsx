import { notFound } from "next/navigation";

import { AdminAuditLogsView } from "@/components/AdminAuditLogsView";
import { AdminGovernanceView } from "@/components/AdminGovernanceView";
import { AdminOrgsView } from "@/components/AdminOrgsView";
import { AdminSystemHealthView } from "@/components/AdminSystemHealthView";
import { AppShell } from "@/components/AppShell";
import { ImportTokensView } from "@/components/ImportTokensView";
import { ProblemManagerView } from "@/components/ProblemManagerView";
import { AdminView } from "@/components/RolePortalViews";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_ADMIN_SECTIONS: Record<string, string> = {
  orgs: "Organizations",
  problems: "Public Problems",
  "import-tokens": "Import API Tokens",
  governance: "Promotion Governance",
  audit: "Audit Logs",
  system: "System Health",
};

interface AdminSectionPageProps {
  params: Promise<{ section: string }>;
}

export default async function AdminSectionPage({ params }: AdminSectionPageProps) {
  const { section } = await params;
  const session = await requirePageAuth({
    currentPath: `/admin/${section}`,
    minRole: "super_admin",
  });
  const label = ALLOWED_ADMIN_SECTIONS[section];
  if (
    !label ||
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
      ) : section === "system" ? (
        <AdminSystemHealthView />
      ) : (
        <AdminView section={label} />
      )}
    </AppShell>
  );
}
