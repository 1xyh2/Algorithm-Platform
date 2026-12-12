"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  Archive,
  Building2,
  Download,
  Gauge,
  KeyRound,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  UserPlus,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  CredentialReceiptPanel,
  type ReceiptPayload,
} from "@/components/CredentialReceiptPanel";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import { formatDateTime } from "@/lib/console-format";
import {
  createAdminOrgAdmin,
  createAdminOrgExport,
  createAdminOrganization,
  disableAdminOrgAdmin,
  downloadAdminOrgExportZip,
  enableAdminOrgAdmin,
  fetchAdminOrgAdmins,
  fetchAdminOrgExports,
  fetchAdminOrganizationQuotas,
  fetchAdminOrganizations,
  getLocalizedApiError,
  isAbortError,
  resetAdminOrgAdminPassword,
  updateAdminOrgAdmin,
  updateAdminOrganization,
  updateAdminOrganizationQuotas,
  updateAdminOrganizationStatus,
} from "@/lib/api-client";
import { formatBytesCompact } from "@/lib/system-health-domain";
import type {
  OrgExportSummary,
  OrgStatus,
  OrganizationQuotas,
  OrganizationSummary,
  UpdateOrganizationQuotasPayload,
  UserSummary,
} from "@/lib/types";

const TIMEZONE_PRESETS = [
  { label: "北京/上海", value: "Asia/Shanghai" },
  { label: "东京", value: "Asia/Tokyo" },
  { label: "新加坡", value: "Asia/Singapore" },
  { label: "伦敦", value: "Europe/London" },
  { label: "纽约", value: "America/New_York" },
] as const;

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]";

function slugifyName(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
}

function orgStatusMetaZh(status: OrgStatus): { label: string; tone: "green" | "orange" | "red" } {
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

function parseOptionalNonNegInt(
  raw: string,
  label: string,
): { value: number | null; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { value: null, error: null };
  }
  if (!/^\d+$/.test(trimmed)) {
    return { value: null, error: `${label}须为非负整数，留空表示无限制。` };
  }
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(parsed) || parsed < 0) {
    return { value: null, error: `${label}超出允许范围。` };
  }
  return { value: parsed, error: null };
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

