"use client";

import { motion } from "motion/react";
import { Archive, GraduationCap, Plus, RotateCcw, UserPlus, Users } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  consoleBadgeClass,
} from "@/lib/console-contrast";
import {
  archiveOrgClass,
  assignOrgClassTeacher,
  createOrgClass,
  enrollOrgClassStudent,
  fetchOrgClasses,
  fetchOrgContext,
  fetchOrgMembers,
  getLocalizedApiError,
  isAbortError,
  removeOrgClassStudent,
  removeOrgClassTeacher,
  restoreOrgClass,
  updateOrgClass,
} from "@/lib/api-client";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import type { ClassDetail, OrgContextResponse, UserSummary } from "@/lib/types";

interface LoadedClassesState {
  scopeKey: string;
  context: OrgContextResponse;
  classes: ClassDetail[];
  members: UserSummary[];
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-secondary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]";

export function OrgClassesView() {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const [loaded, setLoaded] = useState<LoadedClassesState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [newClassName, setNewClassName] = useState("");
  const [newLeadTeacherId, setNewLeadTeacherId] = useState<string>("");

  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [assignTeacherId, setAssignTeacherId] = useState<string>("");
  const [assignAsLead, setAssignAsLead] = useState(false);
  const [enrollStudentId, setEnrollStudentId] = useState<string>("");

  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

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
    async (signal?: AbortSignal) => {
      const requestId = ++requestIdRef.current;
      const epoch = scopeEpochRef.current;

      if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
        setLoaded(null);
        setError(null);
        setLoading(!needsActingOrg);
        return;
      }

      setLoaded(null);
      setError(null);
      setLoading(true);

      try {
        const [ctxRes, classList, memberList] = await Promise.all([
          fetchOrgContext(targetOrgId, signal),
          fetchOrgClasses(targetOrgId, signal),
          fetchOrgMembers(targetOrgId, signal),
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
          members: memberList,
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
        setError(getLocalizedApiError(err, "加载班级列表失败"));
        setLoading(false);
      }
    },
    [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey],
  );

  useEffect(() => {
    scopeEpochRef.current += 1;
    setNewClassName("");
    setNewLeadTeacherId("");
    setSelectedClassId(null);
    setRenameValue("");
    setAssignTeacherId("");
    setAssignAsLead(false);
    setEnrollStudentId("");
    setSubmitting(false);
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
    if (selectedClass) {
      setSelectedClassId(selectedClass.id);
      setRenameValue(selectedClass.name);
    } else {
      setRenameValue("");
    }
  }, [selectedClass?.id, selectedClass?.name]);

  const assignableTeachers = (currentData?.members ?? []).filter(
    (m) => m.role === "teacher" || m.role === "org_admin",
  );
  const orgStudents = (currentData?.members ?? []).filter((m) => m.role === "student");

  const enrolledIds = new Set((selectedClass?.students ?? []).map((s) => s.user_id));
  const availableStudents = orgStudents.filter((s) => !enrolledIds.has(s.id));

  const updateClassInState = (updated: ClassDetail, expectedScopeKey: string) => {
    setLoaded((prev) => {
      if (!prev || prev.scopeKey !== expectedScopeKey) {
        return prev;
      }
      const exists = prev.classes.some((c) => c.id === updated.id);
      const nextClasses = exists
        ? prev.classes.map((c) => (c.id === updated.id ? updated : c))
        : [...prev.classes, updated];
      return { ...prev, classes: nextClasses };
    });
  };

  const handleCreateClass = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const leadId = newLeadTeacherId ? Number.parseInt(newLeadTeacherId, 10) : null;
      const created = await createOrgClass(
        {
          name: newClassName,
          lead_teacher_id: leadId && Number.isInteger(leadId) ? leadId : null,
        },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setNewClassName("");
      setNewLeadTeacherId("");
      updateClassInState(created, scopedScopeKey);
      setSelectedClassId(created.id);
      setStatusMessage(`已创建班级「${created.name}」`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "创建班级失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRenameClass = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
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
      const updated = await updateOrgClass(scopedClassId, { name: renameValue }, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage(`已将班级重命名为「${updated.name}」`);
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "重命名班级失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleToggleArchive = async (cls: ClassDetail) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    setSubmitting(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const updated =
        cls.status === "active"
          ? await archiveOrgClass(cls.id, scopedOrgId)
          : await restoreOrgClass(cls.id, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage(
        updated.status === "archived"
          ? `已归档班级「${updated.name}」`
          : `已恢复班级「${updated.name}」`,
      );
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "更新班级状态失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleAssignTeacher = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (
      waitingForInitialOrg ||
      switchingOrg ||
      needsActingOrg ||
      !selectedClass ||
      !assignTeacherId
    ) {
      return;
    }
    const tid = Number.parseInt(assignTeacherId, 10);
    if (!Number.isInteger(tid) || tid <= 0) {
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
      const updated = await assignOrgClassTeacher(
        scopedClassId,
        { teacher_id: tid, is_lead: assignAsLead },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setAssignTeacherId("");
      setAssignAsLead(false);
      setStatusMessage("已为班级分配教师");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "分配教师失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleSetLead = async (teacherId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await assignOrgClassTeacher(
        scopedClassId,
        { teacher_id: teacherId, is_lead: true },
        scopedOrgId,
      );
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("已更新主讲教师");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "设置主讲教师失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleRemoveTeacher = async (teacherId: number) => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg || !selectedClass) {
      return;
    }
    const epoch = scopeEpochRef.current;
    const scopedScopeKey = scopeKey;
    const scopedOrgId = targetOrgId;
    const scopedClassId = selectedClass.id;
    setSubmitting(true);
    setActionError(null);
    try {
      const updated = await removeOrgClassTeacher(scopedClassId, teacherId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("已移出授课教师");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "移出授课教师失败"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setSubmitting(false);
      }
    }
  };

  const handleEnrollStudent = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (
      waitingForInitialOrg ||
      switchingOrg ||
      needsActingOrg ||
      !selectedClass ||
      !enrollStudentId
    ) {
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
    try {
      const updated = await enrollOrgClassStudent(scopedClassId, sid, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setEnrollStudentId("");
      setStatusMessage("已将学生加入班级");
    } catch (err: unknown) {
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      setActionError(getLocalizedApiError(err, "加入班级失败"));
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
    try {
      const updated = await removeOrgClassStudent(scopedClassId, studentId, scopedOrgId);
      if (epoch !== scopeEpochRef.current) {
        return;
      }
      updateClassInState(updated, scopedScopeKey);
      setStatusMessage("已将学生移出班级");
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

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          班级管理
        </h1>
        {currentData ? (
          <span className={consoleBadgeClass("blue")}>
            {currentData.context.organization.name}
          </span>
        ) : null}
        {currentData ? (
          <a href="#create-class" className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-xl bg-[var(--apple-blue-solid)] px-3 text-[14px] font-medium text-white">
            <Plus className="h-4 w-4" /> 创建班级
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

          <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[252px_minmax(0,1fr)]">
            <AppleCard className="xl:sticky xl:top-20">
              <div className="mb-3.5 flex items-center justify-between gap-2">
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  班级列表
                </h2>
                <span className={consoleBadgeClass("neutral")}>{classes.length} 个</span>
              </div>
              {classes.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  暂未创建班级
                </div>
              ) : (
                <div className="grid max-h-60 grid-cols-1 gap-2.5 overflow-y-auto p-1 sm:grid-cols-2 lg:grid-cols-3 xl:max-h-[65dvh] xl:grid-cols-1">
                  {classes.map((cls) => {
                    const active = selectedClass?.id === cls.id;
                    return (
                      <button
                        key={cls.id}
                        aria-pressed={active}
                        type="button"
                        onClick={() => setSelectedClassId(cls.id)}
                        data-testid={`org-class-item-${cls.id}`}
                        className={`w-full cursor-pointer rounded-2xl border p-3.5 text-left transition-colors ${
                          active
                            ? "border-[#b6d4fe] bg-[#e8f2ff] dark:border-[#1e4b7a] dark:bg-[#0d2847]"
                            : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <strong className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                            {cls.name}
                          </strong>
                          <span
                            className={consoleBadgeClass(
                              cls.status === "active" ? "green" : "orange",
                            )}
                          >
                            {cls.status === "active" ? "活跃" : "已归档"}
                          </span>
                        </div>
                        <div
                          data-ui-meta
                          className={`apple-tabular mt-1.5 text-[12px] ${
                            active
                              ? "text-[#3a3a3c] dark:text-[#e5e5ea]"
                              : "text-[var(--apple-ink-secondary)]"
                          }`}
                        >
                          {cls.teacher_count} 位教师 · {cls.student_count} 名学生
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </AppleCard>

            {selectedClass ? (
              <div className="min-w-0 space-y-5">
                <AppleCard>
                  <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <h2 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
                        {selectedClass.name}
                      </h2>
                      <span
                        className={consoleBadgeClass(
                          selectedClass.status === "active" ? "green" : "orange",
                        )}
                      >
                        {selectedClass.status === "active" ? "活跃" : "已归档"}
                      </span>
                    </div>
                    <AppleButton
                      variant={selectedClass.status === "active" ? "danger" : "primary"}
                      size="sm"
                      className={
                        selectedClass.status === "active" ? CONSOLE_DANGER_BTN_CLASS : undefined
                      }
                      disabled={submitting}
                      onClick={() => void handleToggleArchive(selectedClass)}
                      data-testid="toggle-class-archive-btn"
                    >
                      {selectedClass.status === "active" ? (
                        <>
                          <Archive className="h-3.5 w-3.5" strokeWidth={1.8} />
                          <span>归档班级</span>
                        </>
                      ) : (
                        <>
                          <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.8} />
                          <span>恢复班级</span>
                        </>
                      )}
                    </AppleButton>
                  </div>

                  <form
                    className="flex flex-wrap items-center gap-2.5"
                    onSubmit={(e) => void handleRenameClass(e)}
                  >
                    <input
                      aria-label="修改班级名称"
                      className="h-9 w-full max-w-[320px] rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)]"
                      required
                      maxLength={128}
                      value={renameValue}
                      onChange={(e) => setRenameValue(e.target.value)}
                    />
                    <AppleButton type="submit" variant="secondary" size="sm" disabled={submitting}>
                      重命名
                    </AppleButton>
                  </form>
                </AppleCard>

                <div className="grid grid-cols-1 items-start gap-5">
                <AppleCard>
                  <div className="mb-4 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
                      >
                        <GraduationCap className="h-4 w-4" strokeWidth={1.8} />
                      </span>
                      <h3 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                        授课教师
                      </h3>
                    </div>
                    <span className={consoleBadgeClass("neutral")}>
                      {selectedClass.teachers.length} 位
                    </span>
                  </div>

                  {selectedClass.status === "active" ? (
                    <form
                      className="mb-4 flex flex-wrap items-center gap-2.5"
                      onSubmit={(e) => void handleAssignTeacher(e)}
                    >
                      <select
                        aria-label="选择要分配的教师"
                        className="h-9 min-w-[220px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] sm:max-w-[280px]"
                        value={assignTeacherId}
                        onChange={(e) => setAssignTeacherId(e.target.value)}
                      >
                        <option value="">选择教师或机构管理员</option>
                        {assignableTeachers.map((t) => (
                          <option key={t.id} value={String(t.id)}>
                            {t.display_name} ({t.username})
                          </option>
                        ))}
                      </select>
                      <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-full bg-[var(--apple-surface-secondary)] px-3 py-1.5 text-[13px] font-medium text-[var(--apple-ink)]">
                        <input
                          type="checkbox"
                          checked={assignAsLead}
                          onChange={(e) => setAssignAsLead(e.target.checked)}
                          className="accent-[var(--apple-blue)]"
                        />
                        <span>设为主讲</span>
                      </label>
                      <AppleButton
                        type="submit"
                        variant="primary"
                        size="sm"
                        disabled={submitting || !assignTeacherId}
                      >
                        <UserPlus className="h-3.5 w-3.5" strokeWidth={1.8} />
                        <span>分配教师</span>
                      </AppleButton>
                    </form>
                  ) : null}

                  {selectedClass.teachers.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                    >
                      暂未分配授课教师
                    </div>
                  ) : (
                    <div className="@container/records overflow-x-auto">
                      <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="px-3 py-2.5">用户名</th>
                            <th className="px-3 py-2.5">姓名</th>
                            <th className="px-3 py-2.5">角色</th>
                            <th className="px-3 py-2.5">职责</th>
                            <th className="px-3 py-2.5">操作</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedClass.teachers.map((t) => (
                            <tr
                              key={t.user_id}
                              className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                            >
                              <td data-label="账号" className="px-3 py-3 font-mono text-[var(--apple-ink)]">
                                {t.username}
                              </td>
                              <td data-cell="title" className="px-3 py-3 text-[var(--apple-ink)]">
                                {t.display_name}
                              </td>
                              <td data-label="角色" className="px-3 py-3 text-[var(--apple-ink-secondary)]">
                                {ROLE_LABELS_ZH[t.role]}
                              </td>
                              <td data-label="职责" className="px-3 py-3">
                                <span className={consoleBadgeClass(t.is_lead ? "blue" : "neutral")}>
                                  {t.is_lead ? "主讲教师" : "助教"}
                                </span>
                              </td>
                              <td data-cell="actions" className="px-3 py-3">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {!t.is_lead && selectedClass.status === "active" ? (
                                    <AppleButton
                                      variant="secondary"
                                      size="sm"
                                      disabled={submitting}
                                      onClick={() => void handleSetLead(t.user_id)}
                                    >
                                      设为主讲
                                    </AppleButton>
                                  ) : null}
                                  <AppleButton
                                    variant="danger"
                                    size="sm"
                                    className={CONSOLE_DANGER_BTN_CLASS}
                                    disabled={submitting}
                                    onClick={() => void handleRemoveTeacher(t.user_id)}
                                  >
                                    移出
                                  </AppleButton>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </AppleCard>

                <AppleCard>
                  <div className="mb-4 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                      >
                        <Users className="h-4 w-4" strokeWidth={1.8} />
                      </span>
                      <h3 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                        班级学生
                      </h3>
                    </div>
                    <span className={consoleBadgeClass("neutral")}>
                      {selectedClass.students.length} 人
                    </span>
                  </div>

                  {selectedClass.status === "active" ? (
                    <form
                      className="mb-4 flex flex-wrap items-center gap-2.5"
                      onSubmit={(e) => void handleEnrollStudent(e)}
                    >
                      <select
                        aria-label="选择要加入班级的学生"
                        className="h-9 min-w-[220px] flex-1 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] sm:max-w-[280px]"
                        value={enrollStudentId}
                        onChange={(e) => setEnrollStudentId(e.target.value)}
                      >
                        <option value="">选择机构学生</option>
                        {availableStudents.map((s) => (
                          <option key={s.id} value={String(s.id)}>
                            {s.display_name} ({s.username})
                          </option>
                        ))}
                      </select>
                      <AppleButton
                        type="submit"
                        variant="primary"
                        size="sm"
                        disabled={submitting || !enrollStudentId}
                      >
                        加入班级
                      </AppleButton>
                    </form>
                  ) : null}

                  {selectedClass.students.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                    >
                      该班级暂无学生
                    </div>
                  ) : (
                    <div className="@container/records overflow-x-auto">
                      <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="px-3 py-2.5">用户名</th>
                            <th className="px-3 py-2.5">姓名</th>
                            <th className="px-3 py-2.5">状态</th>
                            <th className="px-3 py-2.5">操作</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selectedClass.students.map((s) => (
                            <tr
                              key={s.user_id}
                              className="border-b border-[var(--apple-glass-border)] last:border-b-0 transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                            >
                              <td data-label="账号" className="px-3 py-3 font-mono text-[var(--apple-ink)]">
                                {s.username}
                              </td>
                              <td data-cell="title" className="px-3 py-3 text-[var(--apple-ink)]">
                                {s.display_name}
                              </td>
                              <td data-label="状态" className="px-3 py-3">
                                <span
                                  className={consoleBadgeClass(
                                    s.status === "active" ? "green" : "red",
                                  )}
                                >
                                  {s.status === "active" ? "正常" : "已停用"}
                                </span>
                              </td>
                              <td data-cell="actions" className="px-3 py-3">
                                <AppleButton
                                  variant="danger"
                                  size="sm"
                                  className={CONSOLE_DANGER_BTN_CLASS}
                                  disabled={submitting}
                                  onClick={() => void handleRemoveStudent(s.user_id)}
                                >
                                  移出
                                </AppleButton>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </AppleCard>
                </div>
              </div>
            ) : (
              <AppleCard>
                <div
                  data-ui-state="empty"
                  className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]"
                >
                  创建班级后可分配授课教师并维护学生名单
                </div>
              </AppleCard>
            )}
          </div>

          <AppleCard id="create-class" data-testid="create-class-card" className="scroll-mt-20">
            <div className="mb-4 flex items-center gap-2.5">
              <span
                className={`inline-flex h-8 w-8 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
              >
                <Plus className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                创建班级
              </h2>
            </div>

            <form
              className="grid grid-cols-1 items-end gap-4 md:grid-cols-3"
              onSubmit={(e) => void handleCreateClass(e)}
            >
              <div className="space-y-1.5">
                <label
                  htmlFor="create-class-name"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  班级名称
                </label>
                <input
                  id="create-class-name"
                  className={INPUT_CLASS}
                  required
                  maxLength={128}
                  placeholder="例如：提高组一班"
                  value={newClassName}
                  onChange={(e) => setNewClassName(e.target.value)}
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="create-class-lead"
                  className="block text-[13px] font-medium text-[var(--apple-ink)]"
                >
                  初始主讲教师
                </label>
                <select
                  id="create-class-lead"
                  className={INPUT_CLASS}
                  value={newLeadTeacherId}
                  onChange={(e) => setNewLeadTeacherId(e.target.value)}
                >
                  <option value="">暂不指定</option>
                  {assignableTeachers.map((t) => (
                    <option key={t.id} value={String(t.id)}>
                      {t.display_name} ({t.username} · {ROLE_LABELS_ZH[t.role]})
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <AppleButton
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={submitting}
                  data-testid="create-class-submit"
                >
                  {submitting ? "创建中..." : "创建班级"}
                </AppleButton>
              </div>
            </form>
          </AppleCard>
        </>
      ) : (
        <AppleCard data-testid="org-context-loading">正在加载机构数据...</AppleCard>
      )}
    </motion.div>
  );
}
