import { notFound } from "next/navigation";

import { AdminOrgsView } from "@/components/AdminOrgsView";
import { AppShell } from "@/components/AppShell";
import { ProblemManagerView } from "@/components/ProblemManagerView";
import { AdminView } from "@/components/RolePortalViews";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_ADMIN_SECTIONS: Record<string, string> = {
  orgs: "Organizations",
  problems: "Public Problems",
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
  if (!label) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      {section === "orgs" ? (
        <AdminOrgsView />
      ) : section === "problems" ? (
        <ProblemManagerView mode="admin" />
      ) : (
        <AdminView section={label} />
      )}
    </AppShell>
  );
}
