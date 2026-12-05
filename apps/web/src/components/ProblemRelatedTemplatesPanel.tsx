"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiClientError, isAbortError } from "@/lib/api-client";
import { mergeRelatedTemplates } from "@/lib/discussion-domain";
import { fetchCodeTemplates } from "@/lib/template-api";
import {
  formatTemplateLanguageLabel,
  getTemplateBadgeLabel,
  type CodeTemplateSummary,
} from "@/lib/template-domain";
import type { TopicTagSummary } from "@/lib/types";

import "./discussions.css";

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
    <section
      className="card"
      style={{ marginTop: 12 }}
      data-testid="problem-related-templates-panel"
    >
      <div className="card-header-row" style={{ marginBottom: 10 }}>
        <h3 className="section-heading" style={{ margin: 0, fontSize: 15 }}>
          Related Code Templates
        </h3>
        <Link href="/templates" className="text-link" style={{ fontSize: 12.5 }}>
          Browse Library
        </Link>
      </div>

      {loading ? (
        <p className="muted-note" style={{ margin: 0 }}>
          Loading related templates...
        </p>
      ) : (
        <div className="disc-related-grid">
          {templates.map((tpl) => {
            const badge = getTemplateBadgeLabel(tpl);
            return (
              <div
                key={tpl.id}
                className="disc-related-card"
                data-testid={`related-template-card-${tpl.id}`}
              >
                <Link href={`/templates/${tpl.id}`} className="disc-card-title" style={{ fontSize: 13.5 }}>
                  {tpl.title}
                </Link>
                <div className="disc-badges">
                  <span className="disc-badge">{formatTemplateLanguageLabel(tpl.language)}</span>
                  <span
                    className={`disc-badge ${badge.tone === "verified" ? "accepted" : ""}`}
                  >
                    {badge.label}
                  </span>
                  <span className="muted-note" style={{ fontSize: 11.5 }}>
                    ▲ {tpl.upvote_count}
                  </span>
                </div>
                <div className="row-actions" style={{ marginTop: 4 }}>
                  <Link href={`/templates/${tpl.id}`} className="btn btn-sm">
                    View
                  </Link>
                  <Link href={`/workspace?template=${tpl.id}`} className="btn btn-sm">
                    Open in Workspace
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
