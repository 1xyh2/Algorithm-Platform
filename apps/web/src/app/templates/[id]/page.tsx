import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { CodeTemplateDetailView } from "@/components/CodeTemplateDetailView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface TemplateDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function TemplateDetailPage({ params }: TemplateDetailPageProps) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) {
    notFound();
  }
  const templateId = Number.parseInt(id, 10);
  if (!Number.isFinite(templateId) || templateId <= 0) {
    notFound();
  }

  const session = await requirePageAuth({ currentPath: `/templates/${templateId}` });

  return (
    <AppShell user={session.user}>
      <CodeTemplateDetailView templateId={templateId} />
    </AppShell>
  );
}
