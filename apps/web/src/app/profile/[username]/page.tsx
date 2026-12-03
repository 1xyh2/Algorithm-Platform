import { AppShell } from "@/components/AppShell";
import { ProfileAnalyticsView } from "@/components/ProfileAnalyticsView";
import { requirePageAuth } from "@/lib/server-auth";

export const dynamic = "force-dynamic";

interface ProfilePageProps {
  params: Promise<{ username: string }>;
}

export default async function ProfilePage({ params }: ProfilePageProps) {
  const { username } = await params;
  const decodedUsername = decodeURIComponent(username);
  const session = await requirePageAuth({
    currentPath: `/profile/${encodeURIComponent(decodedUsername)}`,
  });

  return (
    <AppShell user={session.user}>
      <ProfileAnalyticsView username={decodedUsername} />
    </AppShell>
  );
}
