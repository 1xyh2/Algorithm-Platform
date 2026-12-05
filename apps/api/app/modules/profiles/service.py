from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from redis import Redis
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.attendance import AttendanceRecord, AttendanceSession, UserDailyCheckin
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.contest import Contest, ContestParticipant
from app.models.org_user import Organization, User, utc_now
from app.models.problem import Problem, ProblemStatement, ProblemTopicTag, TopicTag
from app.models.submission import Submission, UserProblemStatus
from app.modules.assignments.progress import compute_student_assignment_progress_summaries
from app.modules.attendance.domain import (
    AttendanceRecordStatus,
    compute_daily_checkin_streak,
    local_day_bounds_utc,
    resolve_local_date,
    resolve_timezone,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import (
    hash_password,
    validate_password_policy,
    verify_password,
)
from app.modules.auth.schemas import UserSummaryResponse
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.contests.exam import parse_proctor_alerts
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)
from app.modules.contests.scoring import (
    ContestStatus,
    EnrollmentMode,
    ParticipationStatus,
    should_mask_oi_submission,
)
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.validators import validate_preferred_language
from app.modules.problems.service import (
    can_view_problem,
    resolve_submission_problem_title,
)
from app.modules.profiles.cache import (
    PROFILE_ANALYTICS_CACHE_TTL_SECONDS,
    invalidate_profile_analytics_cache,
    invalidate_profile_analytics_cache_many,
    read_profile_analytics_cache,
    write_profile_analytics_cache_if_version_matches,
)
from app.modules.profiles.domain import (
    HEATMAP_WINDOW_DAYS,
    AttendanceEntryData,
    AttendanceSummaryStats,
    ClassAttendanceSummaryStats,
    ClassSeed,
    CsvRecentSubmissionRow,
    RawContestParticipationData,
    RawExamProctorAlertData,
    TopicMasteryCount,
    TopicTagNode,
    build_heatmap_365d,
    iter_student_summary_report_csv,
    project_contest_history_and_trend,
    project_exam_proctor_alerts,
    roll_up_topic_tag_mastery,
    safe_csv_filename_slug,
    summarize_attendance_entries,
    validate_avatar_url,
    validate_bio,
)
from app.modules.profiles.schemas import (
    ProfileAnalyticsResponse,
    ProfileAssignmentProgressItem,
    ProfileAttendanceCalendarItem,
    ProfileAttendanceCounts,
    ProfileAttendanceOverview,
    ProfileClassAttendanceSummary,
    ProfileClassRef,
    ProfileContestHistoryItem,
    ProfileDailyCheckinBadge,
    ProfileDifficultyBreakdown,
    ProfileExamProctorAlertItem,
    ProfilePercentileTrendPoint,
    ProfilePracticeOverview,
    ProfileRecentSubmissionItem,
    ProfileTopicMasteryItem,
    SelfProfileUpdateRequest,
)

logger = logging.getLogger(__name__)

_CACHE_SCHEMA_VERSION = 4
_RECENT_SUBMISSIONS_LIMIT = 20
_PROCTOR_ALERTS_LIMIT = 50


def _choose_problem_title(statements: Sequence[ProblemStatement], fallback_code: str) -> str:
    if not statements:
        return fallback_code
    for stmt in statements:
        if stmt.lang == "zh":
            return stmt.title
    return statements[0].title


def _naive_utc(value: dt.datetime | None = None) -> dt.datetime:
    if value is None:
        return utc_now()
    if value.tzinfo is None:
        return value
    return value.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _can_viewer_view_problem_statement(ctx: AuthContext, problem: Problem | None) -> bool:
    if problem is None:
        return False
    return can_view_problem(ctx, problem)


def _can_viewer_view_submission_detail(
    ctx: AuthContext,
    *,
    submission_org_id: int | None,
    submission_user_id: int,
    problem: Problem | None,
) -> bool:
    if ctx.is_super_admin:
        if ctx.is_acting_org:
            return (
                submission_org_id == ctx.effective_org_id
                or submission_user_id == ctx.actor_user.id
            )
        return True

    role = ctx.actor_user.role
    if role == Role.STUDENT:
        return (
            submission_user_id == ctx.actor_user.id
            and submission_org_id == ctx.actor_user.org_id
        )

    if submission_org_id is None or submission_org_id != ctx.effective_org_id:
        return False

    if role == Role.ORG_ADMIN:
        return True

    if (
        submission_user_id != ctx.actor_user.id
        and problem is not None
        and problem.visibility == "private"
        and problem.created_by != ctx.actor_user.id
    ):
        return False
    return True


def _can_viewer_access_contest_proctor_data(
    ctx: AuthContext,
    contest: Contest | None,
    *,
    teacher_class_ids: set[int] | None,
    target_student_class_ids: set[int] | None = None,
) -> bool:
    if contest is None:
        return False
    role = ctx.actor_user.role
    if role == Role.STUDENT:
        return False
    if ctx.is_super_admin:
        if ctx.is_acting_org and contest.org_id != ctx.effective_org_id:
            return False
        return True
    if contest.org_id != ctx.effective_org_id:
        return False
    if role == Role.ORG_ADMIN:
        return True
    if role != Role.TEACHER:
        return False

    allowed_classes = teacher_class_ids or set()
    target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
    is_creator = contest.created_by == ctx.actor_user.id
    if target_class_ids:
        shared_target_classes = target_class_ids & allowed_classes
        if not shared_target_classes:
            return False
        if target_class_ids.issubset(allowed_classes):
            return True
        student_classes = target_student_class_ids or set()
        return bool(shared_target_classes & student_classes)
    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        return is_creator and contest.status == ContestStatus.DRAFT.value
    if is_creator:
        return True
    if (
        contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value
        and contest.status != ContestStatus.DRAFT.value
    ):
        return True
    return False


