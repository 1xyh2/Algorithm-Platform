"use client";

import { AnimatePresence, motion } from "motion/react";
import { Check, Copy, KeyRound, Plus, ShieldAlert, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT, APPLE_SPRING_SNAPPY } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  createAdminImportToken,
  createOrgImportToken,
  fetchAdminImportTokens,
  fetchOrgContext,
  fetchOrgImportTokens,
  getLocalizedApiError,
  isAbortError,
  revokeAdminImportToken,
  revokeOrgImportToken,
} from "@/lib/api-client";
import type {
  ImportApiTokenCreatedResponse,
  ImportApiTokenSummary,
  OrgContextResponse,
  ProblemVisibility,
} from "@/lib/types";

interface ImportTokensViewProps {
  mode: "admin" | "org";
}

interface LoadedTokensState {
  scopeKey: string;
  items: ImportApiTokenSummary[];
  orgContext: OrgContextResponse | null;
}

type ExpiryPreset = "never" | "30d" | "90d" | "custom";

function computeExpiresAtIso(
  preset: ExpiryPreset,
  customValue: string,
): {
  iso: string | null;
  error: string | null;
} {
  if (preset === "never") {
    return { iso: null, error: null };
  }
  if (preset === "30d" || preset === "90d") {
    const days = preset === "30d" ? 30 : 90;
    return {
      iso: new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString(),
      error: null,
    };
  }
  if (!customValue.trim()) {
    return { iso: null, error: "请选择过期时间，或切换为永不过期。" };
  }
  const parsed = new Date(customValue);
  if (Number.isNaN(parsed.getTime())) {
    return { iso: null, error: "过期时间格式无效。" };
  }
  if (parsed.getTime() <= Date.now()) {
    return { iso: null, error: "过期时间必须晚于当前时间。" };
  }
  return { iso: parsed.toISOString(), error: null };
}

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

function visibilityLabelZh(visibility: string): string {
  if (visibility === "platform_public") return "平台公开";
  if (visibility === "org_only") return "仅机构可见";
  return "仅创建者可见";
}

