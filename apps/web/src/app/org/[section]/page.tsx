import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ImportTokensView } from "@/components/ImportTokensView";
import { OrgClassesView } from "@/components/OrgClassesView";
import { OrgSettingsView } from "@/components/OrgSettingsView";
import { OrgUsersView } from "@/components/OrgUsersView";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_ORG_SECTIONS = new Set([
  "teachers",
  "students",
  "classes",
  "import-tokens",
  "settings",
]);

interface OrgSectionPageProps {
  params: Promise<{ section: string }>;
}

export default async function OrgSectionPage({ params }: OrgSectionPageProps) {
  const { section } = await params;
  const session = await requirePageAuth({
    currentPath: `/org/${section}`,
    minRole: "org_admin",
  });
  if (
    !ALLOWED_ORG_SECTIONS.has(section) ||
    (section === "import-tokens" && !isFeatureEnabled("importApiTokens")) ||
    (section === "settings" && !isFeatureEnabled("orgLifecycleExports"))
  ) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      {section === "teachers" ? (
        <OrgUsersView role="teacher" />
      ) : section === "students" ? (
        <OrgUsersView role="student" />
      ) : section === "import-tokens" ? (
        <ImportTokensView mode="org" />
      ) : section === "settings" ? (
        <OrgSettingsView />
      ) : (
        <OrgClassesView />
      )}
    </AppShell>
  );
}
