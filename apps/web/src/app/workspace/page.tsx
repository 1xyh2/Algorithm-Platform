import { AppShell } from "@/components/AppShell";
import { WorkspaceIdeView } from "@/components/WorkspaceIdeView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface WorkspacePageProps {
  searchParams: Promise<{ file?: string; template?: string }>;
}

export default async function WorkspacePage({ searchParams }: WorkspacePageProps) {
  const session = await requirePageAuth({ currentPath: "/workspace" });
  const resolvedParams = await searchParams;
  const parsedFileId =
    resolvedParams.file && /^\d+$/.test(resolvedParams.file)
      ? Number.parseInt(resolvedParams.file, 10)
      : null;
  const rawTemplateId =
    resolvedParams.template && /^\d+$/.test(resolvedParams.template)
      ? Number.parseInt(resolvedParams.template, 10)
      : null;
  const parsedTemplateId = rawTemplateId && rawTemplateId > 0 ? rawTemplateId : null;

  return (
    <AppShell user={session.user} fullBleed>
      <WorkspaceIdeView initialFileId={parsedFileId} initialTemplateId={parsedTemplateId} />
    </AppShell>
  );
}
