"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ApiClientError, apiFetch } from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { useDiscussionRefresh } from "@/lib/use-discussion-refresh";

interface Highlight {
  id: number;
  title: string;
}

interface LiveClass {
  public_id: string;
  class_id: number;
  class_name: string;
  title: string | null;
}

interface HomeActivity {
  live_classes: LiveClass[] | null;
  community: {
    discussions: Highlight[];
    templates: Highlight[];
    discussion_count: number;
    shared_template_count: number;
    moderation_count: number | null;
  } | null;
}

function Highlights({ items, path, title }: { items: Highlight[]; path: string; title: string }) {
  return (
    <section className="card">
      <h2 className="section-heading">
        <Link href={path}>{title}</Link>
      </h2>
      {items.length ? (
        <ul>
          {items.map((item) => (
            <li key={item.id}>
              <Link href={`${path}/${item.id}`}>{item.title}</Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted-note">None yet.</p>
      )}
    </section>
  );
}

export function HomeActivityCards({
  classId,
  orgOverview = false,
}: {
  classId?: number | null;
  orgOverview?: boolean;
}) {
  const { user, actingOrgId } = useActingOrg();
  const [activity, setActivity] = useState<HomeActivity | null>(null);
  const [error, setError] = useState(false);
  const live = isFeatureEnabled("teachingBoardLive");
  const community = isFeatureEnabled("communityAndTemplates");
  const targetOrg = user.role === "super_admin" ? actingOrgId : undefined;

  const enabled = (live || community) && targetOrg !== null;
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const params = new URLSearchParams({
      live: String(live),
      community: String(community),
      moderation: String(orgOverview),
    });
    try {
      const data = await apiFetch<HomeActivity>(`/api/v1/home/activity?${params}`, {
        actingOrgId: targetOrg ?? null,
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setActivity(data);
      setError(false);
    } catch (err) {
      if (controller.signal.aborted) return;
      setActivity(null);
      setError(!(err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE"));
    }
  }, [live, community, orgOverview, targetOrg]);
  useEffect(() => {
    if (enabled) void refresh();
    return () => request.current?.abort();
  }, [enabled, refresh]);
  useDiscussionRefresh(refresh, enabled);

  if (!enabled) return null;
  if (error) return <p role="status">Could not load classroom and community activity.</p>;
  if (!activity) return null;
  const sessions = activity.live_classes?.filter((session) => !classId || session.class_id === classId);
  const feed = activity.community;
  return (
    <div className="card-grid">
      {sessions && (
        <section className="card">
          <h2 className="section-heading">Active live classes</h2>
          {sessions.length ? (
            <ul>
              {sessions.map((session) => (
                <li key={session.public_id}>
                  <Link
                    href={
                      user.role === "student"
                        ? `/live/${encodeURIComponent(session.public_id)}`
                        : `/teach/board?class=${session.class_id}`
                    }
                  >
                    Join {session.class_name}
                    {session.title && ` · ${session.title}`}
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted-note">No active live sessions.</p>
          )}
        </section>
      )}
      {feed && (
        <>
          <Highlights items={feed.discussions} path="/discussions" title="Recent discussions" />
          <Highlights items={feed.templates} path="/templates" title="Recently updated shared templates" />
          {orgOverview && feed.moderation_count !== null && (
            <section className="card">
              <h2 className="section-heading">Community summary</h2>
              <p>
                {feed.discussion_count} discussions · {feed.shared_template_count} shared templates ·{" "}
                {feed.moderation_count} moderation actions
              </p>
            </section>
          )}
        </>
      )}
    </div>
  );
}
