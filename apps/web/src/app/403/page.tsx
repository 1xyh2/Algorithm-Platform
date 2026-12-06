import { ArrowLeft, ShieldAlert } from "lucide-react";
import Link from "next/link";

import { AppShell } from "@/components/AppShell";
import { AppleBadge } from "@/components/ui/ApplePrimitives";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import { requirePageAuth } from "@/lib/server-auth";
import { roleHomePath } from "@/lib/types";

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
      <section
        data-testid="forbidden-page"
        className="apple-glass mx-auto my-12 max-w-[520px] rounded-[28px] p-8 shadow-[var(--apple-shadow-float)] sm:p-10"
      >
        <div className="mb-4 flex items-center gap-2">
          <AppleBadge tone="red">
            <ShieldAlert className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>403 无权访问</span>
          </AppleBadge>
        </div>

        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          暂无访问权限
        </h1>

        <p className="mt-3 text-[15px] leading-relaxed text-[var(--apple-ink-secondary)]">
          当前身份（<strong className="text-[var(--apple-ink)]">{ROLE_LABELS_ZH[session.user.role]}</strong>）无权打开{" "}
          {rawFrom ? (
            <span className="rounded-md bg-[var(--apple-surface-secondary)] px-1.5 py-0.5 font-mono text-[13px] text-[var(--apple-ink)]">
              {rawFrom}
            </span>
          ) : (
            "该页面"
          )}
          。
        </p>

        <div className="mt-7">
          <Link
            href={homePath}
            className="inline-flex h-11 items-center gap-2 rounded-2xl bg-[var(--apple-blue)] px-5 text-[14px] font-medium text-white shadow-[0_2px_10px_rgba(0,113,227,0.28)] transition-colors hover:bg-[var(--apple-blue-hover)]"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.8} />
            <span>返回首页</span>
          </Link>
        </div>
      </section>
    </AppShell>
  );
}
