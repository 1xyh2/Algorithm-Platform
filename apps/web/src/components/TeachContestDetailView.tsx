"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { SubmissionDetailDrawer } from "@/components/SubmissionDetailDrawer";
import {
  ApiClientError,
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  fetchTeachProblems,
  isAbortError,
} from "@/lib/api-client";
import {
  acknowledgeParticipantProctorAlerts,
  extendTeachContest,
  fetchTeachContestDetail,
  fetchTeachContestProctor,
  fetchTeachContestRejudgeStatus,
  fetchTeachContestSubmissions,
  postTeachContestAnnouncement,
  publishTeachContest,
  replaceTeachContestProblems,
  replaceTeachContestTargetClasses,
  replaceTeachContestWhitelist,
  triggerTeachContestRejudge,
  unfreezeTeachContest,
  updateTeachContest,
} from "@/lib/contest-api";
import {
  CONTEST_STATUS_META,
  ENROLLMENT_MODE_META,
  SCORING_MODE_META,
  defaultContestLabel,
  defaultWrongPenaltyForMode,
  formatContestTimestamp,
  formatProctorAlertIpTransition,
  type ContestRejudgeStatusResponse,
  type ContestSubmissionItem,
  type TeachContestDetail,
  type TeachContestProctorResponse,
} from "@/lib/contest-domain";
import {
  fetchSubmissionDetail,
  formatSubmissionMemoryKb,
  verdictToneClass,
  type SubmissionDetail,
} from "@/lib/submission-api";
import type { ClassDetail, OrgUserDetail, ProblemListItem } from "@/lib/types";
import "./assignments.css";
import "./contests.css";
import "./workspace.css";

interface TeachContestDetailViewProps {
  contestId: number;
}

interface EditableContestProblem {
  problem_id: number;
  problem_code: string;
  title: string;
  visibility: "private" | "org_only" | "platform_public";
  label: string;
  max_score: number;
  wrong_penalty: number;
}

