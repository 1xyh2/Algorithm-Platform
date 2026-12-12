"use client";

import { motion } from "motion/react";
import {
  Archive,
  Download,
  FileSearch,
  Flag,
  Gauge,
  KeyRound,
  RefreshCw,
  ScrollText,
  Upload,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_LINK_CLASS,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  createOrgExport,
  downloadOrgExportZip,
  fetchOrgAuditLogs,
  fetchOrgContext,
  fetchOrgDataIssueReports,
  fetchOrgEditProposals,
  fetchOrgExports,
  fetchOrgImportTokens,
  fetchOrgPromotionRequests,
  fetchOrgQuotas,
  getLocalizedApiError,
  isAbortError,
  triageOrgDataIssueReport,
  withdrawOrgEditProposal,
  withdrawOrgPromotionRequest,
} from "@/lib/api-client";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import { formatBytesCompact } from "@/lib/system-health-domain";
import type {
  AuditLogItem,
  DataIssueReasonCategory,
  DataIssueReportItem,
  DataIssueReportStatus,
  EditProposalItem,
  EditProposalStatus,
  EditProposalType,
  ImportApiTokenSummary,
  OrgContextResponse,
  OrgExportSummary,
  OrganizationQuotas,
  PromotionRequestItem,
  PromotionRequestStatus,
  UserRole,
} from "@/lib/types";

interface LoadedSettingsState {
  scopeKey: string;
  orgContext: OrgContextResponse;
  quotas: OrganizationQuotas;
  tokens: ImportApiTokenSummary[];
  exports: OrgExportSummary[];
  promotions: PromotionRequestItem[];
  proposals: EditProposalItem[];
  reports: DataIssueReportItem[];
}

interface LoadedAuditState {
  scopeKey: string;
  items: AuditLogItem[];
  total: number;
  page: number;
  pageSize: number;
}

const AUDIT_PAGE_SIZE = 20;

const INPUT_CLASS =
  "h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]";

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

function formatDateTime(raw: string | null): string {
  if (!raw) {
    return "—";
  }
  const normalized = raw.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(raw) ? raw : `${raw}Z`;
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) {
    return raw;
  }
  return parsed.toLocaleString("zh-CN");
}

function formatQuotaBytes(bytes: number | null): string {
  if (bytes === null) {
    return "无限制";
  }
  return formatBytesCompact(bytes);
}

function usagePercent(used: number, limit: number | null): number {
  if (limit === null || limit <= 0) {
    return 0;
  }
  return Math.min(100, Math.round((used / limit) * 100));
}

function orgStatusMetaZh(status: string): { label: string; tone: "green" | "orange" | "red" } {
  if (status === "active") return { label: "正常", tone: "green" };
  if (status === "suspended") return { label: "已暂停", tone: "orange" };
  return { label: "已归档", tone: "red" };
}

