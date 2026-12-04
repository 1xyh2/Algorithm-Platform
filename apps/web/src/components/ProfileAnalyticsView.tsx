"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { CredentialReceiptPanel, type ReceiptPayload } from "@/components/CredentialReceiptPanel";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import {
  ApiClientError,
  isAbortError,
  resetOrgUserPassword,
  resetTeachClassStudentPassword,
} from "@/lib/api-client";
import { overrideTeachAttendanceRecord } from "@/lib/attendance-api";
import {
  attendanceStatusBadgeClass,
  formatAttendanceRate,
  formatUtcTimestamp,
  type AttendanceRecordStatus,
} from "@/lib/attendance-types";
import { isFeatureEnabled } from "@/lib/feature-flags";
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
import { formatAssignmentTimestamp, formatCompletionPercent } from "@/lib/assignment-domain";
import { SCORING_MODE_META, type ContestScoringMode } from "@/lib/contest-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
} from "@/lib/submission-api";
import { ROLE_LABELS } from "@/lib/types";
import {
  WORKSPACE_LANGUAGE_ORDER,
  WORKSPACE_LANGUAGES,
  normalizeWorkspaceLanguage,
  type WorkspaceLanguage,
} from "@/lib/workspace-domain";
import "./attendance-home.css";
import "./profile.css";
import "./workspace.css";

interface ProfileAnalyticsViewProps {
  username: string;
}

