"use client";

import { AnimatePresence, motion } from "motion/react";
import { FileCheck2, Flag, Globe, RefreshCw, Scale } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_LINK_CLASS,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  applyAdminEditProposal,
  approveAdminPromotionRequest,
  demoteAdminProblem,
  fetchAdminDataIssueReports,
  fetchAdminEditProposals,
  fetchAdminProblems,
  fetchAdminPromotionRequests,
  getLocalizedApiError,
  isAbortError,
  rejectAdminEditProposal,
  rejectAdminPromotionRequest,
  triageAdminDataIssueReport,
  triggerAdminPracticeRejudge,
} from "@/lib/api-client";
import { formatPatchSummaryLines } from "@/lib/governance-domain";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import type {
  DataIssueReasonCategory,
  DataIssueReportItem,
  DataIssueReportStatus,
  EditProposalItem,
  EditProposalStatus,
  EditProposalType,
  ProblemListItem,
  PromotionRequestItem,
  PromotionRequestStatus,
  UserRole,
} from "@/lib/types";

type GovernanceTab = "promotions" | "proposals" | "reports" | "stewardship";

const TABS: readonly { value: GovernanceTab; label: string }[] = [
  { value: "promotions", label: "公开题库审核" },
  { value: "proposals", label: "修改建议" },
  { value: "reports", label: "数据报错" },
  { value: "stewardship", label: "公共题库维护与重测" },
];

const DATA_ISSUE_REASON_ZH: Record<DataIssueReasonCategory, string> = {
  wrong_output: "预期输出有误",
  invalid_input: "测试输入无效",
  time_limit: "时间限制过紧",
  spj_needed: "需要 SPJ 评测",
  other: "其他数据问题",
};

const EDIT_PROPOSAL_TYPE_ZH: Record<EditProposalType, string> = {
  statement: "题面修正",
  limits: "时空限制",
  tags: "算法标签",
  testdata_note: "测试数据说明",
  general: "通用元信息",
};

const SELECT_CLASS =
  "h-9 cursor-pointer rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]";

const INLINE_INPUT_CLASS =
  "h-8 w-44 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[12px] text-[var(--apple-ink)] outline-none placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]";

function formatDateTime(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  const normalized = raw.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  return Number.isNaN(parsed.getTime()) ? raw : parsed.toLocaleString("zh-CN");
}

function promotionStatusMetaZh(
  status: PromotionRequestStatus,
): { label: string; tone: "green" | "orange" | "red" | "neutral" } {
  if (status === "approved") return { label: "已通过", tone: "green" };
  if (status === "pending") return { label: "待审核", tone: "orange" };
  if (status === "rejected") return { label: "已拒绝", tone: "red" };
  return { label: "已撤回", tone: "neutral" };
}

function proposalStatusMetaZh(
  status: EditProposalStatus,
): { label: string; tone: "green" | "orange" | "red" | "neutral" } {
  if (status === "applied") return { label: "已应用", tone: "green" };
  if (status === "pending") return { label: "待处理", tone: "orange" };
  if (status === "rejected") return { label: "已拒绝", tone: "red" };
  return { label: "已撤回", tone: "neutral" };
}

function reportStatusMetaZh(
  status: DataIssueReportStatus,
): { label: string; tone: "green" | "orange" | "red" | "neutral" } {
  if (status === "open") return { label: "待处理", tone: "orange" };
  if (status === "downgraded") return { label: "已退回草稿", tone: "red" };
  if (status === "resolved") return { label: "已解决", tone: "green" };
  return { label: "已驳回", tone: "neutral" };
}

function problemStatusLabelZh(status: string): string {
  if (status === "published") return "已发布";
  if (status === "draft") return "草稿";
  if (status === "archived") return "已归档";
  return status;
}

function visibilityLabelZh(visibility: string): string {
  if (visibility === "platform_public") return "平台公开";
  if (visibility === "org_only") return "仅机构可见";
  return "私有";
}

function provenanceLabelZh(provenance: string): string {
  if (provenance === "manual") return "人工上传";
  if (provenance === "imported") return "外部导入";
  if (provenance === "ai_generated") return "AI 生成";
  return provenance;
}

function reporterRoleLabelZh(role: string | null): string {
  if (!role) return "用户";
  return ROLE_LABELS_ZH[role as UserRole] ?? role;
}

