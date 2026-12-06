"use client";

import { ArrowUp, BadgeCheck, Code2, ExternalLink, FileCode2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { AppleBadge, AppleCard } from "@/components/ui/ApplePrimitives";
import { ApiClientError, isAbortError } from "@/lib/api-client";
import { mergeRelatedTemplates } from "@/lib/discussion-domain";
import { fetchCodeTemplates } from "@/lib/template-api";
import {
  formatTemplateLanguageLabel,
  getTemplateBadgeLabel,
  type CodeTemplateSummary,
} from "@/lib/template-domain";
import type { TopicTagSummary } from "@/lib/types";

interface ProblemRelatedTemplatesPanelProps {
  tags: readonly TopicTagSummary[];
  actingOrgId?: number | null;
  needsActingOrg: boolean;
}

export function ProblemRelatedTemplatesPanel({
  tags,
  actingOrgId,
  needsActingOrg,
}: ProblemRelatedTemplatesPanelProps) {
  const [templates, setTemplates] = useState<CodeTemplateSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [suppressed, setSuppressed] = useState(false);

  const tagKey = tags
    .slice(0, 3)
    .map((t) => t.id)
    .join(",");

  useEffect(() => {
    if (needsActingOrg || !tagKey) {
      setTemplates([]);
      setLoading(false);
      setSuppressed(false);
      return;
    }

    const controller = new AbortController();
    const tagIds = tagKey
      .split(",")
      .map((s) => Number.parseInt(s, 10))
      .filter((n) => Number.isInteger(n) && n > 0);

    setLoading(true);
    setSuppressed(false);

    Promise.all(
      tagIds.map((tagId) =>
        fetchCodeTemplates(
          {
            topic_tag_id: tagId,
            visibility: "org_shared",
            sort: "verified",
            page: 1,
            page_size: 6,
          },
          actingOrgId,
          controller.signal,
        ),
      ),
    )
      .then((responses) => {
        if (controller.signal.aborted) {
          return;
        }
        setTemplates(
          mergeRelatedTemplates(
            responses.map((res) => res.items),
            6,
          ),
        );
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) {
          return;
        }
        if (err instanceof ApiClientError && err.code === "EXAM_MODE_ACTIVE") {
          setSuppressed(true);
          setTemplates([]);
        } else {
          setTemplates([]);
        }
        setLoading(false);
      });

    return () => controller.abort();
  }, [actingOrgId, needsActingOrg, tagKey]);

  if (suppressed || needsActingOrg || !tagKey) {
    return null;
  }
  if (!loading && templates.length === 0) {
    return null;
  }

  return (
    <AppleCard className="mt-4" data-testid="problem-related-templates-panel">
      <div className="mb-3.5 flex items-center justify-between gap-2">
        <h3 className="apple-heading flex items-center gap-2 text-[15px] font-semibold text-[var(--apple-ink)]">
          <FileCode2 className="h-4 w-4 text-[var(--apple-purple)]" strokeWidth={1.8} />
          <span>相关代码模板</span>
        </h3>
        <Link
          href="/templates"
          className="text-[12.5px] font-medium text-[var(--apple-blue)] hover:underline"
        >
          浏览模板库
        </Link>
      </div>

      {loading ? (
        <div className="py-3 text-[13px] text-[var(--apple-ink-secondary)]">
          正在加载相关代码模板...
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {templates.map((tpl) => {
            const badge = getTemplateBadgeLabel(tpl);
            return (
              <div
                key={tpl.id}
                data-testid={`related-template-card-${tpl.id}`}
                className="flex flex-col justify-between gap-2.5 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5"
              >
                <div className="space-y-2">
                  <Link
                    href={`/templates/${tpl.id}`}
                    className="line-clamp-1 text-[14px] font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                  >
                    {tpl.title}
                  </Link>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <AppleBadge tone="neutral" className="font-mono">
                      {formatTemplateLanguageLabel(tpl.language)}
                    </AppleBadge>
                    <AppleBadge tone={badge.tone === "verified" ? "green" : "blue"}>
                      {badge.tone === "verified" ? (
                        <BadgeCheck className="h-3 w-3" strokeWidth={2} />
                      ) : null}
                      <span>{badge.label}</span>
                    </AppleBadge>
                    <span className="apple-tabular inline-flex items-center gap-0.5 text-[12px] text-[var(--apple-ink-secondary)]">
                      <ArrowUp className="h-3 w-3" strokeWidth={2} />
                      <span>{tpl.upvote_count}</span>
                    </span>
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <Link
                    href={`/templates/${tpl.id}`}
                    className="inline-flex h-7 items-center gap-1 rounded-full bg-[var(--apple-surface)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:text-[var(--apple-blue)]"
                  >
                    <ExternalLink className="h-3 w-3" strokeWidth={1.8} />
                    <span>查看</span>
                  </Link>
                  <Link
                    href={`/workspace?template=${tpl.id}`}
                    className="inline-flex h-7 items-center gap-1 rounded-full bg-[var(--apple-blue-soft)] px-2.5 text-[12px] font-medium text-[var(--apple-blue)] transition-colors hover:opacity-90"
                  >
                    <Code2 className="h-3 w-3" strokeWidth={1.8} />
                    <span>在线编程</span>
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </AppleCard>
  );
}
