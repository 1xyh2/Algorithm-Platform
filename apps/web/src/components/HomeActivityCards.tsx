"use client";

import { ArrowUpRight, FileCode2, MessageSquare, Radio, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { useActingOrg } from "@/components/AppShell";
import { AppleBadge, AppleCard } from "@/components/ui/ApplePrimitives";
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

function HighlightCard({
  items,
  path,
  title,
  emptyLabel,
  icon,
}: {
  items: Highlight[];
  path: string;
  title: string;
  emptyLabel: string;
  icon: "discussions" | "templates";
}) {
  return (
    <AppleCard>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-[15px] font-semibold text-[var(--apple-ink)]">
          {icon === "discussions" ? (
            <MessageSquare className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
          ) : (
            <FileCode2 className="h-4 w-4 text-[var(--apple-purple)]" strokeWidth={1.8} />
          )}
          <Link href={path} className="hover:text-[var(--apple-blue)]">
            {title}
          </Link>
        </h2>
        <Link href={path} className="text-[12px] font-medium text-[var(--apple-blue)] hover:underline">
          全部
        </Link>
      </div>
      {items.length > 0 ? (
        <div className="space-y-2">
          {items.slice(0, 4).map((item) => (
            <Link
              key={item.id}
              href={`${path}/${item.id}`}
              className="block truncate rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
            >
              {item.title}
            </Link>
          ))}
        </div>
      ) : (
        <div
          data-ui-state="empty"
          className="rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2.5 text-[13px] text-[var(--apple-ink-secondary)]"
        >
          {emptyLabel}
        </div>
      )}
    </AppleCard>
  );
}

export function HomeActivityCards({
  classId,
  orgOverview = false,
  compact = false,
}: {
  classId?: number | null;
  orgOverview?: boolean;
  compact?: boolean;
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
      if (controller.signal.aborted) {
        return;
      }
      setActivity(data);
      setError(false);
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      setActivity(null);
      setError(!(err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE"));
    }
  }, [live, community, orgOverview, targetOrg]);

  useEffect(() => {
    if (enabled) {
      void refresh();
    }
    return () => request.current?.abort();
  }, [enabled, refresh]);

  useDiscussionRefresh(refresh, enabled);

  if (!enabled) {
    return null;
  }
  if (error) {
    return (
      <div
        role="status"
        className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13px] font-medium text-[var(--apple-red)]"
      >
        无法加载课堂与社区动态
      </div>
    );
  }
  if (!activity) {
    return null;
  }

  const sessions = activity.live_classes?.filter(
    (session) => !classId || session.class_id === classId,
  );
  const feed = activity.community;
  const showOrgCommunitySummary = Boolean(feed && orgOverview && feed.moderation_count !== null);
  const cardCount = (sessions ? 1 : 0) + (feed ? 2 : 0) + (showOrgCommunitySummary ? 1 : 0);
  const gridClass = compact
    ? "space-y-4"
    : cardCount === 4
      ? "grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4"
      : cardCount === 2
        ? "grid grid-cols-1 gap-4 md:grid-cols-2"
        : cardCount <= 1
          ? "grid grid-cols-1 gap-4"
          : "grid grid-cols-1 gap-4 md:grid-cols-3";

  return (
    <div data-testid="home-activity-cards" className={gridClass}>
      {sessions ? (
        <AppleCard variant={sessions.length > 0 ? "glass" : "elevated"}>
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-[15px] font-semibold text-[var(--apple-ink)]">
              <Radio className="h-4 w-4 text-[var(--apple-red)]" strokeWidth={1.8} />
              <span>直播课堂</span>
            </h2>
            {sessions.length > 0 ? <AppleBadge tone="red">正在上课</AppleBadge> : null}
          </div>
          {sessions.length > 0 ? (
            <div className="space-y-2">
              {sessions.map((session) => (
                <Link
                  key={session.public_id}
                  href={
                    user.role === "student"
                      ? `/live/${encodeURIComponent(session.public_id)}`
                      : `/teach/board?class=${session.class_id}`
                  }
                  className="flex items-center justify-between gap-2 rounded-xl bg-[var(--apple-surface)] px-3 py-2 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                >
                  <span className="truncate">
                    进入 {session.class_name}
                    {session.title ? ` · ${session.title}` : ""}
                  </span>
                  <ArrowUpRight className="h-3.5 w-3.5 shrink-0" strokeWidth={1.8} />
                </Link>
              ))}
            </div>
          ) : (
            <div
              data-ui-state="empty"
              className="rounded-xl bg-[var(--apple-surface-secondary)] px-3 py-2.5 text-[13px] text-[var(--apple-ink-secondary)]"
            >
              暂无进行中的直播课堂
            </div>
          )}
        </AppleCard>
      ) : null}

      {feed ? (
        <>
          <HighlightCard
            items={feed.discussions}
            path="/discussions"
            title="讨论区动态"
            emptyLabel="暂无最新讨论"
            icon="discussions"
          />
          <HighlightCard
            items={feed.templates}
            path="/templates"
            title="共享代码模板"
            emptyLabel="暂无共享模板"
            icon="templates"
          />
          {orgOverview && feed.moderation_count !== null ? (
            <AppleCard>
              <div className="mb-3 flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-[var(--apple-green)]" strokeWidth={1.8} />
                <h2 className="text-[15px] font-semibold text-[var(--apple-ink)]">社区概览</h2>
              </div>
              <div className="apple-tabular text-[13px] font-medium text-[var(--apple-ink-secondary)]">
                {feed.discussion_count} 篇讨论 · {feed.shared_template_count} 份共享模板 ·{" "}
                {feed.moderation_count} 次管理记录
              </div>
            </AppleCard>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