export function AdminGovernanceView() {
  const [activeTab, setActiveTab] = useState<GovernanceTab>("promotions");

  const [promoStatus, setPromoStatus] = useState<PromotionRequestStatus | "">("pending");
  const [promotions, setPromotions] = useState<PromotionRequestItem[]>([]);
  const [promoTotal, setPromoTotal] = useState(0);

  const [proposalStatus, setProposalStatus] = useState<EditProposalStatus | "">("pending");
  const [proposals, setProposals] = useState<EditProposalItem[]>([]);
  const [proposalTotal, setProposalTotal] = useState(0);

  const [reportStatus, setReportStatus] = useState<DataIssueReportStatus | "">("open");
  const [reports, setReports] = useState<DataIssueReportItem[]>([]);
  const [reportTotal, setReportTotal] = useState(0);

  const [publicProblems, setPublicProblems] = useState<ProblemListItem[]>([]);
  const [publicTotal, setPublicTotal] = useState(0);

  const [notesByKey, setNotesByKey] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const ctrlRef = useRef<AbortController | null>(null);

  const loadActiveTab = useCallback(async () => {
    ctrlRef.current?.abort();
    const controller = new AbortController();
    ctrlRef.current = controller;
    const seq = ++reqSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      if (activeTab === "promotions") {
        const res = await fetchAdminPromotionRequests(
          { status: promoStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setPromotions(res.items);
        setPromoTotal(res.total);
      } else if (activeTab === "proposals") {
        const res = await fetchAdminEditProposals(
          { status: proposalStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setProposals(res.items);
        setProposalTotal(res.total);
      } else if (activeTab === "reports") {
        const res = await fetchAdminDataIssueReports(
          { status: reportStatus || undefined, page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setReports(res.items);
        setReportTotal(res.total);
      } else {
        const res = await fetchAdminProblems(
          { visibility: "platform_public", page_size: 50 },
          controller.signal,
        );
        if (controller.signal.aborted || seq !== reqSeqRef.current) {
          return;
        }
        setPublicProblems(res.items);
        setPublicTotal(res.total);
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || seq !== reqSeqRef.current || isAbortError(err)) {
        return;
      }
      setError(getLocalizedApiError(err, "题库治理队列加载失败"));
      setLoading(false);
    }
  }, [activeTab, promoStatus, proposalStatus, reportStatus]);

  useEffect(() => {
    void loadActiveTab();
    return () => {
      ctrlRef.current?.abort();
    };
  }, [loadActiveTab]);

  const setNote = (key: string, value: string) => {
    setNotesByKey((prev) => ({ ...prev, [key]: value }));
  };

  const handlePromotionDecision = async (
    req: PromotionRequestItem,
    decision: "approve" | "reject",
  ) => {
    const key = `promo:${req.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      if (decision === "approve") {
        await approveAdminPromotionRequest(req.id, note);
        setFeedback(`已通过 ${req.problem_code} 的公开题库审核并收入平台公共题库`);
      } else {
        await rejectAdminPromotionRequest(req.id, note);
        setFeedback(`已拒绝 ${req.problem_code} 的公开题库审核申请 #${req.id}`);
      }
      await loadActiveTab();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "处理公开题库审核申请失败"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleProposalDecision = async (prop: EditProposalItem, decision: "apply" | "reject") => {
    const key = `prop:${prop.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      if (decision === "apply") {
        await applyAdminEditProposal(prop.id, note);
        setFeedback(`已将修改建议 #${prop.id} 应用到 ${prop.problem_code}`);
      } else {
        await rejectAdminEditProposal(prop.id, note);
        setFeedback(`已拒绝修改建议 #${prop.id}`);
      }
      await loadActiveTab();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "处理修改建议失败"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleReportTriage = async (
    rep: DataIssueReportItem,
    action: "downgrade" | "resolve" | "dismiss",
  ) => {
    const key = `rep:${rep.id}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const note = notesByKey[key]?.trim() || null;
      await triageAdminDataIssueReport(rep.id, action, note);
      setFeedback(
        action === "downgrade"
          ? `已将 ${rep.problem_code} 退回草稿，并将报错 #${rep.id} 标记为已退回`
          : action === "resolve"
            ? `已将报错 #${rep.id} 标记为已解决`
            : `已驳回报错 #${rep.id}`,
      );
      await loadActiveTab();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "处理数据报错失败"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRejudgePractice = async (problem: ProblemListItem) => {
    const key = `rejudge:${problem.problem_code}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      const res = await triggerAdminPracticeRejudge(problem.problem_code);
      setFeedback(
        `已为 ${res.problem_code} 排入 ${res.queued_count} 条练习重测任务（数据包 ${res.bundle_id} v${res.bundle_version}）`,
      );
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "触发练习重测失败"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleDemoteProblem = async (problem: ProblemListItem) => {
    const key = `demote:${problem.problem_code}`;
    setBusyKey(key);
    setError(null);
    setFeedback(null);
    try {
      await demoteAdminProblem(problem.problem_code, {
        reason: notesByKey[key]?.trim() || null,
      });
      setFeedback(`已将 ${problem.problem_code} 降级为仅机构可见`);
      await loadActiveTab();
    } catch (err: unknown) {
      setError(getLocalizedApiError(err, "降级题目失败"));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="admin-governance-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          公开审核与题库治理
        </h1>
        <AppleButton
          variant="secondary"
          size="sm"
          disabled={loading}
          onClick={() => void loadActiveTab()}
        >
          <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
          <span>刷新</span>
        </AppleButton>
      </div>

      <div
        role="tablist"
        aria-label="题库治理队列"
        className="inline-flex flex-wrap items-center gap-1 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-1"
      >
        {TABS.map((tab) => {
          const active = tab.value === activeTab;
          return (
            <button
              key={tab.value}
              type="button"
              role="tab"
              aria-selected={active}
              data-testid={`gov-tab-${tab.value}`}
              onClick={() => setActiveTab(tab.value)}
              className={`relative z-10 cursor-pointer rounded-xl px-3.5 py-1.5 text-[13px] font-medium whitespace-nowrap transition-colors ${
                active
                  ? "text-[var(--apple-ink)]"
                  : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
              }`}
            >
              {active ? (
                <motion.span
                  layoutId="admin-governance-tab-pill"
                  transition={APPLE_SPRING_SNAPPY}
                  className="absolute inset-0 -z-10 rounded-xl bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
                />
              ) : null}
              {tab.label}
            </button>
          );
        })}
      </div>

      {error ? (
        <div
          role="alert"
          data-testid="governance-error"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : null}

      {feedback ? (
        <div
          role="status"
          data-testid="governance-feedback"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {feedback}
        </div>
      ) : null}

      <AnimatePresence mode="wait">
        <motion.div
          key={activeTab}
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -4 }}
          transition={APPLE_SPRING_SNAPPY}
        >
          {activeTab === "promotions" ? (
            <AppleCard data-testid="admin-promotions-queue">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <Scale className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    公开题库审核
                  </h2>
                  <span className={consoleBadgeClass("neutral")}>{promoTotal} 条</span>
                </div>
                <select
                  aria-label="按状态筛选公开题库审核"
                  className={SELECT_CLASS}
                  data-testid="admin-promotions-status-filter"
                  value={promoStatus}
                  onChange={(e) => setPromoStatus(e.target.value as PromotionRequestStatus | "")}
                >
                  <option value="pending">待审核</option>
                  <option value="approved">已通过</option>
                  <option value="rejected">已拒绝</option>
                  <option value="withdrawn">已撤回</option>
                  <option value="">全部状态</option>
                </select>
              </div>

              {loading ? (
                <div className="text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载公开题库审核队列...
                </div>
              ) : promotions.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂无匹配的审核申请
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="px-3 py-2.5">ID</th>
                        <th className="px-3 py-2.5">题目</th>
                        <th className="px-3 py-2.5">来源机构</th>
                        <th className="px-3 py-2.5">申请人</th>
                        <th className="px-3 py-2.5">说明</th>
                        <th className="px-3 py-2.5">状态</th>
                        <th className="px-3 py-2.5">提交时间</th>
                        <th className="px-3 py-2.5">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {promotions.map((req) => {
                        const key = `promo:${req.id}`;
                        const statusMeta = promotionStatusMetaZh(req.status);
                        return (
                          <tr
                            key={req.id}
                            data-testid={`admin-promotion-row-${req.id}`}
                            className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                          >
                            <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                              #{req.id}
                            </td>
                            <td className="px-3 py-3">
                              <Link
                                href={`/problems/${req.problem_code}`}
                                className={CONSOLE_LINK_CLASS}
                              >
                                <span className="font-mono">{req.problem_code}</span> ·{" "}
                                {req.problem_title}
                              </Link>
                            </td>
                            <td className="px-3 py-3 text-[var(--apple-ink)]">
                              {req.origin_org_name ?? `机构 #${req.origin_org_id}`}
                            </td>
                            <td className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                              {req.requested_by_username ?? `#${req.requested_by}`}
                            </td>
                            <td className="px-3 py-3 text-[var(--apple-ink-secondary)]">
                              {req.request_note ?? "—"}
                            </td>
                            <td className="px-3 py-3">
                              <span className={consoleBadgeClass(statusMeta.tone)}>
                                {statusMeta.label}
                              </span>
                            </td>
                            <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                              {formatDateTime(req.created_at)}
                            </td>
                            <td className="px-3 py-3">
                              {req.status === "pending" ? (
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <input
                                    aria-label="审核备注"
                                    className={INLINE_INPUT_CLASS}
                                    placeholder="审核备注（选填）"
                                    value={notesByKey[key] ?? ""}
                                    onChange={(e) => setNote(key, e.target.value)}
                                  />
                                  <AppleButton
                                    variant="primary"
                                    size="sm"
                                    disabled={busyKey === key}
                                    data-testid={`approve-promotion-${req.id}`}
                                    onClick={() => void handlePromotionDecision(req, "approve")}
                                  >
                                    通过
                                  </AppleButton>
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    disabled={busyKey === key}
                                    data-testid={`reject-promotion-${req.id}`}
                                    onClick={() => void handlePromotionDecision(req, "reject")}
                                  >
                                    拒绝
                                  </AppleButton>
                                </div>
                              ) : (
                                <span className="text-[12px] text-[var(--apple-ink-secondary)]">
                                  {req.review_note ?? "—"}
                                </span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </AppleCard>
          ) : activeTab === "proposals" ? (
            <AppleCard data-testid="admin-proposals-queue">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
                  >
                    <FileCheck2 className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    题目修改建议
                  </h2>
                  <span className={consoleBadgeClass("neutral")}>{proposalTotal} 条</span>
                </div>
                <select
                  aria-label="按状态筛选修改建议"
                  className={SELECT_CLASS}
                  data-testid="admin-proposals-status-filter"
                  value={proposalStatus}
                  onChange={(e) => setProposalStatus(e.target.value as EditProposalStatus | "")}
                >
                  <option value="pending">待处理</option>
                  <option value="applied">已应用</option>
                  <option value="rejected">已拒绝</option>
                  <option value="withdrawn">已撤回</option>
                  <option value="">全部状态</option>
                </select>
              </div>

              {loading ? (
                <div className="text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载修改建议...
                </div>
              ) : proposals.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂无匹配的修改建议
                </div>
              ) : (
                <div className="space-y-3">
                  {proposals.map((prop) => {
                    const key = `prop:${prop.id}`;
                    const patchLines = formatPatchSummaryLines(prop.patch_json);
                    const statusMeta = proposalStatusMetaZh(prop.status);
                    return (
                      <div
                        key={prop.id}
                        data-testid={`admin-proposal-card-${prop.id}`}
                        className="space-y-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="apple-tabular font-mono text-[13px] font-bold text-[var(--apple-ink)]">
                              #{prop.id}
                            </span>
                            <Link
                              href={`/problems/${prop.problem_code}`}
                              className={`text-[14px] ${CONSOLE_LINK_CLASS}`}
                            >
                              <span className="font-mono">{prop.problem_code}</span> ·{" "}
                              {prop.problem_title}
                            </Link>
                            <span className={consoleBadgeClass("blue")}>
                              {EDIT_PROPOSAL_TYPE_ZH[prop.proposal_type]}
                            </span>
                            <span className={consoleBadgeClass(statusMeta.tone)}>
                              {statusMeta.label}
                            </span>
                          </div>
                          <span className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]">
                            {prop.origin_org_name ?? `机构 #${prop.origin_org_id}`} ·{" "}
                            {prop.proposed_by_username ?? `#${prop.proposed_by}`} ·{" "}
                            {formatDateTime(prop.created_at)}
                          </span>
                        </div>

                        <div className="text-[14px] font-semibold text-[var(--apple-ink)]">
                          {prop.summary}
                        </div>

                        <pre
                          data-testid={`proposal-patch-${prop.id}`}
                          className="max-h-48 overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] p-3 font-mono text-[12px] leading-relaxed text-[var(--apple-ink)]"
                        >
                          {patchLines.join("\n") || JSON.stringify(prop.patch_json, null, 2)}
                        </pre>

                        {prop.status === "pending" ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <input
                              aria-label="修改建议审核备注"
                              className={INLINE_INPUT_CLASS}
                              placeholder="审核备注（选填）"
                              value={notesByKey[key] ?? ""}
                              onChange={(e) => setNote(key, e.target.value)}
                            />
                            <AppleButton
                              variant="primary"
                              size="sm"
                              disabled={busyKey === key}
                              data-testid={`apply-proposal-${prop.id}`}
                              onClick={() => void handleProposalDecision(prop, "apply")}
                            >
                              应用修改
                            </AppleButton>
                            <AppleButton
                              variant="danger"
                              size="sm"
                              className={CONSOLE_DANGER_BTN_CLASS}
                              disabled={busyKey === key}
                              data-testid={`reject-proposal-${prop.id}`}
                              onClick={() => void handleProposalDecision(prop, "reject")}
                            >
                              拒绝
                            </AppleButton>
                          </div>
                        ) : (
                          <div
                            data-ui-meta
                            className="text-[13px] text-[var(--apple-ink-secondary)]"
                          >
                            审核人：{prop.reviewed_by_username ?? "—"} ·{" "}
                            {prop.review_note ?? "无备注"}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </AppleCard>
          ) : activeTab === "reports" ? (
            <AppleCard data-testid="admin-reports-queue">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
                  >
                    <Flag className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    数据报错
                  </h2>
                  <span className={consoleBadgeClass("neutral")}>{reportTotal} 条</span>
                </div>
                <select
                  aria-label="按状态筛选数据报错"
                  className={SELECT_CLASS}
                  data-testid="admin-reports-status-filter"
                  value={reportStatus}
                  onChange={(e) => setReportStatus(e.target.value as DataIssueReportStatus | "")}
                >
                  <option value="open">待处理</option>
                  <option value="downgraded">已退回草稿</option>
                  <option value="resolved">已解决</option>
                  <option value="dismissed">已驳回</option>
                  <option value="">全部状态</option>
                </select>
              </div>

              {loading ? (
                <div className="text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载数据报错...
                </div>
              ) : reports.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂无匹配的数据报错
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="px-3 py-2.5">ID</th>
                        <th className="px-3 py-2.5">题目</th>
                        <th className="px-3 py-2.5">测试数据包</th>
                        <th className="px-3 py-2.5">提交记录</th>
                        <th className="px-3 py-2.5">反馈人</th>
                        <th className="px-3 py-2.5">原因与详情</th>
                        <th className="px-3 py-2.5">状态</th>
                        <th className="px-3 py-2.5">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {reports.map((rep) => {
                        const key = `rep:${rep.id}`;
                        const statusMeta = reportStatusMetaZh(rep.status);
                        return (
                          <tr
                            key={rep.id}
                            data-testid={`admin-report-row-${rep.id}`}
                            className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                          >
                            <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                              #{rep.id}
                            </td>
                            <td className="px-3 py-3">
                              <Link
                                href={`/problems/${rep.problem_code}`}
                                className={CONSOLE_LINK_CLASS}
                              >
                                <span className="font-mono">{rep.problem_code}</span> ·{" "}
                                {rep.problem_title}
                              </Link>
                              <div className="mt-1.5 flex flex-wrap gap-1.5">
                                <span className={consoleBadgeClass("neutral")}>
                                  {problemStatusLabelZh(rep.problem_status)}
                                </span>
                                <span className={consoleBadgeClass("neutral")}>
                                  {visibilityLabelZh(rep.problem_visibility)}
                                </span>
                              </div>
                            </td>
                            <td className="px-3 py-3 font-mono text-[12px]">
                              <div className="text-[var(--apple-ink)]">
                                {rep.bundle_id ?? `#${rep.test_bundle_id}`}
                                {rep.bundle_version !== null ? ` v${rep.bundle_version}` : ""}
                              </div>
                              <div className="mt-1.5 flex flex-wrap gap-1.5">
                                {rep.bundle_provenance ? (
                                  <span className={consoleBadgeClass("neutral")}>
                                    {provenanceLabelZh(rep.bundle_provenance)}
                                  </span>
                                ) : null}
                                {rep.bundle_verified ? (
                                  <span className={consoleBadgeClass("green")}>已校验</span>
                                ) : null}
                              </div>
                            </td>
                            <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                              #{rep.submission_id}
                            </td>
                            <td className="px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                              <span className="font-mono text-[var(--apple-ink)]">
                                {rep.reporter_username ?? `#${rep.reporter_user_id}`}
                              </span>{" "}
                              ({reporterRoleLabelZh(rep.reporter_role)})
                            </td>
                            <td className="max-w-[260px] px-3 py-3">
                              <span className={consoleBadgeClass("orange", "mb-1.5")}>
                                {DATA_ISSUE_REASON_ZH[rep.reason_category]}
                              </span>
                              <div className="text-[13px] text-[var(--apple-ink)]">
                                {rep.description}
                              </div>
                            </td>
                            <td className="px-3 py-3">
                              <span className={consoleBadgeClass(statusMeta.tone)}>
                                {statusMeta.label}
                              </span>
                            </td>
                            <td className="px-3 py-3">
                              {rep.status === "open" ? (
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <input
                                    aria-label="处理备注"
                                    className={INLINE_INPUT_CLASS}
                                    placeholder="处理备注（选填）"
                                    value={notesByKey[key] ?? ""}
                                    onChange={(e) => setNote(key, e.target.value)}
                                  />
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    disabled={busyKey === key}
                                    data-testid={`downgrade-report-${rep.id}`}
                                    onClick={() => void handleReportTriage(rep, "downgrade")}
                                  >
                                    退回草稿
                                  </AppleButton>
                                  <AppleButton
                                    variant="primary"
                                    size="sm"
                                    disabled={busyKey === key}
                                    data-testid={`resolve-report-${rep.id}`}
                                    onClick={() => void handleReportTriage(rep, "resolve")}
                                  >
                                    标记解决
                                  </AppleButton>
                                  <AppleButton
                                    variant="secondary"
                                    size="sm"
                                    disabled={busyKey === key}
                                    data-testid={`dismiss-report-${rep.id}`}
                                    onClick={() => void handleReportTriage(rep, "dismiss")}
                                  >
                                    驳回
                                  </AppleButton>
                                </div>
                              ) : (
                                <span className="text-[12px] text-[var(--apple-ink-secondary)]">
                                  {rep.resolution_note ?? "—"}
                                </span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </AppleCard>
          ) : (
            <AppleCard data-testid="admin-stewardship-section">
              <div className="mb-4 flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                >
                  <Globe className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  平台公共题目
                </h2>
                <span className={consoleBadgeClass("neutral")}>{publicTotal} 题</span>
              </div>

              {loading ? (
                <div className="text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载平台公共题目...
                </div>
              ) : publicProblems.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂无平台公共题目
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="px-3 py-2.5">题号</th>
                        <th className="px-3 py-2.5">标题</th>
                        <th className="px-3 py-2.5">状态</th>
                        <th className="px-3 py-2.5">来源</th>
                        <th className="px-3 py-2.5">AC / 总提交</th>
                        <th className="px-3 py-2.5">维护操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {publicProblems.map((prob) => {
                        const rejudgeKey = `rejudge:${prob.problem_code}`;
                        const demoteKey = `demote:${prob.problem_code}`;
                        return (
                          <tr
                            key={prob.id}
                            data-testid={`stewardship-row-${prob.problem_code}`}
                            className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                          >
                            <td className="px-3 py-3 font-mono font-bold text-[var(--apple-ink)]">
                              {prob.problem_code}
                            </td>
                            <td className="px-3 py-3">
                              <Link
                                href={`/problems/${prob.problem_code}`}
                                className={CONSOLE_LINK_CLASS}
                              >
                                {prob.title}
                              </Link>
                            </td>
                            <td className="px-3 py-3">
                              <span
                                className={consoleBadgeClass(
                                  prob.status === "published" ? "green" : "orange",
                                )}
                              >
                                {problemStatusLabelZh(prob.status)}
                              </span>
                            </td>
                            <td className="apple-tabular px-3 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                              {prob.origin_org_id !== null ? `机构 #${prob.origin_org_id}` : "平台"}
                            </td>
                            <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink)]">
                              {prob.accepted_count} / {prob.submission_count}
                            </td>
                            <td className="px-3 py-3">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  disabled={busyKey === rejudgeKey || !prob.has_test_bundle}
                                  data-testid={`gov-rejudge-${prob.problem_code}`}
                                  onClick={() => void handleRejudgePractice(prob)}
                                >
                                  {busyKey === rejudgeKey ? "排队中..." : "重测练习提交"}
                                </AppleButton>
                                {prob.origin_org_id !== null ? (
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    disabled={busyKey === demoteKey}
                                    data-testid={`gov-demote-${prob.problem_code}`}
                                    onClick={() => void handleDemoteProblem(prob)}
                                  >
                                    降级为机构私有
                                  </AppleButton>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </AppleCard>
          )}
        </motion.div>
      </AnimatePresence>
    </motion.div>
  );
}
