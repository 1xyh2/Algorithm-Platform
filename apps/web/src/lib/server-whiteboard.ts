import { cookies } from "next/headers";
import { forbidden, notFound } from "next/navigation";

export async function readSnapshotResource<T>(path: string): Promise<T> {
  const base = process.env.API_INTERNAL_URL || "http://api:8000";
  const response = await fetch(new URL(path, base), {
    headers: { Cookie: (await cookies()).toString() },
    cache: "no-store",
  });
  if (response.status === 403) forbidden();
  if (response.status === 404 || response.status === 422) notFound();
  if (!response.ok) throw new Error("Could not load class whiteboard snapshots.");
  return response.json();
}
