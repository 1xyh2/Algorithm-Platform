"use client";

import { AnimatePresence, motion } from "motion/react";
import {
  Activity,
  AlertTriangle,
  BookOpen,
  CalendarCheck2,
  ClipboardCheck,
  Download,
  Flame,
  History,
  KeyRound,
  Settings2,
  ShieldAlert,
  TrendingUp,
  Trophy,
  UserCog,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CredentialReceiptPanel, type ReceiptPayload } from "@/components/CredentialReceiptPanel";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import { AppleBadge, AppleButton, AppleCard } from "@/components/ui/ApplePrimitives";
import { APPLE_SPRING_DEFAULT } from "@/components/ui/motion-presets";
import {
  ApiClientError,
  getLocalizedApiError,
  isAbortError,
  resetOrgUserPassword,
  resetTeachClassStudentPassword,
} from "@/lib/api-client";
import { overrideTeachAttendanceRecord } from "@/lib/attendance-api";
import {
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceRecordStatus,
} from "@/lib/attendance-types";
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import { SCORING_MODE_META, type ContestScoringMode } from "@/lib/contest-domain";
import { isFeatureEnabled } from "@/lib/feature-flags";
import { ROLE_LABELS_ZH } from "@/lib/navigation-spaces";
import {
  PROFILE_BIO_MAX_LENGTH,
  buildAvatarInitials,
  buildHeatmapWeeks,
  buildPercentileTrendChartModel,
  computeDifficultySharePercent,
  computeProgressBarPercent,
  downloadStudentProfileReportCsv,
  fetchProfileAnalytics,
  formatContestPercentile,
  updateMyProfile,
  validateClientAvatarUrl,
  validateClientBio,
  type ProfileAnalyticsResponse,
  type ProfileRecentSubmissionItem,
  type SelfProfileUpdatePayload,
} from "@/lib/profile-api";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  type SubmissionDetail,
} from "@/lib/submission-api";
import { formatSubmissionStatusZh, getSubmissionBadgeTone } from "@/lib/submission-status";
import {
  WORKSPACE_LANGUAGE_ORDER,
  WORKSPACE_LANGUAGES,
  normalizeWorkspaceLanguage,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";

interface ProfileAnalyticsViewProps {
  username: string;
}

interface LoadedProfileState {
  scopeKey: string;
  data: ProfileAnalyticsResponse;
}

const INPUT_CLASS =
  "h-10 w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-3 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none transition-colors";

const COMPACT_INPUT_CLASS =
  "h-9 min-w-0 max-w-full rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3 text-[13px] text-[var(--apple-ink)] focus:border-[var(--apple-blue)] focus:outline-none";

function attendanceStatusMetaZh(status: AttendanceRecordStatus): {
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

function problemGatedBadgeZh(visibility: string, status: string): string {
  if (visibility === "private") return "私有题目";
  if (status === "draft") return "草稿";
  if (status === "archived") return "已归档";
  return "访问受限";
}

function heatmapCellClass(level: 0 | 1 | 2 | 3 | 4): string {
  if (level === 1) return "bg-[#9be9a8] dark:bg-[#0e4429]";
  if (level === 2) return "bg-[#40c463] dark:bg-[#006d32]";
  if (level === 3) return "bg-[#30a14e] dark:bg-[#26a641]";
  if (level === 4) return "bg-[#216e39] dark:bg-[#39d353]";
  return "bg-[var(--apple-surface-secondary)]";
}

export function ProfileAnalyticsView({ username }: ProfileAnalyticsViewProps) {
  const { user, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [selectedClassId, setSelectedClassId] = useState<number | null>(null);
  const [loaded, setLoaded] = useState<LoadedProfileState | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [avatarBroken, setAvatarBroken] = useState(false);

  const [editOpen, setEditOpen] = useState(false);
  const [avatarUrlInput, setAvatarUrlInput] = useState("");
  const [preferredLanguageInput, setPreferredLanguageInput] = useState<WorkspaceLanguage>("cpp20");
  const [bioInput, setBioInput] = useState("");
  const [currentPasswordInput, setCurrentPasswordInput] = useState("");
  const [newPasswordInput, setNewPasswordInput] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [editFeedback, setEditFeedback] = useState<string | null>(null);

  const [overrideOpen, setOverrideOpen] = useState(false);
  const [overrideSessionId, setOverrideSessionId] = useState<string>("");
  const [overrideStatus, setOverrideStatus] = useState<AttendanceRecordStatus>("present");
  const [overrideNote, setOverrideNote] = useState("");
  const [manageBusy, setManageBusy] = useState<string | null>(null);
  const [manageError, setManageError] = useState<string | null>(null);
  const [manageFeedback, setManageFeedback] = useState<string | null>(null);
  const [resetReceipt, setResetReceipt] = useState<ReceiptPayload | null>(null);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerLoading, setDrawerLoading] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const [drawerDetail, setDrawerDetail] = useState<SubmissionDetail | null>(null);

  const scopeEpochRef = useRef(0);
  const fetchReqIdRef = useRef(0);
  const fetchControllerRef = useRef<AbortController | null>(null);
  const drawerControllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const scopeKey = `${username}::${
    isSuperAdmin
      ? actingOrgId !== null
        ? `acting:${actingOrgId}`
        : "platform"
      : `native:${user.org_id ?? "none"}`
  }::${selectedClassId ?? "all"}`;

  const syncEditFormFromProfile = useCallback((profile: ProfileAnalyticsResponse) => {
    setAvatarUrlInput(profile.avatar_url ?? "");
    setPreferredLanguageInput(normalizeWorkspaceLanguage(profile.preferred_language));
    setBioInput(profile.bio ?? "");
    setCurrentPasswordInput("");
    setNewPasswordInput("");
    setAvatarBroken(false);
  }, []);

  const loadProfile = useCallback(
    async (silent = false) => {
      fetchControllerRef.current?.abort();
      fetchControllerRef.current = null;

      const epoch = scopeEpochRef.current;
      const reqId = ++fetchReqIdRef.current;
      if (waitingForInitialOrg || switchingOrg) {
        setLoaded(null);
        setErrorMessage(null);
        setErrorStatus(null);
        setLoading(true);
        return;
      }

      const controller = new AbortController();
      fetchControllerRef.current = controller;
      if (!silent) {
        setLoaded((prev) => (prev && prev.scopeKey === scopeKey ? prev : null));
        setLoading(true);
      }

      try {
        const res = await fetchProfileAnalytics(username, {
          classId: selectedClassId,
          actingOrgId: targetOrgId,
          signal: controller.signal,
        });
        if (
          controller.signal.aborted ||
          reqId !== fetchReqIdRef.current ||
          epoch !== scopeEpochRef.current
        ) {
          return;
        }
        setLoaded({ scopeKey, data: res });
        setErrorMessage(null);
        setErrorStatus(null);
        if (!silent) {
          syncEditFormFromProfile(res);
        }
      } catch (err: unknown) {
        if (
          controller.signal.aborted ||
          reqId !== fetchReqIdRef.current ||
          epoch !== scopeEpochRef.current ||
          isAbortError(err)
        ) {
          return;
        }
        setLoaded(null);
        if (err instanceof ApiClientError) {
          setErrorStatus(err.status);
          setErrorMessage(getLocalizedApiError(err, "加载个人主页数据失败"));
        } else {
          setErrorStatus(null);
          setErrorMessage("加载个人主页数据失败");
        }
      } finally {
        if (
          !controller.signal.aborted &&
          reqId === fetchReqIdRef.current &&
          epoch === scopeEpochRef.current
        ) {
          setLoading(false);
        }
        if (fetchControllerRef.current === controller) {
          fetchControllerRef.current = null;
        }
      }
    },
    [
      waitingForInitialOrg,
      switchingOrg,
      scopeKey,
      username,
      selectedClassId,
      targetOrgId,
      syncEditFormFromProfile,
    ],
  );

  useEffect(() => {
    setSelectedClassId(null);
    setEditOpen(false);
    setOverrideOpen(false);
    setResetReceipt(null);
    setManageError(null);
    setManageFeedback(null);
    setEditError(null);
    setEditFeedback(null);
  }, [username, actingOrgId]);

  useEffect(() => {
    scopeEpochRef.current += 1;
    fetchControllerRef.current?.abort();
    drawerControllerRef.current?.abort();
    setDrawerOpen(false);
    setDrawerDetail(null);
    setDrawerError(null);
    void loadProfile(false);
    return () => {
      scopeEpochRef.current += 1;
      fetchControllerRef.current?.abort();
      drawerControllerRef.current?.abort();
    };
  }, [loadProfile]);

  const profile =
    !waitingForInitialOrg && !switchingOrg && loaded?.scopeKey === scopeKey ? loaded.data : null;

  const heatmapWeeks = useMemo(() => {
    if (!profile) {
      return [];
    }
    return buildHeatmapWeeks(
      profile.practice.heatmap_start_date,
      profile.practice.heatmap_end_date,
      profile.practice.heatmap_365d,
    );
  }, [profile]);

  const maxTopicSolved = useMemo(() => {
    if (!profile || profile.practice.topic_tag_mastery.length === 0) {
      return 1;
    }
    return Math.max(1, ...profile.practice.topic_tag_mastery.map((item) => item.solved_count));
  }, [profile]);

  const trendChart = useMemo(() => {
    if (!profile || profile.percentile_trend.length === 0) {
      return null;
    }
    return buildPercentileTrendChartModel(profile.percentile_trend);
  }, [profile]);

  useEffect(() => {
    if (!profile || !overrideOpen) {
      return;
    }
    const calendar = profile.attendance.calendar;
    if (calendar.length === 0) {
      setOverrideSessionId("");
      return;
    }
    const currentId = Number.parseInt(overrideSessionId, 10);
    const exists = calendar.some((entry) => entry.session_id === currentId);
    if (!exists) {
      setOverrideSessionId(String(calendar[0].session_id));
      setOverrideStatus(calendar[0].status);
      setOverrideNote(calendar[0].note ?? "");
    }
  }, [profile, overrideOpen, overrideSessionId]);

  const handleSaveSelfProfile = async (event: FormEvent) => {
    event.preventDefault();
    if (!profile || !profile.is_self) {
      return;
    }

    const avatarErr = validateClientAvatarUrl(avatarUrlInput);
    if (avatarErr) {
      setEditError(avatarErr);
      return;
    }
    const bioErr = validateClientBio(bioInput);
    if (bioErr) {
      setEditError(bioErr);
      return;
    }
    const wantsPassword = currentPasswordInput.length > 0 || newPasswordInput.length > 0;
    if (wantsPassword && (!currentPasswordInput || !newPasswordInput)) {
      setEditError("修改密码时请同时填写当前密码与新密码。");
      return;
    }

    const payload: SelfProfileUpdatePayload = {
      avatar_url: avatarUrlInput.trim() || null,
      preferred_language: preferredLanguageInput,
      bio: bioInput.trim() || null,
    };
    if (wantsPassword) {
      payload.current_password = currentPasswordInput;
      payload.new_password = newPasswordInput;
    }

    setSavingProfile(true);
    setEditError(null);
    setEditFeedback(null);
    try {
      const updated = await updateMyProfile(payload, targetOrgId);
      setCurrentPasswordInput("");
      setNewPasswordInput("");
      setAvatarBroken(false);
      setEditFeedback(
        updated.password_changed
          ? `个人资料与密码已更新（已吊销 ${updated.revoked_sessions} 个历史会话）。`
          : "个人资料已保存。",
      );
      await loadProfile(true);
    } catch (err: unknown) {
      setEditError(getLocalizedApiError(err, "更新个人资料失败"));
    } finally {
      setSavingProfile(false);
    }
  };

  const resolveManageOrgId = (targetProfile: ProfileAnalyticsResponse): number | null | undefined => {
    if (user.role === "super_admin") {
      return actingOrgId ?? targetProfile.org_id;
    }
    return targetOrgId;
  };

  const handleResetStudentPassword = async () => {
    if (!profile || !profile.can_manage) {
      return;
    }
    const scopedOrgId = resolveManageOrgId(profile);
    setManageBusy("reset-password");
    setManageError(null);
    setManageFeedback(null);
    try {
      const reset =
        user.role === "teacher"
          ? await resetTeachClassStudentPassword(
              profile.manage_class_id ?? 0,
              profile.user_id,
              null,
              scopedOrgId,
            )
          : await resetOrgUserPassword(profile.user_id, null, scopedOrgId);

      setResetReceipt({
        title: `${reset.username} 密码重置凭据`,
        subtitle: `已立即吊销全部 ${reset.revoked_sessions} 个在线会话。`,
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
      setManageFeedback(`已重置 ${reset.username} 的密码，请妥善保存下方一次性凭据。`);
    } catch (err: unknown) {
      setManageError(getLocalizedApiError(err, "重置密码失败"));
    } finally {
      setManageBusy(null);
    }
  };

  const handleExportStudentReport = async () => {
    if (!profile || !profile.can_manage) {
      return;
    }
    setManageBusy("export-csv");
    setManageError(null);
    setManageFeedback(null);
    try {
      const { filename } = await downloadStudentProfileReportCsv(profile.username, {
        classId: selectedClassId,
        actingOrgId: targetOrgId,
      });
      setManageFeedback(`已导出报表：${filename}`);
    } catch (err: unknown) {
      setManageError(getLocalizedApiError(err, "导出学习报表失败"));
    } finally {
      setManageBusy(null);
    }
  };

  const handleOverrideAttendanceSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!profile || !profile.can_manage) {
      return;
    }
    const sessionId = Number.parseInt(overrideSessionId, 10);
    if (!Number.isInteger(sessionId) || sessionId <= 0) {
      setManageError("请选择要调整的点名场次。");
      return;
    }
    const scopedOrgId = resolveManageOrgId(profile);
    setManageBusy("override-attendance");
    setManageError(null);
    setManageFeedback(null);
    try {
      await overrideTeachAttendanceRecord(
        sessionId,
        profile.user_id,
        {
          status: overrideStatus,
          note: overrideNote.trim() || null,
        },
        scopedOrgId,
      );
      setManageFeedback(
        `已将点名场次 #${sessionId} 的出勤状态调整为「${attendanceStatusMetaZh(overrideStatus).label}」。`,
      );
      await loadProfile(true);
    } catch (err: unknown) {
      setManageError(getLocalizedApiError(err, "调整出勤状态失败"));
    } finally {
      setManageBusy(null);
    }
  };

  const handleOpenSubmissionDetail = async (item: ProfileRecentSubmissionItem) => {
    if (!item.can_view_submission_detail) {
      return;
    }
    drawerControllerRef.current?.abort();
    const controller = new AbortController();
    drawerControllerRef.current = controller;
    setDrawerOpen(true);
    setDrawerLoading(true);
    setDrawerError(null);
    setDrawerDetail(null);
    try {
      const detail = await fetchSubmissionDetail(item.submission_id, targetOrgId, controller.signal);
      if (controller.signal.aborted) {
        return;
      }
      setDrawerDetail(detail);
    } catch (err: unknown) {
      if (controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setDrawerError(getLocalizedApiError(err, "加载提交详情失败"));
    } finally {
      if (!controller.signal.aborted) {
        setDrawerLoading(false);
      }
    }
  };

  if (loading && !profile) {
    return (
      <AppleCard data-testid="profile-loading">
        <div className="py-8 text-center text-[14px] text-[var(--apple-ink-secondary)]">
          正在加载 <span className="font-mono">{username}</span> 的学习画像...
        </div>
      </AppleCard>
    );
  }

  if (errorMessage || !profile) {
    return (
      <AppleCard data-testid="profile-error-card" className="mx-auto max-w-lg space-y-4">
        <h1 className="apple-heading text-[22px] font-semibold text-[var(--apple-ink)]">
          {errorStatus === 403 ? "无权访问该主页" : "未找到该用户"}
        </h1>
        <p role="alert" className="text-[14px] text-[var(--apple-ink-secondary)]">
          {errorMessage ?? "无法加载该用户的个人主页。"}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={`/profile/${encodeURIComponent(user.username)}`}
            className="inline-flex h-9 items-center rounded-xl bg-[var(--apple-blue-solid)] px-4 text-[13.5px] font-medium text-white transition-colors hover:bg-[var(--apple-blue-solid-hover)]"
          >
            我的主页
          </Link>
          <Link
            href="/dashboard"
            className="inline-flex h-9 items-center rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-4 text-[13.5px] font-medium text-[var(--apple-ink)]"
          >
            返回首页
          </Link>
        </div>
      </AppleCard>
    );
  }

  const showSafeAvatar =
    Boolean(profile.avatar_url) &&
    !avatarBroken &&
    validateClientAvatarUrl(profile.avatar_url ?? "") === null;
  const totalAc = profile.practice.distinct_ac_count;
  const diff = profile.practice.difficulty_breakdown;
  const preferredLangLabel =
    WORKSPACE_LANGUAGES[normalizeWorkspaceLanguage(profile.preferred_language)]?.label ??
    profile.preferred_language;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={APPLE_SPRING_DEFAULT}
      className="space-y-5"
      data-testid="profile-analytics-view"
    >
      <AppleCard variant="glass" data-testid="profile-header-card">
        <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-[minmax(0,1fr)_auto]">
          <div className="flex min-w-0 items-start gap-3 sm:gap-4">
            <div
              aria-hidden="true"
              className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-blue-soft)] text-[18px] font-semibold text-[var(--apple-blue)] shadow-[var(--apple-shadow-sm)] sm:h-16 sm:w-16 sm:rounded-[20px] sm:text-[22px]"
            >
              {showSafeAvatar && profile.avatar_url ? (
                <img
                  src={profile.avatar_url}
                  alt={profile.display_name}
                  className="h-full w-full object-cover"
                  onError={() => setAvatarBroken(true)}
                />
              ) : (
                buildAvatarInitials(profile.display_name, profile.username)
              )}
            </div>

            <div className="min-w-0 flex-1 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <h1
                  className="apple-display text-[26px] font-semibold text-[var(--apple-ink)]"
                  data-testid="profile-display-name"
                >
                  {profile.display_name}
                </h1>
                <AppleBadge tone="blue">{ROLE_LABELS_ZH[profile.role]}</AppleBadge>
                {profile.org_name ? (
                  <AppleBadge tone="neutral" className="max-w-full whitespace-normal! [overflow-wrap:anywhere]">
                    {profile.org_name}
                  </AppleBadge>
                ) : null}
                <AppleBadge
                  tone="neutral"
                  className="font-mono"
                  data-testid="profile-preferred-language"
                >
                  {preferredLangLabel}
                </AppleBadge>
              </div>

              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[13px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
                <span data-testid="profile-username">@{profile.username}</span>
                <span>时区 {profile.org_timezone}</span>
              </div>

              {profile.classes.length > 0 ? (
                <div className="flex flex-wrap gap-1.5" data-testid="profile-classes-list">
                  {profile.classes.map((cls) => (
                    <AppleBadge
                      key={cls.id}
                      tone={cls.status === "archived" ? "orange" : "blue"}
                      className="max-w-full whitespace-normal! [overflow-wrap:anywhere]"
                    >
                      {cls.name}
                    </AppleBadge>
                  ))}
                </div>
              ) : null}

              {profile.bio ? (
                <p
                  className="whitespace-pre-wrap break-words text-[13.5px] leading-relaxed text-[var(--apple-ink)]"
                  data-testid="profile-bio-text"
                >
                  {profile.bio}
                </p>
              ) : (
                <p
                  data-ui-state="empty"
                  className="text-[13px] text-[var(--apple-ink-secondary)]"
                  data-testid="profile-bio-empty"
                >
                  暂未设置个人简介
                </p>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 pl-15 sm:pl-0">
            {profile.is_self ? (
              <AppleButton
                variant="primary"
                size="sm"
                data-testid="profile-edit-toggle-btn"
                onClick={() => {
                  syncEditFormFromProfile(profile);
                  setEditError(null);
                  setEditFeedback(null);
                  setEditOpen((prev) => !prev);
                }}
              >
                <Settings2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{editOpen ? "收起设置" : "编辑资料"}</span>
              </AppleButton>
            ) : null}
            <Link
              href="/problems"
              className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 text-[13px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors hover:text-[var(--apple-blue)]"
            >
              <BookOpen className="h-3.5 w-3.5" strokeWidth={1.8} />
              <span>题库</span>
            </Link>
          </div>
        </div>
      </AppleCard>

      <AnimatePresence>
        {profile.is_self && editOpen ? (
          <motion.div
            key="profile-self-edit"
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={APPLE_SPRING_DEFAULT}
          >
            <AppleCard data-testid="profile-self-edit-panel" className="space-y-4">
              <div className="flex items-center gap-2">
                <Settings2 className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
                <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                  个人资料设置
                </h2>
              </div>

              <div
                className="grid grid-cols-1 gap-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4 sm:grid-cols-3"
                data-testid="profile-locked-fields"
              >
                <div>
                  <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                    用户名（锁定）
                  </div>
                  <div className="mt-0.5 font-mono text-[13.5px] font-semibold text-[var(--apple-ink)]">
                    {profile.username}
                  </div>
                </div>
                <div>
                  <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                    姓名（锁定）
                  </div>
                  <div className="mt-0.5 text-[13.5px] font-semibold text-[var(--apple-ink)]">
                    {profile.display_name}
                  </div>
                </div>
                <div>
                  <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                    班级（锁定）
                  </div>
                  <div className="mt-0.5 text-[13.5px] font-medium text-[var(--apple-ink)]">
                    {profile.classes.length > 0
                      ? profile.classes.map((c) => c.name).join("、")
                      : "未加入班级"}
                  </div>
                </div>
              </div>

              {editError ? (
                <div
                  role="alert"
                  className="rounded-2xl bg-[var(--apple-red-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-red)]"
                >
                  {editError}
                </div>
              ) : null}
              {editFeedback ? (
                <div
                  role="status"
                  className="rounded-2xl bg-[var(--apple-green-soft)] px-4 py-3 text-[13.5px] font-medium text-[var(--apple-green)]"
                >
                  {editFeedback}
                </div>
              ) : null}

              <form className="space-y-4" onSubmit={(e) => void handleSaveSelfProfile(e)}>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      头像链接
                    </span>
                    <input
                      id="profile-avatar-url"
                      type="text"
                      className={INPUT_CLASS}
                      placeholder="输入站内或外部头像图片链接"
                      data-testid="profile-edit-avatar-input"
                      value={avatarUrlInput}
                      onChange={(e) => setAvatarUrlInput(e.target.value)}
                    />
                  </label>

                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      偏好编程语言
                    </span>
                    <select
                      id="profile-preferred-lang"
                      className={INPUT_CLASS}
                      data-testid="profile-edit-language-select"
                      value={preferredLanguageInput}
                      onChange={(e) =>
                        setPreferredLanguageInput(normalizeWorkspaceLanguage(e.target.value))
                      }
                    >
                      {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                        <option key={langId} value={langId}>
                          {WORKSPACE_LANGUAGES[langId].label}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <label className="block space-y-1.5">
                  <span className="apple-tabular text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                    个人简介（{bioInput.trim().length}/{PROFILE_BIO_MAX_LENGTH}）
                  </span>
                  <textarea
                    id="profile-bio-input"
                    rows={3}
                    maxLength={PROFILE_BIO_MAX_LENGTH}
                    placeholder="写下你的 OI 训练方向或个人目标..."
                    data-testid="profile-edit-bio-input"
                    value={bioInput}
                    onChange={(e) => setBioInput(e.target.value)}
                    className="w-full rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3.5 text-[13.5px] text-[var(--apple-ink)] placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:bg-[var(--apple-surface)] focus:outline-none"
                  />
                </label>

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      当前密码（可选）
                    </span>
                    <input
                      id="profile-current-password"
                      type="password"
                      className={INPUT_CLASS}
                      autoComplete="current-password"
                      data-testid="profile-edit-current-password"
                      value={currentPasswordInput}
                      onChange={(e) => setCurrentPasswordInput(e.target.value)}
                    />
                  </label>
                  <label className="block space-y-1.5">
                    <span className="text-[12.5px] font-medium text-[var(--apple-ink-secondary)]">
                      新密码（可选）
                    </span>
                    <input
                      id="profile-new-password"
                      type="password"
                      className={INPUT_CLASS}
                      autoComplete="new-password"
                      data-testid="profile-edit-new-password"
                      value={newPasswordInput}
                      onChange={(e) => setNewPasswordInput(e.target.value)}
                    />
                  </label>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="sm"
                    disabled={savingProfile}
                    data-testid="profile-edit-save-btn"
                  >
                    {savingProfile ? "正在保存..." : "保存资料"}
                  </AppleButton>
                  <AppleButton
                    variant="secondary"
                    size="sm"
                    disabled={savingProfile}
                    onClick={() => setEditOpen(false)}
                  >
                    取消
                  </AppleButton>
                </div>
              </form>
            </AppleCard>
          </motion.div>
        ) : null}
      </AnimatePresence>

      {profile.can_manage ? (
        <section
          data-testid="profile-management-bar"
          className="space-y-3 rounded-[22px] border border-[var(--apple-orange)]/25 bg-[var(--apple-orange-soft)] p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <UserCog className="h-4.5 w-4.5 text-[var(--apple-orange)]" strokeWidth={1.8} />
              <h2 className="apple-heading text-[15.5px] font-semibold text-[var(--apple-ink)]">
                学生快捷管理
              </h2>
              <AppleBadge tone="orange" className="font-mono">
                @{profile.username}
              </AppleBadge>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={manageBusy !== null}
                data-testid="profile-manage-override-toggle"
                onClick={() => setOverrideOpen((prev) => !prev)}
              >
                <CalendarCheck2 className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{overrideOpen ? "收起调整" : "调整出勤"}</span>
              </AppleButton>
              <AppleButton
                variant="secondary"
                size="sm"
                disabled={
                  manageBusy !== null ||
                  (user.role === "teacher" && profile.manage_class_id === null)
                }
                data-testid="profile-manage-reset-password-btn"
                onClick={() => void handleResetStudentPassword()}
              >
                <KeyRound className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{manageBusy === "reset-password" ? "正在重置..." : "重置学生密码"}</span>
              </AppleButton>
              <AppleButton
                variant="primary"
                size="sm"
                disabled={manageBusy !== null}
                data-testid="profile-manage-export-csv-btn"
                onClick={() => void handleExportStudentReport()}
              >
                <Download className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{manageBusy === "export-csv" ? "正在导出..." : "导出成绩报表"}</span>
              </AppleButton>
              <Link
                href="/teach/attendance"
                className="inline-flex h-8 items-center rounded-full px-3 text-[13px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface)]/50"
              >
                点名控制台
              </Link>
            </div>
          </div>

          {manageError ? (
            <div
              role="alert"
              className="rounded-xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
            >
              {manageError}
            </div>
          ) : null}
          {manageFeedback ? (
            <div
              role="status"
              data-testid="profile-manage-feedback"
              className="rounded-xl bg-[var(--apple-green-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-green)]"
            >
              {manageFeedback}
            </div>
          ) : null}

          {overrideOpen ? (
            <form
              className="flex flex-wrap items-center gap-2 rounded-2xl bg-[var(--apple-surface)]/80 p-3"
              data-testid="profile-override-attendance-form"
              onSubmit={(e) => void handleOverrideAttendanceSubmit(e)}
            >
              {profile.attendance.calendar.length === 0 ? (
                <div
                  data-ui-state="empty"
                  className="text-[13px] text-[var(--apple-ink-secondary)]"
                >
                  暂无可调整的课堂点名记录
                </div>
              ) : (
                <>
                  <select
                    aria-label="选择调整的点名场次"
                    className={COMPACT_INPUT_CLASS}
                    data-testid="profile-override-session-select"
                    value={overrideSessionId}
                    onChange={(e) => {
                      setOverrideSessionId(e.target.value);
                      const picked = profile.attendance.calendar.find(
                        (item) => String(item.session_id) === e.target.value,
                      );
                      if (picked) {
                        setOverrideStatus(picked.status);
                        setOverrideNote(picked.note ?? "");
                      }
                    }}
                  >
                    {profile.attendance.calendar.map((item) => (
                      <option key={item.session_id} value={String(item.session_id)}>
                        #{item.session_id} · {item.local_date} · {item.class_name}（
                        {attendanceStatusMetaZh(item.status).label}）
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="新出勤状态"
                    className={COMPACT_INPUT_CLASS}
                    data-testid="profile-override-status-select"
                    value={overrideStatus}
                    onChange={(e) => setOverrideStatus(e.target.value as AttendanceRecordStatus)}
                  >
                    <option value="present">已出勤</option>
                    <option value="late">迟到</option>
                    <option value="excused">请假</option>
                    <option value="absent">缺勤</option>
                  </select>
                  <input
                    type="text"
                    className={`${COMPACT_INPUT_CLASS} min-w-[180px] flex-1`}
                    placeholder="审计备注（可选）"
                    aria-label="调整出勤备注"
                    data-testid="profile-override-note-input"
                    value={overrideNote}
                    onChange={(e) => setOverrideNote(e.target.value)}
                  />
                  <AppleButton
                    type="submit"
                    variant="primary"
                    size="sm"
                    disabled={manageBusy !== null}
                    data-testid="profile-override-submit-btn"
                  >
                    {manageBusy === "override-attendance" ? "正在保存..." : "应用调整"}
                  </AppleButton>
                </>
              )}
            </form>
          ) : null}

          {resetReceipt ? (
            <CredentialReceiptPanel receipt={resetReceipt} onDismiss={() => setResetReceipt(null)} />
          ) : null}
        </section>
      ) : null}

      <AppleCard data-testid="profile-heatmap-section" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            近一年提交热力图
          </h2>
          <AppleBadge tone="neutral" className="font-mono">
            {profile.practice.heatmap_start_date} → {profile.practice.heatmap_end_date}
          </AppleBadge>
        </div>

        <div className="overflow-x-auto pb-1" dir="rtl">
          <div
            dir="ltr"
            className="grid w-full min-w-[680px] gap-[3px]"
            style={{ gridTemplateColumns: `repeat(${heatmapWeeks.length}, minmax(0, 1fr))` }}
            data-testid="profile-heatmap-365d"
          >
            {heatmapWeeks.map((week) => (
              <div key={week.weekIndex} className="flex flex-col gap-[3px]">
                {week.days.map((cell, dayIdx) =>
                  cell.date ? (
                    <span
                      key={cell.date}
                      className={`aspect-square w-full rounded-[3px] ${heatmapCellClass(cell.level)}`}
                      title={`${cell.date}：${cell.count} 次提交`}
                      data-date={cell.date}
                      data-count={cell.count}
                    />
                  ) : (
                    <span
                      key={`pad-${week.weekIndex}-${dayIdx}`}
                      className="aspect-square w-full rounded-[3px] bg-transparent"
                      aria-hidden="true"
                    />
                  ),
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-[var(--apple-ink-secondary)]">
          <span className="apple-tabular">
            近 365 天有效提交：
            <strong className="font-semibold text-[var(--apple-ink)]">
              {profile.practice.total_submissions_365d}
            </strong>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span>少</span>
            <span className={`h-[11px] w-[11px] rounded-[3px] ${heatmapCellClass(0)}`} />
            <span className={`h-[11px] w-[11px] rounded-[3px] ${heatmapCellClass(1)}`} />
            <span className={`h-[11px] w-[11px] rounded-[3px] ${heatmapCellClass(2)}`} />
            <span className={`h-[11px] w-[11px] rounded-[3px] ${heatmapCellClass(3)}`} />
            <span className={`h-[11px] w-[11px] rounded-[3px] ${heatmapCellClass(4)}`} />
            <span>多</span>
          </span>
        </div>
      </AppleCard>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <AppleCard data-testid="profile-practice-section" className="space-y-5 lg:col-span-6">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-green-soft)] text-[var(--apple-green)]">
              <Activity className="h-4 w-4" strokeWidth={1.8} />
            </span>
            <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
              刷题与能力画像
            </h2>
          </div>

          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3.5">
              <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                累计通过 AC
              </div>
              <div
                className="apple-tabular mt-1 text-[24px] font-semibold text-[var(--apple-green)]"
                data-testid="profile-distinct-ac-count"
              >
                {profile.practice.distinct_ac_count}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3.5">
              <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                已尝试题目
              </div>
              <div
                className="apple-tabular mt-1 text-[24px] font-semibold text-[var(--apple-ink)]"
                data-testid="profile-attempted-count"
              >
                {profile.practice.attempted_count}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3.5">
              <div data-ui-meta className="text-[11.5px] font-medium text-[var(--apple-ink-secondary)]">
                近 365 天提交
              </div>
              <div
                className="apple-tabular mt-1 text-[24px] font-semibold text-[var(--apple-blue)]"
                data-testid="profile-submissions-365d"
              >
                {profile.practice.total_submissions_365d}
              </div>
            </div>
          </div>

          <div className="space-y-3">
            <h3 className="text-[14px] font-semibold text-[var(--apple-ink)]">难度分布</h3>
            <div className="space-y-2.5">
              {(
                [
                  { key: "easy", label: "简单", count: diff.easy, color: "bg-[var(--apple-green)]" },
                  {
                    key: "medium",
                    label: "中等",
                    count: diff.medium,
                    color: "bg-[var(--apple-orange)]",
                  },
                  { key: "hard", label: "困难", count: diff.hard, color: "bg-[var(--apple-red)]" },
                ] as const
              ).map((row) => (
                <div key={row.key} className="space-y-1">
                  <div className="flex items-center justify-between text-[13px]">
                    <span className="font-medium text-[var(--apple-ink)]">{row.label}</span>
                    <span
                      className="apple-tabular font-mono font-semibold text-[var(--apple-ink)]"
                      data-testid={`profile-diff-${row.key}`}
                    >
                      {row.count}
                    </span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-[var(--apple-surface-secondary)]">
                    <div
                      className={`h-full rounded-full transition-all duration-500 ${row.color}`}
                      style={{ width: `${computeDifficultySharePercent(row.count, totalAc)}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="space-y-3">
            <h3 className="text-[14px] font-semibold text-[var(--apple-ink)]">专题掌握度</h3>
            {profile.practice.topic_tag_mastery.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-3 text-[13px] text-[var(--apple-ink-secondary)]"
              >
                暂无已通过的专题标签
              </div>
            ) : (
              <div className="space-y-2.5" data-testid="profile-topic-mastery">
                {profile.practice.topic_tag_mastery.map((topic) => (
                  <div
                    key={topic.category_id}
                    className="space-y-1"
                    data-testid={`profile-topic-row-${topic.slug}`}
                  >
                    <div className="flex items-center justify-between text-[13px]">
                      <span className="font-medium text-[var(--apple-ink)]">{topic.name}</span>
                      <span className="apple-tabular font-mono text-[12.5px] font-semibold text-[var(--apple-blue)]">
                        {topic.solved_count} AC
                      </span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-[var(--apple-surface-secondary)]">
                      <div
                        className="h-full rounded-full bg-[var(--apple-blue)] transition-all duration-500"
                        style={{
                          width: `${computeDifficultySharePercent(topic.solved_count, maxTopicSolved)}%`,
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div
            data-testid="profile-daily-checkin-badge"
            className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--apple-blue)]/20 bg-[var(--apple-blue-soft)] px-4 py-3"
          >
            <div className="flex items-center gap-2 text-[13.5px] font-semibold text-[var(--apple-blue)]">
              <Flame className="h-4 w-4" strokeWidth={2} />
              <span>每日打卡徽章</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <AppleBadge tone="blue" data-testid="profile-checkin-total">
                累计 {profile.practice.daily_checkin_badge.total_days} 天
              </AppleBadge>
              <AppleBadge tone="green" data-testid="profile-checkin-streak">
                连续 {profile.practice.daily_checkin_badge.current_streak} 天
              </AppleBadge>
            </div>
          </div>
        </AppleCard>

        <AppleCard data-testid="profile-attendance-section" className="space-y-5 lg:col-span-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]">
                <CalendarCheck2 className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                课堂出勤概览
              </h2>
            </div>

            <select
              aria-label="按班级筛选出勤"
              className={COMPACT_INPUT_CLASS}
              data-testid="profile-attendance-class-filter"
              value={selectedClassId === null ? "" : String(selectedClassId)}
              onChange={(e) => {
                const raw = e.target.value;
                setSelectedClassId(raw ? Number.parseInt(raw, 10) : null);
              }}
            >
              <option value="">全部班级</option>
              {profile.attendance.by_class.map((cls) => (
                <option key={cls.class_id} value={String(cls.class_id)}>
                  {cls.class_name}
                </option>
              ))}
            </select>
          </div>

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
            <div className="col-span-2 rounded-2xl bg-[var(--apple-surface-secondary)] p-3 sm:col-span-1">
              <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                出勤率
              </div>
              <div
                className="apple-tabular mt-1 text-[20px] font-semibold text-[var(--apple-blue)]"
                data-testid="profile-attendance-rate"
              >
                {formatAttendanceRate(profile.attendance.summary.attendance_rate)}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3">
              <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                出勤
              </div>
              <div
                className="apple-tabular mt-1 text-[20px] font-semibold text-[var(--apple-green)]"
                data-testid="profile-attendance-present"
              >
                {profile.attendance.summary.present}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3">
              <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                迟到
              </div>
              <div
                className="apple-tabular mt-1 text-[20px] font-semibold text-[var(--apple-orange)]"
                data-testid="profile-attendance-late"
              >
                {profile.attendance.summary.late}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3">
              <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                请假
              </div>
              <div
                className="apple-tabular mt-1 text-[20px] font-semibold text-[var(--apple-blue)]"
                data-testid="profile-attendance-excused"
              >
                {profile.attendance.summary.excused}
              </div>
            </div>
            <div className="rounded-2xl bg-[var(--apple-surface-secondary)] p-3">
              <div data-ui-meta className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">
                缺勤
              </div>
              <div
                className="apple-tabular mt-1 text-[20px] font-semibold text-[var(--apple-red)]"
                data-testid="profile-attendance-absent"
              >
                {profile.attendance.summary.absent}
              </div>
            </div>
          </div>

          {profile.attendance.by_class.length > 0 ? (
            <div className="@container/records overflow-x-auto rounded-2xl border border-[var(--apple-glass-border)]">
              <table data-records="standard" className="w-full border-collapse text-left text-[13px]">
                <thead>
                  <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[11.5px] font-semibold text-[var(--apple-ink-secondary)]">
                    <th className="px-3.5 py-2.5">班级</th>
                    <th className="px-3.5 py-2.5">出勤 / 迟到 / 请假 / 缺勤</th>
                    <th className="px-3.5 py-2.5">场次</th>
                    <th className="px-3.5 py-2.5">出勤率</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--apple-glass-border)]">
                  {profile.attendance.by_class.map((cls) => (
                    <tr key={cls.class_id} data-testid={`profile-class-att-row-${cls.class_id}`}>
                      <td data-cell="title" className="px-3.5 py-2.5 font-medium text-[var(--apple-ink)]">
                        {cls.class_name}
                      </td>
                      <td data-label="出勤 / 迟到 / 请假 / 缺勤" className="apple-tabular px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                        {cls.present} / {cls.late} / {cls.excused} / {cls.absent}
                      </td>
                      <td data-label="场次" className="apple-tabular px-3.5 py-2.5 font-mono text-[13px]">
                        {cls.total_sessions}
                      </td>
                      <td data-label="出勤率" className="apple-tabular px-3.5 py-2.5 font-mono text-[13px] font-semibold text-[var(--apple-ink)]">
                        {formatAttendanceRate(cls.attendance_rate)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          <div className="space-y-2.5">
            <h3 className="text-[14px] font-semibold text-[var(--apple-ink)]">
              点名记录 ({profile.attendance.calendar.length})
            </h3>
            {profile.attendance.calendar.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-3.5 py-4 text-[13px] text-[var(--apple-ink-secondary)]"
              >
                暂无课堂点名记录
              </div>
            ) : (
              <div
                className="grid max-h-64 grid-cols-1 gap-2.5 overflow-y-auto pr-1 sm:grid-cols-2"
                data-testid="profile-attendance-calendar"
              >
                {profile.attendance.calendar.map((entry) => {
                  const statusMeta = attendanceStatusMetaZh(entry.status);
                  return (
                    <div
                      key={entry.session_id}
                      data-testid={`profile-attendance-entry-${entry.session_id}`}
                      className="space-y-1 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="apple-tabular font-mono text-[12px] font-semibold text-[var(--apple-ink)]">
                          {entry.local_date}
                        </span>
                        <AppleBadge tone={statusMeta.tone}>{statusMeta.label}</AppleBadge>
                      </div>
                      <div className="truncate text-[13px] font-medium text-[var(--apple-ink)]">
                        {entry.class_name}
                      </div>
                      {entry.session_title ? (
                        <div className="truncate text-[12.5px] text-[var(--apple-ink-secondary)]">
                          {entry.session_title}
                        </div>
                      ) : null}
                      {entry.note ? (
                        <div className="text-[12.5px] text-[var(--apple-ink-secondary)]">
                          备注：{entry.note}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </AppleCard>
      </div>

      <AppleCard data-testid="profile-recent-submissions" className="space-y-4">
        <div className="flex items-center gap-2.5">
          <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]">
            <History className="h-4 w-4" strokeWidth={1.8} />
          </span>
          <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
            最近提交记录 ({profile.recent_submissions.length})
          </h2>
        </div>

        {profile.recent_submissions.length === 0 ? (
          <div
            data-ui-state="empty"
            className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-6 text-center text-[13.5px] text-[var(--apple-ink-secondary)]"
          >
            暂无提交记录
          </div>
        ) : (
          <div className="@container/records max-h-[55dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)]">
            <table data-records="wide" className="w-full border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[11.5px] font-semibold text-[var(--apple-ink-secondary)]">
                  <th className="px-3.5 py-2.5">编号</th>
                  <th className="px-3.5 py-2.5">题目</th>
                  <th className="px-3.5 py-2.5">语言</th>
                  <th className="px-3.5 py-2.5">评测结果</th>
                  <th className="px-3.5 py-2.5">得分</th>
                  <th className="px-3.5 py-2.5">耗时 / 内存</th>
                  <th className="px-3.5 py-2.5">提交时间</th>
                  <th className="px-3.5 py-2.5">详情</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--apple-glass-border)]">
                {profile.recent_submissions.map((sub) => (
                  <tr
                    key={sub.submission_id}
                    data-testid={`profile-submission-row-${sub.submission_id}`}
                    className="transition-colors hover:bg-[var(--apple-surface-secondary)]/60"
                  >
                    <td data-label="编号" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px] text-[var(--apple-ink-secondary)]">
                      #{sub.submission_id}
                    </td>
                    <td data-cell="title" className="px-3.5 py-2.5">
                      {sub.can_view_problem_statement ? (
                        <Link
                          href={`/problems/${encodeURIComponent(sub.problem_code)}`}
                          className="font-medium text-[var(--apple-blue)] hover:underline"
                          data-testid={`profile-submission-problem-link-${sub.submission_id}`}
                        >
                          <span className="font-mono">{sub.problem_code}</span> · {sub.problem_title}
                        </Link>
                      ) : (
                        <span
                          className="inline-flex flex-wrap items-center gap-1.5 text-[var(--apple-ink)]"
                          data-testid={`profile-submission-problem-gated-${sub.submission_id}`}
                        >
                          <span className="font-mono">{sub.problem_code}</span> · {sub.problem_title}
                          <AppleBadge tone="neutral">
                            {problemGatedBadgeZh(sub.problem_visibility, sub.problem_status)}
                          </AppleBadge>
                        </span>
                      )}
                    </td>
                    <td data-label="语言" className="px-3.5 py-2.5 font-mono text-[12.5px] text-[var(--apple-ink)]">
                      {sub.language}
                    </td>
                    <td data-label="结果" className="px-3.5 py-2.5">
                      <AppleBadge tone={getSubmissionBadgeTone(sub.verdict, sub.status)}>
                        {formatSubmissionStatusZh(sub.verdict, sub.status)}
                      </AppleBadge>
                    </td>
                    <td data-label="得分" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px]">
                      {sub.raw_score !== null && sub.max_score !== null
                        ? `${sub.raw_score}/${sub.max_score}`
                        : "—"}
                    </td>
                    <td data-label="耗时/内存" className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                      {sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} ·{" "}
                      {formatSubmissionMemoryKb(sub.memory_kb)}
                    </td>
                    <td data-label="时间" className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                      {formatUtcTimestamp(sub.created_at, profile.org_timezone)}
                    </td>
                    <td data-cell="actions" className="px-3.5 py-2.5">
                      {sub.can_view_submission_detail ? (
                        <AppleButton
                          variant="secondary"
                          size="sm"
                          data-testid={`profile-submission-open-${sub.submission_id}`}
                          onClick={() => void handleOpenSubmissionDetail(sub)}
                        >
                          查看
                        </AppleButton>
                      ) : (
                        <span className="text-[12.5px] text-[var(--apple-ink-tertiary)]">受限</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AppleCard>

      {isFeatureEnabled("assignmentsAndContests") ? (
        <AppleCard data-testid="profile-contest-history-section" className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]">
                <Trophy className="h-4 w-4" strokeWidth={1.8} />
              </span>
              <h2 className="apple-heading text-[17px] font-semibold text-[var(--apple-ink)]">
                比赛与作业记录
              </h2>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <AppleBadge tone="blue" data-testid="profile-contest-count-badge">
                {profile.contest_history.length} 场已结算比赛
              </AppleBadge>
              <AppleBadge tone="neutral" data-testid="profile-assignment-count-badge">
                {profile.assignment_progress.length} 项作业
              </AppleBadge>
            </div>
          </div>

          <div
            data-testid="profile-percentile-trend-chart"
            className="space-y-3 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-1.5 text-[14px] font-semibold text-[var(--apple-ink)]">
                <TrendingUp className="h-4 w-4 text-[var(--apple-blue)]" strokeWidth={1.8} />
                <span>比赛排名百分位趋势</span>
              </h3>
              <AppleBadge tone="neutral">数值越低排名越靠前</AppleBadge>
            </div>

            {trendChart ? (
              <svg
                className="h-auto w-full"
                viewBox={`0 0 ${trendChart.width} ${trendChart.height}`}
                role="img"
                aria-label="比赛排名百分位趋势图"
              >
                {trendChart.gridLines.map((line) => (
                  <g key={line.value}>
                    <line
                      x1={trendChart.padLeft}
                      y1={line.y}
                      x2={trendChart.width - trendChart.padRight}
                      y2={line.y}
                      stroke="var(--apple-glass-border)"
                      strokeDasharray={line.value === 0 || line.value === 100 ? undefined : "3 3"}
                    />
                    <text
                      x={trendChart.padLeft - 8}
                      y={line.y + 4}
                      textAnchor="end"
                      fontSize="10"
                      fill="var(--apple-ink-secondary)"
                    >
                      {line.label}
                    </text>
                  </g>
                ))}
                {trendChart.dots.length >= 2 ? (
                  <polyline
                    fill="none"
                    stroke="var(--apple-blue)"
                    strokeWidth="2.5"
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    points={trendChart.polylinePoints}
                  />
                ) : null}
                {trendChart.dots.map((dot) => (
                  <g key={dot.contest_id}>
                    <circle
                      cx={dot.x}
                      cy={dot.y}
                      r={5}
                      fill="var(--apple-blue)"
                      stroke="var(--apple-surface)"
                      strokeWidth="2"
                      data-testid={`profile-trend-point-${dot.contest_id}`}
                      data-percentile={dot.percentile.toFixed(1)}
                    >
                      <title>
                        {`${dot.title}：#${dot.final_rank}/${dot.total_participants}（前 ${dot.percentile.toFixed(1)}%）`}
                      </title>
                    </circle>
                    <text
                      x={dot.x}
                      y={trendChart.height - 8}
                      textAnchor="middle"
                      fontSize="10"
                      fill="var(--apple-ink-secondary)"
                    >
                      {dot.title.length > 14 ? `${dot.title.slice(0, 13)}…` : dot.title}
                    </text>
                  </g>
                ))}
              </svg>
            ) : (
              <div
                data-ui-state="empty"
                data-testid="profile-trend-empty"
                className="py-3 text-[13px] text-[var(--apple-ink-secondary)]"
              >
                {profile.contest_history.some((c) => c.rank_hidden)
                  ? "暂无已公开排名的比赛数据"
                  : "暂无已结算的参赛记录"}
              </div>
            )}
          </div>

          <div className="space-y-2.5">
            <h3 className="text-[14px] font-semibold text-[var(--apple-ink)]">
              已结算比赛 ({profile.contest_history.length})
            </h3>
            {profile.contest_history.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[13px] text-[var(--apple-ink-secondary)]"
              >
                暂无已结算的参赛记录
              </div>
            ) : (
              <div className="@container/records max-h-[55dvh] overflow-auto rounded-2xl border border-[var(--apple-glass-border)]">
                <table data-records="wide"
                  className="w-full border-collapse text-left text-[13px]"
                  data-testid="profile-contest-history-table"
                >
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[11.5px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3.5 py-2.5">比赛名称</th>
                      <th className="px-3.5 py-2.5">赛制</th>
                      <th className="px-3.5 py-2.5">开始时间</th>
                      <th className="px-3.5 py-2.5">得分 / 通过</th>
                      <th className="px-3.5 py-2.5">排名</th>
                      <th className="px-3.5 py-2.5">百分位</th>
                      {profile.exam_proctor_alerts !== undefined &&
                      profile.exam_proctor_alerts !== null ? (
                        <th className="px-3.5 py-2.5">监考告警</th>
                      ) : null}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {profile.contest_history.map((row) => {
                      const modeMeta =
                        SCORING_MODE_META[row.scoring_mode as ContestScoringMode] ?? null;
                      const showProctorCol =
                        profile.exam_proctor_alerts !== undefined &&
                        profile.exam_proctor_alerts !== null;
                      return (
                        <tr
                          key={row.contest_id}
                          data-testid={`profile-contest-row-${row.contest_id}`}
                        >
                          <td data-cell="title" className="px-3.5 py-2.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Link
                                href={`/contests/${row.contest_id}`}
                                className="font-semibold text-[var(--apple-blue)] hover:underline"
                              >
                                {row.title}
                              </Link>
                              {row.is_exam_mode ? (
                                <AppleBadge
                                  tone="orange"
                                  data-testid={`profile-contest-exam-badge-${row.contest_id}`}
                                >
                                  考试模式
                                </AppleBadge>
                              ) : null}
                            </div>
                          </td>
                          <td data-label="赛制" className="px-3.5 py-2.5">
                            <AppleBadge tone="neutral" className="font-mono">
                              {modeMeta ? modeMeta.shortLabel : row.scoring_mode.toUpperCase()}
                            </AppleBadge>
                          </td>
                          <td data-label="开始时间" className="apple-tabular px-3.5 py-2.5 font-mono text-[12px] text-[var(--apple-ink-secondary)]">
                            {formatUtcTimestamp(row.start_at, profile.org_timezone)}
                          </td>
                          <td data-label="得分/通过" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px]">
                            {row.final_score} 分 · {row.solved_count} AC
                            {row.scoring_mode === "icpc" ? ` · 罚时 ${row.penalty}` : ""}
                          </td>
                          <td data-label="排名" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px]">
                            {row.rank_hidden ? (
                              <AppleBadge
                                tone="orange"
                                data-testid={`profile-contest-rank-hidden-${row.contest_id}`}
                              >
                                考试模式隐藏
                              </AppleBadge>
                            ) : (
                              <span
                                className="font-semibold text-[var(--apple-ink)]"
                                data-testid={`profile-contest-rank-${row.contest_id}`}
                              >
                                #{row.final_rank} / {row.total_participants}
                              </span>
                            )}
                          </td>
                          <td data-label="百分位" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px]">
                            {row.rank_hidden ? (
                              <span className="text-[var(--apple-ink-tertiary)]">—</span>
                            ) : (
                              <AppleBadge
                                tone="blue"
                                data-testid={`profile-contest-percentile-${row.contest_id}`}
                              >
                                {formatContestPercentile(row.percentile, row.rank_hidden)}
                              </AppleBadge>
                            )}
                          </td>
                          {showProctorCol ? (
                            <td data-label="监考告警" className="apple-tabular px-3.5 py-2.5 font-mono text-[12.5px]">
                              {row.proctor_alert_count && row.proctor_alert_count > 0 ? (
                                <AppleBadge
                                  tone="red"
                                  data-testid={`profile-contest-alert-count-${row.contest_id}`}
                                >
                                  {row.proctor_alert_count} 条告警
                                </AppleBadge>
                              ) : (
                                <span className="text-[var(--apple-ink-tertiary)]">0</span>
                              )}
                            </td>
                          ) : null}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="space-y-2.5">
            <h3 className="flex items-center gap-1.5 text-[14px] font-semibold text-[var(--apple-ink)]">
              <ClipboardCheck className="h-4 w-4 text-[var(--apple-green)]" strokeWidth={1.8} />
              <span>作业完成进度 ({profile.assignment_progress.length})</span>
            </h3>
            {profile.assignment_progress.length === 0 ? (
              <div
                data-ui-state="empty"
                className="rounded-2xl bg-[var(--apple-surface-secondary)] px-4 py-4 text-[13px] text-[var(--apple-ink-secondary)]"
              >
                暂无关联作业
              </div>
            ) : (
              <div
                className="grid grid-cols-1 gap-3 md:grid-cols-2"
                data-testid="profile-assignment-progress"
              >
                {profile.assignment_progress.map((asgn) => {
                  const completedTotal = asgn.completed_on_time + asgn.completed_late;
                  const pctWidth = computeProgressBarPercent(asgn.completion_rate);
                  const href =
                    profile.is_self && profile.role === "student"
                      ? `/assignments/${asgn.assignment_id}`
                      : "/teach/assignments";
                  return (
                    <div
                      key={asgn.assignment_id}
                      data-testid={`profile-assignment-card-${asgn.assignment_id}`}
                      className="space-y-2.5 rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <Link
                          href={href}
                          className="font-semibold text-[var(--apple-ink)] transition-colors hover:text-[var(--apple-blue)]"
                        >
                          {asgn.title}
                        </Link>
                        <div className="flex items-center gap-1.5">
                          <AppleBadge tone={asgn.hard_deadline ? "red" : "blue"}>
                            {asgn.hard_deadline ? "硬截止" : "软截止"}
                          </AppleBadge>
                          {asgn.is_overdue ? <AppleBadge tone="red">已逾期</AppleBadge> : null}
                        </div>
                      </div>

                      <div className="apple-tabular text-[12.5px] text-[var(--apple-ink-secondary)]">
                        截止：
                        {asgn.due_at
                          ? formatAssignmentTimestamp(asgn.due_at, profile.org_timezone)
                          : "无截止时间"}
                      </div>

                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[12.5px]">
                          <span className="apple-tabular font-mono text-[var(--apple-ink-secondary)]">
                            {completedTotal}/{asgn.total_problems} 题（按时 {asgn.completed_on_time}
                            ，补交 {asgn.completed_late}）
                          </span>
                          <span className="apple-tabular font-mono font-semibold text-[var(--apple-ink)]">
                            {formatCompletionPercent(asgn.completion_rate)}
                          </span>
                        </div>
                        <div className="h-2 overflow-hidden rounded-full bg-[var(--apple-surface)]">
                          <div
                            className="h-full rounded-full bg-[var(--apple-green)] transition-all duration-500"
                            style={{ width: `${pctWidth}%` }}
                          />
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {Array.isArray(profile.exam_proctor_alerts) && profile.exam_proctor_alerts.length > 0 ? (
            <div
              data-testid="profile-exam-proctor-alerts"
              className="space-y-3 rounded-2xl border border-[var(--apple-red)]/25 bg-[var(--apple-red-soft)]/50 p-4"
            >
              <div className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 text-[var(--apple-red)]" strokeWidth={1.8} />
                <h3 className="text-[14px] font-semibold text-[var(--apple-ink)]">
                  考试模式监考告警 ({profile.exam_proctor_alerts.length})
                </h3>
              </div>

              <div className="@container/records max-h-[55dvh] overflow-auto rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)]">
                <table data-records="wide" className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[11.5px] font-semibold text-[var(--apple-ink-secondary)]">
                      <th className="px-3.5 py-2.5">考试名称</th>
                      <th className="px-3.5 py-2.5">切换时间</th>
                      <th className="px-3.5 py-2.5">IP 变更</th>
                      <th className="px-3.5 py-2.5">状态</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--apple-glass-border)]">
                    {profile.exam_proctor_alerts.map((alert, idx) => (
                      <tr
                        key={`${alert.contest_id}-${alert.switched_at}-${idx}`}
                        data-testid={`profile-proctor-alert-row-${idx}`}
                      >
                        <td data-cell="title" className="px-3.5 py-2.5">
                          <Link
                            href="/teach/assignments?tab=contests"
                            className="font-semibold text-[var(--apple-blue)] hover:underline"
                          >
                            {alert.contest_title}
                          </Link>
                        </td>
                        <td data-label="切换时间" className="apple-tabular px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink-secondary)]">
                          {formatUtcTimestamp(alert.switched_at, profile.org_timezone)}
                        </td>
                        <td data-label="IP 变更" className="apple-tabular px-3.5 py-2.5 font-mono text-[13px] text-[var(--apple-ink)] [overflow-wrap:anywhere]">
                          {alert.old_ip || "未知"} -&gt; {alert.new_ip || "未知"}
                        </td>
                        <td className="px-3.5 py-2.5">
                          {alert.acknowledged_at ? (
                            <AppleBadge tone="green">已确认</AppleBadge>
                          ) : (
                            <AppleBadge tone="red">
                              <AlertTriangle className="h-3 w-3" strokeWidth={2} />
                              <span>待确认</span>
                            </AppleBadge>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </AppleCard>
      ) : null}

      {drawerOpen ? (
        <SubmissionDetailDrawer
          submission={drawerDetail}
          loading={drawerLoading}
          error={drawerError}
          onClose={() => {
            drawerControllerRef.current?.abort();
            setDrawerOpen(false);
            setDrawerDetail(null);
            setDrawerError(null);
          }}
        />
      ) : null}
    </motion.div>
  );
}