function exportStatusMetaZh(
  status: OrgExportSummary["status"],
): { label: string; tone: "green" | "orange" | "red" | "neutral" } {
  if (status === "ready") return { label: "可下载", tone: "green" };
  if (status === "failed") return { label: "失败", tone: "red" };
  if (status === "expired") return { label: "已过期", tone: "neutral" };
  if (status === "running") return { label: "生成中", tone: "orange" };
  return { label: "排队中", tone: "orange" };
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

function visibilityLabelZh(visibility: string): string {
  if (visibility === "platform_public") return "平台公开";
  if (visibility === "org_only") return "仅机构可见";
  return "仅创建者可见";
}

function problemStatusLabelZh(status: string): string {
  if (status === "published") return "已发布";
  if (status === "draft") return "草稿";
  if (status === "archived") return "已归档";
  return status;
}

function actorRoleLabelZh(role: string): string {
  return ROLE_LABELS_ZH[role as UserRole] ?? role;
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function OrgSettingsView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `org:acting:${actingOrgId}`
      : "org:none"
    : `org:native:${user.org_id ?? "none"}`;

  const [loaded, setLoaded] = useState<LoadedSettingsState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [auditState, setAuditState] = useState<LoadedAuditState | null>(null);
  const [loadingAudit, setLoadingAudit] = useState(true);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [auditActionInput, setAuditActionInput] = useState("");
  const [auditTargetTypeInput, setAuditTargetTypeInput] = useState("");
  const [appliedAction, setAppliedAction] = useState("");
  const [appliedTargetType, setAppliedTargetType] = useState("");
  const [auditPage, setAuditPage] = useState(1);

  const [creatingExport, setCreatingExport] = useState(false);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);
  const [governanceBusyKey, setGovernanceBusyKey] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const governanceEnabled = isFeatureEnabled("problemGovernance");

  const scopeEpochRef = useRef(0);
  const settingsReqRef = useRef(0);
  const auditReqRef = useRef(0);
  const settingsCtrlRef = useRef<AbortController | null>(null);
  const auditCtrlRef = useRef<AbortController | null>(null);
  const exportCreateCtrlRef = useRef<AbortController | null>(null);
  const exportDownloadCtrlRef = useRef<AbortController | null>(null);
  const governanceCtrlRef = useRef<AbortController | null>(null);

  const abortAll = useCallback(() => {
    settingsCtrlRef.current?.abort();
    settingsCtrlRef.current = null;
    auditCtrlRef.current?.abort();
    auditCtrlRef.current = null;
    exportCreateCtrlRef.current?.abort();
    exportCreateCtrlRef.current = null;
    exportDownloadCtrlRef.current?.abort();
    exportDownloadCtrlRef.current = null;
    governanceCtrlRef.current?.abort();
    governanceCtrlRef.current = null;
  }, []);

  const loadSettings = useCallback(
    async (options?: { preserveVisible?: boolean }) => {
      settingsCtrlRef.current?.abort();
      const requestId = ++settingsReqRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      settingsCtrlRef.current = controller;
      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        const [orgContext, quotas, tokensRes, exportsRes, promotionsRes, proposalsRes, reportsRes] =
          await Promise.all([
            fetchOrgContext(targetOrgId, controller.signal),
            fetchOrgQuotas(targetOrgId, controller.signal),
            fetchOrgImportTokens(targetOrgId, controller.signal),
            fetchOrgExports(targetOrgId, controller.signal),
            governanceEnabled
              ? fetchOrgPromotionRequests({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
            governanceEnabled
              ? fetchOrgEditProposals({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
            governanceEnabled
              ? fetchOrgDataIssueReports({ page_size: 20 }, targetOrgId, controller.signal)
              : Promise.resolve({ items: [], total: 0, page: 1, page_size: 20 }),
          ]);
        if (
          controller.signal.aborted ||
          requestId !== settingsReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({
          scopeKey,
          orgContext,
          quotas,
          tokens: tokensRes.items,
          exports: exportsRes.items,
          promotions: promotionsRes.items,
          proposals: proposalsRes.items,
          reports: reportsRes.items,
        });
        setLoading(false);
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== settingsReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(getLocalizedApiError(err, "机构设置加载失败"));
        setLoading(false);
      }
    },
    [governanceEnabled, needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  const loadAuditLogs = useCallback(
    async (page: number, action: string, targetType: string) => {
      auditCtrlRef.current?.abort();
      const requestId = ++auditReqRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setAuditState(null);
        setAuditError(null);
        setLoadingAudit(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      auditCtrlRef.current = controller;
      setLoadingAudit(true);
      setAuditError(null);

      try {
        const res = await fetchOrgAuditLogs(
          {
            action: action || undefined,
            target_type: targetType || undefined,
            page,
            page_size: AUDIT_PAGE_SIZE,
          },
          targetOrgId,
          controller.signal,
        );
        if (
          controller.signal.aborted ||
          requestId !== auditReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setAuditState({
          scopeKey,
          items: res.items,
          total: res.total,
          page: res.page,
          pageSize: res.page_size,
        });
        setLoadingAudit(false);
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== auditReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setAuditError(getLocalizedApiError(err, "审计日志加载失败"));
        setLoadingAudit(false);
      }
    },
    [needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAll();
    setLoaded(null);
    setAuditState(null);
    setCreatingExport(false);
    setDownloadingExportId(null);
    setGovernanceBusyKey(null);
    setActionError(null);
    setStatusMessage(null);
    setAuditActionInput("");
    setAuditTargetTypeInput("");
    setAppliedAction("");
    setAppliedTargetType("");
    setAuditPage(1);
    return () => {
      abortAll();
    };
  }, [abortAll, scopeKey]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    void loadAuditLogs(auditPage, appliedAction, appliedTargetType);
  }, [appliedAction, appliedTargetType, auditPage, loadAuditLogs]);

  const visibleSettings = loaded?.scopeKey === scopeKey ? loaded : null;
  const visibleAudit = auditState?.scopeKey === scopeKey ? auditState : null;

  const hasPendingExport = Boolean(
    visibleSettings?.exports.some((item) => item.status === "queued" || item.status === "running"),
  );

  useEffect(() => {
    if (!hasPendingExport) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadSettings({ preserveVisible: true });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [hasPendingExport, loadSettings]);

  const handleCreateExport = async () => {
    exportCreateCtrlRef.current?.abort();
    const controller = new AbortController();
    exportCreateCtrlRef.current = controller;
    setCreatingExport(true);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      const created = await createOrgExport(targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`已创建数据导出任务 ${created.public_id.slice(0, 8)}，生成后 24 小时内可下载`);
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "创建数据导出任务失败"));
    } finally {
      if (exportCreateCtrlRef.current === controller) {
        exportCreateCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setCreatingExport(false);
        }
      }
    }
  };

  const handleDownloadExport = async (exp: OrgExportSummary) => {
    exportDownloadCtrlRef.current?.abort();
    const controller = new AbortController();
    exportDownloadCtrlRef.current = controller;
    setDownloadingExportId(exp.public_id);
    setActionError(null);
    const epoch = scopeEpochRef.current;
    try {
      const { blob, filename } = await downloadOrgExportZip(
        exp.public_id,
        targetOrgId,
        controller.signal,
      );
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      triggerBlobDownload(blob, filename);
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "下载导出包失败"));
    } finally {
      if (exportDownloadCtrlRef.current === controller) {
        exportDownloadCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setDownloadingExportId(null);
        }
      }
    }
  };

  const handleAuditFilterSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setAuditPage(1);
    setAppliedAction(auditActionInput.trim());
    setAppliedTargetType(auditTargetTypeInput.trim());
  };

  const handleAuditFilterReset = () => {
    setAuditActionInput("");
    setAuditTargetTypeInput("");
    setAppliedAction("");
    setAppliedTargetType("");
    setAuditPage(1);
  };

  const handleWithdrawPromotion = async (req: PromotionRequestItem) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `promo:${req.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await withdrawOrgPromotionRequest(req.id, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`已撤回 ${req.problem_code} 的公开题库审核申请 #${req.id}`);
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "撤回申请失败"));
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  const handleWithdrawProposal = async (prop: EditProposalItem) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `prop:${prop.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await withdrawOrgEditProposal(prop.id, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`已撤回 ${prop.problem_code} 的修改建议 #${prop.id}`);
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "撤回修改建议失败"));
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  const handleOrgReportTriage = async (
    rep: DataIssueReportItem,
    action: "downgrade" | "resolve" | "dismiss",
  ) => {
    governanceCtrlRef.current?.abort();
    const controller = new AbortController();
    governanceCtrlRef.current = controller;
    const key = `rep:${rep.id}`;
    setGovernanceBusyKey(key);
    setActionError(null);
    setStatusMessage(null);
    const epoch = scopeEpochRef.current;
    try {
      await triageOrgDataIssueReport(rep.id, action, null, targetOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(
        action === "downgrade"
          ? `已根据报错 #${rep.id} 将 ${rep.problem_code} 退回草稿`
          : action === "resolve"
            ? `已将报错 #${rep.id} 标记为已解决`
            : `已驳回报错 #${rep.id}`,
      );
      await loadSettings({ preserveVisible: true });
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      await loadAuditLogs(auditPage, appliedAction, appliedTargetType);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "处理数据报错失败"));
    } finally {
      if (governanceCtrlRef.current === controller) {
        governanceCtrlRef.current = null;
        if (epoch === scopeEpochRef.current) {
          setGovernanceBusyKey(null);
        }
      }
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard />;
  }

  const quotas = visibleSettings?.quotas ?? null;
  const org = visibleSettings?.orgContext.organization ?? null;
  const orgStatus = org ? orgStatusMetaZh(org.status) : null;
  const totalAuditPages = visibleAudit
    ? Math.max(1, Math.ceil(visibleAudit.total / visibleAudit.pageSize))
    : 1;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="org-settings-view"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            设置与审计
          </h1>
          {org ? <span className={consoleBadgeClass("blue")}>{org.name}</span> : null}
          {orgStatus ? (
            <span
              className={consoleBadgeClass(orgStatus.tone)}
              data-testid="org-settings-status-badge"
            >
              {orgStatus.label}
            </span>
          ) : null}
        </div>
      </div>

      {error || actionError ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {actionError ?? error}
        </div>
      ) : null}

      {statusMessage ? (
        <div
          role="status"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
        >
          {statusMessage}
        </div>
      ) : null}

      <AppleCard data-testid="org-quotas-section">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <Gauge className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              资源配额与实时用量
            </h2>
          </div>
          <AppleButton
            variant="secondary"
            size="sm"
            disabled={loading}
            onClick={() => void loadSettings({ preserveVisible: true })}
          >
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
            <span>刷新</span>
          </AppleButton>
        </div>

        {loading || !quotas ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载配额数据...</div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {[
              {
                key: "students",
                label: "学生名额",
                used: quotas.students_count,
                limit: quotas.max_students,
                display: `${quotas.students_count} / ${quotas.max_students ?? "无限制"}`,
              },
              {
                key: "teachers",
                label: "教师名额",
                used: quotas.teachers_count,
                limit: quotas.max_teachers,
                display: `${quotas.teachers_count} / ${quotas.max_teachers ?? "无限制"}`,
              },
              {
                key: "classes",
                label: "班级数量",
                used: quotas.classes_count,
                limit: quotas.max_classes,
                display: `${quotas.classes_count} / ${quotas.max_classes ?? "无限制"}`,
              },
              {
                key: "storage",
                label: "存储空间",
                used: quotas.storage_used_bytes,
                limit: quotas.max_storage_bytes,
                display: `${formatQuotaBytes(quotas.storage_used_bytes)} / ${formatQuotaBytes(quotas.max_storage_bytes)}`,
              },
              {
                key: "judge",
                label: "评测并发",
                used: quotas.active_judge_inflight,
                limit: quotas.max_concurrent_submissions,
                display: `${quotas.active_judge_inflight} / ${quotas.max_concurrent_submissions ?? "无限制"}`,
              },
              {
                key: "low",
                label: "低优任务并发",
                used: quotas.active_low_inflight,
                limit: quotas.max_low_inflight,
                display: `${quotas.active_low_inflight} / ${quotas.max_low_inflight ?? "无限制"}`,
              },
            ].map((item) => {
              const pct = usagePercent(item.used, item.limit);
              const barColor =
                pct >= 95
                  ? "bg-[var(--apple-red)]"
                  : pct >= 80
                    ? "bg-[var(--apple-orange)]"
                    : "bg-[var(--apple-blue)]";
              return (
                <div
                  key={item.key}
                  data-testid={`org-quota-${item.key}`}
                  className="rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
                >
                  <div className="text-[12px] font-medium text-[var(--apple-ink-secondary)]">
                    {item.label}
                  </div>
                  <div className="apple-tabular mt-1.5 font-mono text-[16px] font-semibold text-[var(--apple-ink)]">
                    {item.display}
                  </div>
                  <div
                    aria-hidden="true"
                    className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--apple-surface-tertiary)]"
                  >
                    <div
                      className={`h-full rounded-full transition-all ${barColor}`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </AppleCard>

      <AppleCard data-testid="org-exports-section">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
            >
              <Archive className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              机构数据导出
            </h2>
            <span className={consoleBadgeClass("neutral")}>24 小时有效</span>
          </div>
          <AppleButton
            variant="primary"
            size="md"
            disabled={creatingExport || loading || org?.status !== "active"}
            data-testid="org-export-create-btn"
            onClick={() => void handleCreateExport()}
          >
            <Download className="h-4 w-4" strokeWidth={1.8} />
            <span>{creatingExport ? "排队中..." : "生成数据导出包"}</span>
          </AppleButton>
        </div>

        {loading || !visibleSettings ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载导出记录...</div>
        ) : visibleSettings.exports.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂未生成数据导出包
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table
              className="w-full border-collapse text-left text-[13px]"
              data-testid="org-exports-table"
            >
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3 py-2.5 whitespace-nowrap">导出编号</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">大小</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">校验摘要</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">创建时间</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">过期时间</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                </tr>
              </thead>
              <tbody>
                {visibleSettings.exports.map((exp) => {
                  const statusMeta = exportStatusMetaZh(exp.status);
                  return (
                    <tr
                      key={exp.public_id}
                      data-testid={`org-export-row-${exp.public_id}`}
                      className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink)]">
                        {exp.public_id.slice(0, 8)}
                      </td>
                      <td className="px-3 py-3">
                        <span
                          className={consoleBadgeClass(statusMeta.tone)}
                          data-testid={`org-export-status-${exp.public_id}`}
                        >
                          {statusMeta.label}
                        </span>
                      </td>
                      <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                        {exp.size_bytes !== null ? formatBytesCompact(exp.size_bytes) : "—"}
                      </td>
                      <td
                        className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]"
                        title={exp.sha256 ?? undefined}
                      >
                        {exp.sha256 ? `${exp.sha256.slice(0, 12)}…` : "—"}
                      </td>
                      <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                        {formatDateTime(exp.created_at)}
                      </td>
                      <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                        {formatDateTime(exp.expires_at)}
                      </td>
                      <td className="px-3 py-3">
                        {exp.status === "ready" ? (
                          <AppleButton
                            variant="primary"
                            size="sm"
                            disabled={downloadingExportId === exp.public_id}
                            data-testid={`org-export-download-${exp.public_id}`}
                            onClick={() => void handleDownloadExport(exp)}
                          >
                            <Download className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>
                              {downloadingExportId === exp.public_id ? "下载中..." : "下载导出包"}
                            </span>
                          </AppleButton>
                        ) : exp.status === "failed" ? (
                          <span className={`text-[12px] ${CONSOLE_ERROR_TEXT_CLASS}`}>
                            {exp.error_message ?? "导出失败"}
                          </span>
                        ) : (
                          <span className="text-[var(--apple-ink-secondary)]">—</span>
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

      <AppleCard data-testid="org-settings-tokens-section">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
            >
              <KeyRound className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              导入令牌
            </h2>
            <span className={consoleBadgeClass("neutral")}>
              {visibleSettings?.tokens.length ?? 0} 个
            </span>
          </div>
          <Link
            href="/org/import-tokens"
            className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
          >
            管理导入令牌
          </Link>
        </div>

        {loading || !visibleSettings ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载导入令牌...</div>
        ) : visibleSettings.tokens.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂未签发导入令牌
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3 py-2.5">名称</th>
                  <th className="px-3 py-2.5">令牌前缀</th>
                  <th className="px-3 py-2.5">默认可见范围</th>
                  <th className="px-3 py-2.5">状态</th>
                  <th className="px-3 py-2.5">最近使用</th>
                </tr>
              </thead>
              <tbody>
                {visibleSettings.tokens.slice(0, 5).map((tok) => (
                  <tr
                    key={tok.id}
                    className="border-b border-[var(--apple-glass-border)] last:border-b-0"
                  >
                    <td className="max-w-[260px] break-all px-3 py-3 font-medium text-[var(--apple-ink)] [overflow-wrap:anywhere]">
                      {tok.name}
                    </td>
                    <td className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                      {tok.token_prefix}…
                    </td>
                    <td className="px-3 py-3">
                      <span className={consoleBadgeClass("neutral")}>
                        {visibilityLabelZh(tok.default_visibility)}
                      </span>
                    </td>
                    <td className="px-3 py-3">
                      <span
                        className={consoleBadgeClass(
                          tok.status === "active"
                            ? "green"
                            : tok.status === "expired"
                              ? "orange"
                              : "red",
                        )}
                      >
                        {tok.status === "active"
                          ? "生效中"
                          : tok.status === "expired"
                            ? "已过期"
                            : "已吊销"}
                      </span>
                    </td>
                    <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                      {tok.last_used_at ? formatDateTime(tok.last_used_at) : "尚未使用"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>

      {governanceEnabled ? (
        <>
          <AppleCard data-testid="org-promotions-section">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                >
                  <Upload className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  公开题库审核申请
                </h2>
                <span className={consoleBadgeClass("neutral")}>
                  {visibleSettings?.promotions.length ?? 0} 条
                </span>
              </div>
              <Link
                href="/teach/problems"
                className="inline-flex h-8 items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)]"
              >
                前往题库管理
              </Link>
            </div>

            {loading || !visibleSettings ? (
              <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载审核申请...</div>
            ) : visibleSettings.promotions.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                暂无公开题库审核申请
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table
                  className="w-full border-collapse text-left text-[13px]"
                  data-testid="org-promotions-table"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3 py-2.5">ID</th>
                      <th className="px-3 py-2.5">题目</th>
                      <th className="px-3 py-2.5">申请人</th>
                      <th className="px-3 py-2.5">状态</th>
                      <th className="px-3 py-2.5">备注</th>
                      <th className="px-3 py-2.5">提交时间</th>
                      <th className="px-3 py-2.5">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.promotions.map((req) => {
                      const statusMeta = promotionStatusMetaZh(req.status);
                      return (
                        <tr
                          key={req.id}
                          data-testid={`org-promotion-row-${req.id}`}
                          className="border-b border-[var(--apple-glass-border)] last:border-b-0"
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
                          <td className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                            {req.requested_by_username ?? `#${req.requested_by}`}
                          </td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass(statusMeta.tone)}>
                              {statusMeta.label}
                            </span>
                          </td>
                          <td className="px-3 py-3 text-[var(--apple-ink-secondary)]">
                            {req.review_note ?? req.request_note ?? "—"}
                          </td>
                          <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                            {formatDateTime(req.created_at)}
                          </td>
                          <td className="px-3 py-3">
                            {req.status === "pending" ? (
                              <AppleButton
                                variant="danger"
                                size="sm"
                                className={CONSOLE_DANGER_BTN_CLASS}
                                disabled={governanceBusyKey === `promo:${req.id}`}
                                data-testid={`org-withdraw-promotion-${req.id}`}
                                onClick={() => void handleWithdrawPromotion(req)}
                              >
                                撤回
                              </AppleButton>
                            ) : (
                              <span className="text-[var(--apple-ink-secondary)]">—</span>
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

          <AppleCard data-testid="org-proposals-section">
            <div className="mb-4 flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
              >
                <FileSearch className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                公共题库修改建议
              </h2>
              <span className={consoleBadgeClass("neutral")}>
                {visibleSettings?.proposals.length ?? 0} 条
              </span>
            </div>

            {loading || !visibleSettings ? (
              <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载修改建议...</div>
            ) : visibleSettings.proposals.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                暂无公共题库修改建议
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table
                  className="w-full border-collapse text-left text-[13px]"
                  data-testid="org-proposals-table"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3 py-2.5">ID</th>
                      <th className="px-3 py-2.5">题目</th>
                      <th className="px-3 py-2.5">类型</th>
                      <th className="px-3 py-2.5">摘要</th>
                      <th className="px-3 py-2.5">状态</th>
                      <th className="px-3 py-2.5">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.proposals.map((prop) => {
                      const statusMeta = proposalStatusMetaZh(prop.status);
                      return (
                        <tr
                          key={prop.id}
                          data-testid={`org-proposal-row-${prop.id}`}
                          className="border-b border-[var(--apple-glass-border)] last:border-b-0"
                        >
                          <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                            #{prop.id}
                          </td>
                          <td className="px-3 py-3 font-mono font-medium text-[var(--apple-ink)]">
                            {prop.problem_code}
                          </td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass("blue")}>
                              {EDIT_PROPOSAL_TYPE_ZH[prop.proposal_type]}
                            </span>
                          </td>
                          <td className="px-3 py-3 text-[var(--apple-ink)]">{prop.summary}</td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass(statusMeta.tone)}>
                              {statusMeta.label}
                            </span>
                          </td>
                          <td className="px-3 py-3">
                            {prop.status === "pending" ? (
                              <AppleButton
                                variant="danger"
                                size="sm"
                                className={CONSOLE_DANGER_BTN_CLASS}
                                disabled={governanceBusyKey === `prop:${prop.id}`}
                                data-testid={`org-withdraw-proposal-${prop.id}`}
                                onClick={() => void handleWithdrawProposal(prop)}
                              >
                                撤回
                              </AppleButton>
                            ) : (
                              <span className="text-[12px] text-[var(--apple-ink-secondary)]">
                                {prop.review_note ?? "—"}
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

          <AppleCard data-testid="org-data-reports-section">
            <div className="mb-4 flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
              >
                <Flag className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                机构数据报错
              </h2>
              <span className={consoleBadgeClass("neutral")}>
                {visibleSettings?.reports.length ?? 0} 条
              </span>
            </div>

            {loading || !visibleSettings ? (
              <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载数据报错...</div>
            ) : visibleSettings.reports.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                暂无机构题目数据报错
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table
                  className="w-full border-collapse text-left text-[13px]"
                  data-testid="org-data-reports-table"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3 py-2.5">ID</th>
                      <th className="px-3 py-2.5">题目</th>
                      <th className="px-3 py-2.5">提交记录</th>
                      <th className="px-3 py-2.5">原因</th>
                      <th className="px-3 py-2.5">详情</th>
                      <th className="px-3 py-2.5">状态</th>
                      <th className="px-3 py-2.5">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleSettings.reports.map((rep) => {
                      const statusMeta = reportStatusMetaZh(rep.status);
                      return (
                        <tr
                          key={rep.id}
                          data-testid={`org-report-row-${rep.id}`}
                          className="border-b border-[var(--apple-glass-border)] last:border-b-0"
                        >
                          <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                            #{rep.id}
                          </td>
                          <td className="px-3 py-3">
                            <span className="font-mono font-medium text-[var(--apple-ink)]">
                              {rep.problem_code}
                            </span>{" "}
                            <span className={consoleBadgeClass("neutral")}>
                              {problemStatusLabelZh(rep.problem_status)}
                            </span>
                          </td>
                          <td className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                            #{rep.submission_id}
                          </td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass("orange")}>
                              {DATA_ISSUE_REASON_ZH[rep.reason_category]}
                            </span>
                          </td>
                          <td className="max-w-[260px] px-3 py-3 text-[var(--apple-ink)]">
                            {rep.description}
                          </td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass(statusMeta.tone)}>
                              {statusMeta.label}
                            </span>
                          </td>
                          <td className="px-3 py-3">
                            {rep.status === "open" ? (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <AppleButton
                                  variant="danger"
                                  size="sm"
                                  className={CONSOLE_DANGER_BTN_CLASS}
                                  disabled={governanceBusyKey === `rep:${rep.id}`}
                                  data-testid={`org-downgrade-report-${rep.id}`}
                                  onClick={() => void handleOrgReportTriage(rep, "downgrade")}
                                >
                                  退回草稿
                                </AppleButton>
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  disabled={governanceBusyKey === `rep:${rep.id}`}
                                  data-testid={`org-resolve-report-${rep.id}`}
                                  onClick={() => void handleOrgReportTriage(rep, "resolve")}
                                >
                                  标记解决
                                </AppleButton>
                                <AppleButton
                                  variant="secondary"
                                  size="sm"
                                  disabled={governanceBusyKey === `rep:${rep.id}`}
                                  data-testid={`org-dismiss-report-${rep.id}`}
                                  onClick={() => void handleOrgReportTriage(rep, "dismiss")}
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
        </>
      ) : null}

      <AppleCard data-testid="org-audit-logs-section">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
            >
              <ScrollText className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              机构审计日志
            </h2>
            <span className={consoleBadgeClass("neutral")}>只读</span>
          </div>
        </div>

        <form
          className="mb-4 grid grid-cols-1 items-end gap-3 md:grid-cols-3"
          onSubmit={handleAuditFilterSubmit}
        >
          <div className="space-y-1.5">
            <label
              htmlFor="org-audit-action-filter"
              className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
            >
              操作标识
            </label>
            <input
              id="org-audit-action-filter"
              className={`${INPUT_CLASS} font-mono`}
              placeholder="输入操作编码"
              value={auditActionInput}
              onChange={(e) => setAuditActionInput(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <label
              htmlFor="org-audit-target-type-filter"
              className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
            >
              目标类型
            </label>
            <input
              id="org-audit-target-type-filter"
              className={`${INPUT_CLASS} font-mono`}
              placeholder="输入目标类型"
              value={auditTargetTypeInput}
              onChange={(e) => setAuditTargetTypeInput(e.target.value)}
            />
          </div>
          <div className="flex items-center gap-2">
            <AppleButton type="submit" variant="primary" size="md" className="!h-9">
              筛选
            </AppleButton>
            <AppleButton variant="secondary" size="md" className="!h-9" onClick={handleAuditFilterReset}>
              重置
            </AppleButton>
          </div>
        </form>

        {auditError ? (
          <div
            role="alert"
            className={`mb-4 rounded-2xl px-4 py-3 text-[13px] font-medium ${CONSOLE_BANNER_TONES.red}`}
          >
            {auditError}
          </div>
        ) : null}

        {loadingAudit || !visibleAudit ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载审计日志...</div>
        ) : visibleAudit.items.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无匹配的审计记录
          </div>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table
                className="w-full border-collapse text-left text-[13px]"
                data-testid="org-audit-logs-table"
              >
                <thead>
                  <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                    <th className="px-3 py-2.5 whitespace-nowrap">时间</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">操作者</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">目标</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">详情摘要</th>
                    <th className="px-3 py-2.5 whitespace-nowrap">来源 IP</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleAudit.items.map((row) => (
                    <tr
                      key={row.id}
                      data-testid={`org-audit-row-${row.id}`}
                      className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]">
                        {formatDateTime(row.created_at)}
                      </td>
                      <td className="px-3 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-[var(--apple-ink)]">
                            {row.actor_username ?? `#${row.actor_user_id}`}
                          </span>
                          <span
                            className={consoleBadgeClass(
                              row.actor_role === "super_admin" ? "orange" : "neutral",
                            )}
                          >
                            {actorRoleLabelZh(row.actor_role)}
                          </span>
                        </div>
                      </td>
                      <td className="px-3 py-3 font-mono text-[12px] text-[var(--apple-ink)]">
                        {row.action}
                      </td>
                      <td className="px-3 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {row.target_type
                          ? `${row.target_type}${row.target_id ? `:${row.target_id}` : ""}`
                          : "—"}
                      </td>
                      <td
                        title={JSON.stringify(row.summary_json)}
                        className="max-w-[320px] px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)]"
                      >
                        {row.summary_json &&
                        typeof row.summary_json === "object" &&
                        !Array.isArray(row.summary_json) &&
                        Object.keys(row.summary_json).length > 0 ? (
                          <div className="flex flex-wrap gap-1.5">
                            {Object.entries(row.summary_json).map(([k, v]) => (
                              <span
                                key={k}
                                className="inline-flex max-w-full items-center gap-1 rounded-md border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-1.5 py-0.5 font-mono text-[11.5px]"
                              >
                                <span className="text-[var(--apple-ink-secondary)]">{k}:</span>
                                <span className="truncate text-[var(--apple-ink)]">
                                  {typeof v === "string" ? v : JSON.stringify(v)}
                                </span>
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="font-mono">{JSON.stringify(row.summary_json)}</span>
                        )}
                      </td>
                      <td className="apple-tabular px-3 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {row.ip_address ?? "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
              <span className="apple-tabular text-[13px] text-[var(--apple-ink-secondary)]">
                第 {visibleAudit.page} / {totalAuditPages} 页 · 共 {visibleAudit.total} 条
              </span>
              <div className="flex items-center gap-2">
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={visibleAudit.page <= 1 || loadingAudit}
                  onClick={() => setAuditPage((p) => Math.max(1, p - 1))}
                >
                  上一页
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={visibleAudit.page >= totalAuditPages || loadingAudit}
                  onClick={() => setAuditPage((p) => p + 1)}
                >
                  下一页
                </AppleButton>
              </div>
            </div>
          </>
        )}
      </AppleCard>
    </motion.div>
  );
}
