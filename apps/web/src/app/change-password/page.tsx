import { AppShell } from "@/components/AppShell";
import { ChangePasswordForm } from "@/components/ChangePasswordForm";
import { requirePageAuth } from "@/lib/server-auth";
import { sanitizeNextPath } from "@/lib/types";

export const dynamic = "force-dynamic";

interface ChangePasswordPageProps {
  searchParams: Promise<{ next?: string | string[] }>;
}

export default async function ChangePasswordPage({ searchParams }: ChangePasswordPageProps) {
  const session = await requirePageAuth({
    currentPath: "/change-password",
    allowMustChangePassword: true,
  });

  const params = await searchParams;
  const rawNext = Array.isArray(params.next) ? params.next[0] : params.next;
  const safeNext = sanitizeNextPath(rawNext);

  if (session.user.must_change_password) {
    return (
      <main className="auth-shell">
        <ChangePasswordForm user={session.user} nextPath={safeNext} forced />
      </main>
    );
  }

  return (
    <AppShell user={session.user}>
      <ChangePasswordForm user={session.user} nextPath={safeNext} forced={false} />
    </AppShell>
  );
}
