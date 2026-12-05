from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_utc_naive
from app.models.assignment import Assignment, AssignmentProblem
from app.models.attendance import AttendanceRecord, AttendanceSession
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.community import ModerationLog
from app.models.contest import Contest, ContestParticipant
from app.models.org_user import Organization, User, utc_now
from app.models.problem import Problem, ProblemStatement
from app.models.submission import Submission, UserProblemStatus
from app.modules.assignments.domain import (
    AssignmentStatus,
    AssignmentTargetType,
    compute_assignment_progress,
    derive_assignment_cell_status,
)
from app.modules.assignments.progress import compute_student_assignment_progress_summaries
from app.modules.assignments.service import (
    _compute_teacher_matrix_scope,
    _fetch_user_problem_status_map,
    _is_problem_student_visible_in_org,
    _resolve_target_students,
)
from app.modules.attendance.domain import (
    AttendanceRecordStatus,
    AttendanceSessionStatus,
    compute_attendance_rate,
    local_day_bounds_utc,
    resolve_local_date,
)
from app.modules.attendance.service import (
    get_daily_checkin_status,
    list_active_student_sessions,
)
from app.modules.auth.schemas import ActingOrgResponse
from app.modules.auth.types import (
    ActingOrg,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.contests.exam import count_unacknowledged_alerts
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)
from app.modules.contests.scoring import (
    ContestStatus,
    EffectiveContestPhase,
    EnrolledVia,
    EnrollmentMode,
    derive_effective_contest_phase,
    should_mask_oi_submission,
)
from app.modules.contests.service import _restrict_student_ids_for_partial_teacher
from app.modules.discussions.service import list_discussion_threads
from app.modules.homepages.judge_probe import probe_judge_engine
from app.modules.homepages.schemas import (
    AdminHomeResponse,
    DashboardAssignmentItem,
    DashboardContestItem,
    DashboardDifficultyBreakdown,
    DashboardHomeResponse,
    DashboardPracticeSummary,
    DashboardRecentSubmissionItem,
    HomeActivity,
    HomeAttendanceSessionItem,
    HomeCommunity,
    HomeHighlight,
    HomeLiveClass,
    HomeProblemSummaryItem,
    OrgAttendanceSummary,
    OrgHomeResponse,
    StudentNeedingAttentionItem,
    TeachClassOption,
    TeachHomeAssignmentItem,
    TeachHomeContestItem,
    TeachHomeResponse,
    TeachProblemQueueSummary,
    TeachTodayAttendanceSummary,
)
from app.modules.live_sessions.service import visible_active_live_classes
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.service import get_authorized_teach_class
from app.modules.problems.service import (
    can_view_problem,
    resolve_submission_problem_title,
)
from app.modules.templates.service import list_code_templates


def _acting_org_to_response(org: ActingOrg) -> ActingOrgResponse:
    return ActingOrgResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=org.status,
    )


def _choose_problem_title(statements: Sequence[ProblemStatement], fallback_code: str) -> str:
    if not statements:
        return fallback_code
    for stmt in statements:
        if stmt.lang == "zh":
            return stmt.title
    return statements[0].title


def _problem_to_home_item(problem: Problem) -> HomeProblemSummaryItem:
    return HomeProblemSummaryItem(
        id=problem.id,
        problem_code=problem.problem_code,
        title=_choose_problem_title(problem.statements, problem.problem_code),
        difficulty=problem.difficulty,
        visibility=problem.visibility,
        status=problem.status,
        has_test_bundle=problem.active_test_bundle_id is not None,
        updated_at=problem.updated_at,
    )


def _naive_utc(value: dt.datetime | None = None) -> dt.datetime:
    if value is None:
        return utc_now()
    if value.tzinfo is None:
        return value
    return value.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _build_session_items(
    db: Session,
    sessions: Sequence[AttendanceSession],
    class_names: dict[int, str],
    now_utc: dt.datetime,
) -> list[HomeAttendanceSessionItem]:
    if not sessions:
        return []
    session_ids = [s.id for s in sessions]
    status_rows = db.execute(
        select(AttendanceRecord.session_id, AttendanceRecord.status).where(
            AttendanceRecord.session_id.in_(session_ids)
        )
    ).all()
    counts_by_session: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for sid, st in status_rows:
        counts_by_session[sid][st] += 1

    items: list[HomeAttendanceSessionItem] = []
    for sess in sessions:
        bucket = counts_by_session.get(sess.id, {})
        present = bucket.get(AttendanceRecordStatus.PRESENT.value, 0)
        late = bucket.get(AttendanceRecordStatus.LATE.value, 0)
        excused = bucket.get(AttendanceRecordStatus.EXCUSED.value, 0)
        absent = bucket.get(AttendanceRecordStatus.ABSENT.value, 0)
        items.append(
            HomeAttendanceSessionItem(
                id=sess.id,
                class_id=sess.class_id,
                class_name=class_names.get(sess.class_id, f"Class #{sess.class_id}"),
                title=sess.title,
                status=AttendanceSessionStatus(sess.status),
                is_active_window=(
                    sess.status == AttendanceSessionStatus.OPEN.value
                    and now_utc <= sess.late_until
                ),
                opens_at=sess.opens_at,
                closes_at=sess.closes_at,
                late_until=sess.late_until,
                present_count=present,
                late_count=late,
                excused_count=excused,
                absent_count=absent,
                total_students=present + late + excused + absent,
            )
        )
    return items


