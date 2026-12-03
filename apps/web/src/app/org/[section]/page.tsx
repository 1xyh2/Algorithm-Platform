import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { OrgView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_ORG_SECTIONS: Record<string, string> = {
  teachers: "Teachers",
  students: "Students",
  classes: "Classes",
};

interface OrgSectionPageProps {
  params: Promise<{ section: string }>;
}

export default async function OrgSectionPage({ params }: OrgSectionPageProps) {
  const { section } = await params;
  const session = await requirePageAuth({
    currentPath: `/org/${section}`,
    minRole: "org_admin",
  });
  const label = ALLOWED_ORG_SECTIONS[section];
  if (!label) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      <OrgView section={label} />
    </AppShell>
  );
}