interface LoadedProfileState {
  scopeKey: string;
  data: ProfileAnalyticsResponse;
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
    isSuperAdmin ? (actingOrgId !== null ? `acting:${actingOrgId}` : "platform") : `native:${user.org_id ?? "none"}`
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
          setErrorMessage(err.message);
        } else {
          setErrorStatus(null);
          setErrorMessage("Failed to load profile analytics");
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
      setEditError("Enter both your current password and new password to change your password.");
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
          ? `Profile and password updated (${updated.revoked_sessions} previous session(s) revoked).`
          : "Profile settings saved.",
      );
      await loadProfile(true);
    } catch (err: unknown) {
      setEditError(err instanceof ApiClientError ? err.message : "Failed to update profile");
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
        title: `Reset password receipt for ${reset.username}`,
        subtitle: `All ${reset.revoked_sessions} active session(s) revoked immediately.`,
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
      setManageFeedback(`Password reset for ${reset.username}. Save the one-time receipt below.`);
    } catch (err: unknown) {
      setManageError(err instanceof ApiClientError ? err.message : "Failed to reset password");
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
      setManageFeedback(`Exported ${filename}.`);
    } catch (err: unknown) {
      setManageError(err instanceof ApiClientError ? err.message : "Failed to export report");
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
      setManageError("Select an attendance session to override.");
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
        `Updated attendance record in session #${sessionId} to ${overrideStatus}.`,
      );
      await loadProfile(true);
    } catch (err: unknown) {
      setManageError(err instanceof ApiClientError ? err.message : "Failed to override attendance");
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
      setDrawerError(err instanceof ApiClientError ? err.message : "Failed to load submission detail");
    } finally {
      if (!controller.signal.aborted) {
        setDrawerLoading(false);
      }
    }
  };

  if (loading && !profile) {
    return (
      <section className="card" data-testid="profile-loading">
        Loading profile analytics for <span className="mono">{username}</span>...
      </section>
    );
  }

  if (errorMessage || !profile) {
    return (
      <section className="card error-card" data-testid="profile-error-card">
        <h1 className="page-title" style={{ marginBottom: 8 }}>
          {errorStatus === 403 ? "Access Denied" : "Profile Not Found"}
        </h1>
        <p className="page-subtitle" style={{ marginBottom: 16 }}>
          {errorMessage ?? "Unable to load this profile."}
        </p>
        <div className="row-actions">
          <Link href={`/profile/${encodeURIComponent(user.username)}`} className="btn btn-primary btn-sm">
            My Profile
          </Link>
          <Link href="/dashboard" className="btn btn-sm">
            Back to Home
          </Link>
        </div>
      </section>
    );
  }

  const showSafeAvatar =
    Boolean(profile.avatar_url) &&
    !avatarBroken &&
    validateClientAvatarUrl(profile.avatar_url ?? "") === null;
  const totalAc = profile.practice.distinct_ac_count;
  const diff = profile.practice.difficulty_breakdown;

  return (
    <div className="section-stack" data-testid="profile-analytics-view">
      <section className="card" data-testid="profile-header-card">
        <div className="profile-hero">
          <div className="profile-identity">
            <div className="profile-avatar" aria-hidden="true">
              {showSafeAvatar && profile.avatar_url ? (
                <img
                  src={profile.avatar_url}
                  alt={profile.display_name}
                  onError={() => setAvatarBroken(true)}
                />
              ) : (
                buildAvatarInitials(profile.display_name, profile.username)
              )}
            </div>
            <div style={{ minWidth: 0 }}>
              <div className="row-actions" style={{ gap: 8 }}>
                <h1 className="page-title" data-testid="profile-display-name">
                  {profile.display_name}
                </h1>
                <span className="badge badge-accent">{ROLE_LABELS[profile.role]}</span>
                {profile.org_name ? <span className="badge">{profile.org_name}</span> : null}
                <span className="badge mono" data-testid="profile-preferred-language">
                  {profile.preferred_language}
                </span>
              </div>
              <p className="page-subtitle" style={{ marginTop: 4 }}>
                <span className="mono" data-testid="profile-username">
                  @{profile.username}
                </span>{" "}
                · Timezone <span className="mono">{profile.org_timezone}</span>
              </p>
              {profile.classes.length > 0 ? (
                <div className="pill-list" style={{ marginTop: 8 }} data-testid="profile-classes-list">
                  {profile.classes.map((cls) => (
                    <span
                      key={cls.id}
                      className={`badge ${cls.status === "archived" ? "badge-warning" : "badge-accent"}`}
                    >
                      {cls.name}
                    </span>
                  ))}
                </div>
              ) : null}
              {profile.bio ? (
                <p className="profile-bio" data-testid="profile-bio-text">
                  {profile.bio}
                </p>
              ) : (
                <p className="muted-note" style={{ marginTop: 8 }} data-testid="profile-bio-empty">
                  No bio set yet.
                </p>
              )}
            </div>
          </div>

          <div className="row-actions">
            {profile.is_self ? (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                data-testid="profile-edit-toggle-btn"
                onClick={() => {
                  syncEditFormFromProfile(profile);
                  setEditError(null);
                  setEditFeedback(null);
                  setEditOpen((prev) => !prev);
                }}
              >
                {editOpen ? "Close Edit" : "Edit Profile"}
              </button>
            ) : null}
            <Link href="/problems" className="btn btn-sm">
              Problem Bank
            </Link>
          </div>
        </div>
      </section>

      {profile.is_self && editOpen ? (
        <section className="card" data-testid="profile-self-edit-panel">
          <div className="card-header-row">
            <div>
              <h2 className="section-heading" style={{ marginBottom: 2 }}>
                Edit My Profile
              </h2>
              <p className="muted-note">
                Update avatar URL, preferred coding language, bio (max 200 chars), or password.
                Username, display name, and class enrollments are managed by your organization.
              </p>
            </div>
          </div>

          <div className="profile-locked-grid" data-testid="profile-locked-fields">
            <div>
              <div className="stat-label">Username (Locked)</div>
              <div className="mono" style={{ fontWeight: 700, marginTop: 2 }}>
                {profile.username}
              </div>
            </div>
            <div>
              <div className="stat-label">Display Name (Locked)</div>
              <div style={{ fontWeight: 700, marginTop: 2 }}>{profile.display_name}</div>
            </div>
            <div>
              <div className="stat-label">Classes (Locked)</div>
              <div style={{ marginTop: 2 }}>
                {profile.classes.length > 0
                  ? profile.classes.map((c) => c.name).join(", ")
                  : "None"}
              </div>
            </div>
          </div>

          {editError ? (
            <div className="alert alert-danger" role="alert" style={{ marginBottom: 12 }}>
              {editError}
            </div>
          ) : null}
          {editFeedback ? (
            <div className="alert alert-success" role="status" style={{ marginBottom: 12 }}>
              {editFeedback}
            </div>
          ) : null}

          <form className="form-stack" onSubmit={(e) => void handleSaveSelfProfile(e)}>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="profile-avatar-url">Avatar URL</label>
                <input
                  id="profile-avatar-url"
                  type="text"
                  className="input"
                  placeholder="https://... or /api/v1/assets/..."
                  data-testid="profile-edit-avatar-input"
                  value={avatarUrlInput}
                  onChange={(e) => setAvatarUrlInput(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="profile-preferred-lang">Preferred Language</label>
                <select
                  id="profile-preferred-lang"
                  className="select"
                  data-testid="profile-edit-language-select"
                  value={preferredLanguageInput}
                  onChange={(e) =>
                    setPreferredLanguageInput(normalizeWorkspaceLanguage(e.target.value))
                  }
                >
                  {WORKSPACE_LANGUAGE_ORDER.map((langId) => (
                    <option key={langId} value={langId}>
                      {WORKSPACE_LANGUAGES[langId].label} ({langId})
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="field">
              <label htmlFor="profile-bio-input">
                Bio ({bioInput.trim().length}/{PROFILE_BIO_MAX_LENGTH})
              </label>
              <textarea
                id="profile-bio-input"
                className="profile-textarea"
                maxLength={PROFILE_BIO_MAX_LENGTH}
                placeholder="Share your algorithm focus or OI training goal..."
                data-testid="profile-edit-bio-input"
                value={bioInput}
                onChange={(e) => setBioInput(e.target.value)}
              />
            </div>

            <div className="form-grid">
              <div className="field">
                <label htmlFor="profile-current-password">Current Password (optional)</label>
                <input
                  id="profile-current-password"
                  type="password"
                  className="input"
                  autoComplete="current-password"
                  data-testid="profile-edit-current-password"
                  value={currentPasswordInput}
                  onChange={(e) => setCurrentPasswordInput(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="profile-new-password">New Password (optional)</label>
                <input
                  id="profile-new-password"
                  type="password"
                  className="input"
                  autoComplete="new-password"
                  data-testid="profile-edit-new-password"
                  value={newPasswordInput}
                  onChange={(e) => setNewPasswordInput(e.target.value)}
                />
              </div>
            </div>

            <div className="row-actions">
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={savingProfile}
                data-testid="profile-edit-save-btn"
              >
                {savingProfile ? "Saving..." : "Save Profile"}
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={savingProfile}
                onClick={() => setEditOpen(false)}
              >
                Cancel
              </button>
            </div>
          </form>
        </section>
      ) : null}

      {profile.can_manage ? (
        <section className="profile-manage-bar" data-testid="profile-management-bar">
          <div className="profile-manage-bar-top">
            <div>
              <strong style={{ color: "#92400e" }}>Quick Student Management</strong>
              <p className="muted-note" style={{ color: "#92400e" }}>
                Teacher &amp; Admin actions for <span className="mono">{profile.username}</span>.
              </p>
            </div>
            <div className="row-actions">
              <button
                type="button"
                className="btn btn-sm"
                disabled={manageBusy !== null}
                data-testid="profile-manage-override-toggle"
                onClick={() => setOverrideOpen((prev) => !prev)}
              >
                {overrideOpen ? "Hide Override Form" : "Override Attendance"}
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={
                  manageBusy !== null ||
                  (user.role === "teacher" && profile.manage_class_id === null)
                }
                data-testid="profile-manage-reset-password-btn"
                onClick={() => void handleResetStudentPassword()}
              >
                {manageBusy === "reset-password" ? "Resetting..." : "Reset Student Password"}
              </button>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={manageBusy !== null}
                data-testid="profile-manage-export-csv-btn"
                onClick={() => void handleExportStudentReport()}
              >
                {manageBusy === "export-csv" ? "Exporting..." : "Export Summary Report CSV"}
              </button>
              <Link href="/teach/attendance" className="btn btn-sm btn-ghost">
                Attendance Console
              </Link>
            </div>
          </div>

          {manageError ? (
            <div className="alert alert-danger" role="alert">
              {manageError}
            </div>
          ) : null}
          {manageFeedback ? (
            <div className="alert alert-success" role="status" data-testid="profile-manage-feedback">
              {manageFeedback}
            </div>
          ) : null}

          {overrideOpen ? (
            <form
              className="row-actions"
              data-testid="profile-override-attendance-form"
              onSubmit={(e) => void handleOverrideAttendanceSubmit(e)}
            >
              {profile.attendance.calendar.length === 0 ? (
                <p className="muted-note">
                  No recorded Attendance Sessions available to override yet.
                </p>
              ) : (
                <>
                  <select
                    aria-label="Attendance session to override"
                    className="inline-input"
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
                        #{item.session_id} · {item.local_date} · {item.class_name} ({item.status})
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="New attendance status"
                    className="inline-input"
                    data-testid="profile-override-status-select"
                    value={overrideStatus}
                    onChange={(e) => setOverrideStatus(e.target.value as AttendanceRecordStatus)}
                  >
                    <option value="present">present</option>
                    <option value="late">late</option>
                    <option value="excused">excused</option>
                    <option value="absent">absent</option>
                  </select>
                  <input
                    type="text"
                    className="inline-input"
                    placeholder="Optional audit note"
                    aria-label="Override audit note"
                    data-testid="profile-override-note-input"
                    value={overrideNote}
                    onChange={(e) => setOverrideNote(e.target.value)}
                  />
                  <button
                    type="submit"
                    className="btn btn-primary btn-sm"
                    disabled={manageBusy !== null}
                    data-testid="profile-override-submit-btn"
                  >
                    {manageBusy === "override-attendance" ? "Saving..." : "Apply Override"}
                  </button>
                </>
              )}
            </form>
          ) : null}

          {resetReceipt ? (
            <CredentialReceiptPanel receipt={resetReceipt} onDismiss={() => setResetReceipt(null)} />
          ) : null}
        </section>
      ) : null}

      <div className="profile-grid-2">
        <section className="card" data-testid="profile-attendance-section">
          <div className="card-header-row">
            <div>
              <h2 className="section-heading" style={{ marginBottom: 2 }}>
                Attendance Overview
              </h2>
              <p className="muted-note">
                Sourced strictly from formal Class Attendance Sessions (separate from Daily Check-in).
              </p>
            </div>
            <select
              aria-label="Filter attendance by class"
              className="inline-input"
              data-testid="profile-attendance-class-filter"
              value={selectedClassId === null ? "" : String(selectedClassId)}
              onChange={(e) => {
                const raw = e.target.value;
                setSelectedClassId(raw ? Number.parseInt(raw, 10) : null);
              }}
            >
              <option value="">All Classes</option>
              {profile.attendance.by_class.map((cls) => (
                <option key={cls.class_id} value={String(cls.class_id)}>
                  {cls.class_name}
                </option>
              ))}
            </select>
          </div>

          <div className="profile-kpi-strip">
            <div className="profile-kpi-box">
              <span className="stat-label">Attendance Rate</span>
              <strong data-testid="profile-attendance-rate">
                {formatAttendanceRate(profile.attendance.summary.attendance_rate)}
              </strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Present</span>
              <strong data-testid="profile-attendance-present">
                {profile.attendance.summary.present}
              </strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Late</span>
              <strong data-testid="profile-attendance-late">{profile.attendance.summary.late}</strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Excused</span>
              <strong data-testid="profile-attendance-excused">
                {profile.attendance.summary.excused}
              </strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Absent</span>
              <strong data-testid="profile-attendance-absent">
                {profile.attendance.summary.absent}
              </strong>
            </div>
          </div>

          {profile.attendance.by_class.length > 0 ? (
            <div className="table-wrap" style={{ marginBottom: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Class</th>
                    <th>P / L / E / A</th>
                    <th>Sessions</th>
                    <th>Rate</th>
                  </tr>
                </thead>
                <tbody>
                  {profile.attendance.by_class.map((cls) => (
                    <tr key={cls.class_id} data-testid={`profile-class-att-row-${cls.class_id}`}>
                      <td>{cls.class_name}</td>
                      <td className="mono">
                        {cls.present} / {cls.late} / {cls.excused} / {cls.absent}
                      </td>
                      <td className="mono">{cls.total_sessions}</td>
                      <td className="mono">{formatAttendanceRate(cls.attendance_rate)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          <h3 className="section-heading" style={{ fontSize: 14 }}>
            Attendance Calendar ({profile.attendance.calendar.length})
          </h3>
          {profile.attendance.calendar.length === 0 ? (
            <p className="muted-note">No formal attendance sessions recorded in this scope yet.</p>
          ) : (
            <div className="profile-calendar-chips" data-testid="profile-attendance-calendar">
              {profile.attendance.calendar.map((entry) => (
                <div
                  key={entry.session_id}
                  className="profile-calendar-item"
                  data-testid={`profile-attendance-entry-${entry.session_id}`}
                >
                  <div className="row-actions" style={{ justifyContent: "space-between" }}>
                    <span className="mono" style={{ fontSize: 12, fontWeight: 700 }}>
                      {entry.local_date}
                    </span>
                    <span className={attendanceStatusBadgeClass(entry.status)}>{entry.status}</span>
                  </div>
                  <div style={{ fontSize: 12.5, fontWeight: 600 }}>{entry.class_name}</div>
                  {entry.session_title ? (
                    <div className="muted-note">{entry.session_title}</div>
                  ) : null}
                  {entry.note ? <div className="muted-note">Note: {entry.note}</div> : null}
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card" data-testid="profile-practice-section">
          <div className="card-header-row">
            <div>
              <h2 className="section-heading" style={{ marginBottom: 2 }}>
                Practice &amp; Capability Profile
              </h2>
              <p className="muted-note">
                Distinct solved problems from <span className="mono">user_problem_status</span>{" "}
                (including historically archived problems).
              </p>
            </div>
          </div>

          <div className="profile-kpi-strip">
            <div className="profile-kpi-box">
              <span className="stat-label">Solved (AC)</span>
              <strong data-testid="profile-distinct-ac-count">
                {profile.practice.distinct_ac_count}
              </strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Attempted</span>
              <strong data-testid="profile-attempted-count">
                {profile.practice.attempted_count}
              </strong>
            </div>
            <div className="profile-kpi-box">
              <span className="stat-label">Submissions (365d)</span>
              <strong data-testid="profile-submissions-365d">
                {profile.practice.total_submissions_365d}
              </strong>
            </div>
          </div>

          <h3 className="section-heading" style={{ fontSize: 14 }}>
            Difficulty Breakdown
          </h3>
          <div className="profile-diff-list" style={{ marginBottom: 16 }}>
            {(
              [
                { key: "easy", label: "Easy", count: diff.easy },
                { key: "medium", label: "Medium", count: diff.medium },
                { key: "hard", label: "Hard", count: diff.hard },
              ] as const
            ).map((row) => (
              <div key={row.key} className="profile-bar-row">
                <div className="profile-bar-head">
                  <span>{row.label}</span>
                  <span className="mono" data-testid={`profile-diff-${row.key}`}>
                    {row.count}
                  </span>
                </div>
                <div className="profile-bar-track">
                  <div
                    className={`profile-bar-fill ${row.key}`}
                    style={{ width: `${computeDifficultySharePercent(row.count, totalAc)}%` }}
                  />
                </div>
              </div>
            ))}
          </div>

          <h3 className="section-heading" style={{ fontSize: 14 }}>
            Topic Tag Mastery
          </h3>
          {profile.practice.topic_tag_mastery.length === 0 ? (
            <p className="muted-note" style={{ marginBottom: 16 }}>
              No solved topic tags yet.
            </p>
          ) : (
            <div
              className="profile-topic-list"
              style={{ marginBottom: 16 }}
              data-testid="profile-topic-mastery"
            >
              {profile.practice.topic_tag_mastery.map((topic) => (
                <div
                  key={topic.category_id}
                  className="profile-bar-row"
                  data-testid={`profile-topic-row-${topic.slug}`}
                >
                  <div className="profile-bar-head">
                    <span>{topic.name}</span>
                    <span className="mono">{topic.solved_count} AC</span>
                  </div>
                  <div className="profile-bar-track">
                    <div
                      className="profile-bar-fill"
                      style={{
                        width: `${computeDifficultySharePercent(topic.solved_count, maxTopicSolved)}%`,
                      }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="profile-checkin-badge-box" data-testid="profile-daily-checkin-badge">
            <div>
              <div className="stat-label" style={{ color: "var(--accent-text)" }}>
                Daily Check-in Badge (Personal Motivation)
              </div>
              <div className="muted-note">
                Cumulative daily check-ins, separate from formal Class Attendance.
              </div>
            </div>
            <div className="row-actions">
              <span className="badge badge-accent" data-testid="profile-checkin-total">
                {profile.practice.daily_checkin_badge.total_days} total days
              </span>
              <span className="badge badge-success" data-testid="profile-checkin-streak">
                Streak: {profile.practice.daily_checkin_badge.current_streak}d
              </span>
            </div>
          </div>
        </section>
      </div>

      <section className="card" data-testid="profile-heatmap-section">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              1-Year Daily Submission Heatmap
            </h2>
            <p className="muted-note">
              Valid graded Submissions grouped by local calendar date in{" "}
              <span className="mono">{profile.org_timezone}</span> (excludes Custom Run).
            </p>
          </div>
          <span className="badge mono">
            {profile.practice.heatmap_start_date} → {profile.practice.heatmap_end_date}
          </span>
        </div>

        <div className="profile-heatmap-wrap">
          <div className="profile-heatmap-grid" data-testid="profile-heatmap-365d">
            {heatmapWeeks.map((week) => (
              <div key={week.weekIndex} className="profile-heatmap-week">
                {week.days.map((cell, dayIdx) =>
                  cell.date ? (
                    <span
                      key={cell.date}
                      className={`profile-heatmap-cell${cell.level > 0 ? ` lvl-${cell.level}` : ""}`}
                      title={`${cell.date}: ${cell.count} submission${cell.count === 1 ? "" : "s"}`}
                      data-date={cell.date}
                      data-count={cell.count}
                    />
                  ) : (
                    <span
                      key={`pad-${week.weekIndex}-${dayIdx}`}
                      className="profile-heatmap-cell empty"
                      aria-hidden="true"
                    />
                  ),
                )}
              </div>
            ))}
          </div>
        </div>
        <div className="profile-heatmap-legend">
          <span>
            Total valid submissions in last 365 days:{" "}
            <strong>{profile.practice.total_submissions_365d}</strong>
          </span>
          <span className="profile-heatmap-legend-swatches">
            <span>Less</span>
            <span className="profile-heatmap-cell" />
            <span className="profile-heatmap-cell lvl-1" />
            <span className="profile-heatmap-cell lvl-2" />
            <span className="profile-heatmap-cell lvl-3" />
            <span className="profile-heatmap-cell lvl-4" />
            <span>More</span>
          </span>
        </div>
      </section>

      <section className="card" data-testid="profile-recent-submissions">
        <div className="card-header-row">
          <div>
            <h2 className="section-heading" style={{ marginBottom: 2 }}>
              Recent Submissions ({profile.recent_submissions.length})
            </h2>
            <p className="muted-note">
              Inspect verdict, score, runtime, and source snapshot. Private problem statements stay
              gated by authorization.
            </p>
          </div>
        </div>

        {profile.recent_submissions.length === 0 ? (
          <p className="muted-note">No submissions recorded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Problem</th>
                  <th>Language</th>
                  <th>Verdict</th>
                  <th>Score</th>
                  <th>Time / Memory</th>
                  <th>Submitted</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {profile.recent_submissions.map((sub) => (
                  <tr
                    key={sub.submission_id}
                    data-testid={`profile-submission-row-${sub.submission_id}`}
                  >
                    <td className="mono">#{sub.submission_id}</td>
                    <td>
                      {sub.can_view_problem_statement ? (
                        <Link
                          href={`/problems/${encodeURIComponent(sub.problem_code)}`}
                          className="text-link"
                          data-testid={`profile-submission-problem-link-${sub.submission_id}`}
                        >
                          <span className="mono">{sub.problem_code}</span> · {sub.problem_title}
                        </Link>
                      ) : (
                        <span data-testid={`profile-submission-problem-gated-${sub.submission_id}`}>
                          <span className="mono">{sub.problem_code}</span> · {sub.problem_title}{" "}
                          <span className="badge" style={{ marginLeft: 4 }}>
                            {sub.problem_visibility === "private" ? "Private" : sub.problem_status}
                          </span>
                        </span>
                      )}
                    </td>
                    <td className="mono">{sub.language}</td>
                    <td>
                      <span
                        className={`ws-verdict-pill ${verdictToneClass(sub.verdict ?? sub.status)}`}
                      >
                        {sub.verdict ?? sub.status}
                      </span>
                    </td>
                    <td className="mono">
                      {sub.raw_score !== null && sub.max_score !== null
                        ? `${sub.raw_score}/${sub.max_score}`
                        : "—"}
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {sub.time_ms !== null ? `${sub.time_ms} ms` : "—"} ·{" "}
                      {formatSubmissionMemoryKb(sub.memory_kb)}
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {formatUtcTimestamp(sub.created_at, profile.org_timezone)}
                    </td>
                    <td>
                      {sub.can_view_submission_detail ? (
                        <button
                          type="button"
                          className="btn btn-sm"
                          data-testid={`profile-submission-open-${sub.submission_id}`}
                          onClick={() => void handleOpenSubmissionDetail(sub)}
                        >
                          Inspect
                        </button>
                      ) : (
                        <span className="muted-note">Restricted</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {isFeatureEnabled("assignmentsAndContests") ? (
        <section className="card" data-testid="profile-contest-history-section">
          <div className="card-header-row">
            <div>
              <h2 className="section-heading" style={{ marginBottom: 2 }}>
                Contest &amp; Assignment History
              </h2>
              <p className="muted-note">
                Finalized contest results (excluding absent participations), percentile trend, and
                published assignment completion progress.
              </p>
            </div>
            <div className="row-actions">
              <span className="badge badge-accent" data-testid="profile-contest-count-badge">
                {profile.contest_history.length} finalized contests
              </span>
              <span className="badge" data-testid="profile-assignment-count-badge">
                {profile.assignment_progress.length} assignments
              </span>
            </div>
          </div>

          <div className="profile-trend-box" data-testid="profile-percentile-trend-chart">
            <div className="card-header-row" style={{ marginBottom: 8 }}>
              <h3 className="section-heading" style={{ fontSize: 14, marginBottom: 0 }}>
                Top X% Percentile Trend
              </h3>
              <span className="muted-note">Lower Top % is better (Top 0% = rank #1)</span>
            </div>
            {trendChart ? (
              <svg
                className="profile-trend-svg"
                viewBox={`0 0 ${trendChart.width} ${trendChart.height}`}
                role="img"
                aria-label="Contest percentile trend chart"
              >
                {trendChart.gridLines.map((line) => (
                  <g key={line.value}>
                    <line
                      x1={trendChart.padLeft}
                      y1={line.y}
                      x2={trendChart.width - trendChart.padRight}
                      y2={line.y}
                      stroke="var(--border)"
                      strokeDasharray={line.value === 0 || line.value === 100 ? undefined : "3 3"}
                    />
                    <text
                      x={trendChart.padLeft - 8}
                      y={line.y + 4}
                      textAnchor="end"
                      fontSize="10"
                      fill="var(--text-muted)"
                    >
                      {line.label}
                    </text>
                  </g>
                ))}
                {trendChart.dots.length >= 2 ? (
                  <polyline
                    fill="none"
                    stroke="var(--accent)"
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
                      fill="var(--accent)"
                      stroke="var(--bg-surface)"
                      strokeWidth="2"
                      data-testid={`profile-trend-point-${dot.contest_id}`}
                      data-percentile={dot.percentile.toFixed(1)}
                    >
                      <title>
                        {`${dot.title}: #${dot.final_rank}/${dot.total_participants} (Top ${dot.percentile.toFixed(1)}%)`}
                      </title>
                    </circle>
                    <text
                      x={dot.x}
                      y={trendChart.height - 8}
                      textAnchor="middle"
                      fontSize="10"
                      fill="var(--text-muted)"
                    >
                      {dot.title.length > 14 ? `${dot.title.slice(0, 13)}…` : dot.title}
                    </text>
                  </g>
                ))}
              </svg>
            ) : (
              <p className="muted-note" style={{ margin: 0 }} data-testid="profile-trend-empty">
                {profile.contest_history.some((c) => c.rank_hidden)
                  ? "No disclosed contest rankings available for the percentile trend yet (undisclosed Exam Mode contests are excluded)."
                  : "No finalized contest participations recorded yet."}
              </p>
            )}
          </div>

          <h3 className="section-heading" style={{ fontSize: 14 }}>
            Finalized Contest History ({profile.contest_history.length})
          </h3>
          {profile.contest_history.length === 0 ? (
            <p className="muted-note" style={{ marginBottom: 16 }}>
              No finalized contest participations yet.
            </p>
          ) : (
            <div className="table-wrap" style={{ marginBottom: 16 }}>
              <table className="data-table" data-testid="profile-contest-history-table">
                <thead>
                  <tr>
                    <th>Contest</th>
                    <th>Mode</th>
                    <th>Start</th>
                    <th>Score / Solved</th>
                    <th>Rank</th>
                    <th>Percentile</th>
                    {profile.exam_proctor_alerts !== undefined &&
                    profile.exam_proctor_alerts !== null ? (
                      <th>Proctor Alerts</th>
                    ) : null}
                  </tr>
                </thead>
                <tbody>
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
                        <td>
                          <Link
                            href={`/contests/${row.contest_id}`}
                            className="text-link"
                            style={{ fontWeight: 600 }}
                          >
                            {row.title}
                          </Link>{" "}
                          {row.is_exam_mode ? (
                            <span
                              className="badge badge-warning"
                              data-testid={`profile-contest-exam-badge-${row.contest_id}`}
                            >
                              Exam Mode
                            </span>
                          ) : null}
                        </td>
                        <td>
                          <span className="badge mono">
                            {modeMeta ? modeMeta.shortLabel : row.scoring_mode.toUpperCase()}
                          </span>
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {formatUtcTimestamp(row.start_at, profile.org_timezone)}
                        </td>
                        <td className="mono">
                          {row.final_score} pts · {row.solved_count} AC
                          {row.scoring_mode === "icpc" ? ` · pen ${row.penalty}` : ""}
                        </td>
                        <td className="mono">
                          {row.rank_hidden ? (
                            <span
                              className="badge badge-warning"
                              data-testid={`profile-contest-rank-hidden-${row.contest_id}`}
                            >
                              Hidden (Exam Mode)
                            </span>
                          ) : (
                            <span data-testid={`profile-contest-rank-${row.contest_id}`}>
                              #{row.final_rank} / {row.total_participants}
                            </span>
                          )}
                        </td>
                        <td className="mono">
                          {row.rank_hidden ? (
                            <span className="muted-note">—</span>
                          ) : (
                            <span
                              className="badge badge-accent"
                              data-testid={`profile-contest-percentile-${row.contest_id}`}
                            >
                              {formatContestPercentile(row.percentile, row.rank_hidden)}
                            </span>
                          )}
                        </td>
                        {showProctorCol ? (
                          <td className="mono">
                            {row.proctor_alert_count && row.proctor_alert_count > 0 ? (
                              <span
                                className="badge badge-danger"
                                data-testid={`profile-contest-alert-count-${row.contest_id}`}
                              >
                                {row.proctor_alert_count} alert
                                {row.proctor_alert_count === 1 ? "" : "s"}
                              </span>
                            ) : (
                              <span className="muted-note">0</span>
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

          <h3 className="section-heading" style={{ fontSize: 14 }}>
            Assignment Progress ({profile.assignment_progress.length})
          </h3>
          {profile.assignment_progress.length === 0 ? (
            <p className="muted-note" style={{ marginBottom: 0 }}>
              No published assignments targeting this account.
            </p>
          ) : (
            <div className="profile-assignment-grid" data-testid="profile-assignment-progress">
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
                    className="profile-assignment-card"
                    data-testid={`profile-assignment-card-${asgn.assignment_id}`}
                  >
                    <div className="row-actions" style={{ justifyContent: "space-between", gap: 6 }}>
                      <Link href={href} className="text-link" style={{ fontWeight: 700 }}>
                        {asgn.title}
                      </Link>
                      <div className="pill-list">
                        <span
                          className={`badge ${asgn.hard_deadline ? "badge-danger" : "badge-accent"}`}
                        >
                          {asgn.hard_deadline ? "Hard" : "Soft"}
                        </span>
                        {asgn.is_overdue ? (
                          <span className="badge badge-danger">Overdue</span>
                        ) : null}
                      </div>
                    </div>
                    <div className="muted-note" style={{ fontSize: 12 }}>
                      Due: {formatAssignmentTimestamp(asgn.due_at, profile.org_timezone)}
                    </div>
                    <div className="profile-bar-row">
                      <div className="profile-bar-head">
                        <span className="mono">
                          {completedTotal}/{asgn.total_problems} solved (on-time:{" "}
                          {asgn.completed_on_time}, late: {asgn.completed_late})
                        </span>
                        <span className="mono">{formatCompletionPercent(asgn.completion_rate)}</span>
                      </div>
                      <div className="profile-bar-track">
                        <div
                          className="profile-bar-fill easy"
                          style={{ width: `${pctWidth}%` }}
                        />
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {Array.isArray(profile.exam_proctor_alerts) && profile.exam_proctor_alerts.length > 0 ? (
            <div className="profile-proctor-alert-box" data-testid="profile-exam-proctor-alerts">
              <div className="card-header-row" style={{ marginBottom: 8 }}>
                <div>
                  <h3 className="section-heading" style={{ fontSize: 14, marginBottom: 2 }}>
                    Exam Mode Proctor Alerts ({profile.exam_proctor_alerts.length})
                  </h3>
                  <p className="muted-note" style={{ margin: 0 }}>
                    Multi-device session handover events recorded during single-device exams
                    (visible to Teachers and Admins only).
                  </p>
                </div>
              </div>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Contest</th>
                      <th>Switched At</th>
                      <th>IP Transition</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {profile.exam_proctor_alerts.map((alert, idx) => (
                      <tr
                        key={`${alert.contest_id}-${alert.switched_at}-${idx}`}
                        data-testid={`profile-proctor-alert-row-${idx}`}
                      >
                        <td>
                          <Link
                            href="/teach/assignments?tab=contests"
                            className="text-link"
                            style={{ fontWeight: 600 }}
                          >
                            {alert.contest_title}
                          </Link>
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {formatUtcTimestamp(alert.switched_at, profile.org_timezone)}
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {(alert.old_ip || "unknown")} -&gt; {(alert.new_ip || "unknown")}
                        </td>
                        <td>
                          {alert.acknowledged_at ? (
                            <span className="badge badge-success">Acknowledged</span>
                          ) : (
                            <span className="badge badge-danger">Unacknowledged</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </section>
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
    </div>
  );
}