@dataclass(frozen=True)
class ResolvedProfileAccess:
    target: User
    is_self: bool
    can_manage: bool
    allowed_class_ids: set[int] | None
    selected_class_id: int | None


def _resolve_profile_access(
    db: Session,
    ctx: AuthContext,
    username: str,
    *,
    class_id: int | None = None,
) -> ResolvedProfileAccess:
    clean_username = username.strip()
    if not clean_username:
        raise ApiError(404, "PROFILE_NOT_FOUND", "Profile not found")

    target = db.execute(select(User).where(User.username == clean_username)).scalar_one_or_none()
    if target is None:
        raise ApiError(404, "PROFILE_NOT_FOUND", "Profile not found")

    is_self = target.id == ctx.actor_user.id

    if ctx.is_super_admin:
        if ctx.is_acting_org and not is_self and target.org_id != ctx.effective_org_id:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Profile not found")
    else:
        if target.org_id is None or target.org_id != ctx.effective_org_id:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Profile not found")

    allowed_class_ids: set[int] | None = None
    teacher_class_ids: set[int] = set()

    if ctx.actor_user.role == Role.STUDENT:
        if not is_self:
            raise ApiError(403, "FORBIDDEN", "Students may only view their own profile")
    elif ctx.actor_user.role == Role.TEACHER:
        teacher_class_ids = set(
            db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.org_id == ctx.effective_org_id,
                    ClassTeacher.teacher_id == ctx.actor_user.id,
                )
            )
            .scalars()
            .all()
        )
        allowed_class_ids = teacher_class_ids
        if not is_self:
            if target.role != Role.STUDENT.value or not teacher_class_ids:
                raise ApiError(
                    403,
                    "FORBIDDEN",
                    "Teachers may only view profiles of students enrolled in their assigned classes",
                )
            shared_class = db.execute(
                select(ClassStudent.class_id)
                .where(
                    ClassStudent.org_id == ctx.effective_org_id,
                    ClassStudent.student_id == target.id,
                    ClassStudent.class_id.in_(teacher_class_ids),
                )
                .limit(1)
            ).scalar_one_or_none()
            if shared_class is None:
                raise ApiError(
                    403,
                    "FORBIDDEN",
                    "Student is not enrolled in any of your assigned classes",
                )

    if class_id is not None:
        cls = db.get(Classroom, class_id)
        if cls is None or target.org_id is None or cls.org_id != target.org_id:
            raise ApiError(404, "NOT_FOUND", "Class not found")
        if (not ctx.is_super_admin or ctx.is_acting_org) and cls.org_id != ctx.effective_org_id:
            raise ApiError(404, "NOT_FOUND", "Class not found")
        if ctx.actor_user.role == Role.TEACHER and cls.id not in teacher_class_ids:
            raise ApiError(403, "FORBIDDEN", "You are not assigned to this class")
        if ctx.actor_user.role == Role.STUDENT:
            enrolled = db.get(ClassStudent, (cls.id, target.id)) is not None
            if not enrolled:
                has_attendance = (
                    db.execute(
                        select(AttendanceRecord.id)
                        .join(
                            AttendanceSession,
                            AttendanceSession.id == AttendanceRecord.session_id,
                        )
                        .where(
                            AttendanceRecord.student_id == target.id,
                            AttendanceSession.class_id == cls.id,
                            AttendanceSession.org_id == target.org_id,
                        )
                        .limit(1)
                    ).scalar_one_or_none()
                    is not None
                )
                if not has_attendance:
                    raise ApiError(403, "FORBIDDEN", "You are not enrolled in this class")

    can_manage = (
        not is_self
        and target.role == Role.STUDENT.value
        and ctx.has_role_at_least(Role.TEACHER)
    )
    return ResolvedProfileAccess(
        target=target,
        is_self=is_self,
        can_manage=can_manage,
        allowed_class_ids=allowed_class_ids,
        selected_class_id=class_id,
    )