def _build_dashboard_upcoming_assignments(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime,
) -> list[DashboardAssignmentItem]:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        return []
    rows = compute_student_assignment_progress_summaries(
        db,
        org_id=int(ctx.actor_user.org_id),
        student_id=ctx.actor_user.id,
        now_utc=now_utc,
        limit=10,
    )
    return [
        DashboardAssignmentItem(
            assignment_id=row.assignment_id,
            title=row.title,
            due_at=row.due_at,
            hard_deadline=row.hard_deadline,
            is_overdue=row.is_overdue,
            completed_on_time=row.completed_on_time,
            completed_late=row.completed_late,
            total_problems=row.total_problems,
            completion_rate=row.completion_rate,
        )
        for row in rows
    ]


def _build_dashboard_upcoming_contests(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime,
) -> list[DashboardContestItem]:
    org_id = ctx.effective_org_id
    if org_id is None:
        return []

    contests = (
        db.execute(
            select(Contest)
            .options(selectinload(Contest.target_classes))
            .where(
                Contest.org_id == org_id,
                Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
            )
            .order_by(Contest.start_at.asc(), Contest.id.asc())
        )
        .scalars()
        .all()
    )
    if not contests:
        return []

    active_candidates: list[tuple[Contest, EffectiveContestPhase]] = []
    for contest in contests:
        phase = derive_effective_contest_phase(
            status=contest.status,
            start_at=contest.start_at,
            end_at=contest.end_at,
            now_utc=now_utc,
        )
        if phase in (EffectiveContestPhase.SCHEDULED, EffectiveContestPhase.RUNNING):
            active_candidates.append((contest, phase))
    if not active_candidates:
        return []

    candidate_ids = [int(c.id) for c, _ in active_candidates]
    part_rows = (
        db.execute(
            select(ContestParticipant).where(
                ContestParticipant.contest_id.in_(candidate_ids),
                ContestParticipant.user_id == ctx.actor_user.id,
            )
        )
        .scalars()
        .all()
    )
    part_by_cid = {int(row.contest_id): row for row in part_rows}

    student_cids: set[int] = set()
    if ctx.actor_user.role == Role.STUDENT:
        student_cids = {
            int(cid)
            for cid in db.execute(
                select(ClassStudent.class_id)
                .join(Classroom, Classroom.id == ClassStudent.class_id)
                .where(
                    ClassStudent.org_id == org_id,
                    Classroom.org_id == org_id,
                    ClassStudent.student_id == ctx.actor_user.id,
                )
            )
            .scalars()
            .all()
        }

    teacher_cids: set[int] = set()
    if ctx.actor_user.role == Role.TEACHER:
        teacher_cids = {
            int(cid)
            for cid in db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.org_id == org_id,
                    ClassTeacher.teacher_id == ctx.actor_user.id,
                )
            )
            .scalars()
            .all()
        }

    items: list[DashboardContestItem] = []
    for contest, phase in active_candidates:
        part = part_by_cid.get(int(contest.id))
        target_cids = {int(tc.class_id) for tc in contest.target_classes}
        if ctx.actor_user.role == Role.STUDENT:
            if contest.enrollment_mode == EnrollmentMode.WHITELIST.value:
                if part is None:
                    continue
                is_enrolled = True
            elif contest.enrollment_mode == EnrollmentMode.CLASSES.value:
                if (target_cids & student_cids) or (
                    part is not None and part.enrolled_via == EnrolledVia.WHITELIST.value
                ):
                    is_enrolled = True
                else:
                    continue
            else:
                is_enrolled = part is not None
        elif ctx.actor_user.role == Role.TEACHER:
            if target_cids:
                if not (target_cids & teacher_cids):
                    continue
            elif (
                contest.created_by != ctx.actor_user.id
                and contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value
            ):
                continue
            is_enrolled = True
        else:
            is_enrolled = True

        items.append(
            DashboardContestItem(
                contest_id=int(contest.id),
                title=contest.title,
                scoring_mode=str(contest.scoring_mode),
                effective_phase=phase.value,
                start_at=contest.start_at,
                end_at=contest.end_at,
                is_exam_mode=bool(contest.is_exam_mode),
                is_enrolled=is_enrolled,
                single_device_lock=bool(contest.single_device_lock),
                lock_workspace_tree=bool(contest.lock_workspace_tree),
            )
        )

    items.sort(
        key=lambda item: (
            0 if item.effective_phase == EffectiveContestPhase.RUNNING.value else 1,
            normalize_utc_naive(item.start_at),
            item.contest_id,
        )
    )
    return items[:10]


