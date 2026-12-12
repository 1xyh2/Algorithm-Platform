"use client";

import { motion } from "motion/react";
import {
  Clock,
  Download,
  History,
  Play,
  RefreshCw,
  Square,
  Timer,
  UserCheck,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import { fetchTeachClasses, getLocalizedApiError, isAbortError } from "@/lib/api-client";
import {
  closeTeachAttendanceSession,
  createTeachAttendanceSession,
  downloadTeachClassAttendanceCsv,
  extendTeachAttendanceSession,
  fetchTeachAttendanceAuditLogs,
  fetchTeachAttendanceSessionDetail,
  fetchTeachClassAttendanceSessions,
  fetchTeachClassAttendanceSummary,
  overrideTeachAttendanceRecord,
  refreshTeachAttendanceCode,
} from "@/lib/attendance-api";
import {
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceAuditLogItem,
  type AttendanceRecordStatus,
  type AttendanceSessionDetail,
  type AttendanceSessionStatus,
  type AttendanceSessionSummary,
  type ClassAttendanceSummary,
} from "@/lib/attendance-types";
import {
  CONSOLE_BANNER_TONES,
  CONSOLE_DANGER_BTN_CLASS,
  CONSOLE_ICON_TONES,
  CONSOLE_KPI_TEXT_TONES,
  CONSOLE_SELECTED_CARD_CLASS,
} from "@/lib/console-contrast";
import type { ClassDetail } from "@/lib/types";

interface OverrideDraft {
  status: AttendanceRecordStatus;
  note: string;
}

function attendanceRecordMetaZh(status: AttendanceRecordStatus): {
  label: string;
  tone: "green" | "orange" | "blue" | "red";
} {
  switch (status) {
    case "present":
      return { label: "已出勤", tone: "green" };
    case "late":
      return { label: "迟到", tone: "orange" };
    case "excused":
      return { label: "请假", tone: "blue" };
    case "absent":
      return { label: "缺勤", tone: "red" };
  }
}

function attendanceSessionMetaZh(
  status: AttendanceSessionStatus,
  isActiveWindow: boolean,
): { label: string; tone: "green" | "orange" | "neutral" } {
  if (status === "closed") {
    return { label: "已结束", tone: "neutral" };
  }
  return isActiveWindow
    ? { label: "进行中", tone: "green" }
    : { label: "已截止", tone: "orange" };
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none transition-colors focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:ring-3 focus:ring-[var(--apple-blue-soft)] disabled:opacity-50";

export function TeachAttendanceView() {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [classesLoadedScope, setClassesLoadedScope] = useState<string | null>(null);
  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);

  const [sessions, setSessions] = useState<AttendanceSessionSummary[]>([]);
  const [summary, setSummary] = useState<ClassAttendanceSummary | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<number | null>(null);
  const [sessionDetail, setSessionDetail] = useState<AttendanceSessionDetail | null>(null);
  const [auditLogs, setAuditLogs] = useState<AttendanceAuditLogItem[]>([]);
  const [overrideDrafts, setOverrideDrafts] = useState<Record<number, OverrideDraft>>({});

  const [titleInput, setTitleInput] = useState("");
  const [durationInput, setDurationInput] = useState("10");
  const [graceInput, setGraceInput] = useState("0");

  const [loadingClasses, setLoadingClasses] = useState(true);
  const [loadingClassData, setLoadingClassData] = useState(false);
  const [loadingSessionDetail, setLoadingSessionDetail] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const scopeEpochRef = useRef(0);
  const sessionSwitchEpochRef = useRef(0);
  const classesReqRef = useRef(0);
  const classDataReqRef = useRef(0);
  const detailReqIdRef = useRef(0);
  const mutationReqRef = useRef(0);
  const classesControllerRef = useRef<AbortController | null>(null);
  const classDataControllerRef = useRef<AbortController | null>(null);
  const detailControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = isSuperAdmin
    ? actingOrgId !== null
      ? `acting:${actingOrgId}`
      : "none"
    : `native:${user.org_id ?? "none"}`;
  const tz = summary?.timezone ?? actingOrg?.timezone ?? "Asia/Shanghai";

  const abortAllRequests = useCallback(() => {
    classesControllerRef.current?.abort();
    classesControllerRef.current = null;
    classDataControllerRef.current?.abort();
    classDataControllerRef.current = null;
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
  }, []);

  const syncDraftsFromDetail = useCallback((detail: AttendanceSessionDetail) => {
    const next: Record<number, OverrideDraft> = {};
    for (const rec of detail.records) {
      next[rec.student_id] = {
        status: rec.status,
        note: rec.note ?? "",
      };
    }
    setOverrideDrafts(next);
  }, []);

  useEffect(() => {
    scopeEpochRef.current += 1;
    sessionSwitchEpochRef.current += 1;
    detailReqIdRef.current += 1;
    mutationReqRef.current += 1;
    abortAllRequests();
    const epoch = scopeEpochRef.current;
    const reqId = ++classesReqRef.current;

    setClasses([]);
    setClassesLoadedScope(null);
    setSelectedClassId(null);
    setSessions([]);
    setSummary(null);
    setSelectedSessionId(null);
    setSessionDetail(null);
    setLoadingSessionDetail(false);
    setAuditLogs([]);
    setOverrideDrafts({});
    setLoadingClassData(false);
    setBusyAction(null);
    setError(null);
    setFeedback(null);

    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoadingClasses(!needsActingOrg);
      return;
    }

    const controller = new AbortController();
    classesControllerRef.current = controller;
    setLoadingClasses(true);

    fetchTeachClasses(targetOrgId, controller.signal)
      .then((list) => {
        if (
          controller.signal.aborted ||
          reqId !== classesReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setClasses(list);
        setClassesLoadedScope(scopeKey);
        const defaultCls = list.find((c) => c.status === "active") ?? list[0] ?? null;
        setSelectedClassId(defaultCls ? defaultCls.id : null);
        setLoadingClasses(false);
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          reqId !== classesReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(getLocalizedApiError(err, "加载班级列表失败"));
        setLoadingClasses(false);
      })
      .finally(() => {
        if (classesControllerRef.current === controller) {
          classesControllerRef.current = null;
        }
      });

    return () => {
      scopeEpochRef.current += 1;
      sessionSwitchEpochRef.current += 1;
      abortAllRequests();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, targetOrgId, scopeKey, abortAllRequests]);

  const loadClassAttendance = useCallback(
    async (classId: number, preferredSessionId?: number | null) => {
      classDataControllerRef.current?.abort();
      const controller = new AbortController();
      classDataControllerRef.current = controller;
      const epoch = scopeEpochRef.current;
      const reqId = ++classDataReqRef.current;
      setLoadingClassData(true);
      try {
        const [sessionList, summaryData] = await Promise.all([
          fetchTeachClassAttendanceSessions(classId, targetOrgId, controller.signal),
          fetchTeachClassAttendanceSummary(classId, targetOrgId, controller.signal),
        ]);
        if (
          controller.signal.aborted ||
          reqId !== classDataReqRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setSessions(sessionList);
        setSummary(summaryData);
        setSelectedSessionId((currentId) => {
          const desired = preferredSessionId ?? currentId;
          if (desired && sessionList.some((s) => s.id === desired)) {
            return desired;
          }
          return sessionList[0]?.id ?? null;
        });
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          reqId !== classDataReqRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(getLocalizedApiError(err, "加载班级考勤数据失败"));
      } finally {
        if (
          !controller.signal.aborted &&
          reqId === classDataReqRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoadingClassData(false);
        }
        if (classDataControllerRef.current === controller) {
          classDataControllerRef.current = null;
        }
      }
    },
    [targetOrgId],
  );

  useEffect(() => {
    classDataControllerRef.current?.abort();
    classDataControllerRef.current = null;
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    sessionSwitchEpochRef.current += 1;
    detailReqIdRef.current += 1;
    mutationReqRef.current += 1;

    setSessions([]);
    setSummary(null);
    setSelectedSessionId(null);
    setSessionDetail(null);
    setLoadingSessionDetail(false);
    setAuditLogs([]);
    setOverrideDrafts({});
    setLoadingClassData(false);
    setBusyAction(null);
    if (selectedClassId === null || classesLoadedScope !== scopeKey) {
      return;
    }
    void loadClassAttendance(selectedClassId, null);
    return () => {
      classDataControllerRef.current?.abort();
      classDataControllerRef.current = null;
      detailControllerRef.current?.abort();
      detailControllerRef.current = null;
    };
  }, [selectedClassId, classesLoadedScope, scopeKey, loadClassAttendance]);

  const loadSessionDetail = useCallback(
    async (sessionId: number) => {
      detailControllerRef.current?.abort();
      const controller = new AbortController();
      detailControllerRef.current = controller;
      const epoch = scopeEpochRef.current;
      const switchEpoch = sessionSwitchEpochRef.current;
      const reqId = ++detailReqIdRef.current;
      setLoadingSessionDetail(true);
      try {
        const [detail, logs] = await Promise.all([
          fetchTeachAttendanceSessionDetail(sessionId, targetOrgId, controller.signal),
          fetchTeachAttendanceAuditLogs(sessionId, targetOrgId, controller.signal),
        ]);
        if (
          controller.signal.aborted ||
          reqId !== detailReqIdRef.current ||
          epoch !== scopeEpochRef.current ||
          switchEpoch !== sessionSwitchEpochRef.current ||
          detail.id !== sessionId
        ) {
          return;
        }
        setSessionDetail(detail);
        setAuditLogs(logs);
        syncDraftsFromDetail(detail);
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          reqId !== detailReqIdRef.current ||
          epoch !== scopeEpochRef.current ||
          switchEpoch !== sessionSwitchEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setError(getLocalizedApiError(err, "加载点名详情失败"));
      } finally {
        if (
          !controller.signal.aborted &&
          reqId === detailReqIdRef.current &&
          epoch === scopeEpochRef.current &&
          switchEpoch === sessionSwitchEpochRef.current
        ) {
          setLoadingSessionDetail(false);
        }
        if (detailControllerRef.current === controller) {
          detailControllerRef.current = null;
        }
      }
    },
    [targetOrgId, syncDraftsFromDetail],
  );

  useEffect(() => {
    sessionSwitchEpochRef.current += 1;
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    detailReqIdRef.current += 1;
    setSessionDetail(null);
    setAuditLogs([]);
    setOverrideDrafts({});

    if (selectedSessionId === null) {
      setLoadingSessionDetail(false);
      return;
    }
    void loadSessionDetail(selectedSessionId);
    return () => {
      detailControllerRef.current?.abort();
      detailControllerRef.current = null;
    };
  }, [selectedSessionId, loadSessionDetail]);

  const activeSessionDetail =
    sessionDetail !== null && sessionDetail.id === selectedSessionId ? sessionDetail : null;

  const handleSelectSession = (nextSessionId: number) => {
    if (nextSessionId === selectedSessionId) {
      if (activeSessionDetail === null && !loadingSessionDetail) {
        void loadSessionDetail(nextSessionId);
      }
      return;
    }
    detailControllerRef.current?.abort();
    detailControllerRef.current = null;
    detailReqIdRef.current += 1;
    sessionSwitchEpochRef.current += 1;
    setSessionDetail(null);
    setAuditLogs([]);
    setOverrideDrafts({});
    setLoadingSessionDetail(true);
    setSelectedSessionId(nextSessionId);
  };

  const handleCreateSession = async (event: FormEvent) => {
    event.preventDefault();
    if (selectedClassId === null) {
      return;
    }
    const duration = Number.parseInt(durationInput, 10);
    const grace = Number.parseInt(graceInput, 10);
    if (!Number.isInteger(duration) || duration < 1 || duration > 240) {
      setError("签到时长须在 1 至 240 分钟之间");
      return;
    }
    if (!Number.isInteger(grace) || grace < 0 || grace > 120) {
      setError("迟到宽限须在 0 至 120 分钟之间");
      return;
    }

    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const mutationId = ++mutationReqRef.current;
    const scopedClassId = selectedClassId;
    const scopedOrgId = targetOrgId;
    setBusyAction("create");
    setError(null);
    setFeedback(null);
    try {
      const created = await createTeachAttendanceSession(
        scopedClassId,
        {
          title: titleInput.trim() || null,
          duration_minutes: duration,
          late_grace_minutes: grace,
        },
        scopedOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current
      ) {
        return;
      }
      setTitleInput("");
      setSelectedSessionId(created.id);
      setFeedback(
        `已发起点名场次 #${created.id}，签到码 ${created.checkin_code}（已锁定 ${created.counts.total_students} 名学生名单）。`,
      );
      await loadClassAttendance(scopedClassId, created.id);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setError(getLocalizedApiError(err, "发起课堂点名失败"));
    } finally {
      if (epoch === scopeEpochRef.current && mutationId === mutationReqRef.current) {
        setBusyAction(null);
      }
      if (mutationControllerRef.current === controller) {
        mutationControllerRef.current = null;
      }
    }
  };

  const handleSessionMutation = async (
    targetSessionId: number,
    actionKey: string,
    fn: (signal: AbortSignal) => Promise<AttendanceSessionDetail>,
    successMsg: (updated: AttendanceSessionDetail) => string,
  ) => {
    if (
      selectedClassId === null ||
      activeSessionDetail === null ||
      activeSessionDetail.id !== targetSessionId ||
      selectedSessionId !== targetSessionId
    ) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const switchEpoch = sessionSwitchEpochRef.current;
    const mutationId = ++mutationReqRef.current;
    const scopedClassId = selectedClassId;
    setBusyAction(actionKey);
    setError(null);
    setFeedback(null);
    try {
      const updated = await fn(controller.signal);
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current
      ) {
        return;
      }
      if (switchEpoch === sessionSwitchEpochRef.current && updated.id === targetSessionId) {
        setSessionDetail(updated);
        syncDraftsFromDetail(updated);
      }
      setFeedback(successMsg(updated));
      await loadClassAttendance(
        scopedClassId,
        switchEpoch === sessionSwitchEpochRef.current ? updated.id : undefined,
      );
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setError(getLocalizedApiError(err, "更新点名状态失败"));
    } finally {
      if (epoch === scopeEpochRef.current && mutationId === mutationReqRef.current) {
        setBusyAction(null);
      }
      if (mutationControllerRef.current === controller) {
        mutationControllerRef.current = null;
      }
    }
  };

  const handleOverrideSave = async (
    targetSessionId: number,
    studentId: number,
    username: string,
  ) => {
    if (
      selectedClassId === null ||
      activeSessionDetail === null ||
      activeSessionDetail.id !== targetSessionId ||
      selectedSessionId !== targetSessionId
    ) {
      return;
    }
    const draft = overrideDrafts[studentId];
    if (!draft) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const switchEpoch = sessionSwitchEpochRef.current;
    const mutationId = ++mutationReqRef.current;
    const scopedClassId = selectedClassId;
    const scopedSessionId = activeSessionDetail.id;
    const scopedOrgId = targetOrgId;
    setBusyAction(`override-${studentId}`);
    setError(null);
    setFeedback(null);
    try {
      await overrideTeachAttendanceRecord(
        scopedSessionId,
        studentId,
        { status: draft.status, note: draft.note.trim() || null },
        scopedOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current
      ) {
        return;
      }
      const nextStatusLabel = attendanceRecordMetaZh(draft.status).label;
      setFeedback(`已更新 ${username} 的考勤状态为「${nextStatusLabel}」（已记入审计日志）。`);
      if (switchEpoch === sessionSwitchEpochRef.current) {
        await Promise.all([
          loadSessionDetail(scopedSessionId),
          loadClassAttendance(scopedClassId, scopedSessionId),
        ]);
      } else {
        await loadClassAttendance(scopedClassId, undefined);
      }
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setError(getLocalizedApiError(err, "手动改签考勤失败"));
    } finally {
      if (epoch === scopeEpochRef.current && mutationId === mutationReqRef.current) {
        setBusyAction(null);
      }
      if (mutationControllerRef.current === controller) {
        mutationControllerRef.current = null;
      }
    }
  };

  const handleExportCsv = async () => {
    if (selectedClassId === null) {
      return;
    }
    mutationControllerRef.current?.abort();
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const epoch = scopeEpochRef.current;
    const mutationId = ++mutationReqRef.current;
    const scopedClassId = selectedClassId;
    const scopedOrgId = targetOrgId;
    setBusyAction("export");
    setError(null);
    setFeedback(null);
    try {
      const { filename } = await downloadTeachClassAttendanceCsv(
        scopedClassId,
        scopedOrgId,
        controller.signal,
      );
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current
      ) {
        return;
      }
      setFeedback(`已导出考勤汇总表（${filename}）。`);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        epoch !== scopeEpochRef.current ||
        mutationId !== mutationReqRef.current ||
        isAbortError(err)
      ) {
        return;
      }
      setError(getLocalizedApiError(err, "导出考勤表失败"));
    } finally {
      if (epoch === scopeEpochRef.current && mutationId === mutationReqRef.current) {
        setBusyAction(null);
      }
      if (mutationControllerRef.current === controller) {
        mutationControllerRef.current = null;
      }
    }
  };

  const currentClass = classes.find((c) => c.id === selectedClassId) ?? null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="apple-display text-[28px] font-semibold text-[var(--apple-ink)]">
          课堂点名
        </h1>

        {classes.length > 0 && selectedClassId !== null ? (
          <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2.5">
            <select
              aria-label="选择班级"
              data-testid="attendance-class-select"
              disabled={busyAction !== null}
              value={String(selectedClassId)}
              onChange={(e) => setSelectedClassId(Number.parseInt(e.target.value, 10))}
              className="h-10 min-w-0 max-w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[14px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] sm:min-w-[220px]"
            >
              {classes.map((cls) => (
                <option key={cls.id} value={String(cls.id)}>
                  {cls.name}（{cls.student_count} 人）
                </option>
              ))}
            </select>
            <AppleButton
              variant="secondary"
              size="md"
              disabled={busyAction !== null}
              data-testid="attendance-export-csv-btn"
              onClick={() => void handleExportCsv()}
            >
              <Download className="h-4 w-4" strokeWidth={1.8} />
              <span>{busyAction === "export" ? "导出中..." : "导出考勤表"}</span>
            </AppleButton>
          </div>
        ) : null}
      </div>

      {waitingForInitialOrg || switchingOrg || loadingClasses ? (
        <AppleCard data-testid="attendance-loading">正在加载课堂点名控制台...</AppleCard>
      ) : needsActingOrg ? (
        <ActingOrgRequiredCard scopeLabel="课堂点名" />
      ) : (
        <>
          {error ? (
            <div
              role="alert"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.red}`}
            >
              {error}
            </div>
          ) : null}
          {feedback ? (
            <div
              role="status"
              data-testid="attendance-feedback"
              className={`rounded-2xl px-4 py-3 text-[14px] font-medium ${CONSOLE_BANNER_TONES.green}`}
            >
              {feedback}
            </div>
          ) : null}

          {classes.length === 0 ? (
            <AppleCard>
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-[14px] text-[var(--apple-ink-secondary)]"
              >
                暂未分配授课班级
              </div>
            </AppleCard>
          ) : (
            <>
              <AppleCard data-testid="start-session-form">
                <div className="mb-4 flex items-center gap-2.5">
                  <span
                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.blue}`}
                  >
                    <Play className="h-4 w-4" strokeWidth={1.8} />
                  </span>
                  <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                    发起新点名{currentClass ? ` · ${currentClass.name}` : ""}
                  </h2>
                </div>
                <form
                  className="grid grid-cols-2 gap-3.5 lg:grid-cols-[minmax(0,2fr)_1fr_1fr_auto]"
                  onSubmit={(e) => void handleCreateSession(e)}
                >
                  <div className="col-span-2 space-y-1.5 lg:col-span-1">
                    <label
                      htmlFor="att-title"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      点名主题（可选）
                    </label>
                    <input
                      id="att-title"
                      data-testid="attendance-title-input"
                      placeholder="如：第 5 周动态规划课"
                      maxLength={128}
                      value={titleInput}
                      onChange={(e) => setTitleInput(e.target.value)}
                      className={INPUT_CLASS}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="att-duration"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      有效时长（分钟）
                    </label>
                    <input
                      id="att-duration"
                      type="number"
                      min={1}
                      max={240}
                      data-testid="attendance-duration-input"
                      value={durationInput}
                      onChange={(e) => setDurationInput(e.target.value)}
                      className={`${INPUT_CLASS} apple-tabular font-mono`}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label
                      htmlFor="att-grace"
                      className="block text-[13px] font-medium text-[var(--apple-ink)]"
                    >
                      迟到宽限（分钟）
                    </label>
                    <input
                      id="att-grace"
                      type="number"
                      min={0}
                      max={120}
                      data-testid="attendance-grace-input"
                      value={graceInput}
                      onChange={(e) => setGraceInput(e.target.value)}
                      className={`${INPUT_CLASS} apple-tabular font-mono`}
                    />
                  </div>
                  <div className="col-span-2 flex items-end lg:col-span-1">
                    <AppleButton
                      type="submit"
                      variant="primary"
                      size="md"
                      fullWidth
                      disabled={busyAction !== null || currentClass?.status === "archived"}
                      data-testid="start-attendance-session-btn"
                    >
                      {busyAction === "create" ? "发起中..." : "发起课堂点名"}
                    </AppleButton>
                  </div>
                </form>
              </AppleCard>

              <div className={`grid grid-cols-1 items-start gap-5 ${sessions.length > 0 ? "lg:grid-cols-[minmax(235px,27%)_minmax(0,1fr)]" : ""}`}>
                <div className="min-w-0">
                  <AppleCard className="flex h-full flex-col">
                    <div className="mb-4 flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2.5">
                        <span
                          className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.purple}`}
                        >
                          <Clock className="h-4 w-4" strokeWidth={1.8} />
                        </span>
                        <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                          历史场次
                        </h2>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {loadingClassData ? <AppleBadge tone="blue">同步中</AppleBadge> : null}
                        <AppleBadge tone="neutral">{sessions.length}</AppleBadge>
                      </div>
                    </div>

                    {sessions.length === 0 ? (
                      <div
                        data-ui-state="empty"
                        className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                      >
                        当前班级暂无点名记录
                      </div>
                    ) : (
                      <div className="flex max-h-60 flex-col gap-2 overflow-y-auto p-1 lg:max-h-[60dvh]">
                        {sessions.map((sess) => {
                          const active = selectedSessionId === sess.id;
                          const badge = attendanceSessionMetaZh(sess.status, sess.is_active_window);
                          return (
                            <button
                              key={sess.id}
                              type="button"
                              data-testid={`session-list-item-${sess.id}`}
                              onClick={() => handleSelectSession(sess.id)}
                              className={`flex w-full cursor-pointer flex-col gap-1.5 rounded-2xl border p-3.5 text-left transition-colors ${
                                active
                                  ? CONSOLE_SELECTED_CARD_CLASS
                                  : "border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] hover:bg-[var(--apple-surface-tertiary)]"
                              }`}
                            >
                              <div className="flex items-center justify-between gap-2">
                                <strong className="truncate text-[14px] font-semibold text-[var(--apple-ink)]">
                                  #{sess.id}
                                  {sess.title ? ` · ${sess.title}` : ""}
                                </strong>
                                <AppleBadge tone={badge.tone}>{badge.label}</AppleBadge>
                              </div>
                              <div
                                data-ui-meta=""
                                className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                              >
                                {formatUtcTimestamp(sess.opens_at, tz)}
                              </div>
                              <div
                                data-ui-meta=""
                                className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                              >
                                出勤 {sess.counts.present} · 迟到 {sess.counts.late} · 请假{" "}
                                {sess.counts.excused} · 缺勤 {sess.counts.absent} ·{" "}
                                {formatAttendanceRate(sess.counts.attendance_rate)}
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </AppleCard>
                </div>

                <div className="min-w-0 space-y-5 empty:hidden">
                  {activeSessionDetail ? (
                    <>
                      <AppleCard data-testid="attendance-session-detail">
                        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
                          <div>
                            <h2 className="apple-heading text-[20px] font-semibold text-[var(--apple-ink)]">
                              点名场次 #{activeSessionDetail.id}
                              {activeSessionDetail.title ? ` · ${activeSessionDetail.title}` : ""}
                            </h2>
                            <div
                              data-ui-meta=""
                              className="apple-tabular mt-1 font-mono text-[12.5px] text-[var(--apple-ink-secondary)]"
                            >
                              开始 {formatUtcTimestamp(activeSessionDetail.opens_at, tz)} · 截止{" "}
                              {formatUtcTimestamp(activeSessionDetail.closes_at, tz)} · 迟到截止{" "}
                              {formatUtcTimestamp(activeSessionDetail.late_until, tz)}
                            </div>
                          </div>
                          <AppleBadge
                            tone={
                              attendanceSessionMetaZh(
                                activeSessionDetail.status,
                                activeSessionDetail.is_active_window,
                              ).tone
                            }
                            data-testid="attendance-session-status"
                          >
                            {
                              attendanceSessionMetaZh(
                                activeSessionDetail.status,
                                activeSessionDetail.is_active_window,
                              ).label
                            }
                          </AppleBadge>
                        </div>

                        <div className="mb-5 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[#b6d4fe] bg-[#e8f2ff] p-4 dark:border-[#1e4b7a] dark:bg-[#0d2847]">
                          <div className="flex flex-wrap items-center gap-4">
                            <span className="text-[13px] font-medium text-[#0055b3] dark:text-[#93c5fd]">
                              动态签到码
                            </span>
                            <div
                              data-testid="attendance-checkin-code"
                              className="apple-tabular rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-5 py-2 font-mono text-[32px] font-bold tracking-[0.22em] text-[#0055b3] shadow-[var(--apple-shadow-sm)] dark:text-[#60a5fa]"
                            >
                              {activeSessionDetail.checkin_code}
                            </div>
                          </div>
                          <div className="flex flex-wrap items-center gap-2">
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={
                                busyAction !== null || activeSessionDetail.status === "closed"
                              }
                              data-testid="attendance-refresh-code-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  activeSessionDetail.id,
                                  "refresh-code",
                                  (signal) =>
                                    refreshTeachAttendanceCode(
                                      activeSessionDetail.id,
                                      targetOrgId,
                                      signal,
                                    ),
                                  (u) => `已刷新签到码为 ${u.checkin_code}。`,
                                )
                              }
                            >
                              <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>刷新签到码</span>
                            </AppleButton>
                            <AppleButton
                              variant="secondary"
                              size="sm"
                              disabled={
                                busyAction !== null || activeSessionDetail.status === "closed"
                              }
                              data-testid="attendance-extend-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  activeSessionDetail.id,
                                  "extend",
                                  (signal) =>
                                    extendTeachAttendanceSession(
                                      activeSessionDetail.id,
                                      { extend_minutes: 5 },
                                      targetOrgId,
                                      signal,
                                    ),
                                  () => "已延长签到时间 5 分钟。",
                                )
                              }
                            >
                              <Timer className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>延长 5 分钟</span>
                            </AppleButton>
                            <AppleButton
                              variant="danger"
                              size="sm"
                              className={CONSOLE_DANGER_BTN_CLASS}
                              disabled={
                                busyAction !== null || activeSessionDetail.status === "closed"
                              }
                              data-testid="attendance-close-btn"
                              onClick={() =>
                                void handleSessionMutation(
                                  activeSessionDetail.id,
                                  "close",
                                  (signal) =>
                                    closeTeachAttendanceSession(
                                      activeSessionDetail.id,
                                      targetOrgId,
                                      signal,
                                    ),
                                  () => `已结束点名场次 #${activeSessionDetail.id}。`,
                                )
                              }
                            >
                              <Square className="h-3.5 w-3.5" strokeWidth={1.8} />
                              <span>结束点名</span>
                            </AppleButton>
                          </div>
                        </div>

                        <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-5">
                          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3">
                            <div
                              className="text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                              data-ui-meta=""
                            >
                              已出勤
                            </div>
                            <div
                              className={`apple-tabular mt-1 font-mono text-2xl font-bold ${CONSOLE_KPI_TEXT_TONES.green}`}
                            >
                              {activeSessionDetail.counts.present}
                            </div>
                          </div>
                          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3">
                            <div
                              className="text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                              data-ui-meta=""
                            >
                              迟到
                            </div>
                            <div
                              className={`apple-tabular mt-1 font-mono text-2xl font-bold ${CONSOLE_KPI_TEXT_TONES.orange}`}
                            >
                              {activeSessionDetail.counts.late}
                            </div>
                          </div>
                          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3">
                            <div
                              className="text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                              data-ui-meta=""
                            >
                              请假
                            </div>
                            <div
                              className={`apple-tabular mt-1 font-mono text-2xl font-bold ${CONSOLE_KPI_TEXT_TONES.blue}`}
                            >
                              {activeSessionDetail.counts.excused}
                            </div>
                          </div>
                          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3">
                            <div
                              className="text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                              data-ui-meta=""
                            >
                              缺勤
                            </div>
                            <div
                              className={`apple-tabular mt-1 font-mono text-2xl font-bold ${CONSOLE_KPI_TEXT_TONES.red}`}
                            >
                              {activeSessionDetail.counts.absent}
                            </div>
                          </div>
                          <div className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3">
                            <div
                              className="text-[12px] font-medium text-[var(--apple-ink-secondary)]"
                              data-ui-meta=""
                            >
                              出勤率
                            </div>
                            <div className="apple-tabular mt-1 font-mono text-2xl font-bold text-[var(--apple-ink)]">
                              {formatAttendanceRate(activeSessionDetail.counts.attendance_rate)}
                            </div>
                          </div>
                        </div>

                        <div className="mb-3 flex items-center justify-between gap-2">
                          <h3 className="apple-heading text-[15px] font-semibold text-[var(--apple-ink)]">
                            点名快照名单（{activeSessionDetail.records.length} 人）
                          </h3>
                        </div>

                        {activeSessionDetail.records.length === 0 ? (
                          <div
                            data-ui-state="empty"
                            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                          >
                            发起点名时班级暂无在读学生
                          </div>
                        ) : (
                          <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                            <table data-records="standard"
                              data-testid="attendance-records-table"
                              className="w-full min-w-[700px] border-collapse text-left text-[13.5px]"
                            >
                              <thead>
                                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                                  <th className="whitespace-nowrap px-3.5 py-2.5">学生</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">状态</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">签到时间</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">手动改签</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                                {activeSessionDetail.records.map((rec) => {
                                  const draft = overrideDrafts[rec.student_id] ?? {
                                    status: rec.status,
                                    note: rec.note ?? "",
                                  };
                                  const badge = attendanceRecordMetaZh(rec.status);
                                  return (
                                    <tr
                                      key={`${activeSessionDetail.id}-${rec.student_id}`}
                                      data-testid={`attendance-record-row-${rec.username}`}
                                      className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                                    >
                                      <td data-cell="title" className="px-3.5 py-2.5">
                                        <Link
                                          href={`/profile/${encodeURIComponent(rec.username)}`}
                                          className="block hover:text-[var(--apple-blue)]"
                                        >
                                          <div className="font-semibold text-[var(--apple-ink)]">
                                            {rec.display_name}
                                          </div>
                                          <div
                                            data-ui-meta=""
                                            className="font-mono text-[12px] text-[var(--apple-ink-secondary)]"
                                          >
                                            {rec.username}
                                          </div>
                                        </Link>
                                      </td>
                                      <td data-label="状态" className="px-3.5 py-2.5">
                                        <AppleBadge tone={badge.tone}>{badge.label}</AppleBadge>
                                        {rec.note ? (
                                          <div
                                            data-ui-meta=""
                                            className="mt-1 text-[12px] text-[var(--apple-ink-secondary)]"
                                          >
                                            {rec.note}
                                          </div>
                                        ) : null}
                                      </td>
                                      <td data-label="签到时间" className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                        {formatUtcTimestamp(rec.checked_in_at, tz)}
                                      </td>
                                      <td data-cell="actions" className="min-w-[290px] whitespace-nowrap px-3.5 py-2.5">
                                        <div className="flex items-center gap-2 whitespace-nowrap">
                                          <select
                                            aria-label={`修改 ${rec.username} 考勤状态`}
                                            data-testid={`override-status-${rec.username}`}
                                            value={draft.status}
                                            onChange={(e) =>
                                              setOverrideDrafts((prev) => ({
                                                ...prev,
                                                [rec.student_id]: {
                                                  ...draft,
                                                  status: e.target.value as AttendanceRecordStatus,
                                                },
                                              }))
                                            }
                                            className="h-8 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)]"
                                          >
                                            <option value="present">已出勤</option>
                                            <option value="late">迟到</option>
                                            <option value="excused">请假</option>
                                            <option value="absent">缺勤</option>
                                          </select>
                                          <input
                                            type="text"
                                            placeholder="备注（可选）"
                                            aria-label={`${rec.username} 改签备注`}
                                            data-testid={`override-note-${rec.username}`}
                                            value={draft.note}
                                            onChange={(e) =>
                                              setOverrideDrafts((prev) => ({
                                                ...prev,
                                                [rec.student_id]: {
                                                  ...draft,
                                                  note: e.target.value,
                                                },
                                              }))
                                            }
                                            className="h-8 w-36 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[13px] text-[var(--apple-ink)] outline-none focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)]"
                                          />
                                          <AppleButton
                                            variant="primary"
                                            size="sm"
                                            disabled={busyAction !== null}
                                            data-testid={`override-save-${rec.username}`}
                                            onClick={() =>
                                              void handleOverrideSave(
                                                activeSessionDetail.id,
                                                rec.student_id,
                                                rec.username,
                                              )
                                            }
                                          >
                                            保存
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

                      <AppleCard data-testid="attendance-audit-logs">
                        <div className="mb-4 flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2.5">
                            <span
                              className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.orange}`}
                            >
                              <History className="h-4 w-4" strokeWidth={1.8} />
                            </span>
                            <h3 className="apple-heading text-[16px] font-semibold text-[var(--apple-ink)]">
                              手动改签审计日志
                            </h3>
                          </div>
                          <AppleBadge tone="neutral">{auditLogs.length}</AppleBadge>
                        </div>

                        {auditLogs.length === 0 ? (
                          <div
                            data-ui-state="empty"
                            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[14px] text-[var(--apple-ink-secondary)]"
                          >
                            当前场次暂无改签记录
                          </div>
                        ) : (
                          <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
                            <table data-records="standard" className="w-full min-w-[640px] border-collapse text-left text-[13px]">
                              <thead>
                                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                                  <th className="whitespace-nowrap px-3.5 py-2.5">时间</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">操作人</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">学生</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">状态变更</th>
                                  <th className="whitespace-nowrap px-3.5 py-2.5">备注</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                                {auditLogs.map((log) => (
                                  <tr key={log.id} data-testid={`audit-log-row-${log.id}`}>
                                    <td data-label="时间" className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                      {formatUtcTimestamp(log.created_at, tz)}
                                    </td>
                                    <td data-label="操作人" className="px-3.5 py-2.5 font-mono">
                                      {log.actor_username}
                                    </td>
                                    <td data-cell="title" className="px-3.5 py-2.5">
                                      <span className="font-medium text-[var(--apple-ink)]">
                                        {log.student_display_name}
                                      </span>{" "}
                                      <span className="font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                                        ({log.student_username})
                                      </span>
                                    </td>
                                    <td data-label="状态变更" className="px-3.5 py-2.5 font-medium text-[var(--apple-ink)]">
                                      {attendanceRecordMetaZh(log.from_status).label} →{" "}
                                      {attendanceRecordMetaZh(log.to_status).label}
                                    </td>
                                    <td data-label="备注" className="px-3.5 py-2.5 text-[var(--apple-ink-secondary)]">
                                      {log.note ?? "—"}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </AppleCard>
                    </>
                  ) : loadingSessionDetail ? (
                    <AppleCard data-testid="attendance-session-detail-loading">
                      <div className="text-[14px] text-[var(--apple-ink-secondary)]">
                        正在加载点名场次详情...
                      </div>
                    </AppleCard>
                  ) : selectedSessionId !== null ? (
                    <AppleCard data-testid="attendance-session-detail-error">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <span className="text-[14px] text-[var(--apple-ink-secondary)]">
                          点名详情加载失败
                        </span>
                        <AppleButton
                          variant="secondary"
                          size="sm"
                          data-testid="attendance-session-detail-retry"
                          onClick={() => void loadSessionDetail(selectedSessionId)}
                        >
                          重试
                        </AppleButton>
                      </div>
                    </AppleCard>
                  ) : sessions.length > 0 ? (
                    <AppleCard className="py-10! text-center text-[14px] text-[var(--apple-ink-secondary)]">
                      <span data-ui-state="empty">请选择点名场次</span>
                    </AppleCard>
                  ) : null}
                </div>
              </div>

              {summary ? (
                <AppleCard data-testid="attendance-summary-table">
                  <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${CONSOLE_ICON_TONES.green}`}
                      >
                        <UserCheck className="h-4 w-4" strokeWidth={1.8} />
                      </span>
                      <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                        班级考勤汇总 · {summary.class_name}
                      </h2>
                    </div>
                    <AppleBadge tone="blue" className="apple-tabular">
                      <Users className="h-3.5 w-3.5" strokeWidth={1.8} />
                      <span>综合出勤率 {formatAttendanceRate(summary.attendance_rate)}</span>
                    </AppleBadge>
                  </div>

                  {summary.students.length === 0 ? (
                    <div
                      data-ui-state="empty"
                      className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-5 text-[14px] text-[var(--apple-ink-secondary)]"
                    >
                      暂无学生考勤记录
                    </div>
                  ) : (
                    <div className="@container/records max-h-[60dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)]">
                      <table data-records="standard" className="w-full min-w-[680px] border-collapse text-left text-[13.5px]">
                        <thead>
                          <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[12px] font-semibold text-[var(--apple-ink-secondary)]">
                            <th className="whitespace-nowrap px-4 py-2.5">学生</th>
                            <th className="whitespace-nowrap px-4 py-2.5">出勤</th>
                            <th className="whitespace-nowrap px-4 py-2.5">迟到</th>
                            <th className="whitespace-nowrap px-4 py-2.5">请假</th>
                            <th className="whitespace-nowrap px-4 py-2.5">缺勤</th>
                            <th className="whitespace-nowrap px-4 py-2.5">总场次</th>
                            <th className="whitespace-nowrap px-4 py-2.5">出勤率</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--apple-glass-border)]">
                          {summary.students.map((st) => (
                            <tr
                              key={st.student_id}
                              data-testid={`attendance-summary-row-${st.username}`}
                              className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                            >
                              <td data-cell="title" className="px-4 py-2.5">
                                <div className="flex flex-wrap items-center gap-2">
                                  <Link
                                    href={`/profile/${encodeURIComponent(st.username)}`}
                                    className="font-semibold text-[var(--apple-ink)] hover:text-[var(--apple-blue)]"
                                  >
                                    {st.display_name}{" "}
                                    <span className="font-mono text-[12.5px] font-normal text-[var(--apple-ink-secondary)]">
                                      ({st.username})
                                    </span>
                                  </Link>
                                  {!st.is_currently_enrolled ? (
                                    <AppleBadge tone="neutral">历史成员</AppleBadge>
                                  ) : null}
                                </div>
                              </td>
                              <td data-label="出勤" className="apple-tabular px-4 py-2.5 font-mono">{st.present}</td>
                              <td data-label="迟到" className="apple-tabular px-4 py-2.5 font-mono">{st.late}</td>
                              <td data-label="请假" className="apple-tabular px-4 py-2.5 font-mono">{st.excused}</td>
                              <td data-label="缺勤" className="apple-tabular px-4 py-2.5 font-mono">{st.absent}</td>
                              <td data-label="总场次" className="apple-tabular px-4 py-2.5 font-mono">
                                {st.total_sessions}
                              </td>
                              <td data-label="出勤率"
                                className="apple-tabular px-4 py-2.5 font-mono font-semibold text-[var(--apple-ink)]"
                                data-testid={`attendance-rate-${st.username}`}
                              >
                                {formatAttendanceRate(st.attendance_rate)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </AppleCard>
              ) : null}
            </>
          )}
        </>
      )}
    </motion.div>
  );
}
