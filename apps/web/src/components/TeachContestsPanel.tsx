"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { useActingOrg } from "@/components/AppShell";
import { ActingOrgRequiredCard } from "@/components/RolePortalViews";
import {
  ApiClientError,
  fetchProblems,
  fetchTeachClasses,
  fetchTeachOrgStudents,
  fetchTeachProblems,
  isAbortError,
} from "@/lib/api-client";
import { fromDateTimeLocalValue, toDateTimeLocalValue } from "@/lib/assignment-domain";
import {
  createTeachContest,
  fetchTeachContests,
  publishTeachContest,
} from "@/lib/contest-api";
import {
  CONTEST_STATUS_META,
  ENROLLMENT_MODE_META,
  SCORING_MODE_META,
  applyExamModePreset,
  buildNonPrivateContestWarnings,
  defaultContestLabel,
  defaultWrongPenaltyForMode,
  formatContestTimestamp,
  validateContestWindowClient,
  type ContestEnrollmentMode,
  type ContestScoringMode,
  type ContestStatus,
  type TeachContestSummary,
} from "@/lib/contest-domain";
import type { ClassDetail, OrgUserDetail, ProblemListItem } from "@/lib/types";
import "./assignments.css";
import "./contests.css";

interface DraftContestProblem {
  problem: ProblemListItem;
  label: string;
  maxScore: number;
  wrongPenalty: number;
}

function defaultStartEndLocal(): { start: string; end: string } {
  const now = new Date();
  const start = new Date(now.getTime() + 10 * 60 * 1000);
  const end = new Date(start.getTime() + 120 * 60 * 1000);
  return {
    start: toDateTimeLocalValue(start.toISOString()),
    end: toDateTimeLocalValue(end.toISOString()),
  };
}

