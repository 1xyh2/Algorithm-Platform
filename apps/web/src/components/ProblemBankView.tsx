"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  ApiClientError,
  fetchProblems,
  fetchTopicTags,
  isAbortError,
} from "@/lib/api-client";
import {
  hasRoleAtLeast,
  type ProblemDifficulty,
  type ProblemListResponse,
  type SourcePlatform,
  type TopicTagSummary,
} from "@/lib/types";

const DIFFICULTY_BADGE: Record<ProblemDifficulty, { label: string; cls: string }> = {
  easy: { label: "Easy", cls: "badge-success" },
  medium: { label: "Medium", cls: "badge-warning" },
  hard: { label: "Hard", cls: "badge-danger" },
};

const VISIBILITY_LABEL: Record<string, string> = {
  platform_public: "Public",
  org_only: "Org Only",
  private: "Private",
};

interface LoadedProblemBankState {
  scopeKey: string;
  data: ProblemListResponse;
}

export function ProblemBankView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [tags, setTags] = useState<TopicTagSummary[]>([]);
  const [loaded, setLoaded] = useState<LoadedProblemBankState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [searchInput, setSearchInput] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [difficulty, setDifficulty] = useState<ProblemDifficulty | "">("");
  const [selectedTagId, setSelectedTagId] = useState<string>("");
  const [contestSeries, setContestSeries] = useState("");
  const [contestYear, setContestYear] = useState("");
  const [sourcePlatform, setSourcePlatform] = useState<SourcePlatform | "">("");
  const [page, setPage] = useState(1);

  const reqIdRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const listControllerRef = useRef<AbortController | null>(null);

  const isTeacherOrAbove = hasRoleAtLeast(user.role, "teacher");
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "platform"
    : `native:${user.org_id ?? "none"}`;

  useEffect(() => {
    scopeEpochRef.current += 1;
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    setLoaded(null);
    setError(null);
    setLoading(true);
    setPage(1);
  }, [scopeKey]);

  useEffect(() => {
    if (!switchingOrg) {
      return;
    }
    scopeEpochRef.current += 1;
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    setLoaded(null);
    setError(null);
    setLoading(true);
  }, [switchingOrg]);

  useEffect(() => {
    return () => {
      scopeEpochRef.current += 1;
      listControllerRef.current?.abort();
      listControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetchTopicTags(controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) {
          setTags(list);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  const tagGroups = useMemo(() => {
    const categories = tags.filter((t) => t.parent_id === null);
    const byParent = new Map<number, TopicTagSummary[]>();
    for (const tag of tags) {
      if (tag.parent_id !== null) {
        const list = byParent.get(tag.parent_id) ?? [];
        list.push(tag);
        byParent.set(tag.parent_id, list);
      }
    }
    return categories.map((cat) => ({
      category: cat,
      children: byParent.get(cat.id) ?? [],
    }));
  }, [tags]);

  const loadProblems = useCallback(async () => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;

    const reqId = ++reqIdRef.current;
    const epoch = scopeEpochRef.current;

    if (waitingForInitialOrg || switchingOrg) {
      setLoaded(null);
      setError(null);
      setLoading(true);
      return;
    }

    const controller = new AbortController();
    listControllerRef.current = controller;
    setLoading(true);
    setError(null);

    try {
      const parsedTagId = selectedTagId ? Number.parseInt(selectedTagId, 10) : NaN;
      const parsedYear = contestYear.trim() ? Number.parseInt(contestYear.trim(), 10) : NaN;
      const data = await fetchProblems(
        {
          q: appliedSearch,
          difficulty,
          tag_ids: Number.isInteger(parsedTagId) && parsedTagId > 0 ? [parsedTagId] : undefined,
          contest_series: contestSeries.trim() || undefined,
          contest_year:
            Number.isInteger(parsedYear) && parsedYear >= 1970 && parsedYear <= 2100
              ? parsedYear
              : undefined,
          source_platform: sourcePlatform,
          page,
          page_size: 20,
        },
        targetOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current
      ) {
        return;
      }
      setLoaded({ scopeKey, data });
      setLoading(false);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        reqId !== reqIdRef.current ||
        epoch !== scopeEpochRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setLoaded(null);
      setError(
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Failed to load problems",
      );
      setLoading(false);
    }
  }, [
    appliedSearch,
    contestSeries,
    contestYear,
    difficulty,
    page,
    scopeKey,
    selectedTagId,
    sourcePlatform,
    switchingOrg,
    targetOrgId,
    waitingForInitialOrg,
  ]);

  useEffect(() => {
    void loadProblems();
    return () => {
      listControllerRef.current?.abort();
      listControllerRef.current = null;
    };
  }, [loadProblems]);

  const result =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;

  const handleSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    setPage(1);
    setAppliedSearch(searchInput);
  };

  const handleResetFilters = () => {
    setSearchInput("");
    setAppliedSearch("");
    setDifficulty("");
    setSelectedTagId("");
    setContestSeries("");
    setContestYear("");
    setSourcePlatform("");
    setPage(1);
  };

  const totalPages = result ? Math.max(1, Math.ceil(result.total / result.page_size)) : 1;

  return (
    <div className="section-stack" data-testid="problem-bank-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">Problems</h1>
          <p className="page-subtitle">
            Published problem bank visible to your organization. Search by code, external ID, or
            Chinese/English title.
          </p>
        </div>
        {isTeacherOrAbove ? (
          <div className="row-actions">
            <Link href="/teach/problems" className="btn btn-primary">
              Manage Org Problems
            </Link>
            {isSuperAdmin ? (
              <Link href="/admin/problems" className="btn">
                Manage Public Bank
              </Link>
            ) : null}
          </div>
        ) : null}
      </div>

      <section className="card">
        <form className="problem-filter-bar" onSubmit={handleSearchSubmit}>
          <div className="field" style={{ flex: "2 1 240px" }}>
            <label htmlFor="problem-search-input">Search</label>
            <input
              id="problem-search-input"
              className="input"
              value={searchInput}
              placeholder="P1001, CF1000A, 线段树, Segment Tree..."
              data-testid="problem-search-input"
              onChange={(e) => setSearchInput(e.target.value)}
            />
          </div>

          <div className="field" style={{ flex: "1 1 130px" }}>
            <label htmlFor="problem-filter-difficulty">Difficulty</label>
            <select
              id="problem-filter-difficulty"
              className="select"
              value={difficulty}
              data-testid="problem-filter-difficulty"
              onChange={(e) => {
                setDifficulty(e.target.value as ProblemDifficulty | "");
                setPage(1);
              }}
            >
              <option value="">All</option>
              <option value="easy">Easy</option>
              <option value="medium">Medium</option>
              <option value="hard">Hard</option>
            </select>
          </div>

          <div className="field" style={{ flex: "1 1 180px" }}>
            <label htmlFor="problem-filter-tag">Topic Tag</label>
            <select
              id="problem-filter-tag"
              className="select"
              value={selectedTagId}
              data-testid="problem-filter-tag"
              onChange={(e) => {
                setSelectedTagId(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All Topics</option>
              {tagGroups.map(({ category, children }) => (
                <optgroup key={category.id} label={category.name}>
                  <option value={String(category.id)}>{category.name} (All)</option>
                  {children.map((child) => (
                    <option key={child.id} value={String(child.id)}>
                      {child.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
          </div>

          <div className="field" style={{ flex: "1 1 130px" }}>
            <label htmlFor="problem-filter-platform">Platform</label>
            <select
              id="problem-filter-platform"
              className="select"
              value={sourcePlatform}
              onChange={(e) => {
                setSourcePlatform(e.target.value as SourcePlatform | "");
                setPage(1);
              }}
            >
              <option value="">All</option>
              <option value="local">Local</option>
              <option value="luogu">Luogu</option>
              <option value="codeforces">Codeforces</option>
              <option value="atcoder">AtCoder</option>
            </select>
          </div>

          <div className="field" style={{ flex: "1 1 130px" }}>
            <label htmlFor="problem-filter-series">Contest Series</label>
            <input
              id="problem-filter-series"
              className="input"
              value={contestSeries}
              placeholder="NOIP / CSP-S"
              onChange={(e) => {
                setContestSeries(e.target.value);
                setPage(1);
              }}
            />
          </div>

          <div className="field" style={{ flex: "0 1 100px" }}>
            <label htmlFor="problem-filter-year">Year</label>
            <input
              id="problem-filter-year"
              className="input"
              value={contestYear}
              placeholder="2025"
              onChange={(e) => {
                setContestYear(e.target.value);
                setPage(1);
              }}
            />
          </div>

          <div className="row-actions" style={{ alignSelf: "flex-end" }}>
            <button type="submit" className="btn btn-primary" data-testid="problem-search-submit">
              Search
            </button>
            <button type="button" className="btn" onClick={handleResetFilters}>
              Reset
            </button>
          </div>
        </form>
      </section>

      {error ? (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      ) : null}

      <section className="card">
        <div className="card-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Catalog {result ? `(${result.total})` : ""}
          </h2>
          {result && totalPages > 1 ? (
            <div className="row-actions">
              <button
                type="button"
                className="btn btn-sm"
                disabled={page <= 1 || loading}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Previous
              </button>
              <span className="muted-note">
                Page {page} / {totalPages}
              </span>
              <button
                type="button"
                className="btn btn-sm"
                disabled={page >= totalPages || loading}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </button>
            </div>
          ) : null}
        </div>

        {loading && !result ? (
          <p className="muted-note">Loading problems...</p>
        ) : result && result.items.length === 0 ? (
          <p className="muted-note" data-testid="problem-bank-empty">
            No published problems match the current filters.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Code</th>
                  <th>Title</th>
                  <th>Difficulty</th>
                  <th>Topic Tags</th>
                  <th>Source / Contest</th>
                  <th>Scope</th>
                  <th>Acceptance</th>
                </tr>
              </thead>
              <tbody>
                {(result?.items ?? []).map((item) => {
                  const diff = DIFFICULTY_BADGE[item.difficulty];
                  const userStatus = item.user_status ?? "unattempted";
                  const statusMeta =
                    userStatus === "ac"
                      ? { label: "AC", cls: "badge-success" }
                      : userStatus === "attempted"
                        ? { label: "Attempted", cls: "badge-warning" }
                        : { label: "Unattempted", cls: "" };
                  const rate =
                    item.submission_count > 0
                      ? `${Math.round((item.accepted_count / item.submission_count) * 100)}% (${item.accepted_count}/${item.submission_count})`
                      : "—";
                  return (
                    <tr key={item.id} data-testid={`problem-row-${item.problem_code}`}>
                      <td>
                        <span
                          className={`badge ${statusMeta.cls}`}
                          data-testid={`problem-status-${item.problem_code}`}
                          data-user-status={userStatus}
                        >
                          {statusMeta.label}
                        </span>
                      </td>
                      <td className="mono" style={{ fontWeight: 700 }}>
                        <Link href={`/problems/${item.problem_code}`} className="text-link">
                          {item.problem_code}
                        </Link>
                      </td>
                      <td>
                        <Link
                          href={`/problems/${item.problem_code}`}
                          className="text-link"
                          style={{ fontWeight: 600 }}
                        >
                          {item.title}
                        </Link>
                        {item.available_langs.length > 1 ? (
                          <span className="badge" style={{ marginLeft: 8 }}>
                            {item.available_langs.join(" / ").toUpperCase()}
                          </span>
                        ) : null}
                      </td>
                      <td>
                        <span className={`badge ${diff.cls}`}>{diff.label}</span>
                      </td>
                      <td>
                        <div className="row-actions" style={{ gap: 4 }}>
                          {item.tags.slice(0, 4).map((tag) => (
                            <span key={tag.id} className="badge">
                              {tag.name}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="muted-note">
                        {[
                          item.contest_series
                            ? `${item.contest_series}${item.contest_year ? ` ${item.contest_year}` : ""}`
                            : null,
                          item.source_platform && item.external_id
                            ? `${item.source_platform}:${item.external_id}`
                            : item.source_platform,
                        ]
                          .filter(Boolean)
                          .join(" · ") || "—"}
                      </td>
                      <td>
                        <span className="badge">
                          {VISIBILITY_LABEL[item.visibility] ?? item.visibility}
                        </span>
                      </td>
                      <td className="mono">{rate}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