def build_dashboard_home(
    db: Session,
    *,
    ctx: AuthContext,
    fortune_secret_salt: str,
    now_utc: dt.datetime | None = None,
) -> DashboardHomeResponse:
    effective_now = _naive_utc(now_utc)
    daily_checkin = get_daily_checkin_status(
        db,
        ctx=ctx,
        fortune_secret_salt=fortune_secret_salt,
        now_utc=effective_now,
    )
    active_sessions = list_active_student_sessions(db, ctx=ctx, now_utc=effective_now)

    visibility_filter = (
        or_(
            Problem.visibility == "platform_public",
            and_(
                Problem.visibility == "org_only",
                Problem.origin_org_id == ctx.effective_org_id,
            ),
        )
        if ctx.effective_org_id is not None
        else (Problem.visibility == "platform_public")
    )
    recent_problems = (
        db.execute(
            select(Problem)
            .options(selectinload(Problem.statements))
            .where(Problem.status == "published", visibility_filter)
            .order_by(Problem.updated_at.desc(), Problem.id.desc())
            .limit(6)
        )
        .scalars()
        .all()
    )

    status_rows = db.execute(
        select(UserProblemStatus.status, Problem.difficulty)
        .join(Problem, Problem.id == UserProblemStatus.problem_id)
        .where(UserProblemStatus.user_id == ctx.actor_user.id)
    ).all()
    distinct_ac_count = 0
    attempted_count = 0
    diff_counts = {"easy": 0, "medium": 0, "hard": 0}
    for st, diff in status_rows:
        if st == "ac":
            distinct_ac_count += 1
            if diff in diff_counts:
                diff_counts[diff] += 1
        elif st == "attempted":
            attempted_count += 1

    unfinalized_contest_ids = get_unfinalized_contest_ids(db, org_id=ctx.effective_org_id)
    total_sub_filters = [
        Submission.user_id == ctx.actor_user.id,
        or_(Submission.verdict.is_(None), Submission.verdict != "SE"),
    ]
    sub_exclusion = active_contest_submission_exclusion_clause(unfinalized_contest_ids)
    if sub_exclusion is not None:
        total_sub_filters.append(sub_exclusion)

    total_submissions = int(
        db.execute(select(func.count(Submission.id)).where(*total_sub_filters)).scalar_one()
    )

    recent_sub_rows = (
        db.execute(
            select(Submission)
            .options(selectinload(Submission.problem).selectinload(Problem.statements))
            .where(Submission.user_id == ctx.actor_user.id)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(8)
        )
        .scalars()
        .all()
    )
    recent_contest_ids = sorted(
        {
            int(sub.context_id)
            for sub in recent_sub_rows
            if sub.context_type == "contest" and sub.context_id is not None
        }
    )
    recent_contests: dict[int, Contest] = {}
    if recent_contest_ids:
        recent_contests = {
            int(c.id): c
            for c in db.execute(select(Contest).where(Contest.id.in_(recent_contest_ids)))
            .scalars()
            .all()
        }

    recent_submissions: list[DashboardRecentSubmissionItem] = []
    for sub in recent_sub_rows:
        prob = sub.problem
        prob_code = prob.problem_code if prob is not None else f"#{sub.problem_id}"
        can_view_stmt = prob is not None and can_view_problem(ctx, prob)
        prob_visibility = prob.visibility if prob is not None else "private"
        prob_status = prob.status if prob is not None else "archived"
        raw_title = (
            _choose_problem_title(prob.statements, prob_code) if prob is not None else prob_code
        )
        prob_title = resolve_submission_problem_title(
            raw_title,
            can_view_statement=can_view_stmt,
        )
        contest = (
            recent_contests.get(int(sub.context_id))
            if sub.context_type == "contest" and sub.context_id is not None
            else None
        )
        is_oi_blind = contest is not None and should_mask_oi_submission(
            contest,
            actor_role=ctx.actor_user.role,
            now_utc=effective_now,
        )
        recent_submissions.append(
            DashboardRecentSubmissionItem(
                submission_id=sub.id,
                problem_id=sub.problem_id,
                problem_code=prob_code,
                problem_title=prob_title,
                problem_status=prob_status,
                problem_visibility=prob_visibility,
                can_view_problem_statement=can_view_stmt,
                language=sub.language,
                status=sub.status,
                verdict=None if is_oi_blind else sub.verdict,
                raw_score=None if is_oi_blind else sub.raw_score,
                max_score=None if is_oi_blind else sub.max_score,
                time_ms=None if is_oi_blind else sub.time_ms,
                memory_kb=None if is_oi_blind else sub.memory_kb,
                passed_cases=0 if is_oi_blind else sub.passed_cases,
                total_cases=0 if is_oi_blind else sub.total_cases,
                created_at=sub.created_at,
            )
        )

    upcoming_assignments = _build_dashboard_upcoming_assignments(
        db,
        ctx=ctx,
        now_utc=effective_now,
    )
    upcoming_contests = _build_dashboard_upcoming_contests(
        db,
        ctx=ctx,
        now_utc=effective_now,
    )

    return DashboardHomeResponse(
        daily_checkin=daily_checkin,
        active_attendance_sessions=active_sessions,
        recent_problems=[_problem_to_home_item(p) for p in recent_problems],
        practice_summary=DashboardPracticeSummary(
            distinct_ac_count=distinct_ac_count,
            attempted_count=attempted_count,
            total_submissions=total_submissions,
            difficulty_breakdown=DashboardDifficultyBreakdown(
                easy=diff_counts["easy"],
                medium=diff_counts["medium"],
                hard=diff_counts["hard"],
            ),
        ),
        recent_submissions=recent_submissions,
        upcoming_assignments=upcoming_assignments,
        upcoming_contests=upcoming_contests,
        server_time_utc=effective_now,
    )


def _count_recent_submissions_7d(
    db: Session,
    *,
    org_id: int,
    student_ids: Sequence[int],
    start_utc: dt.datetime,
    end_utc: dt.datetime,
) -> dict[int, int]:
    if not student_ids:
        return {}
    rows = db.execute(
        select(Submission.user_id, func.count(Submission.id))
        .where(
            Submission.org_id == org_id,
            Submission.user_id.in_(list(student_ids)),
            Submission.created_at >= start_utc,
            Submission.created_at < end_utc,
            or_(Submission.verdict.is_(None), Submission.verdict != "SE"),
        )
        .group_by(Submission.user_id)
    ).all()
    counts = {sid: 0 for sid in student_ids}
    for uid, cnt in rows:
        counts[int(uid)] = int(cnt)
    return counts