def _compute_base_profile_snapshot(
    db: Session,
    target: User,
    *,
    now_utc: dt.datetime,
) -> dict[str, Any]:
    org: Organization | None = (
        db.get(Organization, target.org_id) if target.org_id is not None else None
    )
    org_name = org.name if org is not None else None
    org_timezone, _ = resolve_timezone(org.timezone if org is not None else None)
    today_local = resolve_local_date(now_utc, org_timezone)

    enrolled_classes: list[dict[str, Any]] = []
    if target.org_id is not None:
        if target.role == Role.STUDENT.value:
            cls_rows = db.execute(
                select(Classroom.id, Classroom.name, Classroom.status)
                .join(ClassStudent, ClassStudent.class_id == Classroom.id)
                .where(
                    ClassStudent.org_id == target.org_id,
                    ClassStudent.student_id == target.id,
                    Classroom.org_id == target.org_id,
                )
                .order_by(Classroom.id.asc())
            ).all()
        else:
            cls_rows = db.execute(
                select(Classroom.id, Classroom.name, Classroom.status)
                .join(ClassTeacher, ClassTeacher.class_id == Classroom.id)
                .where(
                    ClassTeacher.org_id == target.org_id,
                    ClassTeacher.teacher_id == target.id,
                    Classroom.org_id == target.org_id,
                )
                .order_by(Classroom.id.asc())
            ).all()
        enrolled_classes = [
            {"id": int(cid), "name": str(cname), "status": str(cstatus)}
            for cid, cname, cstatus in cls_rows
        ]

    attendance_entries: list[dict[str, Any]] = []
    if target.org_id is not None:
        att_rows = db.execute(
            select(AttendanceRecord, AttendanceSession, Classroom.name)
            .join(AttendanceSession, AttendanceSession.id == AttendanceRecord.session_id)
            .join(Classroom, Classroom.id == AttendanceSession.class_id)
            .where(
                AttendanceRecord.student_id == target.id,
                AttendanceRecord.org_id == target.org_id,
                AttendanceSession.org_id == target.org_id,
            )
            .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
        ).all()
        for rec, sess, class_name in att_rows:
            local_day = resolve_local_date(sess.opens_at, org_timezone)
            attendance_entries.append(
                {
                    "session_id": int(sess.id),
                    "class_id": int(sess.class_id),
                    "class_name": str(class_name),
                    "session_title": sess.title,
                    "local_date": local_day.isoformat(),
                    "opens_at": sess.opens_at.isoformat(),
                    "status": str(rec.status),
                    "checked_in_at": (
                        rec.checked_in_at.isoformat() if rec.checked_in_at is not None else None
                    ),
                    "note": rec.note,
                }
            )

    status_rows = db.execute(
        select(UserProblemStatus.problem_id, UserProblemStatus.status, Problem.difficulty)
        .join(Problem, Problem.id == UserProblemStatus.problem_id)
        .where(UserProblemStatus.user_id == target.id)
    ).all()

    distinct_ac_ids: list[int] = []
    attempted_count = 0
    difficulty_counts = {"easy": 0, "medium": 0, "hard": 0}
    for prob_id, st, diff in status_rows:
        if st == "ac":
            distinct_ac_ids.append(int(prob_id))
            if diff in difficulty_counts:
                difficulty_counts[diff] += 1
        elif st == "attempted":
            attempted_count += 1

    topic_mastery: list[dict[str, Any]] = []
    if distinct_ac_ids:
        all_tags = db.execute(select(TopicTag)).scalars().all()
        tag_nodes = [
            TopicTagNode(
                id=int(tag.id),
                parent_id=int(tag.parent_id) if tag.parent_id is not None else None,
                slug=tag.slug,
                name=tag.name,
                sort_order=int(tag.sort_order),
            )
            for tag in all_tags
        ]
        pair_rows = db.execute(
            select(ProblemTopicTag.problem_id, ProblemTopicTag.tag_id).where(
                ProblemTopicTag.problem_id.in_(distinct_ac_ids)
            )
        ).all()
        pairs = [(int(pid), int(tid)) for pid, tid in pair_rows]
        rolled_up = roll_up_topic_tag_mastery(tag_nodes, pairs)
        topic_mastery = [
            {
                "category_id": item.category_id,
                "slug": item.slug,
                "name": item.name,
                "solved_count": item.solved_count,
            }
            for item in rolled_up
        ]

    heatmap_start_local = today_local - dt.timedelta(days=HEATMAP_WINDOW_DAYS - 1)
    heatmap_start_utc, _ = local_day_bounds_utc(heatmap_start_local, org_timezone)
    _, heatmap_end_utc = local_day_bounds_utc(today_local, org_timezone)

    unfinalized_contest_ids = get_unfinalized_contest_ids(db, org_id=target.org_id)
    heatmap_filters: list[Any] = [
        Submission.user_id == target.id,
        Submission.created_at >= heatmap_start_utc,
        Submission.created_at < heatmap_end_utc,
        or_(Submission.verdict.is_(None), Submission.verdict != "SE"),
    ]
    heatmap_exclusion = active_contest_submission_exclusion_clause(unfinalized_contest_ids)
    if heatmap_exclusion is not None:
        heatmap_filters.append(heatmap_exclusion)

    sub_ts_rows = (
        db.execute(select(Submission.created_at).where(*heatmap_filters))
        .scalars()
        .all()
    )
    heatmap_map, start_date, end_date, total_subs_365d = build_heatmap_365d(
        sub_ts_rows,
        timezone_name=org_timezone,
        today_local=today_local,
    )

    checkin_dates = (
        db.execute(
            select(UserDailyCheckin.checkin_date)
            .where(UserDailyCheckin.user_id == target.id)
            .order_by(UserDailyCheckin.checkin_date.desc())
        )
        .scalars()
        .all()
    )
    current_streak, checked_in_today = compute_daily_checkin_streak(checkin_dates, today_local)

    recent_rows = (
        db.execute(
            select(Submission)
            .options(selectinload(Submission.problem).selectinload(Problem.statements))
            .where(Submission.user_id == target.id)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(_RECENT_SUBMISSIONS_LIMIT)
        )
        .scalars()
        .all()
    )

    recent_submissions: list[dict[str, Any]] = []
    for sub in recent_rows:
        prob = sub.problem
        prob_code = prob.problem_code if prob is not None else f"#{sub.problem_id}"
        prob_title = (
            _choose_problem_title(prob.statements, prob_code) if prob is not None else prob_code
        )
        recent_submissions.append(
            {
                "submission_id": int(sub.id),
                "org_id": int(sub.org_id) if sub.org_id is not None else None,
                "user_id": int(sub.user_id),
                "context_type": sub.context_type,
                "context_id": int(sub.context_id) if sub.context_id is not None else None,
                "problem_id": int(sub.problem_id),
                "problem_code": prob_code,
                "problem_title": prob_title,
                "problem_status": prob.status if prob is not None else "archived",
                "problem_visibility": prob.visibility if prob is not None else "private",
                "language": sub.language,
                "status": sub.status,
                "verdict": sub.verdict,
                "raw_score": sub.raw_score,
                "max_score": sub.max_score,
                "time_ms": sub.time_ms,
                "memory_kb": sub.memory_kb,
                "passed_cases": int(sub.passed_cases),
                "total_cases": int(sub.total_cases),
                "created_at": sub.created_at.isoformat(),
            }
        )

    contest_history_raw: list[dict[str, Any]] = []
    exam_proctor_alerts_raw: list[dict[str, Any]] = []
    if target.org_id is not None:
        cp_rows = db.execute(
            select(ContestParticipant, Contest)
            .join(Contest, Contest.id == ContestParticipant.contest_id)
            .where(
                ContestParticipant.user_id == target.id,
                ContestParticipant.org_id == target.org_id,
                Contest.org_id == target.org_id,
                Contest.status != ContestStatus.DRAFT.value,
            )
            .order_by(Contest.start_at.desc(), Contest.id.desc())
        ).all()
        for part, contest in cp_rows:
            parsed_alerts = parse_proctor_alerts(part.proctor_alerts_json)
            for alert in parsed_alerts:
                exam_proctor_alerts_raw.append(
                    {
                        "contest_id": int(contest.id),
                        "contest_title": contest.title,
                        "switched_at": alert["switched_at"],
                        "old_ip": alert["old_ip"],
                        "new_ip": alert["new_ip"],
                        "acknowledged_by": alert["acknowledged_by"],
                        "acknowledged_at": alert["acknowledged_at"],
                    }
                )

            if (
                contest.status == ContestStatus.FINALIZED.value
                and bool(part.is_finalized)
                and part.participation_status != ParticipationStatus.ABSENT.value
                and int(part.submission_count) >= 1
                and part.final_rank is not None
            ):
                contest_history_raw.append(
                    {
                        "contest_id": int(contest.id),
                        "title": contest.title,
                        "scoring_mode": str(contest.scoring_mode),
                        "start_at": contest.start_at.isoformat(),
                        "final_score": (
                            int(part.final_score)
                            if part.final_score is not None
                            else int(part.score)
                        ),
                        "solved_count": int(part.solved_count),
                        "penalty": int(part.penalty),
                        "final_rank": int(part.final_rank),
                        "total_participants": int(part.total_participants or 0),
                        "is_exam_mode": bool(contest.is_exam_mode),
                        "disclose_exam_rank_to_students": bool(
                            contest.disclose_exam_rank_to_students
                        ),
                        "proctor_alert_count": len(parsed_alerts),
                    }
                )

        exam_proctor_alerts_raw.sort(
            key=lambda item: (str(item["switched_at"]), int(item["contest_id"])),
            reverse=True,
        )
        exam_proctor_alerts_raw = exam_proctor_alerts_raw[:_PROCTOR_ALERTS_LIMIT]

    return {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "user_id": int(target.id),
        "username": target.username,
        "display_name": target.display_name,
        "role": target.role,
        "status": target.status,
        "org_id": int(target.org_id) if target.org_id is not None else None,
        "org_name": org_name,
        "org_timezone": org_timezone,
        "avatar_url": target.avatar_url,
        "preferred_language": target.preferred_language,
        "bio": target.bio,
        "enrolled_classes": enrolled_classes,
        "attendance_entries": attendance_entries,
        "distinct_ac_count": len(distinct_ac_ids),
        "attempted_count": attempted_count,
        "difficulty_breakdown": difficulty_counts,
        "heatmap_365d": heatmap_map,
        "heatmap_start_date": start_date.isoformat(),
        "heatmap_end_date": end_date.isoformat(),
        "total_submissions_365d": total_subs_365d,
        "topic_tag_mastery": topic_mastery,
        "daily_checkin_badge": {
            "total_days": len(checkin_dates),
            "current_streak": current_streak,
            "checked_in_today": checked_in_today,
            "last_checkin_date": checkin_dates[0].isoformat() if checkin_dates else None,
        },
        "recent_submissions": recent_submissions,
        "contest_history_raw": contest_history_raw,
        "exam_proctor_alerts_raw": exam_proctor_alerts_raw,
    }


