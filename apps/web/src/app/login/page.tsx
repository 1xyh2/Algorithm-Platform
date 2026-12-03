import { redirect } from "next/navigation";

import { LoginForm } from "@/components/LoginForm";
import { getServerSession } from "@/lib/server-auth";
import { roleHomePath, sanitizeNextPath } from "@/lib/types";

export const dynamic = "force-dynamic";

interface LoginPageProps {
  searchParams: Promise<{ next?: string | string[] }>;
}

export default async function LoginPage({ searchParams }: LoginPageProps) {
  const params = await searchParams;
  const rawNext = Array.isArray(params.next) ? params.next[0] : params.next;
  const safeNext = sanitizeNextPath(rawNext);

  const session = await getServerSession();
  if (session) {
    if (session.user.must_change_password) {
      redirect(safeNext ? `/change-password?next=${encodeURIComponent(safeNext)}` : "/change-password");
    }
    redirect(safeNext ?? roleHomePath(session.user.role));
  }

  return <LoginForm nextPath={safeNext} />;
}