def _build_teach_ongoing_assignments(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    visible_class_ids: Sequence[int],
    selected_class_id: int | None,
) -> list[TeachHomeAssignmentItem]:
    teacher_class_ids = set(visible_class_ids)
    if scoped.actor_user.role == Role.TEACHER and selected_class_id is None and not teacher_class_ids:
        return []

    rows = (
        db.execute(
            select(Assignment)
            .options(
                selectinload(Assignment.problem_links).selectinload(AssignmentProblem.problem),
                selectinload(Assignment.targets),
            )
            .where(
                Assignment.org_id == scoped.org_id,
                Assignment.status == AssignmentStatus.PUBLISHED.value,
            )
            .order_by(
                Assignment.due_at.is_(None).asc(),
                Assignment.due_at.asc(),
                Assignment.published_at.desc(),
                Assignment.id.desc(),
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []

    matched: list[tuple[Assignment, list[int], list[int]]] = []
    all_student_ids: set[int] = set()
    all_problem_ids: set[int] = set()

    for asgn in rows:
        class_target_ids = {
            int(t.class_id)
            for t in asgn.targets
            if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
        }
        if selected_class_id is not None:
            if selected_class_id not in class_target_ids:
                continue
        elif scoped.actor_user.role == Role.TEACHER:
            if not (class_target_ids & teacher_class_ids):
                continue

        visible_problem_ids = [
            int(link.problem_id)
            for link in asgn.problem_links
            if link.problem.status == "published"
            and _is_problem_student_visible_in_org(link.problem, scoped.org_id)
        ]
        restrict_class_ids, include_direct = _compute_teacher_matrix_scope(
            scoped,
            asgn,
            teacher_class_ids,
        )
        resolved = _resolve_target_students(
            db,
            org_id=scoped.org_id,
            targets=asgn.targets,
            restrict_class_ids=restrict_class_ids,
            include_direct_students=include_direct,
            filter_class_id=selected_class_id,
        )
        student_ids = [int(entry.user.id) for entry in resolved]
        all_student_ids.update(student_ids)
        all_problem_ids.update(visible_problem_ids)
        matched.append((asgn, visible_problem_ids, student_ids))
        if len(matched) >= 10:
            break

    if not matched:
        return []

    status_map = _fetch_user_problem_status_map(
        db,
        user_ids=sorted(all_student_ids),
        problem_ids=sorted(all_problem_ids),
    )

    items: list[TeachHomeAssignmentItem] = []
    for asgn, visible_problem_ids, student_ids in matched:
        if student_ids and visible_problem_ids:
            rates: list[float] = []
            for sid in student_ids:
                cell_statuses = [
                    derive_assignment_cell_status(
                        status_map.get((sid, pid)),
                        published_at=asgn.published_at,
                        due_at=asgn.due_at,
                        hard_deadline=bool(asgn.hard_deadline),
                    )
                    for pid in visible_problem_ids
                ]
                rates.append(compute_assignment_progress(cell_statuses).completion_rate)
            avg_rate = round(sum(rates) / len(rates), 4)
        else:
            avg_rate = 0.0
        items.append(
            TeachHomeAssignmentItem(
                assignment_id=int(asgn.id),
                title=asgn.title,
                due_at=asgn.due_at,
                hard_deadline=bool(asgn.hard_deadline),
                problem_count=len(visible_problem_ids),
                target_student_count=len(student_ids),
                avg_completion_rate=avg_rate,
            )
        )
    return items


def _build_teach_active_contests(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    visible_class_ids: Sequence[int],
    selected_class_id: int | None,
    now_utc: dt.datetime,
) -> list[TeachHomeContestItem]:
    teacher_class_ids = set(visible_class_ids)
    contests = (
        db.execute(
            select(Contest)
            .options(
                selectinload(Contest.target_classes),
                selectinload(Contest.participants),
            )
            .where(
                Contest.org_id == scoped.org_id,
                Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
            )
            .order_by(Contest.start_at.asc(), Contest.id.asc())
        )
        .scalars()
        .all()
    )
    if not contests:
        return []

    items: list[TeachHomeContestItem] = []
    for contest in contests:
        phase = derive_effective_contest_phase(
            status=contest.status,
            start_at=contest.start_at,
            end_at=contest.end_at,
            now_utc=now_utc,
        )
        if phase not in (EffectiveContestPhase.SCHEDULED, EffectiveContestPhase.RUNNING):
            continue

        target_cids = {int(tc.class_id) for tc in contest.target_classes}
        if selected_class_id is not None:
            if selected_class_id not in target_cids:
                continue
        elif scoped.actor_user.role == Role.TEACHER:
            if target_cids:
                if not (target_cids & teacher_class_ids):
                    continue
            elif contest.enrollment_mode == EnrollmentMode.CLASSES.value:
                continue
            elif (
                contest.created_by != scoped.actor_user.id
                and contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value
            ):
                continue

        visible_student_ids = _restrict_student_ids_for_partial_teacher(
            db,
            scoped,
            contest,
            teacher_class_ids,
        )
        participants = [
            p
            for p in contest.participants
            if visible_student_ids is None or int(p.user_id) in visible_student_ids
        ]
        unack_alerts = sum(
            count_unacknowledged_alerts(p.proctor_alerts_json) for p in participants
        )
        items.append(
            TeachHomeContestItem(
                contest_id=int(contest.id),
                title=contest.title,
                scoring_mode=str(contest.scoring_mode),
                effective_phase=phase.value,
                start_at=contest.start_at,
                end_at=contest.end_at,
                is_exam_mode=bool(contest.is_exam_mode),
                participant_count=len(participants),
                unacknowledged_alert_count=unack_alerts,
            )
        )

    items.sort(
        key=lambda item: (
            0 if item.effective_phase == EffectiveContestPhase.RUNNING.value else 1,
            normalize_utc_naive(item.start_at),
            item.contest_id,
        )
    )
    return items[:10]


def _count_overdue_incomplete_assignments_by_student(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    target_attention_class_ids: Sequence[int],
    selected_class_id: int | None,
    student_classes: dict[int, list[int]],
    teacher_class_ids: set[int],
    now_utc: dt.datetime,
) -> dict[int, int]:
    if not student_classes:
        return {}

    overdue_assignments = (
        db.execute(
            select(Assignment)
            .options(
                selectinload(Assignment.problem_links).selectinload(AssignmentProblem.problem),
                selectinload(Assignment.targets),
            )
            .where(
                Assignment.org_id == scoped.org_id,
                Assignment.status == AssignmentStatus.PUBLISHED.value,
                Assignment.due_at.is_not(None),
                Assignment.due_at < now_utc,
            )
        )
        .scalars()
        .all()
    )
    if not overdue_assignments:
        return {}

    attention_class_set = set(target_attention_class_ids)
    candidates: list[tuple[Assignment, list[int], list[int]]] = []
    all_sids: set[int] = set()
    all_pids: set[int] = set()

    for asgn in overdue_assignments:
        visible_pids = [
            int(link.problem_id)
            for link in asgn.problem_links
            if link.problem.status == "published"
            and _is_problem_student_visible_in_org(link.problem, scoped.org_id)
        ]
        if not visible_pids:
            continue

        class_targets = {
            int(t.class_id)
            for t in asgn.targets
            if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
        }
        direct_targets = {
            int(t.student_id)
            for t in asgn.targets
            if t.target_type == AssignmentTargetType.STUDENT.value and t.student_id is not None
        }

        affected_sids: list[int] = []
        if class_targets:
            if scoped.actor_user.role == Role.TEACHER and not (class_targets & teacher_class_ids):
                continue
            matched_classes = class_targets & attention_class_set
            include_direct = selected_class_id is None and (
                scoped.actor_user.role != Role.TEACHER
                or class_targets.issubset(teacher_class_ids)
            )
            if not matched_classes and not include_direct:
                continue
            for sid, cids in student_classes.items():
                if any(cid in matched_classes for cid in cids) or (
                    include_direct and sid in direct_targets
                ):
                    affected_sids.append(sid)
        else:
            if selected_class_id is not None:
                continue
            if scoped.actor_user.role == Role.TEACHER and asgn.created_by != scoped.actor_user.id:
                continue
            for sid in student_classes:
                if sid in direct_targets:
                    affected_sids.append(sid)

        if affected_sids:
            all_sids.update(affected_sids)
            all_pids.update(visible_pids)
            candidates.append((asgn, visible_pids, affected_sids))

    if not candidates:
        return {}

    status_map = _fetch_user_problem_status_map(
        db,
        user_ids=sorted(all_sids),
        problem_ids=sorted(all_pids),
    )

    overdue_counts: dict[int, int] = defaultdict(int)
    for asgn, visible_pids, affected_sids in candidates:
        for sid in affected_sids:
            cell_statuses = [
                derive_assignment_cell_status(
                    status_map.get((sid, pid)),
                    published_at=asgn.published_at,
                    due_at=asgn.due_at,
                    hard_deadline=bool(asgn.hard_deadline),
                )
                for pid in visible_pids
            ]
            progress = compute_assignment_progress(cell_statuses)
            if progress.completed_total < progress.total_problems:
                overdue_counts[sid] += 1
    return dict(overdue_counts)


def build_teach_home(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int | None = None,
    now_utc: dt.datetime | None = None,
) -> TeachHomeResponse:
    effective_now = _naive_utc(now_utc)
    today_local = resolve_local_date(effective_now, scoped.org.timezone)
    today_start_utc, today_end_utc = local_day_bounds_utc(today_local, scoped.org.timezone)
    seven_day_start_utc, _ = local_day_bounds_utc(
        today_local - dt.timedelta(days=6),
        scoped.org.timezone,
    )

    if scoped.actor_user.role == Role.TEACHER:
        visible_classes = (
            db.execute(
                select(Classroom)
                .join(ClassTeacher, ClassTeacher.class_id == Classroom.id)
                .where(
                    Classroom.org_id == scoped.org_id,
                    ClassTeacher.org_id == scoped.org_id,
                    ClassTeacher.teacher_id == scoped.actor_user.id,
                )
                .order_by(Classroom.id.asc())
            )
            .scalars()
            .all()
        )
    else:
        visible_classes = (
            db.execute(
                select(Classroom)
                .where(Classroom.org_id == scoped.org_id)
                .order_by(Classroom.id.asc())
            )
            .scalars()
            .all()
        )

    selected_class_id: int | None = None
    if class_id is not None:
        authorized_cls = get_authorized_teach_class(db, scoped, class_id)
        selected_class_id = authorized_cls.id

    visible_class_ids = [c.id for c in visible_classes]
    class_names = {c.id: c.name for c in visible_classes}

    student_counts_by_class: dict[int, int] = defaultdict(int)
    if visible_class_ids:
        count_rows = db.execute(
            select(ClassStudent.class_id, func.count(ClassStudent.student_id))
            .join(User, User.id == ClassStudent.student_id)
            .where(
                ClassStudent.org_id == scoped.org_id,
                ClassStudent.class_id.in_(visible_class_ids),
                User.status == UserStatus.ACTIVE.value,
            )
            .group_by(ClassStudent.class_id)
        ).all()
        for cid, cnt in count_rows:
            student_counts_by_class[int(cid)] = int(cnt)

    class_options = [
        TeachClassOption(
            id=c.id,
            name=c.name,
            status=ClassStatus(c.status),
            student_count=student_counts_by_class.get(c.id, 0),
        )
        for c in visible_classes
    ]

    scoped_class_ids = [selected_class_id] if selected_class_id is not None else visible_class_ids

    today_sessions: list[AttendanceSession] = []
    recent_sessions: list[AttendanceSession] = []
    open_session_count = 0
    if scoped_class_ids:
        today_sessions = (
            db.execute(
                select(AttendanceSession)
                .where(
                    AttendanceSession.org_id == scoped.org_id,
                    AttendanceSession.class_id.in_(scoped_class_ids),
                    AttendanceSession.opens_at >= today_start_utc,
                    AttendanceSession.opens_at < today_end_utc,
                )
                .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
            )
            .scalars()
            .all()
        )
        open_session_count = int(
            db.execute(
                select(func.count(AttendanceSession.id)).where(
                    AttendanceSession.org_id == scoped.org_id,
                    AttendanceSession.class_id.in_(scoped_class_ids),
                    AttendanceSession.status == AttendanceSessionStatus.OPEN.value,
                    AttendanceSession.late_until >= effective_now,
                )
            ).scalar_one()
        )
        recent_sessions = (
            db.execute(
                select(AttendanceSession)
                .where(
                    AttendanceSession.org_id == scoped.org_id,
                    AttendanceSession.class_id.in_(scoped_class_ids),
                )
                .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
                .limit(5)
            )
            .scalars()
            .all()
        )

    today_present = 0
    today_late = 0
    today_excused = 0
    today_absent = 0
    if today_sessions:
        today_ids = [s.id for s in today_sessions]
        today_status_rows = db.execute(
            select(AttendanceRecord.status, func.count(AttendanceRecord.id))
            .where(AttendanceRecord.session_id.in_(today_ids))
            .group_by(AttendanceRecord.status)
        ).all()
        for st, cnt in today_status_rows:
            if st == AttendanceRecordStatus.PRESENT.value:
                today_present = int(cnt)
            elif st == AttendanceRecordStatus.LATE.value:
                today_late = int(cnt)
            elif st == AttendanceRecordStatus.EXCUSED.value:
                today_excused = int(cnt)
            elif st == AttendanceRecordStatus.ABSENT.value:
                today_absent = int(cnt)

    today_attendance = TeachTodayAttendanceSummary(
        sessions_today=len(today_sessions),
        open_sessions=open_session_count,
        present_count=today_present,
        late_count=today_late,
        excused_count=today_excused,
        absent_count=today_absent,
        attendance_rate=compute_attendance_rate(
            present=today_present,
            late=today_late,
            excused=today_excused,
            absent=today_absent,
        ),
        recent_sessions=_build_session_items(db, recent_sessions, class_names, effective_now),
    )

    problem_filters = [
        Problem.origin_org_id == scoped.org_id,
        Problem.visibility != "platform_public",
        or_(
            Problem.status == "draft",
            and_(
                Problem.status != "archived",
                Problem.active_test_bundle_id.is_(None),
            ),
        ),
    ]
    if scoped.actor_user.role == Role.TEACHER:
        problem_filters.append(
            or_(
                Problem.visibility == "org_only",
                and_(
                    Problem.visibility == "private",
                    Problem.created_by == scoped.actor_user.id,
                ),
            )
        )

    queue_problems = (
        db.execute(
            select(Problem)
            .options(selectinload(Problem.statements))
            .where(*problem_filters)
            .order_by(Problem.updated_at.desc(), Problem.id.desc())
        )
        .scalars()
        .all()
    )
    draft_count = sum(1 for p in queue_problems if p.status == "draft")
    missing_bundle_count = sum(1 for p in queue_problems if p.active_test_bundle_id is None)
    problem_queue = TeachProblemQueueSummary(
        draft_count=draft_count,
        missing_test_data_count=missing_bundle_count,
        items=[_problem_to_home_item(p) for p in queue_problems[:8]],
    )

    attention_items: list[StudentNeedingAttentionItem] = []
    if scoped_class_ids:
        active_class_ids = [
            c.id
            for c in visible_classes
            if c.id in scoped_class_ids and c.status == ClassStatus.ACTIVE.value
        ]
        target_attention_class_ids = active_class_ids or scoped_class_ids

        enrolled_rows = db.execute(
            select(ClassStudent.class_id, User)
            .join(User, User.id == ClassStudent.student_id)
            .where(
                ClassStudent.org_id == scoped.org_id,
                ClassStudent.class_id.in_(target_attention_class_ids),
                User.org_id == scoped.org_id,
                User.role == Role.STUDENT.value,
                User.status == UserStatus.ACTIVE.value,
            )
            .order_by(ClassStudent.class_id.asc(), User.id.asc())
        ).all()

        student_classes: dict[int, list[int]] = defaultdict(list)
        student_users: dict[int, User] = {}
        for cid, user in enrolled_rows:
            student_classes[user.id].append(cid)
            student_users[user.id] = user

        latest_closed_by_class: dict[int, int] = {}
        for cid in target_attention_class_ids:
            latest_closed_id = db.execute(
                select(AttendanceSession.id)
                .where(
                    AttendanceSession.org_id == scoped.org_id,
                    AttendanceSession.class_id == cid,
                    or_(
                        AttendanceSession.status == AttendanceSessionStatus.CLOSED.value,
                        AttendanceSession.late_until <= effective_now,
                    ),
                )
                .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if latest_closed_id is not None:
                latest_closed_by_class[cid] = int(latest_closed_id)

        absent_in_latest: dict[int, tuple[int, int]] = {}
        if latest_closed_by_class:
            session_to_class = {sess_id: cid for cid, sess_id in latest_closed_by_class.items()}
            absent_rows = db.execute(
                select(AttendanceRecord.student_id, AttendanceRecord.session_id)
                .where(
                    AttendanceRecord.session_id.in_(list(latest_closed_by_class.values())),
                    AttendanceRecord.status == AttendanceRecordStatus.ABSENT.value,
                )
                .order_by(AttendanceRecord.session_id.desc(), AttendanceRecord.student_id.asc())
            ).all()
            for sid, sess_id in absent_rows:
                student_id = int(sid)
                session_id = int(sess_id)
                cid = session_to_class[session_id]
                if student_id not in absent_in_latest and cid in student_classes.get(student_id, ()):
                    absent_in_latest[student_id] = (cid, session_id)

        sub_counts = _count_recent_submissions_7d(
            db,
            org_id=scoped.org_id,
            student_ids=list(student_users.keys()),
            start_utc=seven_day_start_utc,
            end_utc=today_end_utc,
        )
        overdue_counts = _count_overdue_incomplete_assignments_by_student(
            db,
            scoped=scoped,
            target_attention_class_ids=target_attention_class_ids,
            selected_class_id=selected_class_id,
            student_classes=student_classes,
            teacher_class_ids=set(visible_class_ids),
            now_utc=effective_now,
        )

        for sid, user in student_users.items():
            recent_subs = sub_counts.get(sid, 0)
            absent_info = absent_in_latest.get(sid)
            is_absent_latest = absent_info is not None
            overdue_asgn_count = overdue_counts.get(sid, 0)
            reasons: list[str] = []
            if is_absent_latest:
                reasons.append("absent_latest_closed_session")
            if overdue_asgn_count > 0:
                reasons.append("overdue_incomplete_assignment")
            if recent_subs == 0:
                reasons.append("no_recent_submissions_7d")
            if not reasons:
                continue

            primary_class_id = absent_info[0] if absent_info is not None else student_classes[sid][0]
            attention_items.append(
                StudentNeedingAttentionItem(
                    student_id=user.id,
                    username=user.username,
                    display_name=user.display_name,
                    class_id=primary_class_id,
                    class_name=class_names.get(primary_class_id, f"Class #{primary_class_id}"),
                    recent_submissions_7d=recent_subs,
                    absent_latest_closed_session=is_absent_latest,
                    latest_closed_session_id=absent_info[1] if absent_info is not None else None,
                    overdue_assignment_count=overdue_asgn_count,
                    reasons=reasons,
                )
            )

        attention_items.sort(
            key=lambda item: (
                0 if item.absent_latest_closed_session else 1,
                0 if item.overdue_assignment_count > 0 else 1,
                -item.overdue_assignment_count,
                item.recent_submissions_7d,
                item.student_id,
            )
        )

    ongoing_assignments = _build_teach_ongoing_assignments(
        db,
        scoped=scoped,
        visible_class_ids=visible_class_ids,
        selected_class_id=selected_class_id,
    )
    active_contests = _build_teach_active_contests(
        db,
        scoped=scoped,
        visible_class_ids=visible_class_ids,
        selected_class_id=selected_class_id,
        now_utc=effective_now,
    )

    return TeachHomeResponse(
        organization=_acting_org_to_response(scoped.org),
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        is_acting_org=scoped.is_acting_org,
        today_local_date=today_local,
        selected_class_id=selected_class_id,
        classes=class_options,
        today_attendance=today_attendance,
        problem_queue=problem_queue,
        students_needing_attention=attention_items,
        ongoing_assignments=ongoing_assignments,
        active_contests=active_contests,
        server_time_utc=effective_now,
    )


def build_org_home(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    now_utc: dt.datetime | None = None,
) -> OrgHomeResponse:
    effective_now = _naive_utc(now_utc)
    today_local = resolve_local_date(effective_now, scoped.org.timezone)
    today_start_utc, today_end_utc = local_day_bounds_utc(today_local, scoped.org.timezone)

    user_rows = db.execute(
        select(User.role, User.status, func.count(User.id))
        .where(User.org_id == scoped.org_id)
        .group_by(User.role, User.status)
    ).all()
    member_count = 0
    active_teacher_count = 0
    total_teacher_count = 0
    active_student_count = 0
    total_student_count = 0
    for role, status, cnt in user_rows:
        count = int(cnt)
        member_count += count
        if role == Role.TEACHER.value:
            total_teacher_count += count
            if status == UserStatus.ACTIVE.value:
                active_teacher_count += count
        elif role == Role.STUDENT.value:
            total_student_count += count
            if status == UserStatus.ACTIVE.value:
                active_student_count += count

    class_rows = db.execute(
        select(Classroom.id, Classroom.name, Classroom.status).where(
            Classroom.org_id == scoped.org_id
        )
    ).all()
    class_names = {int(cid): cname for cid, cname, _ in class_rows}
    total_class_count = len(class_rows)
    active_class_count = sum(1 for _, _, st in class_rows if st == ClassStatus.ACTIVE.value)

    total_sessions = int(
        db.execute(
            select(func.count(AttendanceSession.id)).where(
                AttendanceSession.org_id == scoped.org_id
            )
        ).scalar_one()
    )
    open_sessions = int(
        db.execute(
            select(func.count(AttendanceSession.id)).where(
                AttendanceSession.org_id == scoped.org_id,
                AttendanceSession.status == AttendanceSessionStatus.OPEN.value,
                AttendanceSession.late_until >= effective_now,
            )
        ).scalar_one()
    )
    sessions_today = int(
        db.execute(
            select(func.count(AttendanceSession.id)).where(
                AttendanceSession.org_id == scoped.org_id,
                AttendanceSession.opens_at >= today_start_utc,
                AttendanceSession.opens_at < today_end_utc,
            )
        ).scalar_one()
    )

    record_counts = db.execute(
        select(AttendanceRecord.status, func.count(AttendanceRecord.id))
        .where(AttendanceRecord.org_id == scoped.org_id)
        .group_by(AttendanceRecord.status)
    ).all()
    present_count = 0
    late_count = 0
    excused_count = 0
    absent_count = 0
    for st, cnt in record_counts:
        if st == AttendanceRecordStatus.PRESENT.value:
            present_count = int(cnt)
        elif st == AttendanceRecordStatus.LATE.value:
            late_count = int(cnt)
        elif st == AttendanceRecordStatus.EXCUSED.value:
            excused_count = int(cnt)
        elif st == AttendanceRecordStatus.ABSENT.value:
            absent_count = int(cnt)

    recent_sessions = (
        db.execute(
            select(AttendanceSession)
            .where(AttendanceSession.org_id == scoped.org_id)
            .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )

    active_assignments_count = int(
        db.execute(
            select(func.count(Assignment.id)).where(
                Assignment.org_id == scoped.org_id,
                Assignment.status == AssignmentStatus.PUBLISHED.value,
            )
        ).scalar_one()
    )
    contest_rows = db.execute(
        select(Contest.status, Contest.start_at, Contest.end_at).where(
            Contest.org_id == scoped.org_id
        )
    ).all()
    active_contests_count = 0
    running_contests_count = 0
    finalized_contests_count = 0
    for c_status, c_start, c_end in contest_rows:
        if c_status == ContestStatus.FINALIZED.value:
            finalized_contests_count += 1
        phase = derive_effective_contest_phase(
            status=c_status,
            start_at=c_start,
            end_at=c_end,
            now_utc=effective_now,
        )
        if phase == EffectiveContestPhase.RUNNING:
            running_contests_count += 1
            active_contests_count += 1
        elif phase == EffectiveContestPhase.SCHEDULED:
            active_contests_count += 1

    return OrgHomeResponse(
        organization=_acting_org_to_response(scoped.org),
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        is_acting_org=scoped.is_acting_org,
        member_count=member_count,
        active_class_count=active_class_count,
        total_class_count=total_class_count,
        active_teacher_count=active_teacher_count,
        total_teacher_count=total_teacher_count,
        active_student_count=active_student_count,
        total_student_count=total_student_count,
        attendance_summary=OrgAttendanceSummary(
            total_sessions=total_sessions,
            open_sessions=open_sessions,
            sessions_today=sessions_today,
            present_count=present_count,
            late_count=late_count,
            excused_count=excused_count,
            absent_count=absent_count,
            attendance_rate=compute_attendance_rate(
                present=present_count,
                late=late_count,
                excused=excused_count,
                absent=absent_count,
            ),
            recent_sessions=_build_session_items(db, recent_sessions, class_names, effective_now),
        ),
        active_assignments_count=active_assignments_count,
        active_contests_count=active_contests_count,
        running_contests_count=running_contests_count,
        finalized_contests_count=finalized_contests_count,
    )


def build_admin_home(
    db: Session,
    *,
    ctx: AuthContext,
    secrets_to_redact: Sequence[str] = (),
    judge_base_url: str | None = None,
) -> AdminHomeResponse:
    total_orgs = int(db.execute(select(func.count(Organization.id))).scalar_one())
    active_orgs = int(
        db.execute(
            select(func.count(Organization.id)).where(Organization.status == OrgStatus.ACTIVE.value)
        ).scalar_one()
    )
    user_count = int(db.execute(select(func.count(User.id))).scalar_one())
    total_problems = int(db.execute(select(func.count(Problem.id))).scalar_one())
    platform_public_problems = int(
        db.execute(
            select(func.count(Problem.id)).where(Problem.visibility == "platform_public")
        ).scalar_one()
    )
    published_platform_public = int(
        db.execute(
            select(func.count(Problem.id)).where(
                Problem.visibility == "platform_public",
                Problem.status == "published",
            )
        ).scalar_one()
    )

    judge_status = probe_judge_engine(
        base_url=judge_base_url,
        secrets_to_redact=secrets_to_redact,
    )

    return AdminHomeResponse(
        actor_user_id=ctx.actor_user.id,
        acting_org=_acting_org_to_response(ctx.acting_org) if ctx.acting_org is not None else None,
        active_organization_count=active_orgs,
        total_organization_count=total_orgs,
        user_count=user_count,
        platform_public_problem_count=platform_public_problems,
        published_platform_public_problem_count=published_platform_public,
        total_problem_count=total_problems,
        judge_engine=judge_status,
    )


def build_home_activity(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    now_utc: dt.datetime,
    live: bool,
    community: bool,
    moderation: bool,
) -> HomeActivity:
    classes = None
    if live:
        classes = [
            HomeLiveClass(
                public_id=session.public_id, class_id=session.class_id, class_name=name, title=session.title
            )
            for session, name in visible_active_live_classes(db, ctx=scoped.auth, now_utc=now_utc)
        ]

    highlights = None
    if community:
        threads = list_discussion_threads(
            db, scoped=scoped, now_utc=now_utc, homepage_highlights=True, page_size=3
        )
        templates = list_code_templates(
            db, scoped=scoped, now_utc=now_utc, visibility="org_shared", page_size=3
        )
        moderation_count = None
        if moderation and scoped.auth.has_role_at_least(Role.ORG_ADMIN):
            moderation_count = db.execute(
                select(func.count(ModerationLog.id)).where(ModerationLog.org_id == scoped.org_id)
            ).scalar_one()
        highlights = HomeCommunity(
            discussions=[HomeHighlight(id=t.id, title=t.title) for t in threads.items],
            templates=[HomeHighlight(id=t.id, title=t.title) for t in templates.items],
            discussion_count=threads.total,
            shared_template_count=templates.total,
            moderation_count=moderation_count,
        )
    return HomeActivity(live_classes=classes, community=highlights)
