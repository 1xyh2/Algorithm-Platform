import Link from "next/link";

import { AppShell } from "@/components/AppShell";
import { requirePageAuth } from "@/lib/server-auth";
import { ROLE_LABELS, roleHomePath } from "@/lib/types";

export const dynamic = "force-dynamic";

interface ForbiddenPageProps {
  searchParams: Promise<{ from?: string | string[] }>;
}

export default async function ForbiddenPage({ searchParams }: ForbiddenPageProps) {
  const session = await requirePageAuth({ currentPath: "/403" });
  const params = await searchParams;
  const rawFrom = Array.isArray(params.from) ? params.from[0] : params.from;
  const homePath = roleHomePath(session.user.role);

  return (
    <AppShell user={session.user}>
      <section className="card error-card" data-testid="forbidden-page">
        <span className="badge badge-danger">403 Forbidden</span>
        <h1 className="page-title" style={{ marginTop: 12 }}>
          Access denied
        </h1>
        <p className="page-subtitle" style={{ marginTop: 8, marginBottom: 18 }}>
          Your current role (<strong>{ROLE_LABELS[session.user.role]}</strong>) does not have
          permission to open {rawFrom ? <span className="mono">{rawFrom}</span> : "this page"}.
        </p>
        <div className="row-actions">
          <Link href={homePath} className="btn btn-primary">
            Return to Home
          </Link>
        </div>
      </section>
    </AppShell>
  );
}