export function TeachContestDetailView({ contestId }: TeachContestDetailViewProps) {
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();
  const isSuperAdmin = user.role === "super_admin";
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const [contest, setContest] = useState<TeachContestDetail | null>(null);
  const [proctor, setProctor] = useState<TeachContestProctorResponse | null>(null);
  const [submissions, setSubmissions] = useState<ContestSubmissionItem[]>([]);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [editableProblems, setEditableProblems] = useState<EditableContestProblem[]>([]);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedWhitelistIds, setSelectedWhitelistIds] = useState<number[]>([]);
  const [problemSearch, setProblemSearch] = useState("");

  const [extendMinutes, setExtendMinutes] = useState("15");
  const [extendReason, setExtendReason] = useState("");
  const [announcementText, setAnnouncementText] = useState("");

  const [rejudgeScope, setRejudgeScope] = useState<"contest" | "problem" | "submissions">(
    "contest",
  );
  const [rejudgeProblemId, setRejudgeProblemId] = useState<string>("");
  const [selectedRejudgeSubIds, setSelectedRejudgeSubIds] = useState<number[]>([]);
  const [upgradePinnedBundle, setUpgradePinnedBundle] = useState(false);
  const [rejudgeStatus, setRejudgeStatus] = useState<ContestRejudgeStatusResponse | null>(null);

  const [selectedSub, setSelectedSub] = useState<SubmissionDetail | null>(null);
  const [loadingSub, setLoadingSub] = useState(false);
  const [subError, setSubError] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const syncFromDetail = useCallback((detail: TeachContestDetail) => {
    setContest(detail);
    setEditableProblems(
      detail.problems.map((p) => ({
        problem_id: p.problem_id,
        problem_code: p.problem_code,
        title: p.title,
        visibility: p.visibility,
        label: p.label,
        max_score: p.max_score,
        wrong_penalty: p.wrong_penalty,
      })),
    );
    setSelectedClassIds(detail.target_classes.map((tc) => tc.class_id));
    setSelectedWhitelistIds(detail.whitelist_users.map((u) => u.user_id));
  }, []);

  const loadAll = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const [
        detail,
        subResp,
        classList,
        studentList,
        teachProbResp,
        browseProbResp,
        rjStatus,
        proctorResp,
      ] = await Promise.all([
        fetchTeachContestDetail(contestId, targetOrgId, controller.signal),
        fetchTeachContestSubmissions(
          contestId,
          { page: 1, pageSize: 100 },
          targetOrgId,
          controller.signal,
        ),
        fetchTeachClasses(targetOrgId, controller.signal),
        fetchTeachOrgStudents(targetOrgId, controller.signal),
        fetchTeachProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        fetchProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        fetchTeachContestRejudgeStatus(contestId, targetOrgId, controller.signal).catch(
          () => null,
        ),
        fetchTeachContestProctor(contestId, targetOrgId, controller.signal).catch(() => null),
      ]);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      const merged = new Map<number, ProblemListItem>();
      for (const item of teachProbResp.items) {
        if (item.status !== "archived") {
          merged.set(item.id, item);
        }
      }
      for (const item of browseProbResp.items) {
        if (item.status !== "archived" && !merged.has(item.id)) {
          merged.set(item.id, item);
        }
      }
      syncFromDetail(detail);
      setSubmissions(subResp.items);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(Array.from(merged.values()));
      setRejudgeStatus(rjStatus);
      setProctor(proctorResp);
      if (!rejudgeProblemId && detail.problems.length > 0) {
        setRejudgeProblemId(String(detail.problems[0].problem_id));
      }
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load contest");
      setLoading(false);
    }
  }, [contestId, syncFromDetail, targetOrgId]);

  useEffect(() => {
    if ((isSuperAdmin && loadingOrgs) || switchingOrg) {
      return;
    }
    void loadAll();
    return () => controllerRef.current?.abort();
  }, [isSuperAdmin, loadingOrgs, switchingOrg, loadAll]);

  useEffect(() => {
    if (!rejudgeStatus?.in_progress) {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchTeachContestRejudgeStatus(contestId, targetOrgId)
        .then((nextStatus) => {
          setRejudgeStatus(nextStatus);
          if (!nextStatus.in_progress) {
            void loadAll();
          }
        })
        .catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [contestId, loadAll, rejudgeStatus?.in_progress, targetOrgId]);

  useEffect(() => {
    if (!contest || (contest.effective_status !== "running" && !contest.is_exam_mode)) {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchTeachContestProctor(contestId, targetOrgId)
        .then((nextProctor) => setProctor(nextProctor))
        .catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [contest, contestId, targetOrgId]);

  const handleToggleExamSetting = async (
    field: "lock_workspace_tree" | "single_device_lock" | "disclose_exam_rank_to_students",
  ) => {
    if (!contest) {
      return;
    }
    setBusyAction(field);
    setError(null);
    setFeedback(null);
    try {
      const nextVal = !contest[field];
      const updated = await updateTeachContest(contestId, { [field]: nextVal }, targetOrgId);
      syncFromDetail(updated);
      const refreshedProctor = await fetchTeachContestProctor(contestId, targetOrgId).catch(
        () => null,
      );
      if (refreshedProctor) {
        setProctor(refreshedProctor);
      }
      const labels: Record<typeof field, string> = {
        lock_workspace_tree: nextVal
          ? "External Coding Workspace lock enabled."
          : "External Coding Workspace lock disabled.",
        single_device_lock: nextVal
          ? "Single-device session handover enabled."
          : "Single-device session handover disabled.",
        disclose_exam_rank_to_students: nextVal
          ? "Post-exam standings disclosure enabled for students."
          : "Post-exam standings disclosure disabled for students.",
      };
      setFeedback(labels[field]);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update exam setting");
    } finally {
      setBusyAction(null);
    }
  };

  const handleAcknowledgeAlerts = async (userId: number) => {
    setBusyAction(`ack-${userId}`);
    setError(null);
    setFeedback(null);
    try {
      const res = await acknowledgeParticipantProctorAlerts(contestId, userId, targetOrgId);
      const nextProctor = await fetchTeachContestProctor(contestId, targetOrgId).catch(() => null);
      if (nextProctor) {
        setProctor(nextProctor);
      }
      setFeedback(`Acknowledged ${res.acknowledged_count} proctor alert(s).`);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to acknowledge alerts");
    } finally {
      setBusyAction(null);
    }
  };

  const handlePublish = async () => {
    setBusyAction("publish");
    setError(null);
    setFeedback(null);
    try {
      const updated = await publishTeachContest(contestId, targetOrgId);
      syncFromDetail(updated);
      setFeedback("Contest published and scheduled.");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to publish contest");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveProblems = async () => {
    setBusyAction("problems");
    setError(null);
    setFeedback(null);
    try {
      const updated = await replaceTeachContestProblems(
        contestId,
        editableProblems.map((p, idx) => ({
          problem_id: p.problem_id,
          label: p.label,
          sort_order: idx,
          max_score: p.max_score,
          wrong_penalty: p.wrong_penalty,
        })),
        targetOrgId,
      );
      syncFromDetail(updated);
      setFeedback("Contest problem set saved.");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save contest problems");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveTargets = async () => {
    if (!contest) {
      return;
    }
    setBusyAction("targets");
    setError(null);
    setFeedback(null);
    try {
      const updated =
        contest.enrollment_mode === "classes"
          ? await replaceTeachContestTargetClasses(contestId, selectedClassIds, targetOrgId)
          : await replaceTeachContestWhitelist(contestId, selectedWhitelistIds, targetOrgId);
      syncFromDetail(updated);
      setFeedback("Contest enrollment saved.");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save enrollment");
    } finally {
      setBusyAction(null);
    }
  };

  const handleExtend = async (event: FormEvent) => {
    event.preventDefault();
    const mins = Number.parseInt(extendMinutes, 10);
    if (!Number.isInteger(mins) || mins <= 0) {
      setError("Extension minutes must be a positive integer.");
      return;
    }
    setBusyAction("extend");
    setError(null);
    setFeedback(null);
    try {
      const updated = await extendTeachContest(
        contestId,
        { add_minutes: mins, reason: extendReason.trim() || null },
        targetOrgId,
      );
      syncFromDetail(updated);
      setExtendReason("");
      setFeedback(`Contest extended by ${mins} minutes and logged to audit_logs.`);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to extend contest");
    } finally {
      setBusyAction(null);
    }
  };

  const handlePostAnnouncement = async (event: FormEvent) => {
    event.preventDefault();
    if (!announcementText.trim()) {
      return;
    }
    setBusyAction("announce");
    setError(null);
    setFeedback(null);
    try {
      const updated = await postTeachContestAnnouncement(
        contestId,
        announcementText.trim(),
        targetOrgId,
      );
      syncFromDetail(updated);
      setAnnouncementText("");
      setFeedback("Announcement posted to contest participants.");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to post announcement");
    } finally {
      setBusyAction(null);
    }
  };

  const handleUnfreeze = async () => {
    setBusyAction("unfreeze");
    setError(null);
    setFeedback(null);
    try {
      const updated = await unfreezeTeachContest(contestId, targetOrgId);
      syncFromDetail(updated);
      setFeedback("Standings unfrozen and cache refreshed.");
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to unfreeze standings");
    } finally {
      setBusyAction(null);
    }
  };

  const handleToggleUpsolving = async () => {
    if (!contest) {
      return;
    }
    setBusyAction("upsolving");
    setError(null);
    setFeedback(null);
    try {
      const nextVal = !contest.upsolving_enabled;
      const updated = await updateTeachContest(
        contestId,
        { upsolving_enabled: nextVal },
        targetOrgId,
      );
      syncFromDetail(updated);
      setFeedback(
        nextVal
          ? "Upsolving enabled. Participants can submit post-contest practice solutions without affecting finalized ranks."
          : "Upsolving disabled.",
      );
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to toggle upsolving");
    } finally {
      setBusyAction(null);
    }
  };

  const handleTriggerRejudge = async (event: FormEvent) => {
    event.preventDefault();
    if (!contest) {
      return;
    }
    const payload: {
      problem_id?: number;
      submission_ids?: number[];
      upgrade_pinned_bundle: boolean;
    } = {
      upgrade_pinned_bundle: upgradePinnedBundle,
    };
    if (rejudgeScope === "problem") {
      const pid = Number.parseInt(rejudgeProblemId, 10);
      if (!Number.isInteger(pid) || pid <= 0) {
        setError("Select a contest problem to rejudge.");
        return;
      }
      payload.problem_id = pid;
    } else if (rejudgeScope === "submissions") {
      if (selectedRejudgeSubIds.length === 0) {
        setError("Select at least one submission from the table below to rejudge.");
        return;
      }
      payload.submission_ids = selectedRejudgeSubIds;
    }

    setBusyAction("rejudge");
    setError(null);
    setFeedback(null);
    try {
      const res = await triggerTeachContestRejudge(contestId, payload, targetOrgId);
      setFeedback(
        `Queued ${res.queued_count} submission(s) for low-lane paced rejudge` +
          (res.upgraded_problem_ids.length > 0
            ? ` (upgraded pinned bundle for ${res.upgraded_problem_ids.length} problem(s)).`
            : "."),
      );
      setSelectedRejudgeSubIds([]);
      const nextStatus = await fetchTeachContestRejudgeStatus(contestId, targetOrgId).catch(
        () => null,
      );
      setRejudgeStatus(nextStatus);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to trigger contest rejudge");
    } finally {
      setBusyAction(null);
    }
  };

  const handleOpenSub = async (submissionId: number) => {
    setLoadingSub(true);
    setSubError(null);
    setSelectedSub(null);
    try {
      const snap = await fetchSubmissionDetail(submissionId, targetOrgId);
      setSelectedSub(snap);
    } catch (err: unknown) {
      setSubError(err instanceof ApiClientError ? err.message : "Failed to load submission");
    } finally {
      setLoadingSub(false);
    }
  };

  if (loading) {
    return (
      <div className="app-main" data-testid="teach-contest-detail-view">
        <div className="card">
          <p className="muted-note">Loading contest console...</p>
        </div>
      </div>
    );
  }

  if (!contest) {
    return (
      <div className="app-main" data-testid="teach-contest-detail-view">
        <div className="card error-card">
          <h1 className="page-title">Contest Not Found</h1>
          <p className="muted-note">{error ?? "Unable to load contest."}</p>
          <Link href="/teach/assignments?tab=contests" className="btn btn-primary btn-sm">
            Back to Contests
          </Link>
        </div>
      </div>
    );
  }

  const statusMeta = CONTEST_STATUS_META[contest.effective_status];
  const modeMeta = SCORING_MODE_META[contest.scoring_mode];
  const enrollMeta = ENROLLMENT_MODE_META[contest.enrollment_mode];
  const problemsEditable =
    contest.effective_status === "draft" || contest.effective_status === "scheduled";

  const filteredAddProblems = availableProblems.filter((p) => {
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      p.problem_code.toLowerCase().includes(q) ||
      p.title.toLowerCase().includes(q) ||
      p.visibility.toLowerCase().includes(q)
    );
  });

  return (
    <div className="app-main section-stack" data-testid="teach-contest-detail-view">
      <div className="page-header">
        <div>
          <Link href="/teach/assignments?tab=contests" className="text-link">
            ← Back to Contests
          </Link>
          <h1 className="page-title" style={{ marginTop: 6 }}>
            {contest.title}
          </h1>
          <div className="contest-badge-row" style={{ marginTop: 6 }}>
            <span
              className={`contest-status-badge ${statusMeta.badgeClass}`}
              data-testid="contest-status-badge"
            >
              {statusMeta.label}
            </span>
            <span className="contest-mode-pill">{modeMeta.label}</span>
            <span className="contest-mode-pill">{enrollMeta.label}</span>
            {contest.is_exam_mode ? <span className="contest-exam-pill">Exam Mode</span> : null}
            {contest.is_exam_mode && contest.lock_workspace_tree ? (
              <span className="contest-mode-pill" data-testid="contest-workspace-lock-pill">
                Workspace Locked
              </span>
            ) : null}
            {contest.is_exam_mode && contest.single_device_lock ? (
              <span className="contest-mode-pill" data-testid="contest-single-device-pill">
                Single-Device Lock
              </span>
            ) : null}
            {contest.is_exam_mode && contest.disclose_exam_rank_to_students ? (
              <span className="contest-mode-pill" data-testid="contest-rank-disclosed-pill">
                Post-Exam Rank Disclosed
              </span>
            ) : null}
            {contest.access_code ? (
              <span className="contest-mode-pill mono">Code: {contest.access_code}</span>
            ) : null}
          </div>
          <p className="muted-note mono" style={{ marginTop: 8 }}>
            {formatContestTimestamp(contest.start_at, tz)} →{" "}
            {formatContestTimestamp(contest.end_at, tz)} · Freeze{" "}
            {contest.freeze_minutes_before_end}m
          </p>
        </div>

        <div className="row-actions">
          {contest.status !== "draft" ? (
            <Link
              href={`/contests/${contest.id}/standings`}
              className="btn btn-sm"
              data-testid="teach-open-standings-btn"
            >
              Standings
            </Link>
          ) : null}
          {contest.freeze_minutes_before_end > 0 &&
          !contest.unfrozen_at &&
          contest.status !== "draft" ? (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busyAction === "unfreeze"}
              onClick={() => void handleUnfreeze()}
              data-testid="teach-unfreeze-btn"
            >
              {busyAction === "unfreeze" ? "Unfreezing..." : "Unfreeze Standings"}
            </button>
          ) : null}
          {contest.is_exam_mode &&
          contest.effective_status !== "ended" &&
          contest.effective_status !== "finalized" ? (
            <>
              <button
                type="button"
                className={`btn btn-sm ${contest.lock_workspace_tree ? "btn-primary" : ""}`}
                disabled={busyAction === "lock_workspace_tree"}
                onClick={() => void handleToggleExamSetting("lock_workspace_tree")}
                data-testid="contest-lock-workspace-toggle-btn"
              >
                Workspace Lock: {contest.lock_workspace_tree ? "ON" : "OFF"}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${contest.single_device_lock ? "btn-primary" : ""}`}
                disabled={busyAction === "single_device_lock"}
                onClick={() => void handleToggleExamSetting("single_device_lock")}
                data-testid="contest-single-device-toggle-btn"
              >
                Single-Device: {contest.single_device_lock ? "ON" : "OFF"}
              </button>
            </>
          ) : null}
          {contest.is_exam_mode ? (
            <button
              type="button"
              className={`btn btn-sm ${contest.disclose_exam_rank_to_students ? "btn-primary" : ""}`}
              disabled={busyAction === "disclose_exam_rank_to_students"}
              onClick={() => void handleToggleExamSetting("disclose_exam_rank_to_students")}
              data-testid="contest-disclose-rank-toggle-btn"
            >
              Disclose Rank: {contest.disclose_exam_rank_to_students ? "ON" : "OFF"}
            </button>
          ) : null}
          {contest.status !== "draft" ? (
            <button
              type="button"
              className={`btn btn-sm ${contest.upsolving_enabled ? "btn-primary" : ""}`}
              disabled={busyAction === "upsolving"}
              onClick={() => void handleToggleUpsolving()}
              data-testid="contest-upsolving-toggle-btn"
            >
              {busyAction === "upsolving"
                ? "Updating..."
                : contest.upsolving_enabled
                  ? "Upsolving: ON"
                  : "Upsolving: OFF"}
            </button>
          ) : null}
          <button type="button" className="btn btn-sm" onClick={() => void loadAll()}>
            Refresh
          </button>
          {contest.status === "draft" ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={busyAction === "publish"}
              onClick={() => void handlePublish()}
              data-testid="contest-publish-btn"
            >
              {busyAction === "publish" ? "Publishing..." : "Publish Contest"}
            </button>
          ) : null}
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="contest-detail-error">
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div className="alert alert-success" role="status" data-testid="contest-detail-feedback">
          {feedback}
        </div>
      ) : null}

      {contest.warnings.length > 0 ? (
        <div className="contest-warning-box" data-testid="contest-detail-warnings">
          <strong>Configuration Warnings (non-blocking):</strong>
          <ul>
            {contest.warnings.map((w) => (
              <li key={`${w.problem_id}-${w.label}`}>{w.message}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <section className="card section-stack">
        <div className="asgn-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Contest Problems &amp; Test Bundle Pinning
          </h2>
          {problemsEditable ? (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={busyAction === "problems"}
              onClick={() => void handleSaveProblems()}
              data-testid="save-contest-problems-btn"
            >
              {busyAction === "problems" ? "Saving..." : "Save Problems"}
            </button>
          ) : null}
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Label</th>
                <th>Problem</th>
                <th>Visibility</th>
                <th>Max Score</th>
                <th>Penalty</th>
                <th>Pinned Bundle</th>
                {problemsEditable ? <th></th> : null}
              </tr>
            </thead>
            <tbody>
              {contest.problems.map((p) => (
                <tr key={p.problem_id} data-testid={`teach-contest-problem-${p.label}`}>
                  <td className="mono" style={{ fontWeight: 700 }}>
                    {p.label}
                  </td>
                  <td>
                    <strong className="mono">{p.problem_code}</strong> · {p.title}
                  </td>
                  <td className="mono">{p.visibility}</td>
                  <td className="mono">{p.max_score}</td>
                  <td className="mono">{p.wrong_penalty}</td>
                  <td className="mono">
                    {p.pinned_bundle_id ? (
                      <div className="row-actions" style={{ gap: 6 }}>
                        <span className="contest-pin-chip" data-testid={`pinned-bundle-${p.label}`}>
                          {p.pinned_bundle_id} v{p.pinned_bundle_version} ({p.pinned_time_limit_ms}ms)
                        </span>
                        {p.update_available ? (
                          <span
                            className="contest-update-badge"
                            data-testid={`bundle-update-available-${p.label}`}
                          >
                            Update Available (v{p.latest_bundle_version})
                          </span>
                        ) : null}
                      </div>
                    ) : (
                      <span className="muted-note">
                        Unpinned (active: {p.active_bundle_id ?? "none"}
                        {p.active_bundle_version ? ` v${p.active_bundle_version}` : ""})
                      </span>
                    )}
                  </td>
                  {problemsEditable ? (
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() =>
                          setEditableProblems((prev) =>
                            prev
                              .filter((item) => item.problem_id !== p.problem_id)
                              .map((item, idx) => ({
                                ...item,
                                label: defaultContestLabel(idx),
                              })),
                          )
                        }
                      >
                        Remove
                      </button>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {problemsEditable ? (
          <div>
            <input
              type="search"
              className="input"
              placeholder="Add problem by code or title..."
              value={problemSearch}
              onChange={(event) => setProblemSearch(event.target.value)}
              style={{ marginBottom: 8 }}
            />
            <div className="asgn-problem-picker">
              {filteredAddProblems.slice(0, 20).map((prob) => {
                const exists = editableProblems.some((p) => p.problem_id === prob.id);
                return (
                  <div key={prob.id} className="asgn-picker-row">
                    <span>
                      <strong className="mono">{prob.problem_code}</strong> · {prob.title}{" "}
                      <span className="contest-mode-pill">{prob.visibility}</span>
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={exists}
                      onClick={() =>
                        setEditableProblems((prev) => [
                          ...prev,
                          {
                            problem_id: prob.id,
                            problem_code: prob.problem_code,
                            title: prob.title,
                            visibility: prob.visibility,
                            label: defaultContestLabel(prev.length),
                            max_score: contest.scoring_mode === "cf" ? 500 : 100,
                            wrong_penalty: defaultWrongPenaltyForMode(contest.scoring_mode),
                          },
                        ])
                      }
                    >
                      {exists ? "Added" : "+ Add"}
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        ) : null}
      </section>

      {contest.enrollment_mode !== "org_open" ? (
        <section className="card section-stack">
          <div className="asgn-header-row">
            <h2 className="section-heading" style={{ margin: 0 }}>
              {contest.enrollment_mode === "classes" ? "Target Classes" : "Student Whitelist"}
            </h2>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={busyAction === "targets"}
              onClick={() => void handleSaveTargets()}
              data-testid="save-contest-targets-btn"
            >
              {busyAction === "targets" ? "Saving..." : "Save Enrollment"}
            </button>
          </div>
          {contest.enrollment_mode === "classes" ? (
            <div className="asgn-checkbox-list">
              {classes.map((cls) => (
                <label key={cls.id} className="asgn-checkbox-item">
                  <input
                    type="checkbox"
                    checked={selectedClassIds.includes(cls.id)}
                    onChange={() =>
                      setSelectedClassIds((prev) =>
                        prev.includes(cls.id)
                          ? prev.filter((id) => id !== cls.id)
                          : [...prev, cls.id],
                      )
                    }
                  />
                  <span>{cls.name}</span>
                </label>
              ))}
            </div>
          ) : (
            <div className="asgn-checkbox-list">
              {students.map((stu) => (
                <label key={stu.id} className="asgn-checkbox-item">
                  <input
                    type="checkbox"
                    checked={selectedWhitelistIds.includes(stu.id)}
                    onChange={() =>
                      setSelectedWhitelistIds((prev) =>
                        prev.includes(stu.id)
                          ? prev.filter((id) => id !== stu.id)
                          : [...prev, stu.id],
                      )
                    }
                  />
                  <span>
                    {stu.display_name} ({stu.username})
                  </span>
                </label>
              ))}
            </div>
          )}
        </section>
      ) : null}

      <div className="contest-grid-2">
        <section className="card section-stack" data-testid="contest-extend-panel">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Live Control: Extend Time
          </h2>
          <form onSubmit={(event) => void handleExtend(event)} className="section-stack">
            <div className="field">
              <label htmlFor="extend-minutes">Add Minutes</label>
              <input
                id="extend-minutes"
                type="number"
                className="input"
                min={1}
                max={1440}
                value={extendMinutes}
                onChange={(event) => setExtendMinutes(event.target.value)}
                data-testid="contest-extend-minutes-input"
              />
            </div>
            <div className="field">
              <label htmlFor="extend-reason">Reason (recorded in audit_logs)</label>
              <input
                id="extend-reason"
                type="text"
                className="input"
                placeholder="e.g. Judge queue delay"
                value={extendReason}
                onChange={(event) => setExtendReason(event.target.value)}
                data-testid="contest-extend-reason-input"
              />
            </div>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={contest.status === "draft" || busyAction === "extend"}
              data-testid="contest-extend-submit-btn"
            >
              {busyAction === "extend" ? "Extending..." : "Extend End Time"}
            </button>
          </form>
        </section>

        <section className="card section-stack" data-testid="contest-announcement-panel">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Live Control: Announcements ({contest.announcements.length})
          </h2>
          <form onSubmit={(event) => void handlePostAnnouncement(event)} className="section-stack">
            <textarea
              className="input"
              rows={3}
              placeholder="Clarification or broadcast message for all participants..."
              value={announcementText}
              onChange={(event) => setAnnouncementText(event.target.value)}
              data-testid="contest-announcement-input"
            />
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={!announcementText.trim() || busyAction === "announce"}
              data-testid="contest-announcement-submit-btn"
            >
              {busyAction === "announce" ? "Posting..." : "Post Announcement"}
            </button>
          </form>
          {contest.announcements.map((ann) => (
            <div key={ann.id} className="contest-announcement-card">
              <div style={{ fontSize: 12, fontWeight: 600 }}>
                {ann.author_name} · {formatContestTimestamp(ann.created_at, tz)}
              </div>
              <div style={{ marginTop: 4 }}>{ann.content}</div>
            </div>
          ))}
        </section>
      </div>

      {contest.effective_status !== "draft" && contest.effective_status !== "scheduled" ? (
        <section className="card section-stack" data-testid="contest-rejudge-panel">
          <div className="asgn-header-row">
            <h2 className="section-heading" style={{ margin: 0 }}>
              Scoped Contest Rejudge (Low-Lane Paced)
            </h2>
            {rejudgeStatus ? (
              <span
                className={`contest-mode-pill mono ${rejudgeStatus.in_progress ? "contest-rejudge-active" : ""}`}
                data-testid="contest-rejudge-status"
              >
                {rejudgeStatus.in_progress
                  ? `Rejudging: ${rejudgeStatus.pending_count} pending (${rejudgeStatus.running_count} running, ${rejudgeStatus.queued_count} queued)`
                  : `Idle · ${rejudgeStatus.total_submissions} contest submission(s)`}
              </span>
            ) : null}
          </div>
          <form onSubmit={(event) => void handleTriggerRejudge(event)} className="section-stack">
            <div className="row-actions" style={{ flexWrap: "wrap", gap: 12 }}>
              <label className="asgn-checkbox-item">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "contest"}
                  onChange={() => setRejudgeScope("contest")}
                  data-testid="rejudge-scope-contest"
                />
                <span>Full Contest</span>
              </label>
              <label className="asgn-checkbox-item">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "problem"}
                  onChange={() => setRejudgeScope("problem")}
                  data-testid="rejudge-scope-problem"
                />
                <span>Single Problem</span>
              </label>
              <label className="asgn-checkbox-item">
                <input
                  type="radio"
                  name="rejudge-scope"
                  checked={rejudgeScope === "submissions"}
                  onChange={() => setRejudgeScope("submissions")}
                  data-testid="rejudge-scope-submissions"
                />
                <span>Selected Submissions ({selectedRejudgeSubIds.length})</span>
              </label>
            </div>

            {rejudgeScope === "problem" ? (
              <div className="field" style={{ maxWidth: 360 }}>
                <label htmlFor="rejudge-problem-select">Target Problem</label>
                <select
                  id="rejudge-problem-select"
                  className="input"
                  value={rejudgeProblemId}
                  onChange={(event) => setRejudgeProblemId(event.target.value)}
                  data-testid="rejudge-problem-select"
                >
                  {contest.problems.map((p) => (
                    <option key={p.problem_id} value={String(p.problem_id)}>
                      {p.label} — {p.problem_code} ({p.title})
                    </option>
                  ))}
                </select>
              </div>
            ) : null}

            <label className="asgn-checkbox-item">
              <input
                type="checkbox"
                checked={upgradePinnedBundle}
                onChange={(event) => setUpgradePinnedBundle(event.target.checked)}
                data-testid="rejudge-upgrade-bundle-checkbox"
              />
              <span>
                Upgrade pinned Test Bundle &amp; limits to latest published version before rejudging
                (audited to audit_logs)
              </span>
            </label>

            <div className="row-actions">
              <button
                type="submit"
                className="btn btn-primary btn-sm"
                disabled={busyAction === "rejudge"}
                data-testid="contest-rejudge-submit-btn"
              >
                {busyAction === "rejudge" ? "Queueing Rejudge..." : "Trigger Rejudge"}
              </button>
            </div>
          </form>
        </section>
      ) : null}

      {proctor && (contest.status !== "draft" || contest.is_exam_mode) ? (
        <section className="card section-stack" data-testid="teach-contest-proctor-panel">
          <div className="asgn-header-row">
            <div>
              <h2 className="section-heading" style={{ margin: 0 }}>
                Live Proctor Monitor ({proctor.active_participants}/{proctor.total_participants}{" "}
                active)
              </h2>
              <span className="muted-note">
                Live OI/exam participant verdicts, active device session bindings, and single-device
                handover alerts.
              </span>
            </div>
            <div className="row-actions">
              <span
                className={`contest-proctor-alert-pill${proctor.unacknowledged_alerts === 0 ? " acked" : ""}`}
                data-testid="proctor-unacknowledged-count"
              >
                {proctor.unacknowledged_alerts} Unacknowledged Alert
                {proctor.unacknowledged_alerts === 1 ? "" : "s"}
              </span>
            </div>
          </div>

          {proctor.participants.length === 0 ? (
            <p className="muted-note">No participants enrolled yet.</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Student</th>
                    <th>Status</th>
                    <th>Active Device</th>
                    <th>Live Score &amp; Verdicts</th>
                    <th>Handover Alerts</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {proctor.participants.map((p) => {
                    const problemEntries = Object.entries(p.problem_states ?? {});
                    return (
                      <tr key={p.user_id} data-testid={`proctor-participant-row-${p.user_id}`}>
                        <td>
                          <strong>{p.display_name}</strong>{" "}
                          <span className="muted-note mono">({p.username})</span>
                        </td>
                        <td className="mono">
                          {p.participation_status} · {p.submission_count} sub
                        </td>
                        <td className="mono" data-testid={`proctor-device-${p.user_id}`}>
                          {p.active_exam_ip || p.active_exam_session_prefix ? (
                            <div>
                              <div>{p.active_exam_ip ?? "unknown IP"}</div>
                              {p.active_exam_session_prefix ? (
                                <span className="muted-note">
                                  sid {p.active_exam_session_prefix}…
                                </span>
                              ) : null}
                            </div>
                          ) : (
                            <span className="muted-note">—</span>
                          )}
                        </td>
                        <td>
                          <div className="mono" style={{ fontWeight: 600, marginBottom: 4 }}>
                            {p.score} pts · {p.solved_count} solved
                          </div>
                          {problemEntries.length > 0 ? (
                            <div className="contest-proctor-verdict-row">
                              {problemEntries.map(([lbl, st]) => {
                                const solved = Boolean(st?.solved);
                                const lastVerdict =
                                  typeof st?.last_verdict === "string" ? st.last_verdict : null;
                                const pScore = typeof st?.score === "number" ? st.score : 0;
                                const attempts = typeof st?.attempts === "number" ? st.attempts : 0;
                                return (
                                  <span
                                    key={lbl}
                                    className={`contest-proctor-verdict-chip${solved ? " solved" : attempts > 0 ? " attempted" : ""}`}
                                    data-testid={`proctor-verdict-${p.user_id}-${lbl}`}
                                  >
                                    {lbl}: {lastVerdict ?? (solved ? "AC" : "—")} ({pScore})
                                  </span>
                                );
                              })}
                            </div>
                          ) : (
                            <span className="muted-note">No submissions</span>
                          )}
                        </td>
                        <td>
                          {p.proctor_alerts.length === 0 ? (
                            <span className="muted-note">None</span>
                          ) : (
                            <div>
                              <span
                                className={`contest-proctor-alert-pill${p.unacknowledged_alert_count === 0 ? " acked" : ""}`}
                                data-testid={`proctor-alert-badge-${p.user_id}`}
                              >
                                {p.unacknowledged_alert_count > 0
                                  ? `${p.unacknowledged_alert_count} Handover Alert${p.unacknowledged_alert_count === 1 ? "" : "s"}`
                                  : `${p.proctor_alerts.length} Handover (Acknowledged)`}
                              </span>
                              <div className="contest-proctor-alert-list">
                                {p.proctor_alerts.map((alert, idx) => (
                                  <div
                                    key={`${alert.switched_at}-${idx}`}
                                    className={`contest-proctor-alert-item${alert.acknowledged_at ? " acked" : ""}`}
                                    data-testid={`proctor-alert-item-${p.user_id}-${idx}`}
                                  >
                                    <div className="mono">
                                      {formatProctorAlertIpTransition(alert)}
                                    </div>
                                    <div className="mono">
                                      {formatContestTimestamp(alert.switched_at, tz)}
                                      {alert.acknowledged_at ? " · Acked" : " · Unacked"}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </td>
                        <td>
                          {p.unacknowledged_alert_count > 0 ? (
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={busyAction === `ack-${p.user_id}`}
                              onClick={() => void handleAcknowledgeAlerts(p.user_id)}
                              data-testid={`proctor-ack-btn-${p.user_id}`}
                            >
                              {busyAction === `ack-${p.user_id}`
                                ? "Acknowledging..."
                                : "Acknowledge Alerts"}
                            </button>
                          ) : (
                            <span className="muted-note">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}

      <section className="card section-stack" data-testid="teach-contest-submissions-panel">
        <div className="asgn-header-row">
          <h2 className="section-heading" style={{ margin: 0 }}>
            Live Proctoring Submissions ({submissions.length})
          </h2>
          <span className="muted-note">
            Proctors see live verdicts and scores even during OI blind contests.
          </span>
        </div>
        {submissions.length === 0 ? (
          <p className="muted-note">No contest submissions yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th style={{ width: 32 }}>Sel</th>
                  <th>ID</th>
                  <th>Student</th>
                  <th>Problem</th>
                  <th>Verdict</th>
                  <th>Score</th>
                  <th>Language</th>
                  <th>Time / Memory</th>
                  <th>Submitted</th>
                </tr>
              </thead>
              <tbody>
                {submissions.map((sub) => (
                  <tr
                    key={sub.id}
                    style={{ cursor: "pointer" }}
                    onClick={() => void handleOpenSub(sub.id)}
                    data-testid={`teach-contest-sub-row-${sub.id}`}
                  >
                    <td onClick={(event) => event.stopPropagation()}>
                      <input
                        type="checkbox"
                        aria-label={`Select submission ${sub.id}`}
                        checked={selectedRejudgeSubIds.includes(sub.id)}
                        onChange={() =>
                          setSelectedRejudgeSubIds((prev) =>
                            prev.includes(sub.id)
                              ? prev.filter((id) => id !== sub.id)
                              : [...prev, sub.id],
                          )
                        }
                        data-testid={`rejudge-select-sub-${sub.id}`}
                      />
                    </td>
                    <td className="mono">#{sub.id}</td>
                    <td>{sub.display_name || sub.username || `#${sub.user_id}`}</td>
                    <td className="mono">{sub.label ?? sub.problem_code ?? "-"}</td>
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
                        : `${sub.passed_cases ?? 0}/${sub.total_cases}`}
                    </td>
                    <td className="mono">{sub.language}</td>
                    <td className="mono">
                      {sub.time_ms !== null ? `${sub.time_ms} ms` : "-"} /{" "}
                      {formatSubmissionMemoryKb(sub.memory_kb)}
                    </td>
                    <td className="muted-note mono">
                      {formatContestTimestamp(sub.created_at, tz)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <SubmissionDetailDrawer
        submission={selectedSub}
        loading={loadingSub}
        error={subError}
        onClose={() => {
          setSelectedSub(null);
          setLoadingSub(false);
          setSubError(null);
        }}
      />
    </div>
  );
}