function tokenStatusMetaZh(status: string): { label: string; tone: "green" | "orange" | "red" } {
  if (status === "active") return { label: "生效中", tone: "green" };
  if (status === "expired") return { label: "已过期", tone: "orange" };
  return { label: "已吊销", tone: "red" };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:cursor-not-allowed disabled:opacity-60";

export function ImportTokensView({ mode }: ImportTokensViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const requiresActingOrg = mode === "org" && isSuperAdmin;
  const waitingForInitialOrg = requiresActingOrg && loadingOrgs;
  const needsActingOrg = requiresActingOrg && !loadingOrgs && actingOrgId === null;
  const targetOrgId = mode === "org" && isSuperAdmin ? actingOrgId : undefined;
  const scopeKey =
    mode === "admin"
      ? "admin:platform"
      : isSuperAdmin
        ? actingOrgId !== null
          ? `org:acting:${actingOrgId}`
          : "org:none"
        : `org:native:${user.org_id ?? "none"}`;

  const [loaded, setLoaded] = useState<LoadedTokensState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [defaultVisibility, setDefaultVisibility] = useState<ProblemVisibility>(
    mode === "admin" ? "platform_public" : "org_only",
  );
  const [expiryPreset, setExpiryPreset] = useState<ExpiryPreset>("never");
  const [customExpiresAt, setCustomExpiresAt] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [revokingId, setRevokingId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [createdToken, setCreatedToken] = useState<ImportApiTokenCreatedResponse | null>(null);
  const [copied, setCopied] = useState(false);

  const requestIdRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const listControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);

  const abortAll = useCallback(() => {
    listControllerRef.current?.abort();
    listControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
  }, []);

  const loadTokens = useCallback(
    async (options?: { preserveVisible?: boolean }) => {
      listControllerRef.current?.abort();
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      const controller = new AbortController();
      listControllerRef.current = controller;

      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        if (mode === "admin") {
          const res = await fetchAdminImportTokens(controller.signal);
          if (
            controller.signal.aborted ||
            requestId !== requestIdRef.current ||
            epoch !== scopeEpochRef.current
          ) {
            return;
          }
          setLoaded({ scopeKey, items: res.items, orgContext: null });
          setLoading(false);
        } else {
          const [orgCtx, res] = await Promise.all([
            fetchOrgContext(targetOrgId, controller.signal),
            fetchOrgImportTokens(targetOrgId, controller.signal),
          ]);
          if (
            controller.signal.aborted ||
            requestId !== requestIdRef.current ||
            epoch !== scopeEpochRef.current
          ) {
            return;
          }
          setLoaded({ scopeKey, items: res.items, orgContext: orgCtx });
          setLoading(false);
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(getLocalizedApiError(err, "导入令牌列表加载失败"));
        setLoading(false);
      }
    },
    [mode, needsActingOrg, scopeKey, switchingOrg, targetOrgId, waitingForInitialOrg],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    abortAll();
    setName("");
    setDefaultVisibility(mode === "admin" ? "platform_public" : "org_only");
    setExpiryPreset("never");
    setCustomExpiresAt("");
    setCreatedToken(null);
    setCopied(false);
    setSubmitting(false);
    setRevokingId(null);
    setActionError(null);
    setStatusMessage(null);
    void loadTokens();
    return () => {
      scopeEpochRef.current += 1;
      abortAll();
    };
  }, [abortAll, loadTokens, mode]);

  const currentData =
    !waitingForInitialOrg &&
    !(mode === "org" && switchingOrg) &&
    !loading &&
    loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
      return;
    }

    const trimmedName = name.trim();
    if (!trimmedName) {
      setActionError("请输入令牌名称。");
      return;
    }

    const expiry = computeExpiresAtIso(expiryPreset, customExpiresAt);
    if (expiry.error) {
      setActionError(expiry.error);
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;

    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    setCopied(false);

    try {
      const payload = {
        name: trimmedName,
        default_visibility: mode === "admin" ? ("platform_public" as const) : defaultVisibility,
        expires_at: expiry.iso,
      };
      const created =
        mode === "admin"
          ? await createAdminImportToken(payload, controller.signal)
          : await createOrgImportToken(payload, scopedOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setName("");
      setExpiryPreset("never");
      setCustomExpiresAt("");
      setCreatedToken(created);
      setStatusMessage(`已签发导入令牌「${created.name}」（${created.token_prefix}...）`);
      await loadTokens({ preserveVisible: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "签发导入令牌失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRevoke = async (token: ImportApiTokenSummary) => {
    if (waitingForInitialOrg || (mode === "org" && switchingOrg) || needsActingOrg) {
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;

    setRevokingId(token.id);
    setActionError(null);
    setStatusMessage(null);

    try {
      const revoked =
        mode === "admin"
          ? await revokeAdminImportToken(token.id, controller.signal)
          : await revokeOrgImportToken(token.id, scopedOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      setStatusMessage(`已吊销导入令牌「${revoked.name}」（${revoked.token_prefix}...）`);
      if (createdToken?.id === token.id) {
        setCreatedToken(null);
      }
      await loadTokens({ preserveVisible: true });
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setActionError(getLocalizedApiError(err, "吊销导入令牌失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setRevokingId(null);
      }
    }
  };

  const handleCopyPlaintext = async () => {
    if (!createdToken) {
      return;
    }
    try {
      await navigator.clipboard.writeText(createdToken.token);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const scopeBadgeText =
    mode === "admin"
      ? "平台公开题库"
      : (currentData?.orgContext?.organization.name ?? "机构范围");

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="min-w-0 max-w-full space-y-5"
      data-testid={`import-tokens-${mode}`}
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            导入令牌
          </h1>
          <span className={consoleBadgeClass("blue", "max-w-full truncate")}>{scopeBadgeText}</span>
        </div>
      </div>

      {waitingForInitialOrg || (mode === "org" && switchingOrg) ? (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard />
      ) : error ? (
        <div
          role="alert"
          className={`min-w-0 max-w-full break-words rounded-2xl px-4 py-3 text-[14px] font-medium [overflow-wrap:anywhere] ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : currentData ? (
        <>
          {actionError ? (
            <div
              role="alert"
              data-testid="import-tokens-error"
              className={`min-w-0 max-w-full break-words rounded-2xl px-4 py-3 text-[14px] font-medium [overflow-wrap:anywhere] ${CONSOLE_BANNER_TONES.red}`}
            >
              {actionError}
            </div>
          ) : null}

          {statusMessage ? (
            <div
              role="status"
              data-testid="import-tokens-status"
              className={`min-w-0 max-w-full break-all rounded-2xl px-4 py-3 text-[14px] font-medium [overflow-wrap:anywhere] ${CONSOLE_BANNER_TONES.green}`}
            >
              {statusMessage}
            </div>
          ) : null}

          <AppleCard className="min-w-0 max-w-full">
            <div className="mb-4 flex min-w-0 flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                >
                  <Plus className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  签发导入令牌
                </h2>
              </div>
              <span className={consoleBadgeClass("purple")}>题目导入 API 专用</span>
            </div>

            <form className="min-w-0 space-y-4" onSubmit={(e) => void handleCreate(e)}>
              <div
                className={`grid min-w-0 grid-cols-1 items-end gap-4 ${
                  expiryPreset === "custom"
                    ? "md:grid-cols-2 lg:grid-cols-4"
                    : "md:grid-cols-2 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)_auto]"
                }`}
              >
                <div className="min-w-0 space-y-1.5">
                  <label
                    htmlFor="import-token-name"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    令牌名称
                  </label>
                  <input
                    id="import-token-name"
                    className={INPUT_CLASS}
                    required
                    maxLength={128}
                    placeholder="例如：赛题同步工具"
                    value={name}
                    data-testid="import-token-name-input"
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="import-token-visibility"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    默认可见范围
                  </label>
                  {mode === "admin" ? (
                    <select
                      id="import-token-visibility"
                      className={INPUT_CLASS}
                      value="platform_public"
                      disabled
                      data-testid="import-token-visibility-select"
                    >
                      <option value="platform_public">平台公开</option>
                    </select>
                  ) : (
                    <select
                      id="import-token-visibility"
                      className={INPUT_CLASS}
                      value={defaultVisibility}
                      data-testid="import-token-visibility-select"
                      onChange={(e) => setDefaultVisibility(e.target.value as ProblemVisibility)}
                    >
                      <option value="org_only">仅机构可见</option>
                      <option value="private">仅创建者可见</option>
                    </select>
                  )}
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="import-token-expiry"
                    className="block text-[13px] font-medium text-[var(--apple-ink)]"
                  >
                    有效期
                  </label>
                  <select
                    id="import-token-expiry"
                    className={INPUT_CLASS}
                    value={expiryPreset}
                    data-testid="import-token-expiry-select"
                    onChange={(e) => setExpiryPreset(e.target.value as ExpiryPreset)}
                  >
                    <option value="never">永不过期</option>
                    <option value="30d">30 天后过期</option>
                    <option value="90d">90 天后过期</option>
                    <option value="custom">自定义时间</option>
                  </select>
                </div>

                {expiryPreset === "custom" ? (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="import-token-custom-expiry"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      过期时间
                    </label>
                    <input
                      id="import-token-custom-expiry"
                      type="datetime-local"
                      className={INPUT_CLASS}
                      value={customExpiresAt}
                      data-testid="import-token-custom-expiry-input"
                      onChange={(e) => setCustomExpiresAt(e.target.value)}
                    />
                  </div>
                ) : (
                  <div>
                    <AppleButton
                      type="submit"
                      variant="primary"
                      size="md"
                      disabled={submitting}
                      data-testid="create-import-token-submit"
                    >
                      <KeyRound className="h-4 w-4" strokeWidth={1.8} />
                      <span>{submitting ? "签发中..." : "签发导入令牌"}</span>
                    </AppleButton>
                  </div>
                )}
              </div>

              {expiryPreset === "custom" ? (
                <div className="flex justify-end">
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={submitting}
                    data-testid="create-import-token-submit"
                  >
                    <KeyRound className="h-4 w-4" strokeWidth={1.8} />
                    <span>{submitting ? "签发中..." : "签发导入令牌"}</span>
                  </AppleButton>
                </div>
              ) : null}
            </form>
          </AppleCard>

          <AppleCard className="min-w-0 max-w-full">
            <div className="mb-4 flex min-w-0 flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
                >
                  <KeyRound className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  已签发令牌
                </h2>
              </div>
              <span className={consoleBadgeClass("neutral")}>{currentData.items.length} 个</span>
            </div>

            {currentData.items.length === 0 ? (
              <div
                data-ui-state="empty"
                data-testid="import-tokens-empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
              >
                暂未签发导入令牌
              </div>
            ) : (
              <div className="min-w-0 max-w-full overflow-x-auto">
                <table
                  className="w-full border-collapse text-left text-[13px]"
                  data-testid="import-tokens-table"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3 py-2.5 whitespace-nowrap">名称</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">令牌前缀</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">默认可见范围</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">创建与过期</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">最近使用</th>
                      <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {currentData.items.map((item) => {
                      const statusMeta = tokenStatusMetaZh(item.status);
                      return (
                        <tr
                          key={item.id}
                          data-testid={`import-token-row-${item.id}`}
                          className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                        >
                          <td className="max-w-[220px] px-3 py-3 sm:max-w-[300px]">
                            <div className="min-w-0 max-w-full break-all font-semibold text-[var(--apple-ink)] [overflow-wrap:anywhere]">
                              {item.name}
                            </div>
                            {item.created_by_username ? (
                              <div
                                data-ui-meta
                                className="mt-0.5 break-all font-mono text-[12px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]"
                              >
                                {item.created_by_username}
                              </div>
                            ) : null}
                          </td>
                          <td
                            className="apple-tabular px-3 py-3 font-mono text-[var(--apple-ink)] whitespace-nowrap"
                            data-testid={`import-token-prefix-${item.id}`}
                          >
                            {item.token_prefix}...
                          </td>
                          <td className="px-3 py-3">
                            <span className={consoleBadgeClass("neutral")}>
                              {visibilityLabelZh(item.default_visibility)}
                            </span>
                          </td>
                          <td className="px-3 py-3">
                            <span
                              className={consoleBadgeClass(statusMeta.tone)}
                              data-testid={`import-token-status-${item.id}`}
                            >
                              {statusMeta.label}
                            </span>
                          </td>
                          <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)] whitespace-nowrap">
                            <div data-ui-meta>创建 {formatDateTime(item.created_at)}</div>
                            <div data-ui-meta className="mt-0.5">
                              过期 {item.expires_at ? formatDateTime(item.expires_at) : "永不过期"}
                            </div>
                          </td>
                          <td className="apple-tabular px-3 py-3 text-[12px] text-[var(--apple-ink-secondary)] whitespace-nowrap">
                            {item.last_used_at ? formatDateTime(item.last_used_at) : "尚未使用"}
                          </td>
                          <td className="px-3 py-3 whitespace-nowrap">
                            {item.revoked_at ? (
                              <span className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]">
                                {formatDateTime(item.revoked_at)}
                              </span>
                            ) : (
                              <AppleButton
                                variant="danger"
                                size="sm"
                                className={CONSOLE_DANGER_BTN_CLASS}
                                disabled={revokingId === item.id || submitting}
                                data-testid={`revoke-import-token-${item.id}`}
                                onClick={() => void handleRevoke(item)}
                              >
                                <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                                <span>{revokingId === item.id ? "吊销中..." : "吊销"}</span>
                              </AppleButton>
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
      ) : (
        <AppleCard data-testid="org-context-loading">正在加载导入令牌...</AppleCard>
      )}

      <AnimatePresence>
        {createdToken ? (
          <motion.div
            key="import-token-modal-backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            role="dialog"
            aria-modal="true"
            aria-labelledby="import-token-modal-title"
            data-testid="import-token-created-modal"
            className="fixed inset-0 z-50 flex items-center justify-center overflow-x-hidden overflow-y-auto bg-black/40 p-4 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.97, y: 6 }}
              transition={APPLE_SPRING_SNAPPY}
              data-testid="import-token-created-modal-card"
              className="apple-glass-thick my-auto max-h-[calc(100dvh-2rem)] w-full min-w-0 max-w-[min(580px,calc(100vw-2rem))] overflow-x-hidden overflow-y-auto rounded-[28px] border p-5 shadow-[var(--apple-shadow-float)] sm:p-6"
            >
              <div className="mb-4 flex min-w-0 flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2.5">
                  <span
                    className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl ${CONSOLE_ICON_TONES.orange}`}
                  >
                    <ShieldAlert className="h-5 w-5" strokeWidth={1.8} />
                  </span>
                  <h2
                    id="import-token-modal-title"
                    className="apple-heading text-[18px] font-semibold text-[var(--apple-ink)]"
                  >
                    保存新的导入令牌
                  </h2>
                </div>
                <span className={consoleBadgeClass("orange")}>仅展示一次</span>
              </div>

              <div
                role="status"
                className={`mb-4 min-w-0 max-w-full break-words rounded-2xl px-4 py-3 text-[13px] font-medium [overflow-wrap:anywhere] ${CONSOLE_BANNER_TONES.orange}`}
              >
                请立即复制并保存该明文令牌，关闭窗口后服务端不再展示完整内容。
              </div>

              <div className="mb-5 min-w-0 max-w-full space-y-2">
                <div className="flex min-w-0 max-w-full flex-wrap items-start gap-2 text-[13px] font-medium text-[var(--apple-ink)]">
                  <span
                    data-testid="import-token-created-name"
                    className="min-w-0 max-w-full break-all [overflow-wrap:anywhere]"
                  >
                    {createdToken.name}
                  </span>
                  <span className={consoleBadgeClass("neutral")}>
                    {visibilityLabelZh(createdToken.default_visibility)}
                  </span>
                </div>
                <div className="min-w-0 max-w-full overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4">
                  <code
                    data-testid="import-token-plaintext"
                    className="block max-w-full break-all font-mono text-[13px] font-semibold text-[var(--apple-ink)] select-all [overflow-wrap:anywhere]"
                  >
                    {createdToken.token}
                  </code>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-end gap-2">
                <AppleButton
                  variant="secondary"
                  size="md"
                  data-testid="import-token-copy-btn"
                  onClick={() => void handleCopyPlaintext()}
                >
                  {copied ? (
                    <Check
                      className="h-4 w-4 text-[#146c2e] dark:text-[#6ee7b7]"
                      strokeWidth={1.8}
                    />
                  ) : (
                    <Copy className="h-4 w-4" strokeWidth={1.8} />
                  )}
                  <span>{copied ? "已复制" : "复制令牌"}</span>
                </AppleButton>
                <AppleButton
                  variant="primary"
                  size="md"
                  data-testid="import-token-modal-close"
                  onClick={() => {
                    setCreatedToken(null);
                    setCopied(false);
                  }}
                >
                  我已妥善保存
                </AppleButton>
              </div>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
