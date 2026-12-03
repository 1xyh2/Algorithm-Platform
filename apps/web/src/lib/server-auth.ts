import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { hasRoleAtLeast, type MeResponse, type UserRole } from "@/lib/types";

const SERVER_FETCH_TIMEOUT_MS = 4000;

function resolveApiInternalUrl(): string {
  const raw = process.env.API_INTERNAL_URL?.trim();
  return (raw && raw.length > 0 ? raw : "http://api:8000").replace(/\/+$/, "");
}

export async function getServerSession(): Promise<MeResponse | null> {
  const cookieStore = await cookies();
  const serialized = cookieStore
    .getAll()
    .map((entry) => `${entry.name}=${entry.value}`)
    .join("; ");

  if (!serialized) {
    return null;
  }

  try {
    const response = await fetch(`${resolveApiInternalUrl()}/api/v1/auth/me`, {
      method: "GET",
      headers: {
        Cookie: serialized,
      },
      cache: "no-store",
      signal: AbortSignal.timeout(SERVER_FETCH_TIMEOUT_MS),
    });

    if (response.status !== 200) {
      return null;
    }

    return (await response.json()) as MeResponse;
  } catch {
    return null;
  }
}

export interface RequirePageAuthOptions {
  currentPath: string;
  minRole?: UserRole;
  allowMustChangePassword?: boolean;
}

export async function requirePageAuth(options: RequirePageAuthOptions): Promise<MeResponse> {
  const session = await getServerSession();
  if (!session) {
    redirect(`/login?next=${encodeURIComponent(options.currentPath)}`);
  }

  if (session.user.must_change_password && !options.allowMustChangePassword) {
    redirect(`/change-password?next=${encodeURIComponent(options.currentPath)}`);
  }

  if (options.minRole && !hasRoleAtLeast(session.user.role, options.minRole)) {
    redirect(`/403?from=${encodeURIComponent(options.currentPath)}`);
  }

  return session;
}
