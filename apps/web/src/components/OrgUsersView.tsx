"use client";

import { motion } from "motion/react";
import { KeyRound, Pencil, UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  CredentialReceiptPanel,
  type ReceiptPayload,
} from "@/components/CredentialReceiptPanel";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_LINK_CLASS,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  createOrgStudent,
  createOrgTeacher,
  disableOrgUser,
  enableOrgUser,
  fetchOrgClasses,
  fetchOrgContext,
  fetchOrgStudents,
  fetchOrgTeachers,
  getLocalizedApiError,
  isAbortError,
  resetOrgUserPassword,
  updateOrgUser,
} from "@/lib/api-client";
import type { ClassDetail, OrgContextResponse, OrgUserDetail } from "@/lib/types";

interface LoadedUsersState {
  scopeKey: string;
  context: OrgContextResponse;
  users: OrgUserDetail[];
  classes: ClassDetail[];
}

interface OrgUsersViewProps {
  role: "teacher" | "student";
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]";

export function OrgUsersView({ role }: OrgUsersViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedUsersState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [query, setQuery] = useState("");
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [initialPassword, setInitialPassword] = useState("");
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);

  const [editingUserId, setEditingUserId] = useState<number | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<ReceiptPayload | null>(null);

  const requestIdRef = useRef(0);
  const scopeEpochRef = useRef(0);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;

  const roleLabel = role === "teacher" ? "教师" : "学生";

  const loadData = useCallback(
    async (signal?: AbortSignal, options?: { preserveVisible?: boolean }) => {
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      if (!options?.preserveVisible) {
        setLoaded(null);
        setLoading(true);
      }
      setError(null);

      try {
        const [ctxRes, usersList, classList] = await Promise.all([
          fetchOrgContext(targetOrgId, signal),
          role === "teacher"
            ? fetchOrgTeachers(targetOrgId, signal)
            : fetchOrgStudents(targetOrgId, signal),
          role === "student" ? fetchOrgClasses(targetOrgId, signal) : Promise.resolve([]),
        ]);
        if (
          signal?.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({
          scopeKey,
          context: ctxRes,
          users: usersList,
          classes: classList,
        });
        setError(null);
        setLoading(false);
      } catch (err: unknown) {
        if (
          signal?.aborted ||
          requestId !== requestIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        setError(getLocalizedApiError(err, `加载${roleLabel}列表失败`));
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, role, scopeKey, roleLabel],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setQuery("");
    setUsername("");
    setDisplayName("");
    setInitialPassword("");
    setSelectedClassIds([]);
    setEditingUserId(null);
    setEditDisplayName("");
    setSubmitting(false);
    setReceipt(null);
    setActionError(null);
    setStatusMessage(null);
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => {
      scopeEpochRef.current += 1;
      controller.abort();
    };
  }, [loadData]);

  const currentData =
    !waitingForInitialOrg && !switchingOrg && !loading && loaded?.scopeKey === scopeKey
      ? loaded
      : null;

  const searchTerm = query.trim().toLowerCase();
  const members = (currentData?.users ?? []).filter((member) =>
    !searchTerm ||
    member.username.toLowerCase().includes(searchTerm) ||
    member.display_name.toLowerCase().includes(searchTerm) ||
    member.classes.some((cls) => cls.name.toLowerCase().includes(searchTerm)),
  );
  const activeClasses = (currentData?.classes ?? []).filter((c) => c.status === "active");

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created =
        role === "teacher"
          ? await createOrgTeacher(
              {
                username,
                display_name: displayName,
                initial_password: initialPassword || null,
              },
              scopedOrgId,
            )
          : await createOrgStudent(
              {
                username,
                display_name: displayName,
                initial_password: initialPassword || null,
                class_ids: selectedClassIds,
              },
              scopedOrgId,
            );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setUsername("");
      setDisplayName("");
      setInitialPassword("");
      setSelectedClassIds([]);
      setReceipt({
        title: `${roleLabel}账号凭据 · ${created.user.username}`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`已创建${roleLabel}账号 ${created.user.username}`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, `创建${roleLabel}失败`));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleSaveDisplayName = async (userId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    try {
      await updateOrgUser(userId, { display_name: editDisplayName }, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setEditingUserId(null);
      setEditDisplayName("");
      setStatusMessage(`已更新${roleLabel}姓名`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "更新账号失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleResetPassword = async (target: OrgUserDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetOrgUserPassword(target.id, null, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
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
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "重置密码失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleToggleStatus = async (target: OrgUserDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      if (target.status === "active") {
        const res = await disableOrgUser(target.id, scopedOrgId);
        if (epoch !== scopeEpochRef.current) {
          return;
        }
        setStatusMessage(`已停用 ${target.username}（已吊销 ${res.revoked_sessions} 个会话）`);
      } else {
        await enableOrgUser(target.id, scopedOrgId);
        if (epoch !== scopeEpochRef.current) {
          return;
        }
        setStatusMessage(`已重新启用 ${target.username}`);
      }
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "更新账号状态失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const toggleClassSelection = (classId: number) => {
    setSelectedClassIds((prev) =>
      prev.includes(classId) ? prev.filter((id) => id !== classId) : [...prev, classId],
    );
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            {role === "teacher" ? "教师管理" : "学生管理"}
          </h1>
          {currentData ? (
            <span className={consoleBadgeClass("blue")}>
              {currentData.context.organization.name}
            </span>
          ) : null}
        </div>
        {currentData ? (
          <a href="#create-member" className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-3 text-[14px] font-medium text-white min-[1370px]:hidden">
            <UserPlus className="h-4 w-4" /> 创建{roleLabel}
          </a>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard />
      ) : error ? (
        <div
          role="alert"
          className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
        >
          {error}
        </div>
      ) : currentData ? (
        <>
          {actionError ? (
            <div
              role="alert"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
            >
              {actionError}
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

          <div className="grid grid-cols-1 items-start gap-5 min-[1370px]:grid-cols-[minmax(0,1fr)_288px]">
            <AppleCard>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                  >
                    <Users className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    {roleLabel}列表
                  </h2>
                  <span className={consoleBadgeClass("neutral")}>{members.length} 人</span>
                </div>
                <input
                  type="search"
                  aria-label={`搜索${roleLabel}`}
                  placeholder="搜索姓名、账号或班级"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  className="h-9 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[14px] outline-none focus:border-[var(--apple-blue)] sm:w-60"
                />
              </div>

              {members.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  {searchTerm ? `没有符合条件的${roleLabel}` : `暂未创建${roleLabel}账号`}
                </div>
              ) : (
                <div className="@container/records max-h-[70dvh] overflow-auto">
                  <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                    <thead>
                      <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                        <th className="px-3 py-2.5 whitespace-nowrap">用户名</th>
                        <th className="px-3 py-2.5 whitespace-nowrap">姓名</th>
                        <th className="px-3 py-2.5 whitespace-nowrap">所属班级</th>
                        <th className="px-3 py-2.5 whitespace-nowrap">状态</th>
                        <th className="px-3 py-2.5 whitespace-nowrap">密码状态</th>
                        <th className="px-3 py-2.5 whitespace-nowrap">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {members.map((member) => {
                        const isEditing = editingUserId === member.id;
                        return (
                          <tr
                            key={member.id}
                            data-testid={`org-user-row-${member.username}`}
                            className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                          >
                            <td data-label="账号" className="px-3 py-3 font-mono [overflow-wrap:anywhere]">
                              <Link
                                href={`/profile/${encodeURIComponent(member.username)}`}
                                className={CONSOLE_LINK_CLASS}
                              >
                                {member.username}
                              </Link>
                            </td>
                            <td data-cell="title" className="px-3 py-3 text-[var(--apple-ink)]">
                              {isEditing ? (
                                <input
                                  aria-label="编辑姓名"
                                  className="h-8 w-full min-w-24 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
                                  value={editDisplayName}
                                  onChange={(e) => setEditDisplayName(e.target.value)}
                                />
                              ) : (
                                member.display_name
                              )}
                            </td>
                            <td data-label="班级" className="px-3 py-3">
                              {member.classes.length === 0 ? (
                                <span className="text-[13px] text-[var(--apple-ink-secondary)]">
                                  未分班
                                </span>
                              ) : (
                                <div className="flex flex-wrap gap-1.5">
                                  {member.classes.map((cls) => (
                                    <span
                                      key={cls.id}
                                      className={consoleBadgeClass(
                                        cls.status === "archived" ? "orange" : "blue",
                                        "max-w-full whitespace-normal! [overflow-wrap:anywhere]",
                                      )}
                                    >
                                      {cls.name}
                                    </span>
                                  ))}
                                </div>
                              )}
                            </td>
                            <td data-label="状态" className="px-3 py-3">
                              <span
                                className={consoleBadgeClass(
                                  member.status === "active" ? "green" : "red",
                                )}
                              >
                                {member.status === "active" ? "正常" : "已停用"}
                              </span>
                            </td>
                            <td data-label="密码" className="px-3 py-3">
                              <span
                                className={consoleBadgeClass(
                                  member.must_change_password ? "orange" : "neutral",
                                )}
                              >
                                {member.must_change_password ? "待改密" : "已设置"}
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
                                      onClick={() => void handleSaveDisplayName(member.id)}
                                    >
                                      保存
                                    </AppleButton>
                                    <AppleButton
                                      variant="secondary"
                                      size="sm"
                                      disabled={submitting}
                                      onClick={() => setEditingUserId(null)}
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
                                      setEditingUserId(member.id);
                                      setEditDisplayName(member.display_name);
                                    }}
                                  >
                                    <Pencil className="h-3.5 w-3.5" strokeWidth={1.8} />
                                    <span>编辑</span>
                                  </AppleButton>
                                )}
                                <AppleButton
                                  variant="secondary"
                                  size="sm"
                                  disabled={submitting}
                                  onClick={() => void handleResetPassword(member)}
                                >
                                  <KeyRound className="h-3.5 w-3.5" strokeWidth={1.8} />
                                  <span>重置密码</span>
                                </AppleButton>
                                <AppleButton
                                  variant={member.status === "active" ? "danger" : "secondary"}
                                  size="sm"
                                  className={
                                    member.status === "active" ? CONSOLE_DANGER_BTN_CLASS : undefined
                                  }
                                  disabled={submitting}
                                  onClick={() => void handleToggleStatus(member)}
                                >
                                  {member.status === "active" ? "停用" : "启用"}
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

            <AppleCard id="create-member" className="scroll-mt-20">
              <div className="mb-4 flex items-center gap-2.5">
                <span
                  className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                >
                  <UserPlus className="h-4 w-4" strokeWidth={1.8} />
                </span>
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  创建{roleLabel}
                </h2>
              </div>

              <form className="space-y-4" onSubmit={(e) => void handleCreate(e)}>
                <div className="grid grid-cols-1 gap-4 md:max-[1370px]:grid-cols-3">
                  <div className="space-y-1.5">
                    <label
                      htmlFor={`create-${role}-username`}
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      用户名
                    </label>
                    <input
                      id={`create-${role}-username`}
                      className={`${INPUT_CLASS} font-mono`}
                      required
                      maxLength={64}
                      placeholder="输入登录用户名"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor={`create-${role}-display-name`}
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      姓名
                    </label>
                    <input
                      id={`create-${role}-display-name`}
                      className={INPUT_CLASS}
                      required
                      maxLength={128}
                      placeholder="输入显示姓名"
                      value={displayName}
                      onChange={(e) => setDisplayName(e.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor={`create-${role}-password`}
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      初始密码
                    </label>
                    <input
                      id={`create-${role}-password`}
                      type="password"
                      className={INPUT_CLASS}
                      maxLength={128}
                      placeholder="留空则自动生成"
                      value={initialPassword}
                      onChange={(e) => setInitialPassword(e.target.value)}
                    />
                  </div>
                </div>

                {role === "student" && activeClasses.length > 0 ? (
                  <div className="space-y-2">
                    <div className="text-[13px] font-medium text-[var(--apple-ink)]">初始分班</div>
                    <div className="flex max-h-52 flex-wrap gap-2 overflow-y-auto">
                      {activeClasses.map((cls) => {
                        const checked = selectedClassIds.includes(cls.id);
                        return (
                          <label
                            key={cls.id}
                            className={`inline-flex cursor-pointer items-center gap-2 rounded-full border px-3 py-1.5 text-[13px] font-medium transition-colors ${
                              checked
                                ? "border-[#b6d4fe] bg-[#e8f2ff] text-[#0055b3] dark:border-[#1e4b7a] dark:bg-[#0d2847] dark:text-[#93c5fd]"
                                : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)]"
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleClassSelection(cls.id)}
                              className="accent-[var(--apple-blue)]"
                            />
                            <span>{cls.name}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                <div className="flex justify-end">
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={submitting}
                    data-testid={`create-${role}-submit`}
                  >
                    {submitting ? "创建中..." : role === "teacher" ? "创建教师" : "创建学生"}
                  </AppleButton>
                </div>
              </form>
            </AppleCard>
          </div>
        </>
      ) : (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      )}
    </motion.div>
  );
}