export function AdminOrgsView() {
  const {
    actingOrg,
    busy: contextBusy,
    error: shellError,
    enterOrg,
    exitOrg,
    refreshOrganizations,
  } = useActingOrg();

  const [includeArchived, setIncludeArchived] = useState(false);
  const [orgRows, setOrgRows] = useState<OrganizationSummary[]>([]);
  const [loadingOrgsList, setLoadingOrgsList] = useState(true);

  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [orgTimezone, setOrgTimezone] = useState("Asia/Shanghai");
  const [initAdminUsername, setInitAdminUsername] = useState("");
  const [initAdminDisplayName, setInitAdminDisplayName] = useState("");
  const [initAdminPassword, setInitAdminPassword] = useState("");

  const [editingOrgId, setEditingOrgId] = useState<number | null>(null);
  const [editOrgName, setEditOrgName] = useState("");
  const [editOrgTimezone, setEditOrgTimezone] = useState("");

  const [quotaModalOrg, setQuotaModalOrg] = useState<OrganizationSummary | null>(null);
  const [quotaData, setQuotaData] = useState<OrganizationQuotas | null>(null);
  const [loadingQuotaModal, setLoadingQuotaModal] = useState(false);
  const [quotaMaxStudents, setQuotaMaxStudents] = useState("");
  const [quotaMaxTeachers, setQuotaMaxTeachers] = useState("");
  const [quotaMaxClasses, setQuotaMaxClasses] = useState("");
  const [quotaMaxStorageBytes, setQuotaMaxStorageBytes] = useState("");
  const [quotaMaxConcurrentSubmissions, setQuotaMaxConcurrentSubmissions] = useState("");
  const [quotaMaxLowInflight, setQuotaMaxLowInflight] = useState("");
  const [savingQuotas, setSavingQuotas] = useState(false);

  const [exportsModalOrg, setExportsModalOrg] = useState<OrganizationSummary | null>(null);
  const [exportsList, setExportsList] = useState<OrgExportSummary[]>([]);
  const [loadingExportsModal, setLoadingExportsModal] = useState(false);
  const [creatingExport, setCreatingExport] = useState(false);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);

  const [orgAdmins, setOrgAdmins] = useState<UserSummary[]>([]);
  const [loadingAdmins, setLoadingAdmins] = useState(true);
  const [filterOrgId, setFilterOrgId] = useState<string>("");

  const [newAdminOrgId, setNewAdminOrgId] = useState<string>("");
  const [newAdminUsername, setNewAdminUsername] = useState("");
  const [newAdminDisplayName, setNewAdminDisplayName] = useState("");
  const [newAdminPassword, setNewAdminPassword] = useState("");

  const [editingAdminId, setEditingAdminId] = useState<number | null>(null);
  const [editAdminDisplayName, setEditAdminDisplayName] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<ReceiptPayload | null>(null);

  const orgsRequestIdRef = useRef(0);
  const adminsRequestIdRef = useRef(0);
  const exportsRequestIdRef = useRef(0);

  useEffect(() => {
    if (!quotaModalOrg && !exportsModalOrg) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setQuotaModalOrg(null);
        setExportsModalOrg(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [quotaModalOrg, exportsModalOrg]);

  const loadOrganizations = useCallback(
    async (withArchived: boolean, signal?: AbortSignal) => {
      const reqId = ++orgsRequestIdRef.current;
      setLoadingOrgsList(true);
      try {
        const list = await fetchAdminOrganizations({ includeArchived: withArchived, signal });
        if (signal?.aborted || reqId !== orgsRequestIdRef.current) {
          return;
        }
        setOrgRows(list);
      } catch (err: unknown) {
        if (signal?.aborted || reqId !== orgsRequestIdRef.current || isAbortError(err)) {
          return;
        }
        setActionError(getLocalizedApiError(err, "加载机构列表失败"));
      } finally {
        if (!signal?.aborted && reqId === orgsRequestIdRef.current) {
          setLoadingOrgsList(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadOrganizations(includeArchived, controller.signal);
    return () => controller.abort();
  }, [includeArchived, loadOrganizations]);

  const loadOrgAdmins = useCallback(async (orgIdFilter: number | null, signal?: AbortSignal) => {
    const reqId = ++adminsRequestIdRef.current;
    setLoadingAdmins(true);
    try {
      const list = await fetchAdminOrgAdmins(orgIdFilter, signal);
      if (signal?.aborted || reqId !== adminsRequestIdRef.current) {
        return;
      }
      setOrgAdmins(list);
    } catch (err: unknown) {
      if (signal?.aborted || reqId !== adminsRequestIdRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "加载机构管理员列表失败"));
    } finally {
      if (!signal?.aborted && reqId === adminsRequestIdRef.current) {
        setLoadingAdmins(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
    void loadOrgAdmins(
      parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null,
      controller.signal,
    );
    return () => controller.abort();
  }, [filterOrgId, loadOrgAdmins]);

  useEffect(() => {
    if (!newAdminOrgId && orgRows.length > 0) {
      setNewAdminOrgId(String(orgRows[0].id));
    }
  }, [orgRows, newAdminOrgId]);

  const loadAdminExports = useCallback(async (orgId: number, signal?: AbortSignal) => {
    const reqId = ++exportsRequestIdRef.current;
    try {
      const res = await fetchAdminOrgExports(orgId, signal);
      if (signal?.aborted || reqId !== exportsRequestIdRef.current) {
        return;
      }
      setExportsList(res.items);
    } catch (err: unknown) {
      if (signal?.aborted || reqId !== exportsRequestIdRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "加载导出记录失败"));
    } finally {
      if (!signal?.aborted && reqId === exportsRequestIdRef.current) {
        setLoadingExportsModal(false);
      }
    }
  }, []);

  const hasPendingAdminExport = Boolean(
    exportsModalOrg &&
      exportsList.some((item) => item.status === "queued" || item.status === "running"),
  );

  useEffect(() => {
    if (!exportsModalOrg || !hasPendingAdminExport) {
      return;
    }
    const orgId = exportsModalOrg.id;
    const timer = window.setInterval(() => {
      void loadAdminExports(orgId);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [exportsModalOrg, hasPendingAdminExport, loadAdminExports]);

  const syncAfterOrgMutation = async () => {
    await Promise.all([loadOrganizations(includeArchived), refreshOrganizations()]);
    const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
    await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
  };

  const handleCreateOrg = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrganization({
        name: orgName,
        slug: orgSlug,
        timezone: orgTimezone,
        initial_admin: {
          username: initAdminUsername,
          display_name: initAdminDisplayName,
          initial_password: initAdminPassword || null,
        },
      });
      setOrgName("");
      setOrgSlug("");
      setSlugTouched(false);
      setOrgTimezone("Asia/Shanghai");
      setInitAdminUsername("");
      setInitAdminDisplayName("");
      setInitAdminPassword("");
      setReceipt({
        title: `初始机构管理员凭据 · ${created.organization.name}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.organization.slug}-org-admin-credentials.csv`,
      });
      setStatusMessage(
        `已创建机构「${created.organization.name}」（${created.organization.slug}），初始管理员为 ${created.initial_admin.username}`,
      );
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "创建机构失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const startEditOrg = (org: OrganizationSummary) => {
    setEditingOrgId(org.id);
    setEditOrgName(org.name);
    setEditOrgTimezone(org.timezone);
    setActionError(null);
  };

  const handleSaveOrg = async (orgId: number) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await updateAdminOrganization(orgId, {
        name: editOrgName,
        timezone: editOrgTimezone,
      });
      setEditingOrgId(null);
      setStatusMessage(`已更新机构「${updated.name}」（${updated.timezone}）`);
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "更新机构失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleStatusTransition = async (org: OrganizationSummary, nextStatus: OrgStatus) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const res = await updateAdminOrganizationStatus(org.id, { status: nextStatus });
      const prevLabel = orgStatusMetaZh(res.previous_status).label;
      const nextLabel = orgStatusMetaZh(res.status).label;
      setStatusMessage(
        `已将「${org.name}」状态从${prevLabel}切换为${nextLabel}（吊销 ${res.revoked_sessions} 个会话，取消 ${res.cancelled_testcase_gen_jobs} 个排队任务）`,
      );
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "切换机构状态失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const openQuotaModal = async (org: OrganizationSummary) => {
    setQuotaModalOrg(org);
    setQuotaData(null);
    setLoadingQuotaModal(true);
    setActionError(null);
    try {
      const quotas = await fetchAdminOrganizationQuotas(org.id);
      setQuotaData(quotas);
      setQuotaMaxStudents(quotas.max_students === null ? "" : String(quotas.max_students));
      setQuotaMaxTeachers(quotas.max_teachers === null ? "" : String(quotas.max_teachers));
      setQuotaMaxClasses(quotas.max_classes === null ? "" : String(quotas.max_classes));
      setQuotaMaxStorageBytes(
        quotas.max_storage_bytes === null ? "" : String(quotas.max_storage_bytes),
      );
      setQuotaMaxConcurrentSubmissions(
        quotas.max_concurrent_submissions === null ? "" : String(quotas.max_concurrent_submissions),
      );
      setQuotaMaxLowInflight(
        quotas.max_low_inflight === null ? "" : String(quotas.max_low_inflight),
      );
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "加载机构配额失败"));
      setQuotaModalOrg(null);
    } finally {
      setLoadingQuotaModal(false);
    }
  };

  const handleSaveQuotas = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!quotaModalOrg) {
      return;
    }
    const students = parseOptionalNonNegInt(quotaMaxStudents, "学生上限");
    const teachers = parseOptionalNonNegInt(quotaMaxTeachers, "教师上限");
    const classes = parseOptionalNonNegInt(quotaMaxClasses, "班级上限");
    const storage = parseOptionalNonNegInt(quotaMaxStorageBytes, "存储上限（字节）");
    const concurrent = parseOptionalNonNegInt(quotaMaxConcurrentSubmissions, "评测并发上限");
    const lowInflight = parseOptionalNonNegInt(quotaMaxLowInflight, "低优任务并发上限");
    const firstErr =
      students.error ??
      teachers.error ??
      classes.error ??
      storage.error ??
      concurrent.error ??
      lowInflight.error;
    if (firstErr) {
      setActionError(firstErr);
      return;
    }

    const payload: UpdateOrganizationQuotasPayload = {
      max_students: students.value,
      max_teachers: teachers.value,
      max_classes: classes.value,
      max_storage_bytes: storage.value,
      max_concurrent_submissions: concurrent.value,
      max_low_inflight: lowInflight.value,
    };

    setSavingQuotas(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await updateAdminOrganizationQuotas(quotaModalOrg.id, payload);
      setQuotaData(updated);
      setStatusMessage(`已更新「${quotaModalOrg.name}」的资源配额`);
      setQuotaModalOrg(null);
      await syncAfterOrgMutation();
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "保存机构配额失败"));
    } finally {
      setSavingQuotas(false);
    }
  };

  const openExportsModal = async (org: OrganizationSummary) => {
    setExportsModalOrg(org);
    setExportsList([]);
    setLoadingExportsModal(true);
    setActionError(null);
    await loadAdminExports(org.id);
  };

  const handleCreateAdminExport = async () => {
    if (!exportsModalOrg) {
      return;
    }
    setCreatingExport(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrgExport(exportsModalOrg.id);
      setStatusMessage(
        `已为「${exportsModalOrg.name}」创建导出任务 ${created.public_id.slice(0, 8)}`,
      );
      await loadAdminExports(exportsModalOrg.id);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "创建机构导出任务失败"));
    } finally {
      setCreatingExport(false);
    }
  };

  const handleDownloadAdminExport = async (orgId: number, exp: OrgExportSummary) => {
    setDownloadingExportId(exp.public_id);
    setActionError(null);
    try {
      const { blob, filename } = await downloadAdminOrgExportZip(orgId, exp.public_id);
      triggerBlobDownload(blob, filename);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "下载导出包失败"));
    } finally {
      setDownloadingExportId(null);
    }
  };

  const handleCreateOrgAdmin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const targetOrgId = Number.parseInt(newAdminOrgId, 10);
    if (!Number.isInteger(targetOrgId) || targetOrgId <= 0) {
      setActionError("请先选择所属机构。");
      return;
    }
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createAdminOrgAdmin({
        org_id: targetOrgId,
        username: newAdminUsername,
        display_name: newAdminDisplayName,
        initial_password: newAdminPassword || null,
      });
      setNewAdminUsername("");
      setNewAdminDisplayName("");
      setNewAdminPassword("");
      setReceipt({
        title: `机构管理员凭据 · ${created.user.username}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`已创建机构管理员 ${created.user.username}`);
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "创建机构管理员失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveOrgAdmin = async (userId: number) => {
    setSubmitting(true);
    setActionError(null);
    try {
      await updateAdminOrgAdmin(userId, { display_name: editAdminDisplayName });
      setEditingAdminId(null);
      setStatusMessage("已更新机构管理员姓名");
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "更新机构管理员失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleResetOrgAdminPassword = async (admin: UserSummary) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetAdminOrgAdminPassword(admin.id);
      setReceipt({
        title: `重置密码凭据 · ${reset.username}`,
        subtitle: `已立即吊销 ${reset.revoked_sessions} 个活跃登录会话，请妥善保存新的临时密码。`,
        items: [
          {
            user_id: reset.user_id,
            username: reset.username,
            display_name: reset.display_name,
            role: reset.role,
            temporary_password: reset.temporary_password,
            must_change_password: reset.must_change_password,
          },
        ],
        csv: reset.credentials_csv,
        filename: `${reset.username}-reset-credentials.csv`,
      });
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "重置密码失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleOrgAdminStatus = async (admin: UserSummary) => {
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      if (admin.status === "active") {
        const res = await disableAdminOrgAdmin(admin.id);
        setStatusMessage(`已停用 ${admin.username}（已吊销 ${res.revoked_sessions} 个会话）`);
      } else {
        await enableAdminOrgAdmin(admin.id);
        setStatusMessage(`已重新启用 ${admin.username}`);
      }
      const parsedFilter = filterOrgId ? Number.parseInt(filterOrgId, 10) : null;
      await loadOrgAdmins(parsedFilter && Number.isInteger(parsedFilter) ? parsedFilter : null);
    } catch (err: unknown) {
      setActionError(getLocalizedApiError(err, "更新账号状态失败"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          机构管理
        </h1>
        <a href="#create-organization" className="inline-flex h-10 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[14px] font-medium text-white hover:bg-[var(--apple-blue-solid-hover)]">
          <Plus className="h-4 w-4" /> 创建机构
        </a>
      </div>

      {shellError || actionError ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {actionError ?? shellError}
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

      {receipt ? (
        <CredentialReceiptPanel receipt={receipt} onDismiss={() => setReceipt(null)} />
      ) : null}

      <AppleCard>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
            >
              <Building2 className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              机构列表
            </h2>
            <span className={consoleBadgeClass("neutral")}>{orgRows.length}</span>
          </div>
          <label className="inline-flex cursor-pointer items-center gap-2 rounded-full bg-[var(--apple-surface-secondary)] px-3 py-1.5 text-[13px] font-medium text-[var(--apple-ink)]">
            <input
              type="checkbox"
              checked={includeArchived}
              data-testid="admin-orgs-include-archived"
              onChange={(e) => setIncludeArchived(e.target.checked)}
              className="accent-[var(--apple-blue)]"
            />
            <span>包含已归档机构</span>
          </label>
        </div>

        {loadingOrgsList ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载机构列表...</div>
        ) : orgRows.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无符合条件的机构
          </div>
        ) : (
          <div className="@container/records max-h-[65dvh] overflow-auto">
            <table data-records="wide" className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3 py-2.5 whitespace-nowrap">ID</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">机构名称</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">机构标识</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">时区</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                </tr>
              </thead>
              <tbody>
                {orgRows.map((org) => {
                  const isActive = actingOrg?.id === org.id;
                  const isEditing = editingOrgId === org.id;
                  const statusMeta = orgStatusMetaZh(org.status);
                  return (
                    <tr
                      key={org.id}
                      data-testid={`admin-org-row-${org.slug}`}
                      className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td data-label="ID" className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.id}
                      </td>
                      <td data-cell="title" className="px-3 py-3 font-medium text-[var(--apple-ink)]">
                        {isEditing ? (
                          <input
                            aria-label="编辑机构名称"
                            className="h-8 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                            value={editOrgName}
                            onChange={(e) => setEditOrgName(e.target.value)}
                          />
                        ) : (
                          org.name
                        )}
                      </td>
                      <td data-label="标识" className="px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                        {org.slug}
                      </td>
                      <td data-label="时区" className="px-3 py-3 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                        {isEditing ? (
                          <input
                            aria-label="编辑机构时区"
                            className="h-8 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 font-mono text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                            value={editOrgTimezone}
                            onChange={(e) => setEditOrgTimezone(e.target.value)}
                          />
                        ) : (
                          org.timezone
                        )}
                      </td>
                      <td className="px-3 py-3">
                        <span
                          className={consoleBadgeClass(statusMeta.tone)}
                          data-testid={`admin-org-status-${org.slug}`}
                        >
                          {statusMeta.label}
                        </span>
                      </td>
                      <td data-cell="actions" className="px-3 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {isEditing ? (
                            <>
                              <AppleButton
                                variant="primary"
                                size="sm"
                                disabled={submitting}
                                onClick={() => void handleSaveOrg(org.id)}
                              >
                                保存
                              </AppleButton>
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                disabled={submitting}
                                onClick={() => setEditingOrgId(null)}
                              >
                                取消
                              </AppleButton>
                            </>
                          ) : (
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={submitting}
                              onClick={() => startEditOrg(org)}
                            >
                              <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>编辑</span>
                            </AppleButton>
                          )}
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={submitting}
                            data-testid={`org-quotas-btn-${org.slug}`}
                            onClick={() => void openQuotaModal(org)}
                          >
                            <Gauge className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>配额</span>
                          </AppleButton>
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={submitting}
                            data-testid={`org-exports-btn-${org.slug}`}
                            onClick={() => void openExportsModal(org)}
                          >
                            <Archive className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>导出</span>
                          </AppleButton>
                          {org.status !== "active" ? (
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-active`}
                              onClick={() => void handleStatusTransition(org, "active")}
                            >
                              启用
                            </AppleButton>
                          ) : null}
                          {org.status !== "suspended" ? (
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-suspended`}
                              onClick={() => void handleStatusTransition(org, "suspended")}
                            >
                              暂停
                            </AppleButton>
                          ) : null}
                          {org.status !== "archived" ? (
                            <AppleButton
                              variant="danger"
                              size="sm"
                              className={CONSOLE_DANGER_BTN_CLASS}
                              disabled={submitting}
                              data-testid={`org-status-btn-${org.slug}-archived`}
                              onClick={() => void handleStatusTransition(org, "archived")}
                            >
                              归档
                            </AppleButton>
                          ) : null}
                          {isActive ? (
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={contextBusy}
                              onClick={() => void exitOrg()}
                            >
                              退出视角
                            </AppleButton>
                          ) : (
                            <AppleButton
                              variant="primary"
                              size="sm"
                              disabled={contextBusy}
                              onClick={() => void enterOrg(org.id)}
                            >
                              进入视角
                            </AppleButton>
                          )}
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

      <AppleCard id="create-organization" data-testid="create-organization-card" className="scroll-mt-20">
        <div className="mb-4 flex items-center gap-2.5">
          <span
            className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
          >
            <Plus className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            创建机构与初始管理员
          </h2>
        </div>

        <form className="space-y-4" onSubmit={(e) => void handleCreateOrg(e)}>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <div className="space-y-1.5">
              <label
                htmlFor="create-org-name"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                机构名称
              </label>
              <input
                id="create-org-name"
                className={INPUT_CLASS}
                required
                maxLength={128}
                placeholder="例如：星火信息学训练营"
                value={orgName}
                onChange={(e) => {
                  const next = e.target.value;
                  setOrgName(next);
                  if (!slugTouched) {
                    setOrgSlug(slugifyName(next));
                  }
                }}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="create-org-slug"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                机构标识
              </label>
              <input
                id="create-org-slug"
                className={`${INPUT_CLASS} font-mono`}
                required
                maxLength={64}
                placeholder="输入唯一机构短码"
                value={orgSlug}
                onChange={(e) => {
                  setSlugTouched(true);
                  setOrgSlug(e.target.value);
                }}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="create-org-timezone"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                时区
              </label>
              <input
                id="create-org-timezone"
                className={`${INPUT_CLASS} font-mono`}
                required
                placeholder="输入标准时区编码"
                value={orgTimezone}
                onChange={(e) => setOrgTimezone(e.target.value)}
              />
              <div className="flex flex-wrap gap-1.5 pt-1">
                {TIMEZONE_PRESETS.map((preset) => (
                  <button
                    key={preset.value}
                    type="button"
                    onClick={() => setOrgTimezone(preset.value)}
                    className={`cursor-pointer rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                      orgTimezone === preset.value
                        ? "bg-[#e8f2ff] text-[#0055b3] dark:bg-[#0d2847] dark:text-[#93c5fd]"
                        : "bg-[#f2f2f7] text-[#3a3a3c] hover:text-[var(--apple-ink)] dark:bg-[#2c2c2e] dark:text-[#e5e5ea]"
                    }`}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <div className="space-y-1.5">
              <label
                htmlFor="create-org-admin-username"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                初始机构管理员用户名
              </label>
              <input
                id="create-org-admin-username"
                className={`${INPUT_CLASS} font-mono`}
                required
                maxLength={64}
                placeholder="输入登录用户名"
                value={initAdminUsername}
                onChange={(e) => setInitAdminUsername(e.target.value)}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="create-org-admin-display-name"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                初始机构管理员姓名
              </label>
              <input
                id="create-org-admin-display-name"
                className={INPUT_CLASS}
                required
                maxLength={128}
                placeholder="输入显示姓名"
                value={initAdminDisplayName}
                onChange={(e) => setInitAdminDisplayName(e.target.value)}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="create-org-admin-password"
                className="block text-[13px] font-medium text-[var(--apple-ink)]"
              >
                初始密码
              </label>
              <input
                id="create-org-admin-password"
                type="password"
                className={INPUT_CLASS}
                maxLength={128}
                placeholder="留空则自动生成强密码"
                value={initAdminPassword}
                onChange={(e) => setInitAdminPassword(e.target.value)}
              />
            </div>
          </div>

          <div className="flex justify-end">
            <AppleButton
              type="submit"
              variant="primary"
              size="md"
              disabled={submitting}
              data-testid="create-organization-submit"
            >
              {submitting ? "创建中..." : "创建机构"}
            </AppleButton>
          </div>
        </form>
      </AppleCard>

      <AppleCard>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span
              className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
            >
              <ShieldCheck className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              机构管理员账号
            </h2>
          </div>
          <div className="flex w-full min-w-0 items-center gap-2 sm:w-auto">
            <label
              htmlFor="filter-org-admins"
              className="shrink-0 text-[13px] font-medium text-[var(--apple-ink-secondary)]"
            >
              筛选机构
            </label>
            <select
              id="filter-org-admins"
              className="h-9 min-w-0 flex-1 truncate rounded-xl border sm:min-w-[200px] sm:max-w-[320px] border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
              value={filterOrgId}
              onChange={(e) => setFilterOrgId(e.target.value)}
            >
              <option value="">全部机构</option>
              {orgRows.map((org) => (
                <option key={org.id} value={String(org.id)}>
                  {org.name} ({org.slug})
                </option>
              ))}
            </select>
          </div>
        </div>

        {orgRows.length > 0 ? (
          <form
            className="mb-5 grid grid-cols-1 items-end gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 md:grid-cols-12"
            onSubmit={(e) => void handleCreateOrgAdmin(e)}
          >
            <div className="space-y-1.5 md:col-span-4">
              <label
                htmlFor="new-org-admin-org"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                所属机构
              </label>
              <select
                id="new-org-admin-org"
                className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                value={newAdminOrgId}
                onChange={(e) => setNewAdminOrgId(e.target.value)}
              >
                {orgRows.map((org) => (
                  <option key={org.id} value={String(org.id)}>
                    {org.name} ({org.slug})
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5 md:col-span-2">
              <label
                htmlFor="new-org-admin-username"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                管理员用户名
              </label>
              <input
                id="new-org-admin-username"
                className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 font-mono text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                required
                placeholder="输入用户名"
                value={newAdminUsername}
                onChange={(e) => setNewAdminUsername(e.target.value)}
              />
            </div>
            <div className="space-y-1.5 md:col-span-2">
              <label
                htmlFor="new-org-admin-display-name"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                姓名
              </label>
              <input
                id="new-org-admin-display-name"
                className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                required
                placeholder="输入姓名"
                value={newAdminDisplayName}
                onChange={(e) => setNewAdminDisplayName(e.target.value)}
              />
            </div>
            <div className="space-y-1.5 md:col-span-2">
              <label
                htmlFor="new-org-admin-password"
                className="block text-[12px] font-medium text-[var(--apple-ink-secondary)]"
              >
                初始密码
              </label>
              <input
                id="new-org-admin-password"
                type="password"
                className="h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13.5px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                placeholder="留空自动生成"
                value={newAdminPassword}
                onChange={(e) => setNewAdminPassword(e.target.value)}
              />
            </div>
            <div className="md:col-span-2">
              <AppleButton type="submit" variant="primary" size="md" fullWidth disabled={submitting}>
                <UserPlus className="h-4 w-4" strokeWidth={1.8} />
                <span>新增管理员</span>
              </AppleButton>
            </div>
          </form>
        ) : null}

        {loadingAdmins ? (
          <div className="text-[14px] text-[var(--apple-ink-secondary)]">正在加载管理员列表...</div>
        ) : orgAdmins.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
          >
            暂无机构管理员账号
          </div>
        ) : (
          <div className="@container/records overflow-x-auto">
            <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3 py-2.5 whitespace-nowrap">用户名</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">姓名</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">所属机构</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">密码状态</th>
                  <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                </tr>
              </thead>
              <tbody>
                {orgAdmins.map((admin) => {
                  const isEditing = editingAdminId === admin.id;
                  return (
                    <tr
                      key={admin.id}
                      data-testid={`org-admin-row-${admin.username}`}
                      className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                    >
                      <td data-label="用户名" className="px-3 py-3 font-mono text-[var(--apple-ink)]">
                        {admin.username}
                      </td>
                      <td data-cell="title" className="px-3 py-3 text-[var(--apple-ink)]">
                        {isEditing ? (
                          <input
                            aria-label="编辑机构管理员姓名"
                            className="h-8 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                            value={editAdminDisplayName}
                            onChange={(e) => setEditAdminDisplayName(e.target.value)}
                          />
                        ) : (
                          admin.display_name
                        )}
                      </td>
                      <td data-label="所属机构" className="px-3 py-3 text-[var(--apple-ink-secondary)]">
                        {admin.org_name ?? `#${admin.org_id}`}
                      </td>
                      <td className="px-3 py-3">
                        <span
                          className={consoleBadgeClass(
                            admin.status === "active" ? "green" : "red",
                          )}
                        >
                          {admin.status === "active" ? "正常" : "已停用"}
                        </span>
                      </td>
                      <td data-label="密码" className="px-3 py-3">
                        <span
                          className={consoleBadgeClass(
                            admin.must_change_password ? "orange" : "neutral",
                          )}
                        >
                          {admin.must_change_password ? "待改密" : "已设置"}
                        </span>
                      </td>
                      <td data-cell="actions" className="px-3 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {isEditing ? (
                            <>
                              <AppleButton
                                variant="primary"
                                size="sm"
                                disabled={submitting}
                                onClick={() => void handleSaveOrgAdmin(admin.id)}
                              >
                                保存
                              </AppleButton>
                              <AppleButton
                                variant="secondary"
                                size="sm"
                                disabled={submitting}
                                onClick={() => setEditingAdminId(null)}
                              >
                                取消
                              </AppleButton>
                            </>
                          ) : (
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={submitting}
                              onClick={() => {
                                setEditingAdminId(admin.id);
                                setEditAdminDisplayName(admin.display_name);
                              }}
                            >
                              编辑
                            </AppleButton>
                          )}
                          <AppleButton
                            variant="secondary"
                            size="sm"
                            disabled={submitting}
                            onClick={() => void handleResetOrgAdminPassword(admin)}
                          >
                            <KeyRound className="h-3.5 w-3.5" strokeWidth={1.8} />
                            <span>重置密码</span>
                          </AppleButton>
                          <AppleButton
                            variant={admin.status === "active" ? "danger" : "secondary"}
                            size="sm"
                            className={
                              admin.status === "active" ? CONSOLE_DANGER_BTN_CLASS : undefined
                            }
                            disabled={submitting}
                            onClick={() => void handleToggleOrgAdminStatus(admin)}
                          >
                            {admin.status === "active" ? "停用" : "启用"}
                          </AppleButton>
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

      <AnimatePresence>
        {quotaModalOrg ? (
          <motion.div
            key="org-quotas-modal"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            data-testid="admin-org-quotas-modal"
            onClick={(event) => {
              if (event.target === event.currentTarget && !savingQuotas) {
                setQuotaModalOrg(null);
              }
            }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.97, y: 6 }}
              transition={APPLE_SPRING_SNAPPY}
              onClick={(e) => e.stopPropagation()}
              className="apple-glass-thick max-h-[90vh] w-full max-w-[620px] overflow-y-auto rounded-[28px] border p-6 shadow-[var(--apple-shadow-float)]"
            >
              <div className="mb-4 flex items-center justify-between gap-3">
                <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                  配额设置 · {quotaModalOrg.name}
                </h2>
                <AppleButton variant="secondary" size="sm" onClick={() => setQuotaModalOrg(null)}>
                  <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>

              {loadingQuotaModal || !quotaData ? (
                <div className="py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载配额详情...
                </div>
              ) : (
                <form className="space-y-4" onSubmit={(e) => void handleSaveQuotas(e)}>
                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-students"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        学生上限（当前 {quotaData.students_count}）
                      </label>
                      <input
                        id="quota-max-students"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxStudents}
                        onChange={(e) => setQuotaMaxStudents(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-teachers"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        教师上限（当前 {quotaData.teachers_count}）
                      </label>
                      <input
                        id="quota-max-teachers"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxTeachers}
                        onChange={(e) => setQuotaMaxTeachers(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-classes"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        班级上限（当前 {quotaData.classes_count}）
                      </label>
                      <input
                        id="quota-max-classes"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxClasses}
                        onChange={(e) => setQuotaMaxClasses(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-storage"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        存储字节上限（已用 {formatBytesCompact(quotaData.storage_used_bytes)}）
                      </label>
                      <input
                        id="quota-max-storage"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxStorageBytes}
                        onChange={(e) => setQuotaMaxStorageBytes(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-concurrent"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        评测并发上限（当前 {quotaData.active_judge_inflight}）
                      </label>
                      <input
                        id="quota-max-concurrent"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxConcurrentSubmissions}
                        onChange={(e) => setQuotaMaxConcurrentSubmissions(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label
                        htmlFor="quota-max-low"
                        className="apple-tabular block text-[13px] font-medium text-[var(--apple-ink)]"
                      >
                        低优任务并发上限（当前 {quotaData.active_low_inflight}）
                      </label>
                      <input
                        id="quota-max-low"
                        className={`${INPUT_CLASS} apple-tabular font-mono`}
                        inputMode="numeric"
                        placeholder="留空无限制"
                        value={quotaMaxLowInflight}
                        onChange={(e) => setQuotaMaxLowInflight(e.target.value)}
                      />
                    </div>
                  </div>

                  <div className="flex items-center justify-end gap-2 pt-2">
                    <AppleButton
                      variant="secondary"
                      size="md"
                      disabled={savingQuotas}
                      onClick={() => setQuotaModalOrg(null)}
                    >
                      取消
                    </AppleButton>
                    <AppleButton
                      type="submit"
                      variant="primary"
                      size="md"
                      disabled={savingQuotas}
                      data-testid="admin-org-quotas-save-btn"
                    >
                      {savingQuotas ? "保存中..." : "保存配额"}
                    </AppleButton>
                  </div>
                </form>
              )}
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>

      <AnimatePresence>
        {exportsModalOrg ? (
          <motion.div
            key="org-exports-modal"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            data-testid="admin-org-exports-modal"
            onClick={(event) => {
              if (event.target === event.currentTarget) {
                setExportsModalOrg(null);
              }
            }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.97, y: 6 }}
              transition={APPLE_SPRING_SNAPPY}
              onClick={(e) => e.stopPropagation()}
              className="apple-glass-thick max-h-[90vh] w-full max-w-[760px] overflow-y-auto rounded-[28px] border p-6 shadow-[var(--apple-shadow-float)]"
            >
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2.5">
                  <h2 className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]">
                    数据导出 · {exportsModalOrg.name}
                  </h2>
                  <span className={consoleBadgeClass(orgStatusMetaZh(exportsModalOrg.status).tone)}>
                    {orgStatusMetaZh(exportsModalOrg.status).label}
                  </span>
                </div>
                <AppleButton variant="secondary" size="sm" onClick={() => setExportsModalOrg(null)}>
                  <X className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>关闭</span>
                </AppleButton>
              </div>

              <div className="mb-4 flex flex-wrap items-center gap-2">
                <AppleButton
                  variant="primary"
                  size="sm"
                  disabled={creatingExport}
                  data-testid="admin-org-export-create-btn"
                  onClick={() => void handleCreateAdminExport()}
                >
                  <Download className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>{creatingExport ? "排队中..." : "生成数据导出包"}</span>
                </AppleButton>
                <AppleButton
                  variant="secondary"
                  size="sm"
                  disabled={loadingExportsModal}
                  onClick={() => void loadAdminExports(exportsModalOrg.id)}
                >
                  <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
                  <span>刷新</span>
                </AppleButton>
              </div>

              {loadingExportsModal ? (
                <div className="py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]">
                  正在加载导出记录...
                </div>
              ) : exportsList.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂未为该机构生成数据导出包
                </div>
              ) : (
                <div className="@container/records overflow-x-auto">
                  <table data-records="wide" className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="px-3 py-2.5">编号</th>
                        <th className="px-3 py-2.5">状态</th>
                        <th className="px-3 py-2.5">大小</th>
                        <th className="px-3 py-2.5">创建时间</th>
                        <th className="px-3 py-2.5">过期时间</th>
                        <th className="px-3 py-2.5">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {exportsList.map((exp) => {
                        const statusMeta = exportStatusMetaZh(exp.status);
                        return (
                          <tr
                            key={exp.public_id}
                            data-testid={`admin-org-export-row-${exp.public_id}`}
                            className="border-b border-[var(--apple-glass-border)] last:border-b-0"
                          >
                            <td data-label="编号" className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink)]">
                              {exp.public_id.slice(0, 8)}
                            </td>
                            <td className="px-3 py-3">
                              <span className={consoleBadgeClass(statusMeta.tone)}>
                                {statusMeta.label}
                              </span>
                            </td>
                            <td data-label="大小" className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink-secondary)]">
                              {exp.size_bytes !== null ? formatBytesCompact(exp.size_bytes) : "—"}
                            </td>
                            <td data-label="创建时间" className="apple-tabular px-3 py-3 text-[13px] text-[var(--apple-ink-secondary)]">
                              {formatDateTime(exp.created_at)}
                            </td>
                            <td data-label="过期时间" className="apple-tabular px-3 py-3 text-[13px] text-[var(--apple-ink-secondary)]">
                              {formatDateTime(exp.expires_at)}
                            </td>
                            <td data-cell="actions" className="px-3 py-3 [overflow-wrap:anywhere]">
                              {exp.status === "ready" ? (
                                <AppleButton
                                  variant="primary"
                                  size="sm"
                                  disabled={downloadingExportId === exp.public_id}
                                  data-testid={`admin-org-export-download-${exp.public_id}`}
                                  onClick={() =>
                                    void handleDownloadAdminExport(exportsModalOrg.id, exp)
                                  }
                                >
                                  {downloadingExportId === exp.public_id ? "下载中..." : "下载"}
                                </AppleButton>
                              ) : (
                                <span className="text-[12px] text-[var(--apple-ink-secondary)]">
                                  {exp.error_message ?? "—"}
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
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
