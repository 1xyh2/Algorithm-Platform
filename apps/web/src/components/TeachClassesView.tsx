"use client";

import { motion } from "motion/react";
import {
  Building2,
  GraduationCap,
  KeyRound,
  Trash2,
  Upload,
  UserPlus,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import {
  CredentialReceiptPanel,
  type ReceiptPayload,
} from "@/components/CredentialReceiptPanel";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleButton, AppleCard, AppleFileInput } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  bulkImportTeachClassStudents,
  createTeachClassStudent,
  enrollTeachClassStudent,
  fetchTeachClasses,
  fetchTeachContext,
  fetchTeachOrgStudents,
  getLocalizedApiError,
  isAbortError,
  removeTeachClassStudent,
  resetTeachClassStudentPassword,
} from "@/lib/api-client";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ERROR_TEXT_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_LINK_CLASS,
  CONSOLE_SELECTED_CARD_CLASS,
} from "@/lib/console-contrast";
import type {
  BulkStudentImportResponse,
  ClassDetail,
  OrgUserDetail,
  TeachContextResponse,
} from "@/lib/types";

interface LoadedTeachClassesState {
  scopeKey: string;
  context: TeachContextResponse;
  classes: ClassDetail[];
  orgStudents: OrgUserDetail[];
}

function classStatusZh(status: string): { label: string; tone: "green" | "orange" } {
  return status === "active"
    ? { label: "进行中", tone: "green" }
    : { label: "已归档", tone: "orange" };
}

