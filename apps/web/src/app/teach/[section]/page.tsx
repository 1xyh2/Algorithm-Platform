import { notFound } from "next/navigation";

import { AppShell } from "@/components/AppShell";
import { ProblemManagerView } from "@/components/ProblemManagerView";
import { TeachAttendanceView } from "@/components/TeachAttendanceView";
import { TeachClassesView } from "@/components/TeachClassesView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

const ALLOWED_TEACH_SECTIONS: Record<string, string> = {
  classes: "Classes",
  problems: "Problems",
  attendance: "Attendance",
};

interface TeachSectionPageProps {
  params: Promise<{ section: string }>;
}

export default async function TeachSectionPage({ params }: TeachSectionPageProps) {
  const { section } = await params;
  const session = await requirePageAuth({
    currentPath: `/teach/${section}`,
    minRole: "teacher",
  });
  const label = ALLOWED_TEACH_SECTIONS[section];
  if (!label) {
    notFound();
  }
  return (
    <AppShell user={session.user}>
      {section === "classes" ? (
        <TeachClassesView />
      ) : section === "problems" ? (
        <ProblemManagerView mode="teach" />
      ) : (
        <TeachAttendanceView />
      )}
    </AppShell>
  );
}