def _load_or_compute_base_snapshot(
    db: Session,
    target: User,
    *,
    redis_cache: Redis | None,
    now_utc: dt.datetime,
) -> tuple[dict[str, Any], bool]:
    target_id = int(target.id)
    expected_version, raw = read_profile_analytics_cache(redis_cache, target_id)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            if (
                isinstance(parsed, dict)
                and parsed.get("schema_version") == _CACHE_SCHEMA_VERSION
                and parsed.get("user_id") == target_id
            ):
                return parsed, True
        except Exception:
            logger.warning(
                "failed to decode profile analytics cache payload; recomputing from MySQL",
                extra={"user_id": target_id},
            )

    effective_target = target
    bind = db.get_bind()
    if (
        bind is not None
        and bind.dialect.name == "mysql"
        and not db.new
        and not db.dirty
        and not db.deleted
    ):
        db.rollback()
        reloaded = db.get(User, target_id)
        if reloaded is not None:
            effective_target = reloaded

    snapshot = _compute_base_profile_snapshot(db, effective_target, now_utc=now_utc)
    if redis_cache is not None and expected_version is not None:
        encoded = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False)
        write_profile_analytics_cache_if_version_matches(
            redis_cache,
            target_id,
            expected_version=expected_version,
            payload=encoded,
            ttl_seconds=PROFILE_ANALYTICS_CACHE_TTL_SECONDS,
        )
    return snapshot, False