function userStatusZh(status: string): { label: string; tone: "green" | "red" } {
  return status === "active"
    ? { label: "正常", tone: "green" }
    : { label: "已停用", tone: "red" };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachClassesView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedTeachClassesState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [enrollStudentId, setEnrollStudentId] = useState<string>("");

  const [newUsername, setNewUsername] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newInitialPassword, setNewInitialPassword] = useState("");

  const [importFile, setImportFile] = useState<File | null>(null);
  const [importSummary, setImportSummary] = useState<BulkStudentImportResponse | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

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
        const [ctxRes, classList, studentList] = await Promise.all([
          fetchTeachContext(targetOrgId, signal),
          fetchTeachClasses(targetOrgId, signal),
          fetchTeachOrgStudents(targetOrgId, signal),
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
          classes: classList,
          orgStudents: studentList,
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
        setError(getLocalizedApiError(err, "加载教学班级列表失败"));
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setSelectedClassId(null);
    setEnrollStudentId("");
    setNewUsername("");
    setNewDisplayName("");
    setNewInitialPassword("");
    setImportFile(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    setImportSummary(null);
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

  const classes = currentData?.classes ?? [];
  const selectedClass =
    classes.find((c) => c.id === selectedClassId) ??
    classes.find((c) => c.status === "active") ??
    classes[0] ??
    null;

  useEffect(() => {
    if (selectedClass && selectedClass.id !== selectedClassId) {
      setSelectedClassId(selectedClass.id);
    }
  }, [selectedClass, selectedClassId]);

  const enrolledIds = new Set((selectedClass?.students ?? []).map((s) => s.user_id));
  const availableStudents = (currentData?.orgStudents ?? []).filter((s) => !enrolledIds.has(s.id));

  const updateClassInState = (updated: ClassDetail, expectedScopeKey: string) => {
    setLoaded((prev) => {
      if (!prev || prev.scopeKey !== expectedScopeKey) {
        return prev;
      }
      return {
        ...prev,
        classes: prev.classes.map((c) => (c.id === updated.id ? updated : c)),
      };
    });
  };

  const handleEnrollExisting = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass || !enrollStudentId) {
      return;
    }
    const sid = Number.parseInt(enrollStudentId, 10);
    if (!Number.isInteger(sid) || sid <= 0) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await enrollTeachClassStudent(scopedClassId, sid, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setEnrollStudentId("");
      setStatusMessage("已将学生加入当前班级。");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "添加学生到班级失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRemoveStudent = async (studentId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated = await removeTeachClassStudent(scopedClassId, studentId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("已将学生移出班级名册。");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "移出学生失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleCreateSingleStudent = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    const scopedClassName = selectedClass.name;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const created = await createTeachClassStudent(
        scopedClassId,
        {
          username: newUsername,
          display_name: newDisplayName,
          initial_password: newInitialPassword || null,
        },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setNewUsername("");
      setNewDisplayName("");
      setNewInitialPassword("");
      setReceipt({
        title: `新学生账号凭据 · ${created.user.username}`,
        subtitle: `已创建并加入班级「${scopedClassName}」`,
        items: [created.credential_receipt],
        csv: created.credential_receipt.credentials_csv,
        filename: `${created.user.username}-credentials.csv`,
      });
      setStatusMessage(`已创建学生 ${created.user.username} 并加入「${scopedClassName}」。`);
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "创建并加入学生失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleResetStudentPassword = async (studentId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const reset = await resetTeachClassStudentPassword(
        scopedClassId,
        studentId,
        null,
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setReceipt({
        title: `密码重置凭据 · ${reset.username}`,
        subtitle: `已立即注销 ${reset.revoked_sessions} 个在线会话`,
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
      setStatusMessage(`已重置学生 ${reset.username} 的登录密码。`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "重置学生密码失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleBulkImport = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    if (!selectedClass || !importFile) {
      setActionError("请先选择表格导入文件");
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    const fileToUpload = importFile;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    setImportSummary(null);
    try {
      const result = await bulkImportTeachClassStudents(scopedClassId, fileToUpload, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setImportSummary(result);
      setImportFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      if (result.created_count > 0 && result.credentials_csv) {
        setReceipt({
          title: `批量导入学生凭据 · ${result.class_name}（${result.created_count} 人）`,
          subtitle: "请立即保存或下载一次性初始密码清单",
          items: result.created,
          csv: result.credentials_csv,
          filename: `class-${result.class_id}-student-credentials.csv`,
        });
      }
      setStatusMessage(
        `共处理 ${result.total_rows} 行：成功创建并入班 ${result.created_count} 人，失败 ${result.failed_count} 行。`,
      );
      await loadData(undefined, { preserveVisible: true });
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "批量导入学生失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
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
        <div className="flex min-w-0 max-w-full flex-wrap items-center gap-3">
          <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
            班级管理
          </h1>
          {currentData ? (
            <AppleBadge tone="blue" className="max-w-full whitespace-normal! [overflow-wrap:anywhere]">
              <Building2 className="h-3.5 w-3.5 shrink-0" strokeWidth={1.8} />
              <span>{currentData.context.organization.name}</span>
            </AppleBadge>
          ) : null}
        </div>
        {currentData ? (
          <AppleBadge tone="neutral" className="apple-tabular">
            {classes.length} 个班级
          </AppleBadge>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg ? (
        <AppleCard data-testid="teach-context-loading">正在加载教学上下文...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="教学班级管理" />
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

          <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[252px_minmax(0,1fr)]">
            <AppleCard className="xl:sticky xl:top-20">
              <div className="mb-3.5 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <GraduationCap className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    {user.role === "teacher" ? "我的班级" : "机构班级"}
                  </h2>
                </div>
                <AppleBadge tone="neutral">{classes.length}</AppleBadge>
              </div>

              {classes.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  {user.role === "teacher" ? "暂未分配授课班级" : "当前机构暂无班级"}
                </div>
              ) : (
                <div className="grid max-h-60 grid-cols-1 gap-2.5 overflow-y-auto p-1 sm:grid-cols-2 lg:grid-cols-3 xl:max-h-[65dvh] xl:grid-cols-1">
                  {classes.map((cls) => {
                    const active = selectedClass?.id === cls.id;
                    const badge = classStatusZh(cls.status);
                    return (
                      <button
                        key={cls.id}
                        aria-pressed={active}
                        type="button"
                        data-testid={`teach-class-item-${cls.id}`}
                        onClick={() => {
                          setSelectedClassId(cls.id);
                          setImportSummary(null);
                        }}
                        className={`flex w-full cursor-pointer flex-col gap-1.5 rounded-2xl border p-3.5 text-left transition-colors ${
                          active
                            ? CONSOLE_SELECTED_CARD_CLASS
                            : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <strong className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                            {cls.name}
                          </strong>
                          <AppleBadge tone={badge.tone}>{badge.label}</AppleBadge>
                        </div>
                        <div
                          data-ui-meta=""
                          className="apple-tabular text-[12px] text-[var(--apple-ink-secondary)]"
                        >
                          {cls.student_count} 名学生
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </AppleCard>

            <div className="min-w-0 space-y-5">
              {selectedClass ? (
                <>
                  <AppleCard data-testid="teach-class-roster-card">
                    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <div className="flex flex-wrap items-center gap-2.5">
                          <h2 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
                            {selectedClass.name}
                          </h2>
                          <AppleBadge tone={classStatusZh(selectedClass.status).tone}>
                            {classStatusZh(selectedClass.status).label}
                          </AppleBadge>
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[13px] text-[var(--apple-ink-secondary)]">
                          <span>授课教师：</span>
                          {selectedClass.teachers.length === 0 ? (
                            <span>未指派</span>
                          ) : (
                            selectedClass.teachers.map((t) => (
                              <AppleBadge key={t.user_id} tone={t.is_lead ? "blue" : "neutral"}>
                                {t.display_name}
                                {t.is_lead ? " · 主讲" : ""}
                              </AppleBadge>
                            ))
                          )}
                        </div>
                      </div>
                      <AppleBadge tone="neutral" className="apple-tabular">
                        <Users className="h-3.5 w-3.5" strokeWidth={1.8} />
                        <span>{selectedClass.students.length} 名学生</span>
                      </AppleBadge>
                    </div>

                    {selectedClass.status === "active" ? (
                      <form
                        className="mb-4 flex flex-wrap items-center gap-2.5"
                        onSubmit={(e) => void handleEnrollExisting(e)}
                      >
                        <select
                          aria-label="添加机构已有学生"
                          value={enrollStudentId}
                          onChange={(e) => setEnrollStudentId(e.target.value)}
                          className="h-10 min-w-0 w-full flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] sm:w-auto sm:min-w-[220px] sm:max-w-[320px]"
                        >
                          <option value="">选择机构已有学生加入班级...</option>
                          {availableStudents.map((s) => (
                            <option key={s.id} value={String(s.id)}>
                              {s.display_name} ({s.username})
                            </option>
                          ))}
                        </select>
                        <AppleButton
                          type="submit"
                          variant="primary"
                          size="md"
                          disabled={submitting || !enrollStudentId}
                        >
                          <UserPlus className="h-4 w-4" strokeWidth={1.8} />
                          <span>加入班级</span>
                        </AppleButton>
                      </form>
                    ) : null}

                    {selectedClass.students.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                      >
                        当前班级暂无学生
                      </div>
                    ) : (
                      <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                        <table data-records="standard" className="w-full min-w-[320px] border-collapse text-left text-[13.5px]">
                          <thead>
                            <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                              <th className="whitespace-nowrap px-3.5 py-2.5">学生</th>
                              <th className="whitespace-nowrap px-3.5 py-2.5">姓名</th>
                              <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                              <th className="whitespace-nowrap px-3.5 py-2.5 text-right">操作</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-[var(--apple-glass-border)]">
                            {selectedClass.students.map((student) => {
                              const badge = userStatusZh(student.status);
                              return (
                                <tr
                                  key={student.user_id}
                                  data-testid={`teach-roster-row-${student.username}`}
                                  className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                                >
                                  <td data-label="账号" className="px-3.5 py-2.5">
                                    <Link
                                      href={`/profile/${encodeURIComponent(student.username)}`}
                                      className={`font-mono text-[13px] ${CONSOLE_LINK_CLASS}`}
                                    >
                                      {student.username}
                                    </Link>
                                  </td>
                                  <td data-cell="title" className="px-3.5 py-2.5 font-medium text-[var(--apple-ink)]">
                                    <Link
                                      href={`/profile/${encodeURIComponent(student.username)}`}
                                      className="hover:text-[#0055b3] dark:hover:text-[#93c5fd]"
                                    >
                                      {student.display_name}
                                    </Link>
                                  </td>
                                  <td data-label="状态" className="whitespace-nowrap px-3.5 py-2.5">
                                    <AppleBadge tone={badge.tone}>{badge.label}</AppleBadge>
                                  </td>
                                  <td data-cell="actions" className="whitespace-nowrap px-3.5 py-2.5">
                                    <div className="flex items-center justify-end gap-1.5 whitespace-nowrap sm:gap-2">
                                      <AppleButton
                                        variant="secondary"
                                        size="sm"
                                        disabled={submitting}
                                        onClick={() =>
                                          void handleResetStudentPassword(student.user_id)
                                        }
                                      >
                                        <KeyRound className="h-3.5 w-3.5" strokeWidth={1.8} />
                                        <span>重置密码</span>
                                      </AppleButton>
                                      <AppleButton
                                        variant="danger"
                                        size="sm"
                                        className={CONSOLE_DANGER_BTN_CLASS}
                                        disabled={submitting}
                                        onClick={() => void handleRemoveStudent(student.user_id)}
                                      >
                                        <Trash2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                                        <span>移出</span>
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

                  {selectedClass.status === "active" ? (
                    <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-2">
                      <AppleCard data-testid="bulk-import-card" className="flex h-full flex-col justify-between">
                        <div>
                          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2.5">
                              <span
                                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
                              >
                                <Upload className="h-4 w-4" strokeWidth={1.8} />
                              </span>
                              <h3 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                                批量导入学生
                              </h3>
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <AppleBadge tone="neutral">必填：用户名、姓名</AppleBadge>
                              <AppleBadge tone="neutral">可选：初始密码</AppleBadge>
                            </div>
                          </div>

                          <form
                            className="flex flex-wrap items-center gap-3"
                            onSubmit={(e) => void handleBulkImport(e)}
                          >
                            <div className="min-w-0 flex-1">
                              <AppleFileInput
                                key={scopeKey}
                                inputRef={fileInputRef}
                                accept=".csv,.xlsx"
                                aria-label="学生名单导入文件"
                                data-testid="bulk-import-file-input"
                                selectedLabel={importFile?.name ?? null}
                                placeholder="未选择表格名单"
                                buttonLabel="选择名单"
                                onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
                              />
                            </div>
                            <AppleButton
                              type="submit"
                              variant="primary"
                              size="md"
                              disabled={submitting || !importFile}
                              data-testid="bulk-import-submit"
                            >
                              {submitting ? "导入中..." : "批量导入学生"}
                            </AppleButton>
                          </form>
                        </div>

                        {importSummary ? (
                          <div className="mt-4 space-y-3" data-testid="bulk-import-summary">
                            <div className="flex flex-wrap items-center gap-2">
                              <AppleBadge tone="neutral">
                                总行数 {importSummary.total_rows}
                              </AppleBadge>
                              <AppleBadge tone="green">
                                成功 {importSummary.created_count}
                              </AppleBadge>
                              <AppleBadge tone={importSummary.failed_count > 0 ? "red" : "neutral"}>
                                失败 {importSummary.failed_count}
                              </AppleBadge>
                            </div>

                            {importSummary.failed.length > 0 ? (
                              <div className="@container/records max-h-[50dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)]">
                                <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                                  <thead>
                                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                                      <th className="whitespace-nowrap px-3.5 py-2">行号</th>
                                      <th className="whitespace-nowrap px-3.5 py-2">用户名</th>
                                      <th className="whitespace-nowrap px-3.5 py-2">失败原因</th>
                                    </tr>
                                  </thead>
                                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                                    {importSummary.failed.map((err) => (
                                      <tr key={`${err.row_number}-${err.username ?? "blank"}`}>
                                        <td data-label="行号" className="apple-tabular px-3.5 py-2 font-mono">
                                          {err.row_number}
                                        </td>
                                        <td data-cell="title" className="px-3.5 py-2 font-mono">
                                          {err.username ?? "—"}
                                        </td>
                                        <td data-label="失败原因" className={`px-3.5 py-2 [overflow-wrap:anywhere] ${CONSOLE_ERROR_TEXT_CLASS}`}>
                                          {err.reason}
                                        </td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                      </AppleCard>

                      <AppleCard>
                        <div className="mb-4 flex items-center gap-2.5">
                          <span
                            className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                          >
                            <UserPlus className="h-4 w-4" strokeWidth={1.8} />
                          </span>
                          <h3 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                            新建单个学生并入班
                          </h3>
                        </div>

                        <form
                          className="grid grid-cols-1 gap-3.5 sm:grid-cols-2"
                          onSubmit={(e) => void handleCreateSingleStudent(e)}
                        >
                          <div className="space-y-1.5">
                            <label
                              htmlFor="teach-new-student-username"
                              className="block text-[13px] font-medium text-[var(--apple-ink)]"
                            >
                              用户名
                            </label>
                            <input
                              id="teach-new-student-username"
                              required
                              maxLength={64}
                              placeholder="如：2026001"
                              value={newUsername}
                              onChange={(e) => setNewUsername(e.target.value)}
                              className={`${INPUT_CLASS} font-mono`}
                            />
                          </div>
                          <div className="space-y-1.5">
                            <label
                              htmlFor="teach-new-student-display"
                              className="block text-[13px] font-medium text-[var(--apple-ink)]"
                            >
                              姓名
                            </label>
                            <input
                              id="teach-new-student-display"
                              required
                              maxLength={128}
                              placeholder="如：周同学"
                              value={newDisplayName}
                              onChange={(e) => setNewDisplayName(e.target.value)}
                              className={INPUT_CLASS}
                            />
                          </div>
                          <div className="space-y-1.5">
                            <label
                              htmlFor="teach-new-student-password"
                              className="block text-[13px] font-medium text-[var(--apple-ink)]"
                            >
                              初始密码（可选）
                            </label>
                            <input
                              id="teach-new-student-password"
                              type="password"
                              maxLength={128}
                              placeholder="留空则自动生成临时密码"
                              value={newInitialPassword}
                              onChange={(e) => setNewInitialPassword(e.target.value)}
                              className={INPUT_CLASS}
                            />
                          </div>
                          <div className="flex items-end">
                            <AppleButton type="submit" variant="primary" size="md" fullWidth disabled={submitting}>
                              创建并入班
                            </AppleButton>
                          </div>
                        </form>
                      </AppleCard>
                    </div>
                  ) : null}
                </>
              ) : (
                <AppleCard>
                  <div
                    data-ui-state="empty"
                    className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
                  >
                    请先在左侧选择一个班级
                  </div>
                </AppleCard>
              )}
            </div>
          </div>
        </>
      ) : (
        <AppleCard data-testid="teach-context-loading">正在加载教学上下文...</AppleCard>
      )}
    </motion.div>
  );
}