export function TeachContestsPanel({
  initialOpenCreate = false,
}: {
  initialOpenCreate?: boolean;
}) {
  const router = useRouter();
  const { user, actingOrg, actingOrgId, loadingOrgs, switchingOrg } = useActingOrg();

  const [contests, setContests] = useState<TeachContestSummary[]>([]);
  const [classes, setClasses] = useState<ClassDetail[]>([]);
  const [students, setStudents] = useState<OrgUserDetail[]>([]);
  const [availableProblems, setAvailableProblems] = useState<ProblemListItem[]>([]);

  const [statusFilter, setStatusFilter] = useState<ContestStatus | "">("");
  const [modeFilter, setModeFilter] = useState<ContestScoringMode | "">("");

  const [showCreateForm, setShowCreateForm] = useState(initialOpenCreate);
  const initialTimes = useMemo(() => defaultStartEndLocal(), []);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [scoringMode, setScoringMode] = useState<ContestScoringMode>("icpc");
  const [enrollmentMode, setEnrollmentMode] = useState<ContestEnrollmentMode>("classes");
  const [accessCode, setAccessCode] = useState("");
  const [startAtLocal, setStartAtLocal] = useState(initialTimes.start);
  const [endAtLocal, setEndAtLocal] = useState(initialTimes.end);
  const [freezeMinutes, setFreezeMinutes] = useState("0");
  const [isExamMode, setIsExamMode] = useState(false);
  const [hideStandings, setHideStandings] = useState(false);
  const [lockWorkspaceTree, setLockWorkspaceTree] = useState(false);
  const [singleDeviceLock, setSingleDeviceLock] = useState(false);
  const [discloseExamRank, setDiscloseExamRank] = useState(false);
  const [selectedClassIds, setSelectedClassIds] = useState<number[]>([]);
  const [selectedStudentIds, setSelectedStudentIds] = useState<number[]>([]);
  const [selectedProblems, setSelectedProblems] = useState<DraftContestProblem[]>([]);
  const [problemSearch, setProblemSearch] = useState("");

  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const reqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  const isSuperAdmin = user.role === "super_admin";
  const waitingForInitialOrg = isSuperAdmin && loadingOrgs;
  const needsActingOrg = isSuperAdmin && !loadingOrgs && actingOrgId === null;
  const targetOrgId = isSuperAdmin ? actingOrgId : undefined;
  const tz = actingOrg?.timezone ?? "Asia/Shanghai";

  const loadWorkspace = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const reqId = ++reqRef.current;

    setLoading(true);
    setError(null);
    try {
      const [contestResp, classList, studentList, teachProbResp, browseProbResp] =
        await Promise.all([
          fetchTeachContests(
            { status: statusFilter, scoringMode: modeFilter },
            targetOrgId,
            controller.signal,
          ),
          fetchTeachClasses(targetOrgId, controller.signal),
          fetchTeachOrgStudents(targetOrgId, controller.signal),
          fetchTeachProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
          fetchProblems({ page: 1, page_size: 100 }, targetOrgId, controller.signal),
        ]);
      if (controller.signal.aborted || reqId !== reqRef.current) {
        return;
      }
      const mergedMap = new Map<number, ProblemListItem>();
      for (const item of teachProbResp.items) {
        if (item.status !== "archived") {
          mergedMap.set(item.id, item);
        }
      }
      for (const item of browseProbResp.items) {
        if (item.status !== "archived" && !mergedMap.has(item.id)) {
          mergedMap.set(item.id, item);
        }
      }
      setContests(contestResp.items);
      setClasses(classList);
      setStudents(studentList);
      setAvailableProblems(Array.from(mergedMap.values()));
      setLoading(false);
    } catch (err: unknown) {
      if (controller.signal.aborted || reqId !== reqRef.current || isAbortError(err)) {
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Failed to load contests");
      setLoading(false);
    }
  }, [modeFilter, statusFilter, targetOrgId]);

  useEffect(() => {
    if (initialOpenCreate) {
      setShowCreateForm(true);
    }
  }, [initialOpenCreate]);

  useEffect(() => {
    if (waitingForInitialOrg || switchingOrg || needsActingOrg) {
      setLoading(!needsActingOrg);
      return;
    }
    void loadWorkspace();
    return () => {
      controllerRef.current?.abort();
    };
  }, [waitingForInitialOrg, switchingOrg, needsActingOrg, loadWorkspace]);

  const handleScoringModeChange = (nextMode: ContestScoringMode) => {
    setScoringMode(nextMode);
    const defaultPen = defaultWrongPenaltyForMode(nextMode);
    setSelectedProblems((prev) =>
      prev.map((item) => ({
        ...item,
        wrongPenalty: defaultPen,
      })),
    );
  };

  const handleToggleExamMode = (checked: boolean) => {
    const next = applyExamModePreset(
      {
        isExamMode,
        enrollmentMode,
        accessCode,
        hideStandingsFromStudents: hideStandings,
        lockWorkspaceTree,
        singleDeviceLock,
        discloseExamRankToStudents: discloseExamRank,
      },
      checked,
    );
    setIsExamMode(next.isExamMode);
    setEnrollmentMode(next.enrollmentMode);
    setAccessCode(next.accessCode);
    setHideStandings(next.hideStandingsFromStudents);
    setLockWorkspaceTree(next.lockWorkspaceTree);
    setSingleDeviceLock(next.singleDeviceLock);
    setDiscloseExamRank(next.discloseExamRankToStudents);
  };

  const addProblem = (prob: ProblemListItem) => {
    setSelectedProblems((prev) => {
      if (prev.some((p) => p.problem.id === prob.id)) {
        return prev;
      }
      return [
        ...prev,
        {
          problem: prob,
          label: defaultContestLabel(prev.length),
          maxScore: scoringMode === "cf" ? 500 : 100,
          wrongPenalty: defaultWrongPenaltyForMode(scoringMode),
        },
      ];
    });
  };

  const removeProblem = (problemId: number) => {
    setSelectedProblems((prev) =>
      prev
        .filter((p) => p.problem.id !== problemId)
        .map((item, idx) => ({ ...item, label: defaultContestLabel(idx) })),
    );
  };

  const toggleClassId = (classId: number) => {
    setSelectedClassIds((prev) =>
      prev.includes(classId) ? prev.filter((id) => id !== classId) : [...prev, classId],
    );
  };

  const toggleStudentId = (studentId: number) => {
    setSelectedStudentIds((prev) =>
      prev.includes(studentId) ? prev.filter((id) => id !== studentId) : [...prev, studentId],
    );
  };

  const previewWarnings = useMemo(
    () =>
      buildNonPrivateContestWarnings(
        selectedProblems.map((item) => ({
          problem_code: item.problem.problem_code,
          label: item.label,
          visibility: item.problem.visibility,
        })),
        isExamMode,
      ),
    [isExamMode, selectedProblems],
  );

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setFeedback(null);

    const startIso = fromDateTimeLocalValue(startAtLocal);
    const endIso = fromDateTimeLocalValue(endAtLocal);
    const freezeVal = Number.parseInt(freezeMinutes || "0", 10) || 0;
    const winErr = validateContestWindowClient(startIso, endIso, freezeVal);
    if (winErr) {
      setError(winErr);
      return;
    }
    if (!startIso || !endIso) {
      return;
    }

    setBusyAction("create");
    try {
      const created = await createTeachContest(
        {
          title: title.trim(),
          description: description.trim() || null,
          scoring_mode: scoringMode,
          enrollment_mode: enrollmentMode,
          access_code: enrollmentMode === "org_open" ? accessCode.trim() || null : null,
          start_at: startIso,
          end_at: endIso,
          freeze_minutes_before_end: freezeVal,
          is_exam_mode: isExamMode,
          hide_standings_from_students: isExamMode ? true : hideStandings,
          lock_workspace_tree: isExamMode ? lockWorkspaceTree : false,
          single_device_lock: isExamMode ? singleDeviceLock : false,
          disclose_exam_rank_to_students: isExamMode ? discloseExamRank : false,
          problems: selectedProblems.map((item, idx) => ({
            problem_id: item.problem.id,
            label: item.label,
            sort_order: idx,
            max_score: item.maxScore,
            wrong_penalty: item.wrongPenalty,
          })),
          class_ids: enrollmentMode === "classes" ? selectedClassIds : undefined,
          whitelist_user_ids: enrollmentMode === "whitelist" ? selectedStudentIds : undefined,
        },
        targetOrgId,
      );
      router.push(`/teach/contests/${created.id}`);
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to create contest");
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuickPublish = async (contestId: number) => {
    setBusyAction(`publish-${contestId}`);
    setError(null);
    setFeedback(null);
    try {
      await publishTeachContest(contestId, targetOrgId);
      setFeedback(`Contest #${contestId} published.`);
      await loadWorkspace();
    } catch (err: unknown) {
      setError(err instanceof ApiClientError ? err.message : "Failed to publish contest");
    } finally {
      setBusyAction(null);
    }
  };

  if (needsActingOrg) {
    return <ActingOrgRequiredCard scopeLabel="Contests" />;
  }

  const filteredProblems = availableProblems.filter((prob) => {
    const q = problemSearch.trim().toLowerCase();
    if (!q) {
      return true;
    }
    return (
      prob.problem_code.toLowerCase().includes(q) ||
      prob.title.toLowerCase().includes(q) ||
      prob.visibility.toLowerCase().includes(q)
    );
  });

  return (
    <div className="section-stack" data-testid="teach-contests-panel">
      <div className="page-header">
        <div>
          <h1 className="page-title">Contests</h1>
          <p className="page-subtitle">
            Author CF, ICPC, OI (blind), and IOI contests with immutable start_at bundle pinning and live proctoring controls.
          </p>
        </div>
        <div className="row-actions">
          <button
            type="button"
            className="btn btn-primary"
            data-testid="contest-create-toggle-btn"
            onClick={() => setShowCreateForm((prev) => !prev)}
          >
            {showCreateForm ? "Cancel New Contest" : "+ New Contest"}
          </button>
        </div>
      </div>

      {error ? (
        <div className="alert alert-danger" role="alert" data-testid="teach-contests-error">
          {error}
        </div>
      ) : null}
      {feedback ? (
        <div className="alert alert-success" data-testid="teach-contests-feedback">
          {feedback}
        </div>
      ) : null}

      {showCreateForm ? (
        <form
          className="card section-stack"
          data-testid="contest-create-form"
          onSubmit={(event) => void handleCreate(event)}
        >
          <h2 className="section-heading">Create Contest</h2>

          <div className="form-grid">
            <div className="field">
              <label htmlFor="create-contest-title">Title</label>
              <input
                id="create-contest-title"
                className="input"
                type="text"
                required
                maxLength={200}
                placeholder="e.g. Week 5 OI Mock Round"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                data-testid="contest-title-input"
              />
            </div>

            <div className="field">
              <label htmlFor="create-contest-mode">Scoring Mode</label>
              <select
                id="create-contest-mode"
                className="select"
                value={scoringMode}
                onChange={(event) =>
                  handleScoringModeChange(event.target.value as ContestScoringMode)
                }
                data-testid="contest-scoring-mode-select"
              >
                {(Object.keys(SCORING_MODE_META) as ContestScoringMode[]).map((mode) => (
                  <option key={mode} value={mode}>
                    {SCORING_MODE_META[mode].label}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="create-contest-enroll">Enrollment Mode</label>
              <select
                id="create-contest-enroll"
                className="select"
                value={enrollmentMode}
                onChange={(event) =>
                  setEnrollmentMode(event.target.value as ContestEnrollmentMode)
                }
                data-testid="contest-enrollment-mode-select"
              >
                <option value="classes">{ENROLLMENT_MODE_META.classes.label}</option>
                <option value="org_open" disabled={isExamMode}>
                  {ENROLLMENT_MODE_META.org_open.label}
                </option>
                <option value="whitelist">{ENROLLMENT_MODE_META.whitelist.label}</option>
              </select>
            </div>

            {enrollmentMode === "org_open" ? (
              <div className="field">
                <label htmlFor="create-contest-code">Access Code (optional)</label>
                <input
                  id="create-contest-code"
                  className="input"
                  type="text"
                  maxLength={64}
                  placeholder="Optional join password"
                  value={accessCode}
                  onChange={(event) => setAccessCode(event.target.value)}
                  data-testid="contest-access-code-input"
                />
              </div>
            ) : null}

            <div className="field">
              <label htmlFor="create-contest-start">Start Time</label>
              <input
                id="create-contest-start"
                className="input"
                type="datetime-local"
                required
                value={startAtLocal}
                onChange={(event) => setStartAtLocal(event.target.value)}
                data-testid="contest-start-at-input"
              />
            </div>

            <div className="field">
              <label htmlFor="create-contest-end">End Time</label>
              <input
                id="create-contest-end"
                className="input"
                type="datetime-local"
                required
                value={endAtLocal}
                onChange={(event) => setEndAtLocal(event.target.value)}
                data-testid="contest-end-at-input"
              />
            </div>

            <div className="field">
              <label htmlFor="create-contest-freeze">Scoreboard Freeze (minutes before end)</label>
              <input
                id="create-contest-freeze"
                className="input"
                type="number"
                min={0}
                value={freezeMinutes}
                onChange={(event) => setFreezeMinutes(event.target.value)}
                data-testid="contest-freeze-input"
              />
            </div>
          </div>

          <div className="field">
            <label htmlFor="create-contest-desc">Description (optional)</label>
            <textarea
              id="create-contest-desc"
              className="input"
              rows={2}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              data-testid="contest-description-input"
            />
          </div>

          <div className="row-actions" style={{ flexWrap: "wrap", gap: 14 }}>
            <label className="row-actions" style={{ gap: 6 }}>
              <input
                type="checkbox"
                checked={isExamMode}
                onChange={(event) => handleToggleExamMode(event.target.checked)}
                data-testid="contest-exam-mode-checkbox"
              />
              <span>Exam Mode (classes/whitelist only, hides standings, locks workspace by default)</span>
            </label>
            <label className="row-actions" style={{ gap: 6 }}>
              <input
                type="checkbox"
                checked={isExamMode ? true : hideStandings}
                disabled={isExamMode}
                onChange={(event) => setHideStandings(event.target.checked)}
                data-testid="contest-hide-standings-checkbox"
              />
              <span>Hide Standings from Students</span>
            </label>
            {isExamMode ? (
              <>
                <label className="row-actions" style={{ gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={lockWorkspaceTree}
                    onChange={(event) => setLockWorkspaceTree(event.target.checked)}
                    data-testid="contest-lock-workspace-checkbox"
                  />
                  <span>Lock External Coding Workspace</span>
                </label>
                <label className="row-actions" style={{ gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={singleDeviceLock}
                    onChange={(event) => setSingleDeviceLock(event.target.checked)}
                    data-testid="contest-single-device-checkbox"
                  />
                  <span>Single-Device Session Handover</span>
                </label>
                <label className="row-actions" style={{ gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={discloseExamRank}
                    onChange={(event) => setDiscloseExamRank(event.target.checked)}
                    data-testid="contest-disclose-rank-checkbox"
                  />
                  <span>Disclose Standings After Exam Ends</span>
                </label>
              </>
            ) : null}
          </div>

          {enrollmentMode === "classes" ? (
            <div className="field">
              <label>Target Classes</label>
              <div className="asgn-checkbox-list">
                {classes
                  .filter((c) => c.status === "active")
                  .map((cls) => (
                    <label key={cls.id} className="asgn-checkbox-item">
                      <input
                        type="checkbox"
                        checked={selectedClassIds.includes(cls.id)}
                        onChange={() => toggleClassId(cls.id)}
                        data-testid={`contest-target-class-${cls.id}`}
                      />
                      <span>{cls.name}</span>
                    </label>
                  ))}
              </div>
            </div>
          ) : null}

          {enrollmentMode === "whitelist" ? (
            <div className="field">
              <label>Whitelist Students</label>
              <div className="asgn-checkbox-list">
                {students.map((stu) => (
                  <label key={stu.id} className="asgn-checkbox-item">
                    <input
                      type="checkbox"
                      checked={selectedStudentIds.includes(stu.id)}
                      onChange={() => toggleStudentId(stu.id)}
                      data-testid={`contest-whitelist-student-${stu.id}`}
                    />
                    <span>
                      {stu.display_name} ({stu.username})
                    </span>
                  </label>
                ))}
              </div>
            </div>
          ) : null}

          <div className="field">
            <label>Problems ({selectedProblems.length} selected)</label>
            {previewWarnings.length > 0 ? (
              <div className="contest-warning-box" data-testid="contest-create-visibility-warning">
                <strong>Non-blocking Visibility Warning:</strong>
                <ul>
                  {previewWarnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </div>
            ) : null}

            {selectedProblems.length > 0 ? (
              <div className="table-wrap" style={{ marginBottom: 10 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Label</th>
                      <th>Problem</th>
                      <th>Visibility</th>
                      <th>Max Score</th>
                      <th>Wrong Penalty</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedProblems.map((item) => (
                      <tr key={item.problem.id}>
                        <td className="mono" style={{ fontWeight: 700 }}>
                          {item.label}
                        </td>
                        <td>
                          {item.problem.problem_code} · {item.problem.title}
                        </td>
                        <td className="mono">{item.problem.visibility}</td>
                        <td>
                          <input
                            type="number"
                            className="input"
                            style={{ width: 90 }}
                            min={1}
                            value={item.maxScore}
                            onChange={(e) => {
                              const val = Number.parseInt(e.target.value, 10) || 100;
                              setSelectedProblems((prev) =>
                                prev.map((p) =>
                                  p.problem.id === item.problem.id ? { ...p, maxScore: val } : p,
                                ),
                              );
                            }}
                          />
                        </td>
                        <td>
                          <input
                            type="number"
                            className="input"
                            style={{ width: 90 }}
                            min={0}
                            value={item.wrongPenalty}
                            onChange={(e) => {
                              const val = Number.parseInt(e.target.value, 10) || 0;
                              setSelectedProblems((prev) =>
                                prev.map((p) =>
                                  p.problem.id === item.problem.id
                                    ? { ...p, wrongPenalty: val }
                                    : p,
                                ),
                              );
                            }}
                          />
                        </td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => removeProblem(item.problem.id)}
                          >
                            Remove
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}

            <input
              type="search"
              className="input"
              placeholder="Filter problems by code, title, or visibility (private / org_only / platform_public)..."
              value={problemSearch}
              onChange={(event) => setProblemSearch(event.target.value)}
              style={{ marginBottom: 8 }}
            />
            <div className="asgn-problem-picker">
              {filteredProblems.slice(0, 40).map((prob) => {
                const alreadyAdded = selectedProblems.some((p) => p.problem.id === prob.id);
                return (
                  <div key={prob.id} className="asgn-picker-row">
                    <span>
                      <strong className="mono">{prob.problem_code}</strong> · {prob.title}{" "}
                      <span className="contest-mode-pill">{prob.visibility}</span>
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={alreadyAdded}
                      data-testid={`contest-add-problem-${prob.problem_code}`}
                      onClick={() => addProblem(prob)}
                    >
                      {alreadyAdded ? "Added" : "+ Add"}
                    </button>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={busyAction === "create"}
              data-testid="contest-create-submit-btn"
            >
              {busyAction === "create" ? "Creating..." : "Create Draft Contest"}
            </button>
          </div>
        </form>
      ) : null}

      <div className="card">
        <div className="row-actions" style={{ marginBottom: 12 }}>
          <select
            className="select"
            aria-label="Filter by status"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as ContestStatus | "")}
          >
            <option value="">All Statuses</option>
            <option value="draft">Draft</option>
            <option value="scheduled">Scheduled</option>
            <option value="running">Running</option>
            <option value="ended">Ended</option>
            <option value="finalized">Finalized</option>
          </select>
          <select
            className="select"
            aria-label="Filter by scoring mode"
            value={modeFilter}
            onChange={(event) => setModeFilter(event.target.value as ContestScoringMode | "")}
          >
            <option value="">All Scoring Modes</option>
            <option value="cf">CF</option>
            <option value="icpc">ICPC</option>
            <option value="oi">OI</option>
            <option value="ioi">IOI</option>
          </select>
        </div>

        {loading ? (
          <p className="muted-note">Loading contests...</p>
        ) : contests.length === 0 ? (
          <p className="muted-note" data-testid="teach-contests-empty">
            No contests created yet.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table" data-testid="teach-contests-table">
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th>Window</th>
                  <th>Problems</th>
                  <th>Participants</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {contests.map((contest) => {
                  const statusMeta = CONTEST_STATUS_META[contest.effective_status];
                  const modeMeta = SCORING_MODE_META[contest.scoring_mode];
                  return (
                    <tr key={contest.id} data-testid={`teach-contest-row-${contest.id}`}>
                      <td>
                        <Link href={`/teach/contests/${contest.id}`} className="text-link">
                          {contest.title}
                        </Link>
                        {contest.is_exam_mode ? (
                          <span className="contest-exam-pill" style={{ marginLeft: 6 }}>
                            Exam
                          </span>
                        ) : null}
                        {(contest.unacknowledged_alert_count ?? 0) > 0 ? (
                          <span
                            className="contest-proctor-alert-pill"
                            style={{ marginLeft: 6 }}
                            data-testid={`teach-contest-alert-count-${contest.id}`}
                          >
                            {contest.unacknowledged_alert_count} Alert
                            {contest.unacknowledged_alert_count === 1 ? "" : "s"}
                          </span>
                        ) : null}
                      </td>
                      <td className="mono">{modeMeta.shortLabel}</td>
                      <td>
                        <span className={`contest-status-badge ${statusMeta.badgeClass}`}>
                          {statusMeta.label}
                        </span>
                      </td>
                      <td className="mono muted-note">
                        {formatContestTimestamp(contest.start_at, tz)} →{" "}
                        {formatContestTimestamp(contest.end_at, tz)}
                      </td>
                      <td className="mono">{contest.problem_count}</td>
                      <td className="mono">
                        {contest.active_participant_count}/{contest.participant_count}
                      </td>
                      <td className="row-actions">
                        <Link
                          href={`/teach/contests/${contest.id}`}
                          className="btn btn-sm"
                          data-testid={`manage-contest-${contest.id}`}
                        >
                          Manage
                        </Link>
                        {contest.status === "draft" ? (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={busyAction === `publish-${contest.id}`}
                            onClick={() => void handleQuickPublish(contest.id)}
                          >
                            Publish
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
