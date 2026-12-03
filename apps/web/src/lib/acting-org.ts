export const ACTING_ORG_STORAGE_KEY = "algo_acting_org_id";

export function readActingOrgId(): number | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.sessionStorage.getItem(ACTING_ORG_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = Number.parseInt(raw, 10);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

export function writeActingOrgId(orgId: number): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(ACTING_ORG_STORAGE_KEY, String(orgId));
  } catch {
    // Ignore storage errors in restricted browsing contexts.
  }
}

export function clearActingOrgId(): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.removeItem(ACTING_ORG_STORAGE_KEY);
  } catch {
    // Ignore storage errors in restricted browsing contexts.
  }
}