def _project_snapshot_for_viewer(
    db: Session,
    ctx: AuthContext,
    access: ResolvedProfileAccess,
    snapshot: dict[str, Any],
    *,
    now_utc: dt.datetime,
) -> ProfileAnalyticsResponse:
    enrolled_seeds = [
        ClassSeed(id=int(c["id"]), name=str(c["name"]), status=str(c["status"]))
        for c in snapshot.get("enrolled_classes", [])
    ]
    if access.allowed_class_ids is not None:
        visible_enrolled = [c for c in enrolled_seeds if c.id in access.allowed_class_ids]
    else:
        visible_enrolled = enrolled_seeds

    att_entries = [
        AttendanceEntryData(
            session_id=int(e["session_id"]),
            class_id=int(e["class_id"]),
            class_name=str(e["class_name"]),
            session_title=e.get("session_title"),
            local_date=str(e["local_date"]),
            opens_at=str(e["opens_at"]),
            status=str(e["status"]),
            checked_in_at=e.get("checked_in_at"),
            note=e.get("note"),
        )
        for e in snapshot.get("attendance_entries", [])
    ]
    overall_stats, by_class_stats, calendar_entries = summarize_attendance_entries(
        att_entries,
        enrolled_seeds,
        allowed_class_ids=access.allowed_class_ids,
        selected_class_id=access.selected_class_id,
    )

    raw_recent = snapshot.get("recent_submissions", [])
    recent_problem_ids = list(
        dict.fromkeys(int(item["problem_id"]) for item in raw_recent if "problem_id" in item)
    )
    live_problems: dict[int, Problem] = {}
    if recent_problem_ids:
        prob_rows = (
            db.execute(select(Problem).where(Problem.id.in_(recent_problem_ids))).scalars().all()
        )
        live_problems = {int(p.id): p for p in prob_rows}

    raw_contest_history = snapshot.get("contest_history_raw", [])
    raw_proctor_alerts = snapshot.get("exam_proctor_alerts_raw", [])
    all_contest_ids = list(
        dict.fromkeys(
            [
                int(item["context_id"])
                for item in raw_recent
                if item.get("context_type") == "contest" and item.get("context_id") is not None
            ]
            + [int(row["contest_id"]) for row in raw_contest_history if "contest_id" in row]
            + [int(a["contest_id"]) for a in raw_proctor_alerts if "contest_id" in a]
        )
    )
    live_contests: dict[int, Contest] = {}
    if all_contest_ids:
        contest_rows = (
            db.execute(
                select(Contest)
                .options(selectinload(Contest.target_classes))
                .where(Contest.id.in_(all_contest_ids))
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        live_contests = {int(c.id): c for c in contest_rows}

    recent_items: list[ProfileRecentSubmissionItem] = []
    for item in raw_recent:
        pid = int(item["problem_id"])
        live_prob = live_problems.get(pid)
        live_visibility = (
            live_prob.visibility if live_prob is not None else str(item["problem_visibility"])
        )
        live_status = live_prob.status if live_prob is not None else str(item["problem_status"])
        can_view_stmt = _can_viewer_view_problem_statement(ctx, live_prob)
        can_view_detail = _can_viewer_view_submission_detail(
            ctx,
            submission_org_id=item.get("org_id"),
            submission_user_id=int(item["user_id"]),
            problem=live_prob,
        )
        title = resolve_submission_problem_title(
            str(item["problem_title"]),
            can_view_statement=can_view_stmt,
        )
        contest_id = item.get("context_id") if item.get("context_type") == "contest" else None
        contest = live_contests.get(int(contest_id)) if contest_id is not None else None
        is_oi_blind = contest is not None and should_mask_oi_submission(
            contest,
            actor_role=ctx.actor_user.role,
            now_utc=now_utc,
        )
        recent_items.append(
            ProfileRecentSubmissionItem(
                submission_id=int(item["submission_id"]),
                problem_id=pid,
                problem_code=str(item["problem_code"]),
                problem_title=title,
                problem_status=live_status,
                problem_visibility=live_visibility,
                can_view_problem_statement=can_view_stmt,
                can_view_submission_detail=can_view_detail,
                language=str(item["language"]),
                status=str(item["status"]),
                verdict=None if is_oi_blind else item.get("verdict"),
                raw_score=None if is_oi_blind else item.get("raw_score"),
                max_score=None if is_oi_blind else item.get("max_score"),
                time_ms=None if is_oi_blind else item.get("time_ms"),
                memory_kb=None if is_oi_blind else item.get("memory_kb"),
                passed_cases=0 if is_oi_blind else int(item.get("passed_cases", 0)),
                total_cases=0 if is_oi_blind else int(item.get("total_cases", 0)),
                created_at=dt.datetime.fromisoformat(str(item["created_at"])),
            )
        )

    viewer_is_student = ctx.actor_user.role == Role.STUDENT
    authorized_contest_ids: set[int] | None = None
    if not viewer_is_student:
        target_student_class_ids: set[int] = set()
        if ctx.actor_user.role == Role.TEACHER and snapshot.get("org_id") is not None:
            target_student_class_ids = {
                int(cid)
                for cid in db.execute(
                    select(ClassStudent.class_id).where(
                        ClassStudent.org_id == int(snapshot["org_id"]),
                        ClassStudent.student_id == int(snapshot["user_id"]),
                    )
                )
                .scalars()
                .all()
            }
        authorized_contest_ids = {
            cid
            for cid, contest_obj in live_contests.items()
            if _can_viewer_access_contest_proctor_data(
                ctx,
                contest_obj,
                teacher_class_ids=access.allowed_class_ids,
                target_student_class_ids=target_student_class_ids,
            )
        }

    raw_contest_entries: list[RawContestParticipationData] = []
    for row in raw_contest_history:
        cid = int(row["contest_id"])
        live_contest = live_contests.get(cid)
        raw_contest_entries.append(
            RawContestParticipationData(
                contest_id=cid,
                title=str(row["title"]),
                scoring_mode=str(row["scoring_mode"]),
                start_at=str(row["start_at"]),
                final_score=int(row["final_score"]),
                solved_count=int(row["solved_count"]),
                penalty=int(row["penalty"]),
                final_rank=int(row["final_rank"]),
                total_participants=int(row["total_participants"]),
                is_exam_mode=(
                    bool(live_contest.is_exam_mode)
                    if live_contest is not None
                    else bool(row.get("is_exam_mode", False))
                ),
                disclose_exam_rank_to_students=(
                    bool(live_contest.disclose_exam_rank_to_students)
                    if live_contest is not None
                    else False
                ),
                proctor_alert_count=int(row.get("proctor_alert_count", 0)),
            )
        )
    projected_history, projected_trend = project_contest_history_and_trend(
        raw_contest_entries,
        viewer_is_student=viewer_is_student,
        authorized_contest_ids=authorized_contest_ids,
    )
    contest_history_items = [
        ProfileContestHistoryItem(
            contest_id=item.contest_id,
            title=item.title,
            scoring_mode=item.scoring_mode,
            start_at=dt.datetime.fromisoformat(item.start_at),
            final_score=item.final_score,
            solved_count=item.solved_count,
            penalty=item.penalty,
            final_rank=item.final_rank,
            total_participants=item.total_participants,
            percentile=item.percentile,
            is_exam_mode=item.is_exam_mode,
            rank_hidden=item.rank_hidden,
            proctor_alert_count=item.proctor_alert_count,
        )
        for item in projected_history
    ]
    percentile_trend_items = [
        ProfilePercentileTrendPoint(
            contest_id=pt.contest_id,
            title=pt.title,
            start_at=dt.datetime.fromisoformat(pt.start_at),
            final_rank=pt.final_rank,
            total_participants=pt.total_participants,
            percentile=pt.percentile,
        )
        for pt in projected_trend
    ]

    raw_alert_entries = [
        RawExamProctorAlertData(
            contest_id=int(a["contest_id"]),
            contest_title=str(a["contest_title"]),
            switched_at=str(a["switched_at"]),
            old_ip=a.get("old_ip"),
            new_ip=a.get("new_ip"),
            acknowledged_by=(
                int(a["acknowledged_by"]) if a.get("acknowledged_by") is not None else None
            ),
            acknowledged_at=(
                str(a["acknowledged_at"]) if a.get("acknowledged_at") is not None else None
            ),
        )
        for a in raw_proctor_alerts
    ]
    projected_alerts = project_exam_proctor_alerts(
        raw_alert_entries,
        viewer_is_student=viewer_is_student,
        authorized_contest_ids=authorized_contest_ids,
    )
    exam_proctor_alert_items: list[ProfileExamProctorAlertItem] | None = (
        None
        if projected_alerts is None
        else [
            ProfileExamProctorAlertItem(
                contest_id=a.contest_id,
                contest_title=a.contest_title,
                switched_at=a.switched_at,
                old_ip=a.old_ip,
                new_ip=a.new_ip,
                acknowledged_by=a.acknowledged_by,
                acknowledged_at=a.acknowledged_at,
            )
            for a in projected_alerts
        ]
    )

    assignment_progress_items: list[ProfileAssignmentProgressItem] = []
    if (
        str(snapshot["role"]) == Role.STUDENT.value
        and snapshot.get("org_id") is not None
    ):
        asgn_rows = compute_student_assignment_progress_summaries(
            db,
            org_id=int(snapshot["org_id"]),
            student_id=int(snapshot["user_id"]),
            now_utc=now_utc,
            allowed_class_ids=access.allowed_class_ids,
            limit=20,
        )
        assignment_progress_items = [
            ProfileAssignmentProgressItem(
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
            for row in asgn_rows
        ]

    manage_class_id: int | None = None
    if access.can_manage and visible_enrolled:
        active_cls = next(
            (c for c in visible_enrolled if c.status == ClassStatus.ACTIVE.value),
            visible_enrolled[0],
        )
        manage_class_id = active_cls.id

    diff_raw = snapshot.get("difficulty_breakdown") or {}
    badge_raw = snapshot.get("daily_checkin_badge") or {}
    last_checkin_raw = badge_raw.get("last_checkin_date")

    return ProfileAnalyticsResponse(
        user_id=int(snapshot["user_id"]),
        username=str(snapshot["username"]),
        display_name=str(snapshot["display_name"]),
        role=Role(snapshot["role"]),
        status=UserStatus(snapshot["status"]),
        org_id=snapshot.get("org_id"),
        org_name=snapshot.get("org_name"),
        org_timezone=str(snapshot["org_timezone"]),
        avatar_url=snapshot.get("avatar_url"),
        preferred_language=str(snapshot["preferred_language"]),
        bio=snapshot.get("bio"),
        classes=[
            ProfileClassRef(id=c.id, name=c.name, status=ClassStatus(c.status))
            for c in visible_enrolled
        ],
        is_self=access.is_self,
        can_manage=access.can_manage,
        manage_class_id=manage_class_id,
        attendance=ProfileAttendanceOverview(
            selected_class_id=access.selected_class_id,
            summary=ProfileAttendanceCounts(
                present=overall_stats.present,
                late=overall_stats.late,
                excused=overall_stats.excused,
                absent=overall_stats.absent,
                total_sessions=overall_stats.total_sessions,
                attendance_rate=overall_stats.attendance_rate,
            ),
            by_class=[
                ProfileClassAttendanceSummary(
                    class_id=c.class_id,
                    class_name=c.class_name,
                    class_status=ClassStatus(c.class_status),
                    present=c.present,
                    late=c.late,
                    excused=c.excused,
                    absent=c.absent,
                    total_sessions=c.total_sessions,
                    attendance_rate=c.attendance_rate,
                )
                for c in by_class_stats
            ],
            calendar=[
                ProfileAttendanceCalendarItem(
                    session_id=e.session_id,
                    class_id=e.class_id,
                    class_name=e.class_name,
                    session_title=e.session_title,
                    local_date=dt.date.fromisoformat(e.local_date),
                    opens_at=dt.datetime.fromisoformat(e.opens_at),
                    status=AttendanceRecordStatus(e.status),
                    checked_in_at=(
                        dt.datetime.fromisoformat(e.checked_in_at)
                        if e.checked_in_at is not None
                        else None
                    ),
                    note=e.note,
                )
                for e in calendar_entries
            ],
        ),
        practice=ProfilePracticeOverview(
            distinct_ac_count=int(snapshot.get("distinct_ac_count", 0)),
            attempted_count=int(snapshot.get("attempted_count", 0)),
            difficulty_breakdown=ProfileDifficultyBreakdown(
                easy=int(diff_raw.get("easy", 0)),
                medium=int(diff_raw.get("medium", 0)),
                hard=int(diff_raw.get("hard", 0)),
            ),
            heatmap_365d={
                str(k): int(v) for k, v in (snapshot.get("heatmap_365d") or {}).items()
            },
            heatmap_start_date=dt.date.fromisoformat(str(snapshot["heatmap_start_date"])),
            heatmap_end_date=dt.date.fromisoformat(str(snapshot["heatmap_end_date"])),
            total_submissions_365d=int(snapshot.get("total_submissions_365d", 0)),
            topic_tag_mastery=[
                ProfileTopicMasteryItem(
                    category_id=int(t["category_id"]),
                    slug=str(t["slug"]),
                    name=str(t["name"]),
                    solved_count=int(t["solved_count"]),
                )
                for t in snapshot.get("topic_tag_mastery", [])
            ],
            daily_checkin_badge=ProfileDailyCheckinBadge(
                total_days=int(badge_raw.get("total_days", 0)),
                current_streak=int(badge_raw.get("current_streak", 0)),
                checked_in_today=bool(badge_raw.get("checked_in_today", False)),
                last_checkin_date=(
                    dt.date.fromisoformat(str(last_checkin_raw))
                    if last_checkin_raw is not None
                    else None
                ),
            ),
        ),
        recent_submissions=recent_items,
        contest_history=contest_history_items,
        percentile_trend=percentile_trend_items,
        assignment_progress=assignment_progress_items,
        exam_proctor_alerts=exam_proctor_alert_items,
    )


def get_profile_analytics(
    db: Session,
    *,
    ctx: AuthContext,
    username: str,
    class_id: int | None = None,
    redis_cache: Redis | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[ProfileAnalyticsResponse, bool]:
    access = _resolve_profile_access(db, ctx, username, class_id=class_id)
    effective_now = _naive_utc(now_utc)
    snapshot, cache_hit = _load_or_compute_base_snapshot(
        db,
        access.target,
        redis_cache=redis_cache,
        now_utc=effective_now,
    )
    projected = _project_snapshot_for_viewer(db, ctx, access, snapshot, now_utc=effective_now)
    return projected, cache_hit


def build_student_report_csv_stream(
    db: Session,
    *,
    ctx: AuthContext,
    username: str,
    class_id: int | None = None,
    redis_cache: Redis | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[str, Iterator[str]]:
    access = _resolve_profile_access(db, ctx, username, class_id=class_id)
    if not access.can_manage:
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only teachers and administrators in scope may export student summary reports",
        )
    effective_now = _naive_utc(now_utc)
    snapshot, _ = _load_or_compute_base_snapshot(
        db,
        access.target,
        redis_cache=redis_cache,
        now_utc=effective_now,
    )
    projected = _project_snapshot_for_viewer(db, ctx, access, snapshot, now_utc=effective_now)
    filename_slug = safe_csv_filename_slug(projected.username)

    stream = iter_student_summary_report_csv(
        username=projected.username,
        display_name=projected.display_name,
        org_name=projected.org_name,
        org_timezone=projected.org_timezone,
        preferred_language=projected.preferred_language,
        enrolled_class_names=[c.name for c in projected.classes],
        attendance_summary=AttendanceSummaryStats(
            present=projected.attendance.summary.present,
            late=projected.attendance.summary.late,
            excused=projected.attendance.summary.excused,
            absent=projected.attendance.summary.absent,
            total_sessions=projected.attendance.summary.total_sessions,
            attendance_rate=projected.attendance.summary.attendance_rate,
        ),
        by_class=[
            ClassAttendanceSummaryStats(
                class_id=c.class_id,
                class_name=c.class_name,
                class_status=c.class_status.value,
                present=c.present,
                late=c.late,
                excused=c.excused,
                absent=c.absent,
                total_sessions=c.total_sessions,
                attendance_rate=c.attendance_rate,
            )
            for c in projected.attendance.by_class
        ],
        distinct_ac_count=projected.practice.distinct_ac_count,
        attempted_count=projected.practice.attempted_count,
        easy_ac=projected.practice.difficulty_breakdown.easy,
        medium_ac=projected.practice.difficulty_breakdown.medium,
        hard_ac=projected.practice.difficulty_breakdown.hard,
        total_submissions_365d=projected.practice.total_submissions_365d,
        daily_checkin_total=projected.practice.daily_checkin_badge.total_days,
        daily_checkin_streak=projected.practice.daily_checkin_badge.current_streak,
        topic_mastery=[
            TopicMasteryCount(
                category_id=t.category_id,
                slug=t.slug,
                name=t.name,
                solved_count=t.solved_count,
            )
            for t in projected.practice.topic_tag_mastery
        ],
        recent_submissions=[
            CsvRecentSubmissionRow(
                submission_id=s.submission_id,
                problem_code=s.problem_code,
                problem_title=s.problem_title,
                language=s.language,
                verdict=s.verdict or s.status,
                raw_score=s.raw_score,
                max_score=s.max_score,
                time_ms=s.time_ms,
                memory_kb=s.memory_kb,
                created_at=s.created_at.isoformat(),
            )
            for s in projected.recent_submissions
        ],
    )
    return filename_slug, stream


def update_self_profile(
    db: Session,
    *,
    ctx: AuthContext,
    payload: SelfProfileUpdateRequest,
    redis_cache: Redis | None = None,
) -> tuple[UserSummaryResponse, bool, User]:
    fields = payload.model_fields_set
    if not fields:
        raise ApiError(400, "EMPTY_UPDATE", "At least one profile field must be provided")

    user = db.get(User, ctx.actor_user.id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        raise ApiError(401, "UNAUTHENTICATED", "Authentication required")

    wants_password_change = (
        payload.current_password is not None or payload.new_password is not None
    )
    if wants_password_change:
        if not payload.current_password or not payload.new_password:
            raise ApiError(
                400,
                "INVALID_PASSWORD_CHANGE",
                "Both current_password and new_password are required to change password",
            )
        if not verify_password(payload.current_password, user.password_hash):
            raise ApiError(400, "INVALID_CURRENT_PASSWORD", "Current password is incorrect")
        if payload.new_password == payload.current_password:
            raise ApiError(
                400,
                "PASSWORD_UNCHANGED",
                "New password must differ from the current password",
            )
        try:
            validate_password_policy(payload.new_password)
        except ValueError as exc:
            raise ApiError(400, "WEAK_PASSWORD", str(exc)) from None

    try:
        if "avatar_url" in fields:
            user.avatar_url = validate_avatar_url(payload.avatar_url)
        if "preferred_language" in fields:
            if payload.preferred_language is None:
                raise ValueError("Preferred language must not be null")
            user.preferred_language = validate_preferred_language(payload.preferred_language)
        if "bio" in fields:
            user.bio = validate_bio(payload.bio)
    except ValueError as exc:
        raise ApiError(400, "INVALID_PROFILE_INPUT", str(exc)) from None

    password_changed = False
    if wants_password_change and payload.new_password is not None:
        user.password_hash = hash_password(payload.new_password)
        user.must_change_password = False
        password_changed = True

    db.commit()
    db.refresh(user)
    invalidate_profile_analytics_cache(redis_cache, user.id)

    org_name = ctx.actor_user.org_name
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name=org_name,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=bool(user.must_change_password),
        avatar_url=user.avatar_url,
        preferred_language=user.preferred_language,
        bio=user.bio,
    )
    return UserSummaryResponse.from_actor(actor), password_changed, user
